"""One SWARMIT worker. Runs as its own small Python process, no Blender.

Blender's own data (bpy) is not thread-safe, so the coordinator snapshots
the real values in Blender's main process and hands each worker one input
file and one folder of its own. The worker does the real checking,
validating, writing and read-back here. Two workers never write the same
place. The artifact itself carries no clock and no process id, so a swarm
run and a one-at-a-time run of the same job match byte for byte.
"""
import hashlib
import json
import os
import sys
import time


def _check_value(checks, label, value, meta):
    """Validate one real value against Blender's own type and range."""
    kind = meta.get("type")
    if value is None:
        checks.append({"check": label, "ok": True, "note": "nothing set"})
        return
    if kind in ("INT", "FLOAT"):
        values = value if isinstance(value, list) else [value]
        flat = []
        for v in values:
            flat.extend(v if isinstance(v, list) else [v])
        numbers = [v for v in flat if isinstance(v, (int, float))
                   and not isinstance(v, bool)]
        ok = len(numbers) == len(flat)
        low, high = meta.get("hard_min"), meta.get("hard_max")
        if ok and isinstance(low, (int, float)) and isinstance(high, (int, float)):
            ok = all(low <= v <= high for v in numbers)
        checks.append({"check": label, "ok": bool(ok),
                       "note": "number inside Blender's range" if ok
                       else "number outside Blender's range or not a number"})
    elif kind == "ENUM":
        items = meta.get("enum_items") or []
        values = value if isinstance(value, list) else [value]
        if not items:
            checks.append({"check": label, "ok": True,
                           "note": "Blender builds this choice list live; value recorded"})
        else:
            ok = all(v in items for v in values)
            checks.append({"check": label, "ok": bool(ok),
                           "note": "choice is one Blender offers" if ok
                           else "choice is not in Blender's list"})
    elif kind == "BOOLEAN":
        values = value if isinstance(value, list) else [value]
        ok = all(isinstance(v, bool) for v in values)
        checks.append({"check": label, "ok": bool(ok), "note": "on/off value"})
    elif kind == "STRING":
        checks.append({"check": label, "ok": isinstance(value, str),
                       "note": "text value"})
    else:
        checks.append({"check": label, "ok": True,
                       "note": "recorded as Blender holds it"})


def validate(snapshot):
    checks = []
    meta = snapshot.get("setting") or {}
    if "value" in snapshot and meta:
        _check_value(checks, "current value", snapshot["value"], meta)
    for inst in snapshot.get("instances") or []:
        if "value" in inst and meta:
            _check_value(checks, "value on " + str(inst.get("where", "?")),
                         inst["value"], meta)
    if snapshot.get("kind") == "process":
        checks.append({"check": "real file scanned", "ok": True,
                       "note": "%d item(s) found" % int(snapshot.get("count", 0))})
    if snapshot.get("kind") == "addon":
        checks.append({"check": "add-on folder checked",
                       "ok": bool(snapshot.get("found")),
                       "note": "%d file(s)" % int(snapshot.get("file_count", 0))})
    if not checks:
        checks.append({"check": "record written", "ok": True,
                       "note": snapshot.get("note", "real record, nothing to range-check")})
    return checks


def main(argv):
    started = time.time_ns()
    input_path = argv[1]
    with open(input_path, encoding="utf-8") as fh:
        task = json.load(fh)
    out_dir = os.path.realpath(task["dir"])
    job_root = os.path.realpath(task["job_root"])
    result = {
        "id": task["id"], "lead_id": task["lead"]["id"],
        "lead_name": task["lead"]["name"], "kind": task["lead"]["kind"],
        "role": "Builder", "roles": task["roles"],
        "process_id": os.getpid(), "started_ns": started,
        "attempts": int(task.get("attempt", 1)), "status": "failed",
        "error": "", "path": "", "sha256": "",
    }

    def finish(code):
        result["ended_ns"] = time.time_ns()
        os.makedirs(out_dir, exist_ok=True)
        tmp = os.path.join(out_dir, "_result.json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, sort_keys=True)
        os.replace(tmp, os.path.join(out_dir, "_result.json"))
        return code

    # Gatekeeper: a worker only ever writes inside its own job folder.
    if os.path.commonpath([out_dir, job_root]) != job_root:
        print("gatekeeper refused a write outside the job folder",
              file=sys.stderr)
        return 2
    if task.get("test_failure"):
        result["error"] = "injected test failure"
        return finish(1)

    snapshot = task["snapshot"]
    checks = validate(snapshot)
    artifact = {
        "job": task["job"], "copy": task["index"],
        "lead": task["lead"]["id"], "lead_name": task["lead"]["name"],
        "kind": task["lead"]["kind"], "group": task["lead"].get("group", ""),
        "core_roles": task["roles"],
        "record": snapshot, "checks": checks,
        "checks_passed": sum(1 for c in checks if c["ok"]),
        "checks_total": len(checks),
        "setting_changed": False,
    }
    text = json.dumps(artifact, indent=2, sort_keys=True) + "\n"
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, task.get("artifact", "record.json"))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    # Validator: read the real bytes back and hash them.
    with open(path, "rb") as fh:
        back = fh.read()
    if back.decode("utf-8") != text:
        result["error"] = "read-back did not match"
        return finish(1)
    result["status"] = "done"
    result["path"] = path
    result["sha256"] = hashlib.sha256(back).hexdigest()
    result["checks_passed"] = artifact["checks_passed"]
    result["checks_total"] = artifact["checks_total"]
    return finish(0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

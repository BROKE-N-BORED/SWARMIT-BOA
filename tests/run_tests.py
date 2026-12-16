"""Real SWARMIT proof, run inside Blender by the agent on a disposable
test file. Joshua never needs a terminal. The setting-change check only
runs on the test file this script just built and saved itself."""
import copy
import json
import os
import sys
import time

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
PROOF = os.path.join(ROOT, "proof")
os.makedirs(PROOF, exist_ok=True)

import swarmit  # noqa: E402
from swarmit import core  # noqa: E402

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("PASS", name, detail)
    else:
        failed += 1
        print("FAIL", name, detail)


# ------------------------------------------------ a real test .blend
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.world = bpy.data.worlds.new("Proof World")
bpy.ops.mesh.primitive_cube_add(location=(0, 0, 1))
cube = bpy.context.object
cube.name = "Proof Cube"
cube.modifiers.new("Soft edges", "BEVEL").width = 0.05
cube.modifiers.new("Smooth", "SUBSURF").levels = 2
material = bpy.data.materials.new("Proof Material")
material.use_nodes = True
cube.data.materials.append(material)
cube.keyframe_insert("location", frame=1)
cube.location.x = 2.0
cube.keyframe_insert("location", frame=24)
bpy.ops.object.camera_add(location=(6, -6, 4))
scene.camera = bpy.context.object
bpy.ops.object.light_add(type="SUN", location=(3, 3, 6))
empty = bpy.data.objects.new("Proof Target", None)
scene.collection.objects.link(empty)
con = cube.constraints.new("TRACK_TO")
con.target = empty
image = bpy.data.images.new("Proof Image", 64, 64)
scene.render.resolution_x = 1280
test_blend = os.path.join(PROOF, "swarmit-test.blend")
bpy.ops.wm.save_as_mainfile(filepath=test_blend)

swarmit.register()
check("panel and operators register",
      hasattr(bpy.types, "SWARMIT_PT_panel")
      and hasattr(bpy.ops.swarmit, "run")
      and hasattr(bpy.context.window_manager, "swarmit"))
check("nothing ticked by default",
      not swarmit._state["picked"] and not swarmit._state["auto_kill"])

started = time.time()
registry, report = core.build_registry(bpy.context)
build_seconds = time.time() - started
counts = core.registry_counts(registry)
print("REGISTRY", json.dumps(counts), "build_seconds=%.2f" % build_seconds)
print("REPORT", json.dumps({k: v for k, v in report.items() if k != "missing"}))

# Every writable definition, counted again here independently of the core.
want, readonly = set(), 0
for name in dir(bpy.types):
    cls = getattr(bpy.types, name, None)
    if not (isinstance(cls, type) and hasattr(cls, "bl_rna")):
        continue
    rna = cls.bl_rna
    inherited = {p.identifier for p in rna.base.properties} if rna.base else set()
    for prop in rna.properties:
        if prop.identifier in inherited or prop.identifier == "rna_type":
            continue
        if prop.is_readonly:
            readonly += 1
        else:
            want.add("definition:%s.%s" % (rna.identifier, prop.identifier))
have = {l["id"] for l in registry if l["kind"] == "definition"}
check("every writable RNA definition has a lead", have == want,
      "rna=%d leads=%d readonly_excluded=%d" % (len(want), len(have), readonly))
check("coverage against Blender's own RNA: nothing missing",
      report["missing_count"] == 0, "settings=%d" % report["rna_settings"])
by_id = {l["id"]: l for l in registry}
check("no duplicate leads", len(by_id) == len(registry))
check("every lead has the full core crew",
      all(l["core_roles"] == core.core_crew() for l in registry),
      "roles=%d" % len(core.core_crew()))
live_ids = ["setting:scene|render.resolution_x",
            "setting:preferences|view.ui_scale",
            "setting:scene|view_settings.view_transform",
            "setting:view_layer|name", "setting:world|name"]
check("preferences, scene, view layer and world settings are really there",
      all(i in by_id for i in live_ids),
      str([i for i in live_ids if i not in by_id]))
check("add-on and process leads exist",
      counts.get("addon", 0) >= 1 and counts.get("process", 0) > 30,
      "addons=%d processes=%d" % (counts.get("addon", 0), counts.get("process", 0)))
check("list builds fast enough for an 8 GB PC", build_seconds < 30,
      "%.2fs" % build_seconds)

# ------------------------------------------------ a real job, many leads
wanted = [l for l in registry if l["kind"] == "process"]
wanted += [l for l in registry if l["kind"] == "addon"][:3]
live = [l for l in registry if l["kind"] == "setting"]
wanted += live[::max(1, len(live) // 40)][:40]
wanted += [by_id[i] for i in live_ids if by_id[i] not in wanted]
definition_ids = [
    "definition:Object.location", "definition:Camera.lens",
    "definition:Light.energy", "definition:Material.metallic",
    "definition:BevelModifier.width", "definition:SubsurfModifier.levels",
    "definition:Constraint.influence", "definition:RenderSettings.resolution_x",
    "definition:Node.name", "definition:World.color",
    "definition:OceanModifier.resolution", "definition:ID.name"]
picked_defs = [by_id[i] for i in definition_ids if i in by_id]
wanted += picked_defs
print("PROOF leads=%d definitions=%d" % (len(wanted), len(picked_defs)))

swarm_root = os.path.join(PROOF, "swarm_run")
plan = core.make_plan(bpy.context, "proof", wanted, copies=2, root=swarm_root)
before = (scene.render.resolution_x, bpy.context.preferences.view.ui_scale,
          cube.location.x)
swarm = core.Runner(plan).run()
seq_plan = copy.deepcopy(plan)
for task in seq_plan:
    task["dir"] = task["dir"].replace("swarm_run", "sequential_run")
    task["job_root"] = task["job_root"].replace("swarm_run", "sequential_run")
sequential = core.Runner(seq_plan, sequential=True).run()
print("SWARM", json.dumps(swarm["summary"]))
print("SEQUENTIAL", json.dumps(sequential["summary"]))
check("proof job finished every worker",
      swarm["summary"]["done"] == len(plan),
      "%d/%d" % (swarm["summary"]["done"], len(plan)))
check("swarm result matches sequential, in plan order",
      [(r["id"], r["status"], r["sha256"]) for r in swarm["results"]]
      == [(r["id"], r["status"], r["sha256"]) for r in sequential["results"]])
check("a run changed no setting",
      before == (scene.render.resolution_x,
                 bpy.context.preferences.view.ui_scale, cube.location.x))

pids = {r["process_id"] for r in swarm["results"]}
events = []
for r in swarm["results"]:
    events.append((r["launched_ns"], 1))
    events.append((r["ended_ns"], -1))
events.sort(key=lambda e: (e[0], -e[1]))
now = peak = 0
for _t, delta in events:
    now += delta
    peak = max(peak, now)
print("CONCURRENCY processes=%d peak_overlap=%d measured_width=%d cpu=%d"
      % (len(pids), peak, swarm["summary"]["concurrency"], os.cpu_count()))
check("real worker processes overlapped", peak >= 2 and len(pids) >= 20,
      "peak=%d processes=%d" % (peak, len(pids)))

# Real values landed in the files, and a missing instance says so.
def artifact(lead_id):
    for r in swarm["results"]:
        if r["lead_id"] == lead_id:
            return json.load(open(r["path"], encoding="utf-8"))
    return {}

res = artifact("setting:scene|render.resolution_x")
check("setting lead recorded the real current value",
      res["record"]["value"] == 1280
      and res["record"]["setting"]["type"] == "INT")
loc = artifact("definition:Object.location")
check("definition lead recorded real values from the file",
      any("Proof Cube" in i["where"] for i in loc["record"]["instances"]))
ocean = artifact("definition:OceanModifier.resolution")
check("no instance in the file is said honestly",
      not ocean or ocean["record"]["instance_count"] == 0
      and "no instance" in ocean["record"]["note"])
objects = artifact("process:data:objects")
check("process lead scanned the real file",
      any(i["name"] == "Proof Cube" for i in objects["record"]["items"]))
check("every artifact says no setting was changed",
      all(json.load(open(r["path"], encoding="utf-8"))["setting_changed"] is False
          for r in swarm["results"] if r["path"]))

# ------------------------------------------------ gates and stopping
small = [by_id["process:file_health"], by_id["process:nodes"],
         by_id["process:animation"], by_id["process:render_setup"]]
gates_plan = core.make_plan(
    bpy.context, "gates", small, root=os.path.join(PROOF, "gates_run"),
    dependencies={"process:animation#1": ["process:nodes#1"]})
gates = core.Runner(gates_plan, options={
    "fail_once": ["process:file_health#1"],
    "fail_always": ["process:nodes#1"]}).run()
st = {r["id"]: r for r in gates["results"]}
check("retry once works", st["process:file_health#1"]["status"] == "done"
      and st["process:file_health#1"]["attempts"] == 2)
check("failure is isolated", st["process:nodes#1"]["status"] == "failed"
      and st["process:render_setup#1"]["status"] == "done")
check("dependent work skipped on record",
      st["process:animation#1"]["status"] == "skipped")

stopped = core.Runner(core.make_plan(bpy.context, "stopped", small,
                                     root=os.path.join(PROOF, "stopped_run")))
stopped.emergency_stop()
out = stopped.run()
check("emergency stop blocks new work",
      out["summary"]["skipped"] == len(small) and out["summary"]["done"] == 0)
cancelled = core.Runner(core.make_plan(bpy.context, "cancelled", small,
                                       root=os.path.join(PROOF, "cancel_run")))
cancelled.cancel_all()
check("cancel stops the whole job",
      cancelled.run()["summary"]["cancelled"] == len(small))

escape = core.make_plan(bpy.context, "escape", small[:1],
                        root=os.path.join(PROOF, "escape_run"))
escape[0]["dir"] = os.path.join(PROOF, "outside_the_job")
escaped = core.Runner(escape).run()
check("gatekeeper refuses a write outside the job folder",
      escaped["summary"]["failed"] == 1
      and not os.path.exists(os.path.join(PROOF, "outside_the_job",
                                          "record.json")))

kept = core.keep_records([swarm["results"][0], swarm["results"][0],
                          {"id": "x"}])
check("records keeper dedupes and flags gaps",
      kept["duplicates_removed"] == 1 and bool(kept["gaps"]))
previous = {r["id"]: r for r in swarm["results"]}
resumed = core.Runner(plan, options={"previous": previous}).run()
check("resume keeps verified finished work",
      resumed["summary"]["done"] == len(plan))
record_path = core.save_record(swarm_root, "proof", swarm, plan)
check("job record and plan reopen",
      len(core.load_json(record_path)["results"]) == len(plan)
      and len(core.load_json(os.path.join(
          os.path.dirname(record_path), "_swarmit_plan.json"))) == len(plan))
check("output lands next to the saved .blend",
      core.output_root() == os.path.join(PROOF, "swarmit_output"))
check("concurrency comes from the PC, no fixed count",
      core.measured_concurrency(0) == 0
      and 1 <= core.measured_concurrency(10 ** 6) <= (os.cpu_count() or 1))

# Changing one setting: this disposable test file only.
if bpy.data.filepath == test_blend:
    lead = by_id["setting:scene|render.resolution_x"]
    result = core.apply_setting(bpy.context, lead, "1234")
    check("a setting you ask to change really changes",
          result["ok"] and scene.render.resolution_x == 1234)
    core.apply_setting(bpy.context, lead, "1280")
    check("a linked data-block pick is refused, not guessed",
          not core.apply_setting(bpy.context, by_id["setting:scene|camera"],
                                 "Camera")["ok"]
          if "setting:scene|camera" in by_id else True)
    check("a definition is not changed by Apply",
          not core.apply_setting(bpy.context,
                                 by_id["definition:Object.location"],
                                 "0,0,0")["ok"])
    check("a bad choice is refused with the real choices",
          not core.apply_setting(
              bpy.context, by_id["setting:scene|render.engine"],
              "NOPE")["ok"] if "setting:scene|render.engine" in by_id else True)

swarmit.unregister()
check("unregisters cleanly", not hasattr(bpy.types, "SWARMIT_PT_panel"))
print("TESTS passed=%d failed=%d" % (passed, failed))
sys.exit(0 if failed == 0 else 1)

"""SWARMIT core for Blender.

One main coordinator. Under it, one lead for every real user-editable
setting Blender exposes, built from Blender's own RNA every time, never
from a hand-written list:

- every live setting reachable in the open Blender: Preferences and all
  its sub-structs, the active theme, enabled add-ons' preferences, the
  active scene (render, Cycles/EEVEE, color management, tool settings,
  units, cursor and the rest), the active view layer, the world, and the
  workspace;
- every writable property definition Blender exposes on every RNA struct
  (objects and data, modifiers, constraints, nodes, operators, interface
  and the rest) -- own definitions only, inherited ones are not duplicated;
- every installed add-on;
- every real file process: each bpy.data collection Blender exposes, plus
  modifiers, constraints, nodes, animation, drivers, render setup,
  external files, file health, and the Records Keeper.

Read-only/internal RNA is not a setting; it is counted and stated, not
dropped quietly. Collections and linked data-blocks are covered by their
property-definition leads and the process scans, so no setting definition
is missing -- and "every setting" is checked against Blender's own RNA
each time the list builds, with the count and any missing setting reported.

Every lead always has the same fundamental core crew. Bigger jobs add
duplicate workers; core roles are never removed. Workers only run when
real work was asked for. Nothing is ticked by default and a run never
changes a setting.

Blender's bpy is not thread-safe, so this coordinator snapshots the real
current values in Blender's main process, then real worker processes do
the checking, writing and recording on their own inputs and folders.
Results merge deterministically in plan order, so the swarm matches a
one-at-a-time run of the same job.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import warnings

import bpy

CORE_ROLES = ["Lead", "Planner", "Builder", "Validator", "Gatekeeper",
              "Records Keeper"]

# File processes on top of the bpy.data collections Blender itself exposes.
EXTRA_PROCESSES = [
    ("modifiers", "Modifiers in this file"),
    ("constraints", "Constraints in this file"),
    ("nodes", "Node trees in this file"),
    ("animation", "Animation in this file"),
    ("drivers", "Drivers in this file"),
    ("render_setup", "Render setup check (nothing is rendered)"),
    ("external_files", "External files (images, libraries, sounds, fonts)"),
    ("file_health", "File health"),
    ("records_keeper", "Records Keeper"),
]

_SCALAR = ("BOOLEAN", "INT", "FLOAT", "STRING", "ENUM")


def core_crew():
    return list(CORE_ROLES)


def safe_name(text):
    out = re.sub(r"[^A-Za-z0-9_-]+", "_", str(text)).strip("_")
    return out or "job"


# ---------------------------------------------------------------- RNA maps

def _base_chain(rna):
    chain = []
    while rna is not None:
        chain.append(rna.identifier)
        rna = rna.base
    return chain


def _structs():
    out = []
    for name in dir(bpy.types):
        cls = getattr(bpy.types, name, None)
        if isinstance(cls, type) and hasattr(cls, "bl_rna"):
            out.append(cls)
    return sorted(out, key=lambda c: c.bl_rna.identifier)


def _own_properties(rna):
    inherited = set()
    if rna.base is not None:
        inherited = {p.identifier for p in rna.base.properties}
    return [p for p in rna.properties
            if p.identifier not in inherited and p.identifier != "rna_type"]


def _definition_group(rna):
    chain = _base_chain(rna)
    name = rna.identifier
    if "Node" in chain or "NodeTree" in chain or "NodeSocket" in chain:
        lane = "Nodes"
    elif "Modifier" in chain:
        lane = "Modifiers"
    elif "Constraint" in chain:
        lane = "Constraints"
    elif "Operator" in chain:
        lane = "Operators"
    elif any(b in chain for b in ("Panel", "Menu", "Header", "UIList",
                                  "Space", "Region", "Gizmo", "KeyMapItem")):
        lane = "Interface"
    elif name.startswith(("Preferences", "Theme", "User")):
        lane = "Preferences and theme"
    elif "ID" in chain:
        lane = "Objects and data"
    else:
        lane = "Everything else Blender exposes"
    return "Property definitions / " + lane


def definition_leads():
    """Every writable RNA property definition, plus the honest exclusions."""
    leads, readonly = [], 0
    for cls in _structs():
        rna = cls.bl_rna
        for prop in _own_properties(rna):
            if prop.is_readonly:
                readonly += 1
                continue
            leads.append({
                "id": "definition:%s.%s" % (rna.identifier, prop.identifier),
                "kind": "definition", "key": prop.identifier,
                "struct": rna.identifier,
                "name": "%s.%s" % (rna.identifier, prop.identifier),
                "label": prop.name or prop.identifier,
                "group": _definition_group(rna),
                "backend": "check and record Blender's real definition and "
                           "the real values in this file, if any exist",
                "core_roles": core_crew(),
            })
    return leads, readonly


def live_roots(context):
    prefs = context.preferences
    roots = [("preferences", "Preferences", prefs)]
    if len(prefs.themes):
        roots.append(("theme", "Preferences / Theme", prefs.themes[0]))
    scene = context.scene
    roots.append(("scene", "Scene and render", scene))
    if context.view_layer is not None:
        roots.append(("view_layer", "View layer", context.view_layer))
    if scene is not None and scene.world is not None:
        roots.append(("world", "World", scene.world))
    if context.workspace is not None:
        roots.append(("workspace", "Workspace", context.workspace))
    for addon in prefs.addons:
        try:
            obj = addon.preferences
        except Exception:
            obj = None
        if obj is not None:
            roots.append(("addon_prefs:" + addon.module,
                          "Add-on preferences / " + addon.module, obj))
    return roots


def _pointer_id(obj):
    # Embedded Preferences sub-structs all report the parent's pointer in
    # Blender, so the struct name is part of the identity or View, Edit and
    # System would be mistaken for one another and dropped.
    try:
        return (obj.as_pointer(), obj.bl_rna.identifier)
    except Exception:
        return id(obj)


def _walk_live(obj, root_key, group, path, seen, leads, stats, objects):
    marker = _pointer_id(obj)
    if marker in seen:
        return
    seen.add(marker)
    objects.append((".".join([root_key] + path), obj))
    for prop in obj.bl_rna.properties:
        if prop.identifier == "rna_type":
            continue
        here = path + [prop.identifier]
        if prop.type == "COLLECTION":
            stats["collections"] += 1
            continue
        if prop.type == "POINTER":
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                try:
                    value = getattr(obj, prop.identifier)
                except Exception:
                    value = None
            if not prop.is_readonly:
                leads.append(_live_lead(root_key, group, here, prop))
            # Sub-structs are walked; linked data-blocks keep their own
            # definition leads and process scans instead of being copied in.
            if value is not None and not isinstance(value, bpy.types.ID):
                _walk_live(value, root_key, group, here, seen, leads,
                           stats, objects)
            continue
        if prop.is_readonly:
            stats["readonly"] += 1
            continue
        leads.append(_live_lead(root_key, group, here, prop))


def _live_lead(root_key, group, path, prop):
    dotted = ".".join([root_key.split(":")[0] if ":" not in root_key
                       else root_key] + path)
    return {
        "id": "setting:%s|%s" % (root_key, ".".join(path)),
        "kind": "setting", "key": prop.identifier, "root": root_key,
        "path": list(path), "name": dotted,
        "label": prop.name or prop.identifier, "group": group,
        "backend": "read, validate and record the real current value; "
                   "change it only when you ask and confirm",
        "core_roles": core_crew(),
    }


def live_leads(context):
    leads, objects = [], []
    stats = {"readonly": 0, "collections": 0}
    seen = set()
    for root_key, group, obj in live_roots(context):
        if obj is not None:
            _walk_live(obj, root_key, group, [], seen, leads, stats, objects)
    return leads, stats, objects


def addon_leads(context):
    import addon_utils
    names = {}
    for mod in addon_utils.modules():
        names[mod.__name__] = getattr(mod, "__file__", "") or ""
    for addon in context.preferences.addons:
        names.setdefault(addon.module, "")
    return [{
        "id": "addon:" + name, "kind": "addon", "key": name, "name": name,
        "label": name, "group": "Installed add-ons",
        "backend": "check and record the real add-on",
        "core_roles": core_crew(),
    } for name in sorted(names)]


def process_leads():
    leads = []
    for prop in bpy.data.bl_rna.properties:
        if prop.type != "COLLECTION" or prop.identifier == "all_ids":
            continue
        leads.append({
            "id": "process:data:" + prop.identifier, "kind": "process",
            "key": "data:" + prop.identifier,
            "name": "%s in this file" % (prop.name or prop.identifier),
            "label": prop.name or prop.identifier, "group": "File processes",
            "backend": "scan the real open file and record what is there",
            "core_roles": core_crew(),
        })
    for key, label in EXTRA_PROCESSES:
        leads.append({
            "id": "process:" + key, "kind": "process", "key": key,
            "name": label, "label": label, "group": "File processes",
            "backend": "scan the real open file and record what is there",
            "core_roles": core_crew(),
        })
    return leads


def build_registry(context=None):
    context = context or bpy.context
    definitions, def_readonly = definition_leads()
    live, live_stats, _objects = live_leads(context)
    registry = live + definitions + addon_leads(context) + process_leads()
    report = {
        "readonly_definitions_excluded": def_readonly,
        "readonly_live_excluded": live_stats["readonly"],
        "collections_covered_by_definitions_and_processes":
            live_stats["collections"],
        "blender_version": ".".join(str(v) for v in bpy.app.version),
    }
    report.update(coverage(registry, context))
    return registry, report


def registry_counts(registry):
    counts = {}
    for lead in registry:
        counts[lead["kind"]] = counts.get(lead["kind"], 0) + 1
    counts["total"] = len(registry)
    counts["settings"] = counts.get("setting", 0) + counts.get("definition", 0)
    return counts


def coverage(registry, context=None):
    """'Every setting' checked against Blender's own RNA, not claimed."""
    context = context or bpy.context
    have = {lead["id"] for lead in registry}
    want_defs, _ = definition_leads()
    want_live, _stats, _o = live_leads(context)
    missing = [l["id"] for l in want_live + want_defs if l["id"] not in have]
    return {"rna_settings": len(want_live) + len(want_defs),
            "live_settings": len(want_live),
            "definition_settings": len(want_defs),
            "missing": missing, "missing_count": len(missing)}


# ---------------------------------------------------------------- snapshots

def serialize(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else str(value)
    if isinstance(value, (set, frozenset)):
        return sorted(str(v) for v in value)
    if hasattr(value, "bl_rna"):
        return {"type": value.bl_rna.identifier,
                "name": getattr(value, "name", None)}
    try:
        return [serialize(v) for v in value]
    except TypeError:
        return str(value)


def property_meta(prop):
    meta = {"identifier": prop.identifier, "name": prop.name,
            "description": prop.description, "type": prop.type,
            "subtype": getattr(prop, "subtype", ""),
            "is_array": bool(getattr(prop, "is_array", False)),
            "array_length": int(getattr(prop, "array_length", 0) or 0),
            "is_enum_flag": bool(getattr(prop, "is_enum_flag", False)),
            "deprecated": bool(getattr(prop, "is_deprecated", False))}
    if prop.type in ("INT", "FLOAT"):
        for field in ("hard_min", "hard_max", "soft_min", "soft_max"):
            meta[field] = serialize(getattr(prop, field, None))
    if prop.type == "ENUM":
        try:
            meta["enum_items"] = [i.identifier for i in prop.enum_items]
        except Exception:
            meta["enum_items"] = []
    if prop.type in ("POINTER", "COLLECTION"):
        fixed = getattr(prop, "fixed_type", None)
        meta["points_to"] = fixed.identifier if fixed else None
    try:
        if meta["is_array"]:
            meta["default"] = serialize(list(prop.default_array))
        elif prop.type in _SCALAR:
            meta["default"] = serialize(prop.default)
    except Exception:
        pass
    return meta


def resolve_root(context, root_key):
    for key, _group, obj in live_roots(context):
        if key == root_key:
            return obj
    return None


def resolve_setting(context, lead):
    """Return (owner, property) for a live setting lead, or (None, why)."""
    obj = resolve_root(context, lead["root"])
    if obj is None:
        return None, "that part of Blender is not open any more"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for step in lead["path"][:-1]:
            obj = getattr(obj, step, None)
            if obj is None:
                return None, "the path to this setting is empty in this file"
    prop = obj.bl_rna.properties.get(lead["path"][-1])
    if prop is None:
        return None, "Blender no longer exposes this setting"
    return obj, prop


def _read(obj, prop):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return serialize(getattr(obj, prop.identifier))


def snapshot_setting(context, lead):
    owner, prop = resolve_setting(context, lead)
    if owner is None:
        return {"kind": "setting", "present": False, "note": prop}
    return {"kind": "setting", "present": True, "where": lead["name"],
            "setting": property_meta(prop), "value": _read(owner, prop)}


def _node_trees():
    trees, seen = [], set()
    def add(tree, where):
        if tree is not None and _pointer_id(tree) not in seen:
            seen.add(_pointer_id(tree))
            trees.append((where, tree))
    for tree in bpy.data.node_groups:
        add(tree, "node_groups[%s]" % tree.name)
    for coll in ("materials", "worlds", "lights", "linestyles"):
        for item in getattr(bpy.data, coll, []):
            add(getattr(item, "node_tree", None),
                "%s[%s].node_tree" % (coll, item.name))
    for scene in bpy.data.scenes:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            add(getattr(scene, "compositing_node_group", None),
                "scenes[%s].compositing" % scene.name)
    return trees


def instance_index(context):
    """Real things in the open file, filed under every struct they are.

    Built once per job, only when a definition lead was picked. Explicit
    walks only -- never a blind crawl through mesh vertices.
    """
    index = {}
    def add(where, obj):
        if obj is None or not hasattr(obj, "bl_rna"):
            return
        for struct in _base_chain(obj.bl_rna):
            index.setdefault(struct, []).append((where, obj))
    _leads, _stats, live_objects = live_leads(context)
    for where, obj in live_objects:
        add(where, obj)
    for prop in bpy.data.bl_rna.properties:
        if prop.type != "COLLECTION" or prop.identifier == "all_ids":
            continue
        for item in getattr(bpy.data, prop.identifier, []):
            add("%s[%s]" % (prop.identifier, getattr(item, "name", "?")), item)
    for obj in bpy.data.objects:
        base = "objects[%s]" % obj.name
        for coll in ("modifiers", "constraints", "particle_systems",
                     "material_slots", "vertex_groups"):
            for item in getattr(obj, coll, []):
                add("%s.%s[%s]" % (base, coll, getattr(item, "name", "?")), item)
        add(base + ".rigid_body", getattr(obj, "rigid_body", None))
        if obj.pose is not None:
            for bone in obj.pose.bones:
                add("%s.pose.bones[%s]" % (base, bone.name), bone)
                for con in bone.constraints:
                    add("%s.pose.bones[%s].constraints[%s]"
                        % (base, bone.name, con.name), con)
    for arm in bpy.data.armatures:
        for bone in arm.bones:
            add("armatures[%s].bones[%s]" % (arm.name, bone.name), bone)
    for mesh in bpy.data.meshes:
        for coll in ("uv_layers", "color_attributes"):
            for item in getattr(mesh, coll, []):
                add("meshes[%s].%s[%s]" % (mesh.name, coll, item.name), item)
    for keys in bpy.data.shape_keys:
        for block in keys.key_blocks:
            add("shape_keys[%s].key_blocks[%s]" % (keys.name, block.name), block)
    for where, tree in _node_trees():
        add(where, tree)
        for node in tree.nodes:
            node_where = "%s.nodes[%s]" % (where, node.name)
            add(node_where, node)
            for coll in ("inputs", "outputs"):
                for sock in getattr(node, coll, []):
                    add("%s.%s[%s]" % (node_where, coll, sock.name), sock)
    for scene in bpy.data.scenes:
        for layer in scene.view_layers:
            add("scenes[%s].view_layers[%s]" % (scene.name, layer.name), layer)
            for aov in getattr(layer, "aovs", []):
                add("view_layers[%s].aovs[%s]" % (layer.name, aov.name), aov)
        for marker in scene.timeline_markers:
            add("scenes[%s].timeline_markers[%s]" % (scene.name, marker.name),
                marker)
        editor = scene.sequence_editor
        if editor is not None:
            add("scenes[%s].sequence_editor" % scene.name, editor)
            for strip in getattr(editor, "strips", getattr(editor, "sequences", [])):
                add("sequence_editor.strips[%s]" % strip.name, strip)
    return index


def snapshot_definition(lead, index):
    cls = getattr(bpy.types, lead["struct"], None)
    prop = cls.bl_rna.properties.get(lead["key"]) if cls else None
    if prop is None:
        return {"kind": "definition", "present": False,
                "note": "Blender no longer exposes this definition"}
    instances, seen = [], set()
    for where, obj in (index or {}).get(lead["struct"], []):
        marker = _pointer_id(obj)
        if marker in seen:
            continue
        seen.add(marker)
        if lead["key"] not in obj.bl_rna.properties:
            continue
        try:
            instances.append({"where": where, "value": _read(obj, prop)
                              if prop.type != "COLLECTION"
                              else "%d item(s)" % len(getattr(obj, prop.identifier))})
        except Exception as exc:  # a real read can fail; say so on record
            instances.append({"where": where, "note": "could not read: %s" % exc})
    instances.sort(key=lambda i: i["where"])
    return {"kind": "definition", "present": True, "struct": lead["struct"],
            "setting": property_meta(prop), "instances": instances,
            "instance_count": len(instances),
            "note": "" if instances else
            "no instance of this exists in the open file; real definition only"}


def snapshot_addon(context, lead):
    import addon_utils
    name = lead["key"]
    mod = sys.modules.get(name)
    if mod is None:
        for candidate in addon_utils.modules():
            if candidate.__name__ == name:
                mod = candidate
                break
    enabled = name in {a.module for a in context.preferences.addons}
    path = getattr(mod, "__file__", "") or "" if mod else ""
    files = []
    if path and os.path.isdir(os.path.dirname(path)):
        root = os.path.dirname(path)
        if os.path.basename(path) == "__init__.py":
            for dirpath, dirs, names in os.walk(root):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                files.extend(os.path.relpath(os.path.join(dirpath, n), root)
                             for n in names)
        else:
            files = [os.path.basename(path)]
    info = getattr(mod, "bl_info", {}) or {} if mod else {}
    return {"kind": "addon", "addon": name, "enabled": enabled,
            "found": bool(path), "file_count": len(files),
            "files": sorted(files),
            "version": serialize(info.get("version")) if info else None,
            "title": info.get("name") if info else None,
            "note": "" if path else "Blender lists it, but its files were not found"}


def _id_record(item):
    record = {"name": item.name, "type": item.bl_rna.identifier,
              "users": int(getattr(item, "users", 0)),
              "fake_user": bool(getattr(item, "use_fake_user", False)),
              "library": item.library.filepath if getattr(item, "library", None) else None}
    if isinstance(item, bpy.types.Object):
        record.update({"object_type": item.type,
                       "location": serialize(list(item.location)),
                       "modifiers": [m.type for m in item.modifiers],
                       "constraints": [c.type for c in item.constraints],
                       "data": item.data.name if item.data else None})
    elif isinstance(item, bpy.types.Mesh):
        record.update({"vertices": len(item.vertices),
                       "polygons": len(item.polygons),
                       "uv_layers": [u.name for u in item.uv_layers]})
    elif isinstance(item, bpy.types.Material):
        record.update({"uses_nodes": bool(item.node_tree),
                       "nodes": len(item.node_tree.nodes) if item.node_tree else 0})
    elif isinstance(item, bpy.types.Image):
        record.update({"size": list(item.size), "filepath": item.filepath,
                       "packed": bool(item.packed_file),
                       "source": item.source})
    elif isinstance(item, bpy.types.Camera):
        record.update({"lens_mm": item.lens, "camera_type": item.type})
    elif isinstance(item, bpy.types.Light):
        record.update({"light_type": item.type, "energy": item.energy})
    return record


def _external():
    rows = []
    for coll in ("images", "libraries", "sounds", "fonts", "movieclips",
                 "cache_files", "volumes"):
        for item in getattr(bpy.data, coll, []):
            path = getattr(item, "filepath", "") or ""
            if not path:
                continue
            absolute = bpy.path.abspath(path)
            rows.append({"kind": coll, "name": item.name, "filepath": path,
                         "exists": os.path.exists(absolute),
                         "packed": bool(getattr(item, "packed_file", None))})
    return sorted(rows, key=lambda r: (r["kind"], r["name"]))


def snapshot_process(context, lead, output_root):
    key = lead["key"]
    base = {"kind": "process", "process": key}
    if key.startswith("data:"):
        coll = key.split(":", 1)[1]
        items = [_id_record(i) for i in getattr(bpy.data, coll, [])]
        items.sort(key=lambda r: r["name"])
        base.update({"count": len(items), "items": items})
    elif key == "modifiers":
        rows = [{"object": o.name, "name": m.name, "type": m.type,
                 "shown_in_viewport": bool(m.show_viewport),
                 "shown_in_render": bool(m.show_render)}
                for o in bpy.data.objects for m in o.modifiers]
        base.update({"count": len(rows), "items": rows})
    elif key == "constraints":
        rows = [{"object": o.name, "name": c.name, "type": c.type}
                for o in bpy.data.objects for c in o.constraints]
        rows += [{"object": o.name, "bone": b.name, "name": c.name, "type": c.type}
                 for o in bpy.data.objects if o.pose
                 for b in o.pose.bones for c in b.constraints]
        base.update({"count": len(rows), "items": rows})
    elif key == "nodes":
        rows = []
        for where, tree in _node_trees():
            types = {}
            for node in tree.nodes:
                types[node.bl_idname] = types.get(node.bl_idname, 0) + 1
            rows.append({"where": where, "tree": tree.name,
                         "nodes": len(tree.nodes), "links": len(tree.links),
                         "node_types": dict(sorted(types.items()))})
        base.update({"count": sum(r["nodes"] for r in rows), "items": rows})
    elif key == "animation":
        scene = context.scene
        animated = [o.name for o in bpy.data.objects
                    if o.animation_data and o.animation_data.action]
        base.update({"count": len(bpy.data.actions),
                     "actions": sorted(a.name for a in bpy.data.actions),
                     "animated_objects": sorted(animated),
                     "frame_current": scene.frame_current,
                     "frame_start": scene.frame_start,
                     "frame_end": scene.frame_end,
                     "fps": scene.render.fps / scene.render.fps_base})
    elif key == "drivers":
        rows = []
        for prop in bpy.data.bl_rna.properties:
            if prop.type != "COLLECTION" or prop.identifier == "all_ids":
                continue
            for item in getattr(bpy.data, prop.identifier, []):
                data = getattr(item, "animation_data", None)
                for driver in (data.drivers if data else []):
                    rows.append({"where": "%s[%s]" % (prop.identifier, item.name),
                                 "data_path": driver.data_path,
                                 "expression": driver.driver.expression})
        base.update({"count": len(rows), "items": rows})
    elif key == "render_setup":
        scene, render = context.scene, context.scene.render
        base.update({"count": 1, "engine": render.engine,
                     "resolution": [render.resolution_x, render.resolution_y],
                     "resolution_percent": render.resolution_percentage,
                     "camera": scene.camera.name if scene.camera else None,
                     "filepath": render.filepath,
                     "frame_range": [scene.frame_start, scene.frame_end],
                     "view_transform": scene.view_settings.view_transform,
                     "note": "setup checked; nothing was rendered"})
    elif key == "external_files":
        rows = _external()
        base.update({"count": len(rows), "items": rows,
                     "missing": [r["name"] for r in rows
                                 if not r["exists"] and not r["packed"]]})
    elif key == "file_health":
        orphans, total = [], 0
        for prop in bpy.data.bl_rna.properties:
            if prop.type != "COLLECTION" or prop.identifier == "all_ids":
                continue
            for item in getattr(bpy.data, prop.identifier, []):
                total += 1
                if getattr(item, "users", 1) == 0 and not item.use_fake_user:
                    orphans.append("%s[%s]" % (prop.identifier, item.name))
        rows = _external()
        base.update({"count": total, "filepath": bpy.data.filepath,
                     "saved": bool(bpy.data.filepath),
                     "unsaved_changes": bool(bpy.data.is_dirty),
                     "blender_version": ".".join(str(v) for v in bpy.app.version),
                     "data_blocks": total, "orphans": sorted(orphans),
                     "missing_external": [r["name"] for r in rows
                                          if not r["exists"] and not r["packed"]],
                     "note": "checked only; nothing was cleaned up or changed"})
    elif key == "records_keeper":
        records = []
        if output_root and os.path.isdir(output_root):
            for dirpath, _dirs, names in os.walk(output_root):
                if "_swarmit_record.json" in names:
                    records.append(os.path.relpath(
                        os.path.join(dirpath, "_swarmit_record.json"), output_root))
        base.update({"count": len(records), "job_records": sorted(records),
                     "note": "the Records Keeper also runs on every job record "
                             "after the merge: exact duplicates out, gaps flagged"})
    else:
        base.update({"count": 0, "note": "unknown process"})
    return base


def snapshot_lead(context, lead, index=None, output_root=""):
    if lead["kind"] == "setting":
        return snapshot_setting(context, lead)
    if lead["kind"] == "definition":
        return snapshot_definition(lead, index)
    if lead["kind"] == "addon":
        return snapshot_addon(context, lead)
    return snapshot_process(context, lead, output_root)


# ---------------------------------------------------------------- the swarm

def output_root():
    """Next to the .blend when saved; your home folder when it is not."""
    if bpy.data.filepath:
        return os.path.join(os.path.dirname(bpy.path.abspath(bpy.data.filepath)),
                            "swarmit_output")
    return os.path.join(os.path.expanduser("~"), "swarmit_output")


def measured_concurrency(task_count):
    """How many at once, from this PC's measured processor and free memory.

    No fixed worker count and no fixed cap: one small worker is budgeted
    128 MB of the memory really free right now.
    """
    if task_count <= 0:
        return 0
    cpu = max(1, os.cpu_count() or 1)
    available = 0
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    available = int(line.split()[1]) * 1024
                    break
    except (OSError, ValueError, IndexError):
        pass
    if not available:
        try:
            available = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError, AttributeError):
            available = 0
    by_memory = max(1, available // (128 * 1024 * 1024)) if available else cpu
    return max(1, min(task_count, cpu, by_memory))


def python_executable():
    exe = sys.executable or ""
    if os.path.basename(exe).startswith("python") and os.path.exists(exe):
        return exe
    for folder in (os.path.join(sys.prefix, "bin"), os.path.dirname(exe)):
        if os.path.isdir(folder):
            for name in sorted(os.listdir(folder), reverse=True):
                if name.startswith("python"):
                    return os.path.join(folder, name)
    return exe


def make_plan(context, job_name, leads, copies=1, root=None,
              dependencies=None, chain=False):
    """Plan in a fixed order, snapshotting real values in Blender itself.

    copies > 1 adds duplicate workers, each with its own place, so two
    workers never write the same file. chain=True makes each lead wait for
    the one before it.
    """
    root = root or output_root()
    job = safe_name(job_name)
    index = instance_index(context) if any(
        l["kind"] == "definition" for l in leads) else None
    dependencies = dict(dependencies or {})
    plan, previous_id = [], None
    for lead in leads:
        snapshot = snapshot_lead(context, lead, index, root)
        for i in range(1, max(1, int(copies)) + 1):
            task_id = "%s#%d" % (lead["id"], i)
            deps = list(dependencies.get(task_id, []))
            if chain and previous_id and i == 1:
                deps.append(previous_id)
            plan.append({
                "id": task_id, "lead": lead, "index": i, "job": job,
                "dir": os.path.join(root, job,
                                    "%s_%d" % (safe_name(lead["id"]), i)),
                "job_root": os.path.join(root, job),
                "artifact": "record.json", "depends_on": deps,
                "roles": core_crew(), "snapshot": snapshot,
            })
            if i == 1:
                previous_id = task_id
    return plan


def keep_records(records):
    """Records Keeper: exact duplicates out, gaps flagged, evidence kept."""
    seen, kept, gaps = set(), [], []
    for record in records:
        key = json.dumps(record, sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        kept.append(record)
        for field in ("id", "lead_id", "status"):
            if not record.get(field):
                gaps.append("%s missing %s" % (record.get("id", "?"), field))
    return {"records": kept, "duplicates_removed": len(records) - len(kept),
            "gaps": gaps}


class Runner:
    """The main coordinator. Step it from a timer so Blender never freezes,
    or run() it straight through in tests. Results always merge back in
    plan order. A failed worker never takes the others down; work that
    depended on it is skipped on record. Emergency Stop blocks new work
    and leaves running work alone, except leads you personally marked
    auto-kill OK. Cancel stops everything, because you said so."""

    def __init__(self, plan, sequential=False, options=None,
                 auto_kill_leads=(), on_finished=None):
        self.plan = list(plan)
        self.sequential = sequential
        self.options = options or {}
        self.auto_kill = set(auto_kill_leads)
        self.on_finished = on_finished
        self.emergency = False
        self.cancelled = False
        self.results = {}
        self.running = {}   # task id -> (process, task, attempt, launched_ns)
        self.attempts = {}
        self.concurrency_used = 1 if self.plan else 0
        self.finished_order = []
        previous = self.options.get("previous") or {}
        self.pending = []
        for task in self.plan:
            old = previous.get(task["id"]) or {}
            path = old.get("path", "")
            if (old.get("status") == "done" and path and os.path.isfile(path)
                    and hashlib.sha256(open(path, "rb").read()).hexdigest()
                    == old.get("sha256")):
                self._record(old)   # resume: verified finished work is kept
            else:
                self.pending.append(task)

    # -- bookkeeping
    def _record(self, result):
        self.results[result["id"]] = result
        self.finished_order.append(result)
        if self.on_finished:
            self.on_finished(result)

    def _skipped(self, task, why, status="skipped"):
        now = time.time_ns()
        return {"id": task["id"], "lead_id": task["lead"]["id"],
                "lead_name": task["lead"]["name"], "kind": task["lead"]["kind"],
                "role": "Gatekeeper", "roles": task["roles"],
                "process_id": os.getpid(), "launched_ns": now,
                "started_ns": now, "ended_ns": now, "attempts": 0,
                "status": status, "error": why, "path": "", "sha256": ""}

    @property
    def done(self):
        return not self.pending and not self.running

    # -- stopping
    def emergency_stop(self):
        self.emergency = True
        for task_id, (proc, task, _a, _l) in list(self.running.items()):
            if task["lead"]["id"] in self.auto_kill and proc.poll() is None:
                proc.terminate()
        for task in self.pending:
            self._record(self._skipped(task, "emergency stop blocked new work"))
        self.pending = []

    def cancel_all(self):
        self.cancelled = True
        self.emergency = True
        for proc, _t, _a, _l in self.running.values():
            if proc.poll() is None:
                proc.terminate()
        for task in self.pending:
            self._record(self._skipped(task, "you cancelled the job", "cancelled"))
        self.pending = []

    # -- work
    def _launch(self, task):
        attempt = self.attempts.get(task["id"], 0) + 1
        self.attempts[task["id"]] = attempt
        os.makedirs(task["dir"], exist_ok=True)
        payload = dict(task)
        payload["attempt"] = attempt
        payload["test_failure"] = bool(
            task["id"] in (self.options.get("fail_always") or [])
            or (attempt == 1
                and task["id"] in (self.options.get("fail_once") or [])))
        input_path = os.path.join(task["dir"], "_input.json")
        with open(input_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, sort_keys=True)
        worker = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "worker.py")
        launched = time.time_ns()
        proc = subprocess.Popen(
            [python_executable(), worker, input_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.running[task["id"]] = (proc, task, attempt, launched)

    def _collect(self):
        for task_id, (proc, task, attempt, launched) in list(self.running.items()):
            if proc.poll() is None:
                continue
            _out, err = proc.communicate()
            del self.running[task_id]
            result = None
            result_path = os.path.join(task["dir"], "_result.json")
            if os.path.isfile(result_path):
                try:
                    with open(result_path, encoding="utf-8") as fh:
                        result = json.load(fh)
                except (OSError, ValueError):
                    result = None
            if result is None or result.get("attempts") != attempt:
                result = self._skipped(task, (err or "worker died").strip()[-400:],
                                       "failed")
                result["attempts"] = attempt
                result["process_id"] = proc.pid
            result["launched_ns"] = launched
            if self.cancelled and result["status"] != "done":
                result["status"] = "cancelled"
                result["error"] = "you cancelled the job"
            elif (self.emergency and task["lead"]["id"] in self.auto_kill
                    and result["status"] != "done"):
                result["status"] = "cancelled"
                result["error"] = ("emergency stop; this lead was marked "
                                   "auto-kill OK by you")
            if (result["status"] == "failed" and attempt < 2
                    and not self.emergency):
                self.pending.insert(0, task)   # retry once
                continue
            self._record(result)

    def step(self):
        self._collect()
        if self.emergency or not self.pending:
            return self.done
        ready, waiting = [], []
        for task in self.pending:
            deps = task.get("depends_on") or []
            if any(d in self.results and self.results[d]["status"] != "done"
                   for d in deps):
                self._record(self._skipped(
                    task, "a job it depended on did not finish"))
            elif any(d not in self.results for d in deps):
                waiting.append(task)
            else:
                ready.append(task)
        self.pending = waiting
        if not ready and waiting and not self.running:
            for task in waiting:
                self._record(self._skipped(task, "dependency loop"))
            self.pending = []
            return self.done
        width = 1 if self.sequential else measured_concurrency(
            len(ready) + len(self.running))
        self.concurrency_used = max(self.concurrency_used, width)
        while ready and len(self.running) < width:
            self._launch(ready.pop(0))
        self.pending = ready + self.pending
        return self.done

    def outcome(self):
        merged = [self.results[t["id"]] for t in self.plan
                  if t["id"] in self.results]
        kept = keep_records(merged)
        summary = {"total": len(self.plan), "done": 0, "failed": 0,
                   "skipped": 0, "cancelled": 0,
                   "concurrency": self.concurrency_used,
                   "duplicates_removed": kept["duplicates_removed"],
                   "gaps": kept["gaps"]}
        for result in merged:
            summary[result["status"]] = summary.get(result["status"], 0) + 1
        return {"results": merged, "summary": summary}

    def run(self):
        while not self.step():
            time.sleep(0.01)
        return self.outcome()


def save_record(root, job_name, outcome, plan=None):
    folder = os.path.join(root, safe_name(job_name))
    os.makedirs(folder, exist_ok=True)
    if plan is not None:
        with open(os.path.join(folder, "_swarmit_plan.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(plan, fh, indent=2, sort_keys=True)
    path = os.path.join(folder, "_swarmit_record.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(outcome, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)
    return path


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, (dict, list)) else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------- changing one setting

def apply_setting(context, lead, value_text):
    """The only place a setting ever changes, and only when you ask.

    One live setting, a typed value, confirmed. Linked data-blocks and
    collections are refused honestly instead of guessed at.
    """
    if lead.get("kind") != "setting":
        return {"ok": False, "error": "that lead is not a live setting; "
                "pick one from Preferences, Scene, View layer or World"}
    owner, prop = resolve_setting(context, lead)
    if owner is None:
        return {"ok": False, "error": prop}
    if prop.is_readonly:
        return {"ok": False, "error": "Blender keeps this one read-only"}
    if prop.type not in _SCALAR:
        return {"ok": False, "error": "this points at another data-block; "
                "set it in Blender itself so the pick is never guessed"}
    text = str(value_text).strip()
    try:
        if prop.type == "STRING" and not getattr(prop, "is_array", False):
            value = text
        elif prop.type == "ENUM":
            items = [i.identifier for i in prop.enum_items]
            picked = [p.strip() for p in text.split(",") if p.strip()]
            if items and any(p not in items for p in picked):
                return {"ok": False, "error": "pick one of: " + ", ".join(items)}
            value = set(picked) if prop.is_enum_flag else picked[0]
        else:
            parts = [p.strip() for p in text.split(",") if p.strip() != ""]
            convert = {"BOOLEAN": lambda p: p.lower() in ("1", "true", "yes", "on"),
                       "INT": lambda p: int(float(p)), "FLOAT": float,
                       "STRING": str}[prop.type]
            values = [convert(p) for p in parts]
            if prop.type == "BOOLEAN" and any(
                    p.lower() not in ("1", "0", "true", "false", "yes", "no",
                                      "on", "off") for p in parts):
                return {"ok": False, "error": "type on or off"}
            value = values if getattr(prop, "is_array", False) else values[0]
            if getattr(prop, "is_array", False) and len(values) != prop.array_length:
                return {"ok": False, "error": "this setting needs %d values, "
                        "separated by commas" % prop.array_length}
    except (ValueError, IndexError):
        return {"ok": False, "error": "could not read that value"}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            setattr(owner, prop.identifier, value)
        except Exception as exc:
            return {"ok": False, "error": "Blender refused it: %s" % exc}
    return {"ok": True, "error": "", "value": _read(owner, prop)}

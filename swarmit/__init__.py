"""SWARMIT for Blender -- the panel Joshua sees.

Press N in the 3D view and open the SWARMIT tab. Plain words, the numbers
that matter first, technical detail behind a toggle. Nothing is ticked
for you, a run never changes a setting, and Blender stays usable while
work runs: a timer steps the coordinator and the live view only shows
real finished workers as they land.

Works installed either way: as a Blender extension (see
blender_manifest.toml) or as a classic add-on folder in scripts/addons,
which is how the double-click installer puts it in, so bl_info is here.
"""

bl_info = {
    "name": "SWARMIT",
    "author": "Broke n' Bored Studio",
    "version": (1, 0, 0),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar > SWARMIT",
    "description": ("One lead for every setting Blender has, "
                    "real workers, records for everything"),
    "category": "System",
}

import os

import bpy
from bpy.props import (BoolProperty, EnumProperty, IntProperty,
                       PointerProperty, StringProperty)

from . import core

PAGE = 12
_state = {"registry": [], "report": {}, "picked": set(), "auto_kill": set(),
          "runner": None, "finished": [], "status": "", "groups": [],
          "job": "", "root": "", "plan": []}


def _by_id():
    return {lead["id"]: lead for lead in _state["registry"]}


def _group_items(self, context):
    items = [("ALL", "All groups", "Every lead")]
    for group in _state["groups"]:
        items.append((group, group, group))
    _state["group_items"] = items   # Blender needs the strings kept alive
    return items


class SwarmitSettings(bpy.types.PropertyGroup):
    search: StringProperty(name="Search", default="",
                           description="Type part of a name, like resolution")
    group: EnumProperty(name="Group", items=_group_items)
    page: IntProperty(name="Page", default=0, min=0)
    job_name: StringProperty(name="Job name", default="my job")
    copies: IntProperty(
        name="Workers per lead", default=1, min=1,
        description="Duplicates doing the same job in different places")
    chain: BoolProperty(
        name="Each lead waits for the one before it", default=False)
    show_labels: BoolProperty(name="Show names", default=True)
    show_details: BoolProperty(name="Technical detail", default=False)
    new_value: StringProperty(name="New value", default="")
    last_record: StringProperty(name="Last job record", default="")


def _filtered(settings):
    text = settings.search.strip().lower()
    out = []
    for lead in _state["registry"]:
        if settings.group != "ALL" and lead["group"] != settings.group:
            continue
        if text and text not in (lead["id"] + " " + lead["name"] + " "
                                 + lead["label"] + " " + lead["group"]).lower():
            continue
        out.append(lead)
    return out


def _redraw():
    wm = bpy.context.window_manager
    for window in wm.windows:
        for area in window.screen.areas:
            area.tag_redraw()


class SWARMIT_OT_build_list(bpy.types.Operator):
    bl_idname = "swarmit.build_list"
    bl_label = "Build the list from Blender"
    bl_description = ("Map every setting, add-on and process from Blender "
                      "itself. Nothing is ticked for you")

    def execute(self, context):
        registry, report = core.build_registry(context)
        _state["registry"] = registry
        _state["report"] = report
        _state["groups"] = sorted({l["group"] for l in registry})
        known = {l["id"] for l in registry}
        _state["picked"] &= known
        _state["auto_kill"] &= known
        counts = core.registry_counts(registry)
        _state["status"] = ("%d settings, %d leads in all, %d missing."
                            % (counts["settings"], counts["total"],
                               report["missing_count"]))
        print("SWARMIT", _state["status"], "missing:", report["missing"][:10])
        context.window_manager.swarmit.page = 0
        return {"FINISHED"}


class SWARMIT_OT_toggle(bpy.types.Operator):
    bl_idname = "swarmit.toggle"
    bl_label = "Tick"
    lead_id: StringProperty()
    auto_kill: BoolProperty(default=False)

    def execute(self, context):
        picked = _state["auto_kill"] if self.auto_kill else _state["picked"]
        picked.symmetric_difference_update({self.lead_id})
        return {"FINISHED"}


class SWARMIT_OT_page(bpy.types.Operator):
    bl_idname = "swarmit.page"
    bl_label = "Page"
    step: IntProperty(default=1)

    def execute(self, context):
        settings = context.window_manager.swarmit
        pages = max(1, -(-len(_filtered(settings)) // PAGE))
        settings.page = min(max(0, settings.page + self.step), pages - 1)
        return {"FINISHED"}


class SWARMIT_OT_clear(bpy.types.Operator):
    bl_idname = "swarmit.clear"
    bl_label = "Untick everything"

    def execute(self, context):
        _state["picked"].clear()
        _state["auto_kill"].clear()
        return {"FINISHED"}


def _tick():
    runner = _state["runner"]
    if runner is None:
        return None
    finished = runner.step()
    _redraw()
    if not finished:
        return 0.2
    outcome = runner.outcome()
    path = core.save_record(_state["root"], _state["job"], outcome,
                            _state["plan"])
    bpy.context.window_manager.swarmit.last_record = path
    s = outcome["summary"]
    _state["status"] = ("Done: %d finished, %d failed, %d skipped, "
                        "%d cancelled. Files: %s"
                        % (s["done"], s["failed"], s["skipped"], s["cancelled"],
                           os.path.dirname(path)))
    _state["runner"] = None
    _redraw()
    return None


def _start(runner, root, job, plan):
    _state.update({"runner": runner, "root": root, "job": job, "plan": plan,
                   "finished": []})
    runner.on_finished = _state["finished"].append
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=0.05)


class SWARMIT_OT_run(bpy.types.Operator):
    bl_idname = "swarmit.run"
    bl_label = "Run"
    bl_description = ("Run real workers for what you ticked. No setting is "
                      "ever changed by a run")

    def execute(self, context):
        if _state["runner"] is not None:
            self.report({"WARNING"}, "A job is already running")
            return {"CANCELLED"}
        settings = context.window_manager.swarmit
        by_id = _by_id()
        leads = [by_id[i] for i in (l["id"] for l in _state["registry"])
                 if i in _state["picked"]]
        if not leads:
            self.report({"WARNING"}, "Tick something first -- nothing is "
                                     "ticked for you")
            return {"CANCELLED"}
        root = core.output_root()
        plan = core.make_plan(context, settings.job_name, leads,
                              settings.copies, root, chain=settings.chain)
        _start(core.Runner(plan, auto_kill_leads=_state["auto_kill"]),
               root, settings.job_name, plan)
        _state["status"] = "Running %d real workers..." % len(plan)
        return {"FINISHED"}


class SWARMIT_OT_emergency_stop(bpy.types.Operator):
    bl_idname = "swarmit.emergency_stop"
    bl_label = "Emergency Stop"
    bl_description = ("Block new work. Running work is left alone, except "
                      "leads you personally marked auto-kill OK")

    def execute(self, context):
        if _state["runner"] is not None:
            _state["runner"].emergency_stop()
            _state["status"] = "Emergency Stop: no new work will start."
        return {"FINISHED"}


class SWARMIT_OT_cancel(bpy.types.Operator):
    bl_idname = "swarmit.cancel"
    bl_label = "Cancel the whole job"

    def execute(self, context):
        if _state["runner"] is not None:
            _state["runner"].cancel_all()
            _state["status"] = "Cancelling everything."
        return {"FINISHED"}


class SWARMIT_OT_resume(bpy.types.Operator):
    bl_idname = "swarmit.resume"
    bl_label = "Resume the last job"
    bl_description = ("Reopen the last job record. Finished work whose file "
                      "still checks out is kept; the rest runs again")

    def execute(self, context):
        settings = context.window_manager.swarmit
        if _state["runner"] is not None or not settings.last_record:
            self.report({"WARNING"}, "No finished job record to resume")
            return {"CANCELLED"}
        folder = os.path.dirname(settings.last_record)
        plan = core.load_json(os.path.join(folder, "_swarmit_plan.json"))
        record = core.load_json(settings.last_record)
        if not plan:
            self.report({"WARNING"}, "That job record has no plan beside it")
            return {"CANCELLED"}
        previous = {r["id"]: r for r in record.get("results", [])}
        _start(core.Runner(plan, options={"previous": previous},
                           auto_kill_leads=_state["auto_kill"]),
               os.path.dirname(folder), os.path.basename(folder), plan)
        _state["status"] = "Resuming %s..." % os.path.basename(folder)
        return {"FINISHED"}


class SWARMIT_OT_apply(bpy.types.Operator):
    bl_idname = "swarmit.apply"
    bl_label = "Apply the new value"
    bl_description = "Change exactly the one ticked setting, after you confirm"

    def invoke(self, context, event):
        if len(_state["picked"]) != 1:
            self.report({"WARNING"}, "Tick exactly one setting to change it")
            return {"CANCELLED"}
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        settings = context.window_manager.swarmit
        if len(_state["picked"]) != 1:
            self.report({"WARNING"}, "Tick exactly one setting to change it")
            return {"CANCELLED"}
        lead = _by_id()[next(iter(_state["picked"]))]
        result = core.apply_setting(context, lead, settings.new_value)
        if result["ok"]:
            _state["status"] = "%s is now %s" % (lead["name"], result["value"])
            return {"FINISHED"}
        self.report({"WARNING"}, result["error"])
        _state["status"] = result["error"]
        return {"CANCELLED"}


class SWARMIT_PT_panel(bpy.types.Panel):
    bl_label = "SWARMIT"
    bl_idname = "SWARMIT_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "SWARMIT"

    def draw(self, context):
        layout = self.layout
        settings = context.window_manager.swarmit
        registry, report = _state["registry"], _state["report"]
        if not registry:
            layout.label(text="One lead for every setting Blender has.")
            layout.label(text="Press this and SWARMIT maps Blender itself:")
            layout.operator("swarmit.build_list", icon="FILE_REFRESH")
            return
        counts = core.registry_counts(registry)
        box = layout.box()
        box.label(text="%d settings  -  %d leads in all"
                  % (counts["settings"], counts["total"]), icon="OUTLINER")
        box.label(text="Missing: %d.  6 core roles on every lead."
                  % report.get("missing_count", 0))
        box.label(text="Ticked by you: %d" % len(_state["picked"]))
        layout.operator("swarmit.build_list", text="Rebuild the list",
                        icon="FILE_REFRESH")
        layout.prop(settings, "group", text="")
        layout.prop(settings, "search", text="", icon="VIEWZOOM")
        found = _filtered(settings)
        pages = max(1, -(-len(found) // PAGE))
        page = min(settings.page, pages - 1)
        row = layout.row(align=True)
        row.operator("swarmit.page", text="", icon="TRIA_LEFT").step = -1
        row.label(text="%d shown - page %d of %d" % (len(found), page + 1, pages))
        row.operator("swarmit.page", text="", icon="TRIA_RIGHT").step = 1
        layout.label(text="Tick what you want. The X is auto-kill OK, "
                          "yours to set.")
        for lead in found[page * PAGE:(page + 1) * PAGE]:
            row = layout.row(align=True)
            op = row.operator(
                "swarmit.toggle", text=lead["name"],
                icon="CHECKBOX_HLT" if lead["id"] in _state["picked"]
                else "CHECKBOX_DEHLT", depress=lead["id"] in _state["picked"])
            op.lead_id, op.auto_kill = lead["id"], False
            op = row.operator(
                "swarmit.toggle", text="", icon="X",
                depress=lead["id"] in _state["auto_kill"])
            op.lead_id, op.auto_kill = lead["id"], True
        layout.operator("swarmit.clear")
        layout.separator()
        layout.prop(settings, "job_name")
        layout.prop(settings, "copies")
        layout.prop(settings, "chain")
        running = _state["runner"] is not None
        row = layout.row(align=True)
        row.enabled = not running
        row.operator("swarmit.run", icon="PLAY")
        row.operator("swarmit.resume", text="Resume last", icon="FILE_REFRESH")
        row = layout.row(align=True)
        row.enabled = running
        row.alert = True
        row.operator("swarmit.emergency_stop", icon="CANCEL")
        layout.operator("swarmit.cancel")
        if _state["status"]:
            for line in _wrap(_state["status"]):
                layout.label(text=line)
        layout.separator()
        layout.label(text="Change one setting (a run never does):")
        layout.prop(settings, "new_value")
        layout.operator("swarmit.apply")
        if _state["finished"]:
            layout.separator()
            layout.prop(settings, "show_labels")
            layout.label(text="Main coordinator", icon="OUTLINER")
            by_lead = {}
            for result in _state["finished"]:
                by_lead.setdefault(result["lead_name"], []).append(result)
            for lead_name in list(by_lead)[-10:]:
                layout.label(text="    " + (lead_name if settings.show_labels
                                            else "lead"))
                for result in by_lead[lead_name]:
                    icon = {"done": "CHECKMARK", "failed": "ERROR",
                            "skipped": "TRIA_RIGHT",
                            "cancelled": "X"}.get(result["status"], "DOT")
                    text = ("        %s worker %s - %s"
                            % (result["role"], result["process_id"],
                               result["status"]) if settings.show_labels
                            else "        " + result["status"])
                    layout.label(text=text, icon=icon)
        layout.separator()
        layout.prop(settings, "show_details")
        if settings.show_details:
            for line in (
                    "Live settings: %d" % counts.get("setting", 0),
                    "Property definitions: %d" % counts.get("definition", 0),
                    "Add-ons: %d   Processes: %d"
                    % (counts.get("addon", 0), counts.get("process", 0)),
                    "Read-only RNA excluded: %d definitions, %d live"
                    % (report.get("readonly_definitions_excluded", 0),
                       report.get("readonly_live_excluded", 0)),
                    "Core roles: " + ", ".join(core.CORE_ROLES),
                    "At once, from this PC: %d"
                    % core.measured_concurrency(10 ** 6),
                    "Output: " + core.output_root(),
                    "Workers are real processes on snapshots taken in",
                    "Blender itself, because bpy is not thread-safe."):
                layout.label(text=line)


def _wrap(text, width=44):
    lines, line = [], ""
    for word in str(text).split():
        if len(line) + len(word) + 1 > width and line:
            lines.append(line)
            line = word
        else:
            line = (line + " " + word).strip()
    return lines + ([line] if line else [])


CLASSES = (SwarmitSettings, SWARMIT_OT_build_list, SWARMIT_OT_toggle,
           SWARMIT_OT_page, SWARMIT_OT_clear, SWARMIT_OT_run,
           SWARMIT_OT_emergency_stop, SWARMIT_OT_cancel, SWARMIT_OT_resume,
           SWARMIT_OT_apply, SWARMIT_PT_panel)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.swarmit = PointerProperty(type=SwarmitSettings)


def unregister():
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    if hasattr(bpy.types.WindowManager, "swarmit"):
        del bpy.types.WindowManager.swarmit
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)

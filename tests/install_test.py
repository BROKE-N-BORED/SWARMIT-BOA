import bpy, sys, os, time
mods=[a.module for a in bpy.context.preferences.addons]
print("ENABLED", [m for m in mods if 'swarmit' in m])
assert any('swarmit' in m for m in mods), mods
assert hasattr(bpy.types,"SWARMIT_PT_panel")
mod=[m for n,m in sys.modules.items() if n.endswith('swarmit') and hasattr(m,'_state')][0]
print("MODULE",mod.__name__)
bpy.ops.swarmit.build_list()
print("STATUS",mod._state["status"],"picked",len(mod._state["picked"]))
assert not mod._state["picked"]
bpy.ops.swarmit.toggle(lead_id="process:file_health", auto_kill=False)
bpy.ops.swarmit.toggle(lead_id="setting:scene|render.resolution_x", auto_kill=False)
s=bpy.context.window_manager.swarmit
s.job_name="install proof"
# unsaved file -> home fallback (clean HOME in this test)
bpy.ops.swarmit.run()
for _ in range(600):
    if mod._state["runner"] is None: break
    mod._tick(); time.sleep(0.05)
print("FINAL",mod._state["status"])
assert mod._state["runner"] is None
assert os.path.isfile(s.last_record), s.last_record
print("RECORD",s.last_record)
print("INSTALL TEST OK")

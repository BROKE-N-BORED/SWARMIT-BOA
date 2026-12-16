# SWARMIT for Blender

Simple numbers first (counted on a real test .blend, Blender
5.3.0 on the build machine, 2026-12-15):

- **11,030 settings** — 2,513 live settings in the open Blender
  (Preferences and all its sub-structs, the theme, enabled add-ons'
  preferences, scene and render, view layer, world, workspace) + 8,517
  writable property definitions Blender exposes (objects and data,
  modifiers, constraints, nodes, operators, interface, and the rest).
  Every one has its own lead. Missing: **0**.
- **11,091 leads in all** — the settings above, plus 13 installed add-ons
  and 48 file processes. (11,092 once SWARMIT itself is installed — it
  counts itself too.)
- **6 core roles on every lead, always**: Lead, Planner, Builder,
  Validator, Gatekeeper, Records Keeper.
- Proof job: **214 real worker processes, 214 finished, 4 at once** on
  the build machine, and the swarm result matched a one-at-a-time run exactly.
- **34/34 tests passed**, plus a clean-config install test: Blender
  installed and enabled the packaged zip itself, built the list, and ran
  a job from the panel operators with no errors.

The counts move a little with the open file and enabled add-ons — that is
why the list is built from Blender's own RNA every time you press the
button, never from a hand-written list. "Every setting" is checked
against Blender's own RNA each time, and the panel shows the count and
any missing setting. Read-only/internal RNA is not a setting: 1,769
read-only definitions and 110 read-only live values were excluded and are
stated in the panel's technical detail. Collections and linked
data-blocks are covered by their definition leads and the process scans,
so no setting definition is missing. The list built in about 4 seconds
on a loaded build machine, and the panel only ever draws one page of 12, so 11,000
leads stay light on an 8 GB PC.

## Install it (clicks only, no terminal)

1. Download **SWARMIT-BOA-v1.0.0.zip** from the Release.
2. Unzip it and keep everything in that one folder together.
3. Double-click **Install SWARMIT** in that folder. If it opens as text
   or your file manager asks first, right-click it, choose **Allow
   Launching** if you see it, then double-click again.
4. A window opens and looks for Blender on its own. Click **Install
   SWARMIT** and wait for it to say it is done. It asks Blender itself
   where add-ons belong, puts SWARMIT in, turns it on, and checks in a
   fresh Blender that it stayed on. **Uninstall SWARMIT** in the same
   folder takes it out again; your .blend files and job records are not
   touched.

## Use it

1. In the 3D view press **N** and open the **SWARMIT** tab on the right.
   Press **Build the list from Blender**. The numbers appear at the top —
   that is how you know it worked.
2. Pick a group or type in the search box (like `resolution`), and tick
   the settings, add-ons or processes you want. Nothing is ticked for
   you. The small X beside a row is "auto-kill OK" — yours to set, off
   for everything by default.
3. Name the job. Set workers per lead if you want duplicates doing the
   same job in different places.
4. Press **Run**. Real finished workers appear in the live view under
   Main coordinator > lead > worker, and you can keep looking around
   Blender while it runs. Names can be turned off.
5. Files land in `swarmit_output/<job name>/` next to your .blend — or in
   your home folder if the file was never saved — with a job record.

No setting is ever changed by a run. To change one, tick exactly one live
setting, type the new value, press Apply, and confirm. Linked data-block
picks (like which camera) are refused honestly instead of guessed.

**Emergency Stop** blocks new work and leaves running work alone, except
leads Joshua personally marked auto-kill OK. **Cancel the whole job**
stops everything. **Resume last** reopens the last job record.

## What each lead really does

- Live setting lead: reads, validates against Blender's own type and
  range, and records the real current value; applies a new value only
  when Joshua asks and confirms.
- Property definition lead: records Blender's real definition (type,
  range, default, choices) and the real values on every instance in the
  open file — objects, meshes, modifiers, constraints, nodes, bones,
  shape keys, view layers and more. If no instance exists in the file,
  the record says so honestly.
- Add-on lead: checks and records the real add-on and its files.
- Process lead: scans the real open file — every bpy.data collection
  Blender exposes (objects, meshes, materials, textures, lights,
  cameras, images, actions, libraries and the rest), plus modifiers,
  constraints, node trees, animation, drivers, render setup (nothing is
  rendered), external files, file health (checked only, nothing cleaned
  up), and the Records Keeper.

Workers run only when real work was asked for. Blender's bpy is not
thread-safe, so the coordinator snapshots the real values in Blender
itself, then real worker processes do the checking, writing and recording
on their own inputs and folders — two workers never write the same file.
Results merge back in plan order. How many run at once comes from the
PC's measured processor count and free memory — no fixed worker count.
Dependencies, gates, retry once, failure isolation, cancel, resume from
the job record, and a Records Keeper that removes exact duplicates and
flags gaps are all in the core and tested.

## Honest limits

- Verified headless on the build machine only. A screenshot was attempted under a
  virtual display and came out black (no GPU there), so the panel was
  **not visually checked** — the panel code ran in a real Blender GUI
  session with no errors, but nobody has seen it. Joshua's real-PC
  verdict closes it.
- A setting lead's basic operation is check/record, plus apply on
  request. That is real, but it is not mastery of every setting. No lead
  models, renders, or edits your scene.
- Operator settings are only what RNA exposes as definitions (7 in
  Blender 5.3); Blender builds most operator options live when an
  operator runs, so they are not standing settings.
- Built and tested on Blender 5.3.0; the manifest allows 4.2.0 and up,
  but 4.x was not tested.

## Files

- `swarmit/` — the add-on source (panel, core, worker, manifest)
- `installer/` — the double-click installer and uninstaller window
- `Install SWARMIT.desktop`, `Uninstall SWARMIT.desktop` — the launchers
- `tests/` — the proof and clean-install tests (they build their own
  disposable test file; no proof outputs are kept in the repo)

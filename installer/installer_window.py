#!/usr/bin/env python3
"""Double-click installer and uninstaller for SWARMIT.

Standard library only. The person using this never needs a terminal:
the two .desktop files beside this folder open this window, and this
program does all the work itself, including asking Blender where its
own add-ons belong.

Window choices, in order:
  1. tkinter (the normal window)
  2. zenity dialogs, if this computer has no tkinter
  3. a plain desktop notification plus a log file, if neither exists

The work itself (find Blender, copy the add-on, turn it on, check it
really turned on) lives in plain functions at the top so it can be
tested without opening a window.
"""

import json
import os
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

ADDON_NAME = "swarmit"
DISPLAY_NAME = "SWARMIT"
MARKER = "SWARMIT_RESULT="

HERE = Path(__file__).resolve().parent          # installer/
ROOT = HERE.parent                              # the downloaded folder
SOURCE = ROOT / ADDON_NAME                      # the add-on package
ICON = HERE / "swarmit.png"

HOW_TO_OPEN = (
    "How to open it:\n"
    "1. Open Blender. If Blender was already open, close it and open it again.\n"
    "2. In the 3D view, press the N key if there is no side panel on the right.\n"
    "3. Along the right edge of that side panel are upright tabs. "
    "Click the tab that says \"SWARMIT\".\n"
    "4. Press \"Build the list from Blender\". The numbers appear at the top "
    "of the panel - that is how you know it worked.\n"
    "Nothing is ticked for you, and a run never changes a setting."
)


class PlainError(Exception):
    """An error already written in plain English, safe to show as-is."""


# ---------------------------------------------------------------- log

def log_path():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "swarmit" / "installer.log"


def write_log(text):
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n")
    except OSError:
        pass  # a log we cannot write must never block the install


# --------------------------------------------------------- find Blender

def _is_program(path):
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def blender_candidates(home=None):
    """Places Blender honestly turns up, most likely first."""
    home = Path(home) if home else Path.home()
    found = []

    def add(path):
        path = Path(path)
        if _is_program(path) and path not in found:
            found.append(path)

    add(home / ".local" / "bin" / "blender")
    on_path = shutil.which("blender")
    if on_path:
        add(on_path)
    # Portable downloads: a folder like blender-5.3.0-linux-x64 with the
    # program called "blender" inside it, on the Desktop or at home.
    for parent in (home / "Desktop", home, home / "Downloads", home / "Applications"):
        try:
            folders = sorted(parent.glob("blender*"), reverse=True)
        except OSError:
            folders = []
        for folder in folders:
            if folder.is_dir():
                add(folder / "blender")
            else:
                add(folder)
    for path in ("/usr/bin/blender", "/usr/local/bin/blender", "/snap/bin/blender"):
        add(path)
    return found


def find_blender(home=None):
    candidates = blender_candidates(home)
    return candidates[0] if candidates else None


# -------------------------------------------------------- talk to Blender

def _run_blender(blender, code, factory=False, env=None, timeout=180):
    """Run a short piece of Python inside Blender and read its answer.

    The code must print one line starting with MARKER followed by JSON.
    factory=True is only ever used for reading (where things live, which
    version this is). Turning the add-on on or off runs WITHOUT factory
    settings, so saving preferences can never wipe the person's own.
    """
    command = [str(blender), "--background"]
    if factory:
        command.append("--factory-startup")
    command += ["--python-expr", code]
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    write_log("Running: " + " ".join(command[:3]) + " ...")
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout, env=full_env)
    except subprocess.TimeoutExpired:
        raise PlainError(
            "Blender took too long to answer, so nothing was changed.\n"
            "Close Blender if it is open, then try again.")
    except OSError:
        raise PlainError(
            "That Blender program would not start.\n"
            "Use \"Choose Blender myself\" and pick the file named blender "
            "inside your Blender folder.")
    output = (done.stdout or "") + "\n" + (done.stderr or "")
    write_log(output)
    for line in output.splitlines():
        if line.strip().startswith(MARKER):
            try:
                return json.loads(line.strip()[len(MARKER):])
            except ValueError:
                break
    raise PlainError(
        "Blender started, but it did not answer the way it should, "
        "so nothing was finished.\n"
        "Close Blender if it is open, then try again. If it happens again, "
        "use \"Choose Blender myself\" and pick the file named blender "
        "inside your Blender folder.")


def probe_blender(blender, env=None):
    """Ask Blender itself its version and where its add-ons belong."""
    code = (
        "import bpy, json; "
        "print(%r + json.dumps({"
        "'version': bpy.app.version_string, "
        "'scripts': bpy.utils.user_resource('SCRIPTS', create=True), "
        "'config': bpy.utils.user_resource('CONFIG', create=True)}))"
        % MARKER
    )
    info = _run_blender(blender, code, factory=True, env=env)
    if not info.get("scripts"):
        raise PlainError(
            "Blender did not say where its add-ons belong, so nothing was changed.\n"
            "Open Blender once, close it, then run this installer again.")
    return info


def _set_enabled(blender, enable, env=None):
    if enable:
        action = ("import addon_utils; addon_utils.modules_refresh(); "
                  "bpy.ops.preferences.addon_enable(module=%r); " % ADDON_NAME)
    else:
        action = ("try:\n bpy.ops.preferences.addon_disable(module=%r)\n"
                  "except Exception:\n pass\n" % ADDON_NAME)
    code = (
        "import bpy, json\n" + action +
        "bpy.ops.wm.save_userpref()\n"
        "print(%r + json.dumps({'enabled': %r in "
        "[a.module for a in bpy.context.preferences.addons]}))\n"
        % (MARKER, ADDON_NAME)
    )
    return _run_blender(blender, code, factory=False, env=env)


# ------------------------------------------------------------ the work

def _checked_target(scripts):
    """The one folder we are ever allowed to replace or remove."""
    target = Path(scripts) / "addons" / ADDON_NAME
    if target.name != ADDON_NAME or target.parent.name != "addons":
        raise PlainError("Something looked wrong with Blender's add-on "
                         "folder, so nothing was changed.")
    return target


def install_addon(blender, source=SOURCE, env=None, say=lambda text: None):
    source = Path(source)
    if not (source / "__init__.py").is_file():
        raise PlainError(
            "SWARMIT files are not beside this installer.\n"
            "Unzip the whole download first, keep everything in that one "
            "folder together, then double-click the installer inside it.")
    say("Asking Blender where its add-ons belong...")
    info = probe_blender(blender, env=env)
    # The add-on declares Blender 4.2 as its minimum, and Blender
    # refuses to turn on an add-on newer than itself. Say that in
    # plain words here instead of copying files and then blaming
    # the tick box.
    numbers = []
    for part in str(info.get("version", "")).replace("-", ".").split("."):
        digits = "".join(c for c in part if c.isdigit())
        numbers.append(int(digits) if digits else 0)
    if tuple((numbers + [0, 0, 0])[:3]) < (4, 2, 0):
        raise PlainError(
            "This Blender is version %s, and SWARMIT needs "
            "Blender 4.2 or newer, so nothing was changed.\n"
            "Install a newer Blender, or click \"Choose Blender myself\" "
            "if you already have one in another folder."
            % info.get("version", "unknown"))
    target = _checked_target(info["scripts"])
    say("Putting SWARMIT into Blender %s..." % info["version"])
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.parent / (".%s-installing" % ADDON_NAME)
    if staging.exists():
        shutil.rmtree(staging)
    try:
        shutil.copytree(source, staging,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        if not (staging / "__init__.py").is_file():
            raise PlainError("The copy did not finish, so your old copy "
                             "was left alone. Try again.")
        # Only now, with a complete new copy in hand, replace the old one.
        if target.exists():
            shutil.rmtree(target)
        staging.rename(target)
    except PlainError:
        raise
    except OSError:
        raise PlainError(
            "SWARMIT could not be copied into Blender's folder.\n"
            "Check there is room on the drive, close Blender, then try again.")
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    say("Turning SWARMIT on inside Blender...")
    _set_enabled(blender, True, env=env)
    # Check in a fresh Blender, the way the person will next open it:
    # turned on in the run that enabled it is not proof it was saved.
    say("Checking Blender kept it turned on...")
    result = _run_blender(
        blender,
        "import bpy, json; print(%r + json.dumps({'enabled': %r in "
        "[a.module for a in bpy.context.preferences.addons]}))"
        % (MARKER, ADDON_NAME),
        factory=False, env=env)
    if not result.get("enabled"):
        raise PlainError(
            "The files are in place, but Blender would not turn SWARMIT on.\n"
            "Open Blender, open Edit, then Preferences, then Add-ons, "
            "search for SWARMIT, and tick its box.")
    _copy_icon()
    return {"version": info["version"], "target": str(target), "enabled": True}


def saved_data_paths(info):
    """Folders where saved SWARMIT folders in Blender may live, outside the add-on.

    Only folders actually named for this add-on, never a shared folder.
    """
    candidates = []
    scripts, config = info.get("scripts"), info.get("config")
    if scripts:
        candidates += [Path(scripts) / "presets" / ADDON_NAME,
                       Path(scripts) / ADDON_NAME]
    if config:
        candidates.append(Path(config) / ADDON_NAME)
    candidates.append(Path.home() / ".config" / ADDON_NAME)
    seen = []
    for path in candidates:
        if path.is_dir() and path.name == ADDON_NAME and path not in seen:
            seen.append(path)
    return seen


def uninstall_addon(blender, delete_saved=False, env=None, say=lambda text: None):
    say("Asking Blender where its add-ons belong...")
    info = probe_blender(blender, env=env)
    target = _checked_target(info["scripts"])
    was_there = target.exists()
    say("Turning SWARMIT off inside Blender...")
    try:
        _set_enabled(blender, False, env=env)
    except PlainError:
        pass  # removing the files below is the part that matters
    if was_there:
        say("Removing SWARMIT...")
        shutil.rmtree(target)
    removed_saved = []
    if delete_saved:
        for path in saved_data_paths(info):
            shutil.rmtree(path)
            removed_saved.append(str(path))
    return {"version": info["version"], "was_there": was_there,
            "removed_saved": removed_saved, "kept_saved": not delete_saved}


def _copy_icon():
    try:
        if ICON.is_file():
            dest = (Path.home() / ".local" / "share" / "icons" / "hicolor"
                    / "256x256" / "apps" / "swarmit.png")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ICON, dest)
    except OSError:
        pass  # the icon is decoration; never fail an install over it


# ------------------------------------------------------------- wording

def found_text(blender, info):
    return ("Found Blender %s here:\n%s" % (info["version"], blender))


NOT_FOUND = (
    "Blender was not found on its own.\n"
    "Click \"Choose Blender myself\", open your Blender folder, and pick "
    "the file named blender inside it (no ending on the name)."
)


# -------------------------------------------------------- tkinter window

def run_tkinter(mode):
    import queue
    import threading
    import tkinter as tk
    from tkinter import filedialog

    installing = mode == "install"
    root = tk.Tk()
    root.title(("Install " if installing else "Uninstall ") + DISPLAY_NAME)
    root.minsize(580, 600)
    state = {"blender": None, "info": None, "busy": False}
    messages = queue.Queue()

    frame = tk.Frame(root, padx=20, pady=18)
    frame.pack(fill="both", expand=True)
    tk.Label(frame, text=("Install SWARMIT" if installing
                          else "Uninstall SWARMIT"),
             font=("TkDefaultFont", 17, "bold"), anchor="w").pack(fill="x")
    intro = (
        "This puts SWARMIT into Blender and turns it on for you. "
        "Nothing else on this computer is changed, and you can take it out "
        "again any time with the uninstaller."
        if installing else
        "This turns SWARMIT off in Blender and removes it. "
        "Your .blend files and job records are not touched.")
    tk.Label(frame, text=intro, wraplength=510, justify="left",
             anchor="w").pack(fill="x", pady=(8, 12))

    box = tk.Frame(frame)
    box.pack(fill="both", expand=True)
    scroll = tk.Scrollbar(box)
    scroll.pack(side="right", fill="y")
    status = tk.Text(box, wrap="word", height=17, width=64, padx=10, pady=10,
                     yscrollcommand=scroll.set)
    status.insert("1.0", "Looking for Blender...")
    status.config(state="disabled")
    status.pack(side="left", fill="both", expand=True)
    scroll.config(command=status.yview)

    delete_saved = tk.BooleanVar(value=False)  # unchecked: keep them
    confirm = tk.BooleanVar(value=False)
    if not installing:
        tk.Checkbutton(
            frame, variable=delete_saved, anchor="w", justify="left",
            wraplength=500,
            text="Also delete my saved SWARMIT folders in Blender "
                 "(leave this unticked to keep them)").pack(fill="x", pady=(10, 0))
        tk.Checkbutton(
            frame, variable=confirm, anchor="w",
            text="Yes, remove SWARMIT").pack(fill="x")

    buttons = tk.Frame(frame)
    buttons.pack(fill="x", pady=(14, 0))
    choose = tk.Button(buttons, text="Choose Blender myself")
    choose.pack(side="left")
    close = tk.Button(buttons, text="Close", command=root.destroy)
    close.pack(side="right")
    action = tk.Button(buttons, state="disabled",
                       text="Install SWARMIT" if installing
                       else "Uninstall SWARMIT")
    action.pack(side="right", padx=(0, 8))

    def show(text):
        status.config(state="normal")
        status.delete("1.0", "end")
        status.insert("1.0", text)
        status.config(state="disabled")

    def refresh_button():
        ready = bool(state["blender"]) and not state["busy"]
        if not installing and not confirm.get():
            ready = False
        action.config(state="normal" if ready else "disabled")
        choose.config(state="disabled" if state["busy"] else "normal")

    if not installing:
        confirm.trace_add("write", lambda *_: refresh_button())

    def work(job):
        state["busy"] = True
        refresh_button()

        def runner():
            try:
                job(lambda text: messages.put(("say", text)))
            except PlainError as error:
                messages.put(("say", str(error)))
            except Exception:
                write_log(traceback.format_exc())
                messages.put(("say",
                              "Something unexpected went wrong, and it was "
                              "written down in the installer log.\n"
                              "Close Blender if it is open, then try again."))
            finally:
                messages.put(("done", None))
        threading.Thread(target=runner, daemon=True).start()

    def pump():
        try:
            while True:
                kind, text = messages.get_nowait()
                if kind == "say":
                    show(text)
                else:
                    state["busy"] = False
                    refresh_button()
        except queue.Empty:
            pass
        root.after(120, pump)

    def use_blender(path, say):
        say("Checking Blender. This can take a few seconds...")
        info = probe_blender(path)
        state["blender"], state["info"] = Path(path), info
        say(found_text(path, info) + "\n\n" + (
            "Click \"Install SWARMIT\" when you are ready. "
            "If that is the wrong Blender, click \"Choose Blender myself\"."
            if installing else
            "Tick \"Yes, remove SWARMIT\", then click "
            "\"Uninstall SWARMIT\"."))

    def look(say):
        path = find_blender()
        if path is None:
            say(NOT_FOUND)
            return
        use_blender(path, say)

    def choose_myself():
        picked = filedialog.askopenfilename(
            title="Pick the file named blender inside your Blender folder",
            initialdir=str(Path.home()))
        if picked:
            work(lambda say: use_blender(Path(picked), say))

    def do_action(say):
        if installing:
            result = install_addon(state["blender"], say=say)
            say("Done. SWARMIT is installed in Blender %s and "
                "turned on.\n\n%s" % (result["version"], HOW_TO_OPEN))
        else:
            result = uninstall_addon(state["blender"],
                                     delete_saved=delete_saved.get(), say=say)
            if not result["was_there"]:
                say("SWARMIT was not in Blender %s, so there was "
                    "nothing to remove." % result["version"])
            else:
                say("Done. SWARMIT has been removed from "
                    "Blender %s.\n%s" % (
                        result["version"],
                        "Your saved SWARMIT folders in Blender were kept."
                        if result["kept_saved"] else
                        "Your saved SWARMIT folders in Blender were deleted, as you asked."))

    choose.config(command=choose_myself)
    action.config(command=lambda: work(do_action))
    root.after(120, pump)
    root.after(200, lambda: work(look))
    root.mainloop()
    return 0


# --------------------------------------------------------- zenity backup

def _zenity(args):
    return subprocess.run(["zenity"] + args, capture_output=True, text=True)


def run_zenity(mode):
    installing = mode == "install"
    title = ("Install " if installing else "Uninstall ") + DISPLAY_NAME

    def info_box(text):
        _zenity(["--info", "--title=" + title, "--width=520", "--text=" + text])

    blender = find_blender()
    if blender is None:
        info_box(NOT_FOUND)
        picked = _zenity(["--file-selection",
                          "--title=Pick the file named blender"]).stdout.strip()
        if not picked:
            return 0
        blender = Path(picked)
    try:
        info = probe_blender(blender)
        if installing:
            asked = _zenity(["--question", "--title=" + title, "--width=520",
                             "--ok-label=Install SWARMIT",
                             "--text=" + found_text(blender, info) +
                             "\n\nPut SWARMIT into this Blender "
                             "and turn it on?"])
            if asked.returncode != 0:
                return 0
            result = install_addon(blender)
            info_box("Done. SWARMIT is installed in Blender %s "
                     "and turned on.\n\n%s" % (result["version"], HOW_TO_OPEN))
        else:
            asked = _zenity(["--question", "--title=" + title, "--width=520",
                             "--ok-label=Yes, remove it",
                             "--text=" + found_text(blender, info) +
                             "\n\nRemove SWARMIT from this Blender?"])
            if asked.returncode != 0:
                return 0
            delete = _zenity(["--question", "--title=" + title, "--width=520",
                              "--ok-label=Keep them",
                              "--cancel-label=Delete them",
                              "--text=Keep your saved SWARMIT folders in Blender?"])
            delete_saved = False
            if delete.returncode != 0:
                # Closing a zenity question counts as its cancel
                # button, so deleting needs one clear yes of its own.
                sure = _zenity(["--question", "--title=" + title,
                                "--width=520",
                                "--ok-label=Yes, delete them",
                                "--cancel-label=Keep them",
                                "--text=Delete your saved SWARMIT folders in Blender "
                                "for good?"])
                delete_saved = sure.returncode == 0
            result = uninstall_addon(blender, delete_saved=delete_saved)
            info_box("Done. SWARMIT has been removed from "
                     "Blender %s." % result["version"]
                     if result["was_there"] else
                     "SWARMIT was not in Blender %s, so there "
                     "was nothing to remove." % result["version"])
    except PlainError as error:
        _zenity(["--error", "--title=" + title, "--width=520",
                 "--text=" + str(error)])
    return 0


def main(argv):
    mode = argv[1] if len(argv) > 1 and argv[1] in ("install", "uninstall") else "install"
    try:
        import tkinter  # noqa: F401
    except Exception:
        if shutil.which("zenity"):
            return run_zenity(mode)
        write_log("No tkinter and no zenity on this computer.")
        if shutil.which("notify-send"):
            subprocess.run(["notify-send", DISPLAY_NAME,
                            "This computer is missing the window tools the "
                            "installer needs. Nothing was changed."])
        return 1
    return run_tkinter(mode)


if __name__ == "__main__":
    sys.exit(main(sys.argv))

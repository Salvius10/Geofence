"""The packaged app: what runs when someone double-clicks "Client-office attendance" on Windows or a Mac.

It starts the same local server as server.py, opens the browser at it, and shows a small window that keeps
the app running until it is closed. Nothing leaves this computer.

The office tables live in a folder of the app's own for this user, so the app itself can sit anywhere
and a new version keeps them:

    Windows   %APPDATA%\\Client-office attendance\\master
    Mac       ~/Library/Application Support/Client-office attendance/master

On the first start that folder is filled with the office tables packed into the app, if the build packed
any, or else with empty tables to fill in on the Offices page. Tables already there are never replaced.
"Import office tables" in the app's window takes a colleague's tables in their place (the replaced ones are
archived first). A settings.yaml put in the same folder overrides the default settings.

    Client-office attendance                 the normal start: window and browser
    Client-office attendance --headless      no window: serve until stopped (used by the build's checks)
    Client-office attendance --no-browser    do not open the browser
    Client-office attendance --self-test     load and run each library it needs, then stop (the build's check)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

import pandas as pd

import server
from geofence import __version__, io

APP_TITLE = "Client-office attendance"
RUNNING_FILE = "running.json"     # where a running copy says which port it is on
LOG_FILE = "app.log"
LOG_LIMIT = 1_000_000             # bytes; a longer log starts again


# ------------------------------------------------------------------ folders

def bundle_dir() -> Path:
    """The app's own files: the pages, the default settings and any office tables packed in."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def data_dir() -> Path:
    """This user's folder for the app: the office tables, the log, the running copy's port."""
    override = os.environ.get("GEOFENCE_DATA")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / APP_TITLE


def prepare_data(folder: Path, seed: Path | None) -> Path:
    """The office tables folder, made on the first start.

    Each table missing from it is copied from `seed` (the tables packed into the app) when that has it,
    or else written empty. A table already there is never replaced, so edits survive a new version.
    """
    master = folder / "master"
    master.mkdir(parents=True, exist_ok=True)
    for kind, name in io.MASTER_FILES.items():
        target = master / name
        if target.exists():
            continue
        source = seed / name if seed is not None else None
        if source is not None and source.is_file():
            shutil.copy2(source, target)
        else:
            columns = io.ALIAS_COLUMNS if kind == "project_aliases" else io.SITE_COLUMNS
            io.write_master(pd.DataFrame(columns=columns), target)
    return master


_TABLE_NAME = re.compile(r"^(client_sites|ganit_sites|project_aliases)\b", re.IGNORECASE)


def import_tables(paths: list[Path], master: Path, lock: threading.Lock) -> tuple[list[str], list[str]]:
    """Take office tables chosen by the user in place of this user's own. Answers (taken, problems).

    A file is known by its name (client_sites, ganit_sites or project_aliases, also as "client_sites (1).xlsx"
    after a second download) and must pass the same checks as a table the app reads. Nothing is taken
    unless every chosen file passes. The tables replaced are archived first.
    """
    chosen: dict[str, Path] = {}
    problems: list[str] = []
    for path in paths:
        found = _TABLE_NAME.match(path.stem)
        if path.suffix.lower() != ".xlsx" or not found:
            problems.append(f"{path.name}: not an office table. They are named "
                            + ", ".join(io.MASTER_FILES.values()) + ".")
            continue
        kind = found.group(1).lower()
        if kind in chosen:
            problems.append(f"{path.name}: two files for {io.MASTER_FILES[kind]} were chosen. Choose one.")
            continue
        try:
            if kind == "project_aliases":
                io.load_aliases(path)
            else:
                io.load_sites(path, "client" if kind == "client_sites" else "ganit")
        except Exception as exc:  # noqa: BLE001 - any reason the app could not use it
            problems.append(f"{path.name}: {exc}")
            continue
        chosen[kind] = path
    if problems or not chosen:
        return [], problems or ["No file was chosen."]
    taken = []
    with lock:                       # not while a check or a save on the Offices page is running
        for kind, source in chosen.items():
            target = master / io.MASTER_FILES[kind]
            io.archive_if_changed(target)
            part = target.with_name(f"~writing_{target.name}")
            shutil.copyfile(source, part)
            os.replace(part, target)
            io.archive_if_changed(target)
            taken.append(target.name)
    return taken, []


def settings_file(folder: Path) -> Path:
    own = folder / "settings.yaml"
    return own if own.is_file() else bundle_dir() / "config" / "settings.yaml"


def send_output_to_log(folder: Path) -> None:
    """The packaged app has no console to print to: what it would print goes to app.log in its folder."""
    if not server.FROZEN and sys.stdout is not None and sys.stderr is not None:
        return                      # run from source in a terminal: print there
    path = folder / LOG_FILE
    try:
        if path.exists() and path.stat().st_size > LOG_LIMIT:
            path.unlink()             # fails while another copy has it open: it then just grows a little more
    except OSError:
        pass
    try:
        log = open(path, "a", encoding="utf-8", buffering=1)   # noqa: SIM115 - open for the life of the app
    except OSError:
        log = open(os.devnull, "w", encoding="utf-8")         # noqa: SIM115 - no log rather than no app
    sys.stdout = sys.stderr = log


WINDOWS_PATH_LIMIT = 259      # characters; Windows cannot open a file whose full path is longer


def too_deep() -> str | None:
    """On Windows, why the app cannot run from where it was unpacked, if it sits too deep in other folders."""
    if sys.platform != "win32" or not server.FROZEN:
        return None
    deepest = max((len(os.path.join(folder, name)) for folder, _, names in os.walk(bundle_dir()) for name in names),
                  default=0)
    if deepest <= WINDOWS_PATH_LIMIT:
        return None
    return (f"Windows cannot open some of the app's files from this folder, because it is too deep inside "
            f"other folders:\n\n{Path(sys.executable).parent}\n\n"
            f"Move the \"{APP_TITLE}\" folder to your Desktop or Documents, and start it from there.")


def self_test() -> None:
    """Load and run each library the app needs, without a window or a server. Raises when one fails."""
    import io as stdlib_io
    import tkinter

    import numpy as np
    from sklearn.cluster import DBSCAN

    near, far = [18.5, 73.9], [19.0, 72.0]
    found = DBSCAN(eps=0.0001, min_samples=2, metric="haversine", algorithm="ball_tree").fit_predict(
        np.radians([near, near, far]))
    assert found.tolist() == [0, 0, -1], found
    book = stdlib_io.BytesIO()
    pd.DataFrame({"a": [1, 2]}).to_excel(book, index=False)
    assert pd.read_excel(stdlib_io.BytesIO(book.getvalue()))["a"].tolist() == [1, 2]
    server.load_settings(bundle_dir() / "config" / "settings.yaml")
    for name in server.PAGES.values():
        assert (server.WEB / name[0]).is_file(), name[0]
    assert tkinter.Tcl().eval("info patchlevel").startswith("8.6")
    print("SELF-TEST: OK")


def open_browser(url: str) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", url], check=False)      # the default browser, without asking for permissions
    else:
        webbrowser.open(url)


def open_folder(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - a folder of the app's own
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path)], check=False)


# ------------------------------------------------------------ the running copy

def read_running(folder: Path) -> dict | None:
    try:
        return json.loads((folder / RUNNING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def already_running(folder: Path) -> str | None:
    """The address of a copy of this version that is already running for this user, if there is one.

    A running copy of another version is asked to stop, so this one takes its place.
    """
    running = read_running(folder)
    if not running or not isinstance(running.get("url"), str):
        return None
    url = running["url"]
    status = server._running_copy(url)
    if status is None:
        return None
    if status.get("code") == server.code_stamp():
        return url
    print(f"Another version of the app is running at {url}. Stopping it to start this one.")
    server._stop_running_copy(url, int(running.get("port") or 0))
    return None


def start_server(master: Path, config: Path) -> server.LocalServer:
    """On the usual port when it is free, else on any free port."""
    try:
        return server.make_server(master, config, server.DEFAULT_PORT)
    except OSError:
        return server.make_server(master, config, 0)


# ------------------------------------------------------------------ the window

def show_window(url: str, folder: Path, stopped: threading.Event, lock: threading.Lock) -> None:
    """The small window that keeps the app running. Closing it stops the app; so does the server stopping."""
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter import font as tkfont

    if sys.platform == "win32":
        try:                        # sharp text on a high-resolution screen
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    root.title(APP_TITLE)
    root.resizable(False, False)
    try:
        icon = tk.PhotoImage(file=str(bundle_dir() / "icon.png"))
        root.iconphoto(True, icon)
    except tk.TclError:
        pass                        # the window works without its icon

    # the system's own font and text colour (light text in a Mac's dark mode), larger or bold where needed
    base = tkfont.nametofont("TkDefaultFont")
    heading = base.copy()
    heading.configure(size=round(base.actual("size") * 1.5), weight="bold")
    bold = base.copy()
    bold.configure(weight="bold")

    frame = ttk.Frame(root, padding=(24, 20, 24, 20))
    frame.grid(sticky="nsew")
    title = ttk.Label(frame, text="The app is running", font=heading)
    title.grid(row=0, column=0, columnspan=3, sticky="w")
    ttk.Label(frame, justify="left", text=(
        "It is open in your browser. Keep this window open while you work,\n"
        "and close it to stop the app. Nothing leaves this computer.")).grid(
        row=1, column=0, columnspan=3, sticky="w", pady=(6, 4))
    ttk.Label(frame, text=url).grid(row=2, column=0, columnspan=3, sticky="w", pady=(0, 14))

    def choose_tables() -> None:
        names = filedialog.askopenfilenames(
            parent=root, title="Choose the office tables to use",
            filetypes=[("Office tables", "*.xlsx")])
        if not names:
            return
        taken, problems = import_tables([Path(name) for name in names], folder / "master", lock)
        if problems:
            messagebox.showerror(APP_TITLE, "Nothing was imported.\n\n" + "\n\n".join(problems), parent=root)
        else:
            messagebox.showinfo(APP_TITLE, "Imported: " + ", ".join(taken) + ".\n\nThe tables they replaced "
                                "are kept in the archive folder. Go back to the browser: the app uses them now.",
                                parent=root)

    ttk.Button(frame, text="Open in browser", command=lambda: open_browser(url)).grid(row=3, column=0, sticky="w")
    ttk.Button(frame, text="Stop", command=root.destroy).grid(row=3, column=2, sticky="e", padx=(8, 0))
    ttk.Separator(frame).grid(row=4, column=0, columnspan=3, sticky="ew", pady=(16, 12))
    ttk.Label(frame, text="Office tables", font=bold).grid(
        row=5, column=0, columnspan=3, sticky="w")
    ttk.Button(frame, text="Import office tables...", command=choose_tables).grid(
        row=6, column=0, sticky="w", pady=(6, 0))
    ttk.Button(frame, text="Open the folder", command=lambda: open_folder(folder / "master")).grid(
        row=6, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
    ttk.Label(frame, text=f"Version {__version__}").grid(
        row=7, column=0, columnspan=3, sticky="w", pady=(16, 0))

    root.protocol("WM_DELETE_WINDOW", root.destroy)
    if sys.platform == "darwin":
        root.createcommand("tk::mac::Quit", root.destroy)   # Cmd-Q, and Quit in the Dock menu

    def watch() -> None:
        if stopped.is_set():        # stopped from outside, such as by a newer version starting
            root.destroy()
        else:
            root.after(400, watch)

    root.after(400, watch)
    root.lift()
    root.attributes("-topmost", True)
    root.after(1500, lambda: root.attributes("-topmost", False))
    root.mainloop()


def show_error(message: str) -> None:
    """Say why the app could not start, in a window when there is one."""
    print(message, file=sys.stderr)
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(APP_TITLE, message)
        root.destroy()
    except Exception:  # noqa: BLE001 - no window possible: the log has the message
        pass


# ------------------------------------------------------------------ the start

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog=APP_TITLE, description="Client-office attendance, on this computer only.")
    p.add_argument("--headless", action="store_true", help="no window: serve until stopped")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser")
    p.add_argument("--self-test", action="store_true", help="load and run each library it needs, then stop")
    args, _ = p.parse_known_args(argv)      # macOS may add its own arguments, such as -psn_...

    folder = data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    send_output_to_log(folder)
    print(f"\n{time.strftime('%Y-%m-%d %H:%M:%S')} {APP_TITLE} {__version__} starting. Folder: {folder}")

    if args.self_test:
        try:
            self_test()
        except Exception:  # noqa: BLE001 - report any failure as a failed check
            traceback.print_exc()
            print("SELF-TEST: FAILED")
            return 1
        return 0
    problem = too_deep()
    if problem:
        show_error(problem)
        return 1

    try:
        url = already_running(folder)
        if url:
            print(f"Already running at {url}")
            if not args.no_browser:
                open_browser(url)
            return 0
        seed = bundle_dir() / "seed" / "master"
        master = prepare_data(folder, seed if seed.is_dir() else None)
        httpd = start_server(master, settings_file(folder))
    except Exception as exc:  # noqa: BLE001 - anything at all: say it, do not vanish
        traceback.print_exc()
        show_error(f"The app could not start.\n\n{exc}\n\nDetails are in {folder / LOG_FILE}.")
        return 1

    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    stopped = threading.Event()

    def serve() -> None:
        try:
            httpd.serve_forever()
        finally:
            stopped.set()

    threading.Thread(target=serve, name="server", daemon=True).start()
    threading.Thread(target=server._warm_up, daemon=True).start()
    running = folder / RUNNING_FILE
    running.write_text(json.dumps({"url": url, "port": port, "pid": os.getpid(), "code": server.code_stamp()}),
                       encoding="utf-8")
    print(f"Running at {url}")
    if not args.no_browser:
        open_browser(url)

    try:
        if args.headless:
            while not stopped.wait(0.5):    # a short wait, so Ctrl-C is noticed on Windows too
                pass
        else:
            try:
                show_window(url, folder, stopped, httpd.app.lock)
            except Exception:  # noqa: BLE001 - no window possible (no display): keep serving without one
                traceback.print_exc()
                print("No window could be shown. The app keeps running until it is stopped.")
                while not stopped.wait(0.5):
                    pass
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
        if (read_running(folder) or {}).get("pid") == os.getpid():
            running.unlink(missing_ok=True)
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

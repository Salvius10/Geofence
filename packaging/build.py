"""Build the packaged app for this computer's system, check it end to end, and zip it for sharing.

    python packaging/build.py                    the app with empty office tables
    python packaging/build.py --seed master      pack these office tables in: they fill a new user's tables
                                                 on the first start (tables a user already has are kept)

Gives, in dist/:
    Windows               Client-office-attendance-<version>-Windows.zip
    Mac, Apple silicon    Client-office-attendance-<version>-Mac-Apple-silicon.zip
    Mac, Intel            Client-office-attendance-<version>-Mac-Intel.zip

A Mac app can only be built on a Mac, and a Windows app on Windows. Run this with the build environment's
Python: see "Share the app" in README.md. The GitHub workflow .github/workflows/build-apps.yml runs it on all
three systems.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from geofence import __version__, io  # noqa: E402

NAME = "Client-office attendance"
# The deepest path inside the zip may not pass this, so the app can be unpacked into a folder whose own path is
# up to 259 - DEEPEST_ALLOWED characters long (Windows cannot open longer paths), such as a OneDrive folder.
DEEPEST_ALLOWED = 130
MAC_MINIMUM = (12, 0)       # the oldest macOS the app runs on: LSMinimumSystemVersion in attendance.spec
MACH_O = {b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"}


def system() -> str:
    if sys.platform == "win32":
        return "Windows"
    if sys.platform == "darwin":
        return "Mac-Apple-silicon" if platform.machine() == "arm64" else "Mac-Intel"
    raise SystemExit("The app is built for Windows and Mac only.")


def check_tools() -> None:
    if sys.version_info[:2] != (3, 11):
        raise SystemExit(f"Build with Python 3.11, the version the app is tested on (this is {platform.python_version()}).")
    try:
        import PyInstaller  # noqa: F401
        import tkinter  # noqa: F401
    except ImportError as exc:
        raise SystemExit(f"{exc.name} is missing. Install the build tools: "
                         "python -m pip install -r packaging/requirements-build.txt") from None


def seed_folder(source: Path, work: Path) -> Path:
    """The three office tables from source, checked as the app reads them, in a folder of their own."""
    seed = work / "seed"
    seed.mkdir(parents=True)
    for kind, name in io.MASTER_FILES.items():
        path = source / name
        if not path.is_file():
            raise SystemExit(f"--seed: {path} is missing. A seed folder needs all three office tables.")
        if kind == "project_aliases":
            io.load_aliases(path)
        else:
            io.load_sites(path, "client" if kind == "client_sites" else "ganit")
        shutil.copy2(path, seed / name)
    return seed


def pyinstaller(work: Path, seed: Path | None) -> Path:
    env = os.environ.copy()
    env.pop("GEOFENCE_SEED", None)
    if seed is not None:
        env["GEOFENCE_SEED"] = str(seed)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
                    "--distpath", str(work / "dist"), "--workpath", str(work / "build"),
                    str(HERE / "attendance.spec")], check=True, env=env, cwd=ROOT)
    built = work / "dist" / (f"{NAME}.app" if sys.platform == "darwin" else NAME)
    if not built.exists():
        raise SystemExit(f"PyInstaller finished but {built} is not there.")
    return built


def macos_needed(otool_l: str) -> tuple[int, ...] | None:
    """The macOS version a program or library needs, from `otool -l`: LC_BUILD_VERSION's minos (platform 1,
    macOS) or LC_VERSION_MIN_MACOSX's version. None when it says neither."""
    found = []
    for block in otool_l.split("Load command")[1:]:
        if re.search(r"\bcmd LC_BUILD_VERSION\b", block) and re.search(r"\bplatform (1|MACOS)\b", block):
            found += re.findall(r"\bminos (\d+(?:\.\d+)*)", block)
        elif re.search(r"\bcmd LC_VERSION_MIN_MACOSX\b", block):
            found += re.findall(r"^\s*version (\d+(?:\.\d+)*)", block, re.MULTILINE)
    return max((tuple(int(n) for n in v.split(".")) for v in found), default=None)


def check_mac_app(app: Path) -> None:
    """The app's signature holds (a broken one makes macOS call the app damaged), and no part of it needs a
    newer macOS than the app says it runs on."""
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    newest, which, count = (0,), "", 0
    for path in app.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        with open(path, "rb") as file:
            if file.read(4) not in MACH_O:
                continue
        count += 1
        needed = macos_needed(subprocess.run(["otool", "-l", str(path)], capture_output=True, text=True).stdout)
        if needed and needed > newest:
            newest, which = needed, str(path.relative_to(app))
    shown = ".".join(map(str, newest))
    if newest > MAC_MINIMUM:
        raise SystemExit(f"{which} needs macOS {shown}, newer than the app's minimum, macOS "
                         f"{'.'.join(map(str, MAC_MINIMUM))}. Install the libraries built for that minimum "
                         "(see .github/workflows/build-apps.yml).")
    print(f"Signature holds. {count} programs and libraries; the newest macOS any needs is {shown} ({which}).")


def deepest(folder: Path) -> tuple[int, str]:
    """The longest path inside folder, counted from folder's parent, as it will be inside the zip."""
    paths = [str(path.relative_to(folder.parent)) for path in folder.rglob("*")]
    longest = max(paths, key=len)
    return len(longest), longest


def package(built: Path, out: Path, readme: Path, work: Path) -> None:
    """The zip people get: one folder with the app and its READ ME FIRST.txt."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    stage = work / "stage"                       # a short path: the app's own paths are long enough
    folder = stage / NAME
    if sys.platform != "darwin":
        length, path = deepest(built)
        if length > DEEPEST_ALLOWED:
            raise SystemExit(f"The deepest path in the app is {length} characters ({path}), over {DEEPEST_ALLOWED}. "
                             "Unpacked in a deep folder it would not open on Windows. Leave out what the app does not "
                             "load in attendance.spec.")
        print(f"Deepest path inside the zip: {length} characters ({path})")
    if sys.platform == "darwin":
        folder.mkdir(parents=True)
        # ditto keeps the app's links and signature; a zip made any other way can leave it "damaged"
        subprocess.run(["ditto", str(built), str(folder / built.name)], check=True)
        shutil.copy2(readme, folder / "READ ME FIRST.txt")
        subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(folder), str(out)], check=True)
    else:
        shutil.copytree(built, folder)
        shutil.copy2(readme, folder / "READ ME FIRST.txt")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for path in sorted(folder.rglob("*")):
                archive.write(path, path.relative_to(stage))


def main() -> None:
    p = argparse.ArgumentParser(description="Build the packaged app for this system.")
    p.add_argument("--seed", type=Path, help="a folder with the three office tables to pack in")
    p.add_argument("--out", type=Path, default=ROOT / "dist", help="where the zip goes (default: dist)")
    p.add_argument("--no-check", action="store_true", help="skip the end-to-end check of the built app")
    p.add_argument("--headless", action="store_true", help="run the check without the app's window")
    p.add_argument("--keep", action="store_true", help="keep the build folder, to look inside the built app")
    args = p.parse_args()

    check_tools()
    started = time.monotonic()
    target = system()
    work = Path(tempfile.mkdtemp(prefix="attendance-build-"))      # outside OneDrive and the project
    try:
        seed = seed_folder(args.seed.resolve(), work) if args.seed else None
        print(f"Building {NAME} {__version__} for {target}"
              + (f", with the office tables from {args.seed}" if seed else ", with empty office tables"))
        built = pyinstaller(work, seed)
        if sys.platform == "darwin":
            check_mac_app(built)
        if not args.no_check:
            print("Checking the built app end to end")
            check = [sys.executable, str(HERE / "smoke_test.py"), str(built)] + (["--headless"] if args.headless else [])
            if subprocess.run(check, cwd=ROOT).returncode != 0:
                raise SystemExit("The built app failed its check. Nothing was zipped.")
        readme = HERE / ("READ ME FIRST - Windows.txt" if target == "Windows" else "READ ME FIRST - Mac.txt")
        out = args.out.resolve() / f"Client-office-attendance-{__version__}-{target}.zip"
        package(built, out, readme, work)
    finally:
        if args.keep:
            print(f"The build folder is kept: {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    size = out.stat().st_size / 1024 / 1024
    print(f"\nDone in {time.monotonic() - started:.0f} s: {out} ({size:.0f} MB)")
    if seed:
        print("It holds your office tables. Share it only with people who may see them.")


if __name__ == "__main__":
    main()

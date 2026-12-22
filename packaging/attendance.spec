# PyInstaller recipe for the packaged app. Run it through packaging/build.py, not directly.
#
# Windows: a folder with "Client-office attendance.exe" and its _internal folder.
# Mac:     "Client-office attendance.app".
#
# GEOFENCE_SEED (set by build.py) names a folder of office tables to pack in. They fill a new user's
# office tables folder on the first start (desktop.py). Without it the app starts with empty tables.

import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent
sys.path.insert(0, str(ROOT))
from geofence import __version__  # noqa: E402
NAME = "Client-office attendance"
HERE = ROOT / "packaging"

datas = [(str(ROOT / "web" / name), "web") for name in ("index.html", "app.css", "app.js", "favicon.svg")]
datas += [(str(ROOT / "config" / "settings.yaml"), "config"), (str(HERE / "icon.png"), ".")]
seed = os.environ.get("GEOFENCE_SEED")
if seed:
    datas += [(str(path), "seed/master") for path in sorted(Path(seed).glob("*.xlsx"))]

a = Analysis(
    [str(ROOT / "desktop.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=[
        "sklearn.cluster",                 # imported inside a function (geofence/anchors.py)
        "openpyxl.cell._writer",
        "yaml",
    ],
    excludes=[
        # never used by the app: leaving them out keeps the download smaller
        "pytest", "_pytest", "IPython", "matplotlib", "notebook", "PyQt5", "PySide2", "PySide6", "PyQt6",
        "sphinx", "docutils",
    ],
    noarchive=False,
)
# Files the app never loads: the libraries' own test data, and files only a compiler uses. Leaving them out
# keeps the download smaller and the deepest path short (Windows refuses paths over 260 characters).
LIBRARIES = {"sklearn", "scipy", "numpy", "pandas"}
COMPILER_ONLY = (".lib", ".pyi", ".pxd", ".pyx", ".pxi", ".h", ".hpp", ".c", ".cpp", ".f", ".f90")


def loaded(entry, data: bool) -> bool:
    parts = entry[0].replace("\\", "/").split("/")
    if parts[-1].lower().endswith(COMPILER_ONLY):
        return False
    return not (data and parts[0] in LIBRARIES and "tests" in parts[1:])


a.datas = [entry for entry in a.datas if loaded(entry, data=True)]
a.binaries = [entry for entry in a.binaries if loaded(entry, data=False)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,                         # a window, not a terminal
    icon=str(HERE / ("icon.ico" if sys.platform == "win32" else "icon.icns")),
    upx=False,                             # compressed programs are flagged by virus scanners more often
    disable_windowed_traceback=False,
    argv_emulation=False,
    codesign_identity=None,                # Mac: signed ad hoc, which Apple silicon needs to run at all
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(HERE / "icon.icns"),
        bundle_identifier="local.client-office-attendance",
        version=__version__,
        info_plist={
            "CFBundleName": NAME,
            "CFBundleDisplayName": NAME,
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "NSHighResolutionCapable": True,
            "NSAppSleepDisabled": True,           # keep answering the browser while the window is out of sight
            "LSMinimumSystemVersion": "12.0",     # MAC_MINIMUM in build.py checks every library against it
            "NSHumanReadableCopyright": "Runs on this computer only. Nothing leaves it.",
        },
    )

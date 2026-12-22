"""The packaged app's start (desktop.py) and its build recipe (packaging/)."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pandas as pd
import pytest

import desktop
import server
from geofence import io
from helpers import OFFICE, site, write_masters

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packaging"))
import build  # noqa: E402

TABLES = sorted(io.MASTER_FILES.values())


# ------------------------------------------------------------------ the folder of its own

def test_a_first_start_makes_empty_office_tables_the_app_can_read(tmp_path):
    master = desktop.prepare_data(tmp_path, None)
    assert sorted(p.name for p in master.glob("*.xlsx")) == TABLES
    assert io.load_sites(master / "client_sites.xlsx", "client").empty
    assert io.load_sites(master / "ganit_sites.xlsx", "ganit").empty
    assert io.load_aliases(master / "project_aliases.xlsx") == {}


def test_packed_tables_fill_a_first_start_but_never_replace_a_users_own(tmp_path):
    seed = write_masters(tmp_path / "seed", client_sites=[site("ACME-01", "Acme", OFFICE)],
                         aliases=[("Acme-old", "Acme")])
    own = write_masters(tmp_path / "data" / "master", client_sites=[site("KITE-01", "Kite", OFFICE)])
    (own / "project_aliases.xlsx").unlink()
    kept = (own / "client_sites.xlsx").read_bytes()

    master = desktop.prepare_data(tmp_path / "data", seed)

    assert (master / "client_sites.xlsx").read_bytes() == kept                      # the user's own: kept
    assert (master / "project_aliases.xlsx").read_bytes() == (seed / "project_aliases.xlsx").read_bytes()


def test_the_folder_is_the_systems_own_place_for_app_data(monkeypatch, tmp_path):
    monkeypatch.delenv("GEOFENCE_DATA", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert desktop.data_dir() == tmp_path / "Library" / "Application Support" / "Client-office attendance"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert desktop.data_dir() == tmp_path / "Roaming" / "Client-office attendance"
    monkeypatch.setenv("GEOFENCE_DATA", str(tmp_path / "elsewhere"))
    assert desktop.data_dir() == tmp_path / "elsewhere"


def test_own_settings_win_over_the_packed_ones(tmp_path):
    assert desktop.settings_file(tmp_path) == desktop.bundle_dir() / "config" / "settings.yaml"
    (tmp_path / "settings.yaml").write_text("radius_m: 300\n", encoding="utf-8")
    assert desktop.settings_file(tmp_path) == tmp_path / "settings.yaml"


# ------------------------------------------------------------------ importing a colleague's tables

def colleague(folder: Path, suffix: str = "") -> list[Path]:
    write_masters(folder, client_sites=[site("ACME-01", "Acme", OFFICE), site("ACME-02", "Acme", (18.6, 73.8))],
                  aliases=[("Acme-old", "Acme")])
    if suffix:                                   # as a browser names a second download
        for path in list(folder.glob("*.xlsx")):
            path.rename(path.with_name(f"{path.stem}{suffix}.xlsx"))
    return sorted(folder.glob("*.xlsx"))


def test_imported_tables_replace_the_users_and_the_old_ones_are_archived(tmp_path):
    master = desktop.prepare_data(tmp_path / "data", None)
    before = (master / "client_sites.xlsx").read_bytes()
    chosen = colleague(tmp_path / "from colleague", suffix=" (1)")

    taken, problems = desktop.import_tables(chosen, master, threading.Lock())

    assert problems == [] and sorted(taken) == TABLES
    assert len(io.load_sites(master / "client_sites.xlsx", "client")) == 2
    assert io.load_aliases(master / "project_aliases.xlsx") == {io.norm_key("Acme-old"): "Acme"}
    archived = list((master / "archive").glob("client_sites*.xlsx"))
    assert any(path.read_bytes() == before for path in archived)
    assert not list(master.glob("~writing_*"))


def test_nothing_is_imported_when_one_file_is_wrong(tmp_path):
    master = desktop.prepare_data(tmp_path / "data", None)
    before = {name: (master / name).read_bytes() for name in TABLES}
    chosen = colleague(tmp_path / "from colleague")
    broken = tmp_path / "broken" / "ganit_sites.xlsx"
    broken.parent.mkdir()
    pd.DataFrame({"something": ["else"]}).to_excel(broken, index=False)
    other = tmp_path / "offices.xlsx"
    pd.DataFrame({"a": [1]}).to_excel(other, index=False)

    taken, problems = desktop.import_tables(
        [p for p in chosen if not p.name.startswith("ganit")] + [broken, other], master, threading.Lock())

    assert taken == []
    assert any(p.startswith("ganit_sites.xlsx:") for p in problems)
    assert any(p.startswith("offices.xlsx: not an office table") for p in problems)
    assert {name: (master / name).read_bytes() for name in TABLES} == before


def test_two_files_for_one_table_are_refused(tmp_path):
    master = desktop.prepare_data(tmp_path / "data", None)
    first = colleague(tmp_path / "a")
    second = colleague(tmp_path / "b", suffix=" (2)")
    taken, problems = desktop.import_tables([first[0], second[0]], master, threading.Lock())
    assert taken == [] and "two files" in problems[0]


def test_choosing_nothing_imports_nothing(tmp_path):
    assert desktop.import_tables([], tmp_path, threading.Lock()) == ([], ["No file was chosen."])


# ------------------------------------------------------------------ the copy already running

@pytest.fixture
def serving(tmp_path):
    """A running copy of the app, as desktop.main leaves it: a server and its running.json."""
    master = desktop.prepare_data(tmp_path, None)
    httpd = server.make_server(master, ROOT / "config" / "settings.yaml", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    (tmp_path / desktop.RUNNING_FILE).write_text(json.dumps({"url": url, "port": httpd.server_address[1]}))
    yield tmp_path, url, thread
    httpd.shutdown()
    httpd.server_close()


def test_a_second_start_of_the_same_version_goes_to_the_running_copy(serving):
    folder, url, thread = serving
    assert desktop.already_running(folder) == url
    assert thread.is_alive()


def test_a_newer_version_stops_the_running_copy_and_takes_its_place(serving, monkeypatch):
    folder, url, thread = serving
    monkeypatch.setattr(server, "code_stamp", lambda: "a newer version")
    assert desktop.already_running(folder) is None
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_a_running_file_left_behind_is_ignored(tmp_path):
    (tmp_path / desktop.RUNNING_FILE).write_text(json.dumps({"url": "http://127.0.0.1:9/", "port": 9}))
    assert desktop.already_running(tmp_path) is None
    (tmp_path / desktop.RUNNING_FILE).write_text("not json")
    assert desktop.already_running(tmp_path) is None


def test_the_usual_port_is_used_when_free_and_any_free_port_when_not(tmp_path):
    master = desktop.prepare_data(tmp_path, None)
    busy = server.make_server(master, ROOT / "config" / "settings.yaml", 0)
    try:
        monkey_port = busy.server_address[1]
        original = server.DEFAULT_PORT
        server.DEFAULT_PORT = monkey_port
        try:
            httpd = desktop.start_server(master, ROOT / "config" / "settings.yaml")
        finally:
            server.DEFAULT_PORT = original
        assert httpd.server_address[1] not in (monkey_port, 0)
        httpd.server_close()
    finally:
        busy.server_close()


# ------------------------------------------------------------------ checks

def test_the_self_test_passes_from_source(capsys):
    desktop.self_test()
    assert "SELF-TEST: OK" in capsys.readouterr().out


def test_the_folder_depth_check_is_only_for_the_packaged_app_on_windows():
    assert desktop.too_deep() is None          # from source: Python's own paths, not the app's


# ------------------------------------------------------------------ the build recipe

def test_the_build_packs_every_page_the_server_serves():
    recipe = (ROOT / "packaging" / "attendance.spec").read_text(encoding="utf-8")
    for name, _ in set(server.PAGES.values()):
        assert f'"{name}"' in recipe, f"web/{name} is served but not packed into the app"
    for path in ("config", "settings.yaml", "icon.png", "icon.ico", "icon.icns"):
        assert path in recipe
    for name in ("icon.png", "icon.ico", "icon.icns", "READ ME FIRST - Windows.txt", "READ ME FIRST - Mac.txt"):
        assert (ROOT / "packaging" / name).is_file()


def test_the_mac_minimum_is_the_same_in_the_recipe_and_the_check():
    recipe = (ROOT / "packaging" / "attendance.spec").read_text(encoding="utf-8")
    assert f'"LSMinimumSystemVersion": "{".".join(map(str, build.MAC_MINIMUM))}"' in recipe
    workflow = (ROOT / ".github" / "workflows" / "build-apps.yml").read_text(encoding="utf-8")
    assert workflow.count(f"macosx_{build.MAC_MINIMUM[0]}_{build.MAC_MINIMUM[1]}_") == 2


@pytest.mark.parametrize("otool, needed", [
    ("Load command 9\n      cmd LC_BUILD_VERSION\n  cmdsize 32\n platform 1\n    minos 12.0\n      sdk 14.0\n", (12, 0)),
    ("Load command 1\n      cmd LC_VERSION_MIN_MACOSX\n  cmdsize 16\n  version 10.9\n      sdk 10.14\n", (10, 9)),
    ("Load command 9\n      cmd LC_BUILD_VERSION\n platform 2\n    minos 17.0\n", None),        # an iPhone build
    ("Load command 3\n      cmd LC_ID_DYLIB\n      current version 1.0.0\ncompatibility version 1.0.0\n"
     "Load command 4\n      cmd LC_SOURCE_VERSION\n  version 0.0\n", None),
])
def test_the_macos_version_a_library_needs_is_read_from_otool(otool, needed):
    assert build.macos_needed(otool) == needed


def test_the_app_version_is_a_plain_version_number():
    from geofence import __version__
    assert all(part.isdigit() for part in __version__.split(".")) and __version__.count(".") == 2

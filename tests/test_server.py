"""The local web app over real HTTP: the pages, a run from two uploads, and saving an office table."""

import base64
import io
import json
import socket
import threading
import urllib.error
import urllib.request

import pandas as pd
import pytest
from openpyxl import load_workbook

import server
from geofence import SITE_UNKNOWN
from geofence import io as gio
from helpers import OFFICE, read_export, write_export

CONFIG = server.ROOT / "config" / "settings.yaml"
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def _strict_json(body: bytes):
    def refuse(name):
        raise AssertionError(f"{name} is not valid JSON; a browser would reject this answer")
    return json.loads(body, parse_constant=refuse)


def call(url: str, data: bytes | None = None, headers: dict | None = None):
    """(status, headers, body). A JSON body is decoded."""
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with _open(request, timeout=60) as response:
            status, head, body = response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        status, head, body = error.code, error.headers, error.read()
    return status, head, _strict_json(body) if head.get_content_type() == "application/json" else body


def upload(base: str, files: dict, month: str = "", preview: bool = False, headers: dict | None = None):
    """Post a form the way the page does: the files plus the month and the preview tick."""
    boundary = "----geofence-test-boundary"
    parts = []
    for name, path in files.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{path.name}"\r\n'
                     "Content-Type: application/octet-stream\r\n\r\n".encode() + path.read_bytes() + b"\r\n")
    for name, value in (("month", month), ("preview", "1" if preview else "0")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    head = {"Content-Type": f"multipart/form-data; boundary={boundary}", "X-Geofence": "1", **(headers or {})}
    return call(f"{base}/api/run", body, head)


def save(base: str, kind: str, rows: list):
    return call(f"{base}/api/master/{kind}", json.dumps({"rows": rows}).encode(),
                {"Content-Type": "application/json", "X-Geofence": "1"})


@pytest.fixture
def app(month):
    clockins, details, master = month
    httpd = server.make_server(master, CONFIG, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", clockins, details, master
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


# ------------------------------------------------------------------- the pages

def test_the_page_is_served_with_its_own_files_and_nothing_else(app):
    base, *_ = app
    status, head, body = call(f"{base}/")
    assert status == 200 and head.get_content_type() == "text/html"
    assert b"Client-office attendance" in body and b'id="check-form"' in body
    assert "default-src 'none'" in head["Content-Security-Policy"]      # nothing may load from elsewhere
    assert head["Cache-Control"] == "no-store"

    for path, kind in (("/app.js", "text/javascript"), ("/app.css", "text/css"), ("/favicon.svg", "image/svg+xml")):
        status, head, body = call(base + path)
        assert (status, head.get_content_type()) == (200, kind) and body

    for path in ("/run.py", "/../run.py", "/web/index.html", "/config/settings.yaml", "/master/client_sites.xlsx",
                 "/api/unknown"):
        assert call(base + path)[0] == 404, path


def test_the_pages_point_at_nothing_on_the_internet():
    for name in ("index.html", "app.js", "app.css"):
        text = (server.WEB / name).read_text(encoding="utf-8")
        assert "http://" not in text and "https://" not in text and "//cdn" not in text, name


def test_other_websites_are_refused(app):
    base, clockins, details, _ = app
    files = {"clockins": clockins, "details": details}
    assert call(f"{base}/api/status", headers={"Host": "attacker.example"})[0] == 403        # DNS rebinding
    assert call(f"{base}/api/status", headers={"Origin": "http://attacker.example"})[0] == 403
    assert upload(base, files, headers={"Origin": "http://attacker.example"})[0] == 403
    assert upload(base, files, headers={"X-Geofence": "0"})[0] == 403                        # a plain cross-site form


def test_status_gives_the_rules_and_how_many_offices_are_verified(app):
    base, *_ = app
    status, _, body = call(f"{base}/api/status")
    assert status == 200 and body["problems"] == []
    assert body["rules"]["radius_m"] == 500 and body["rules"]["day_rule"] == "first_in"
    assert body["offices"]["client_sites"] == {"candidate": 1, "verified": 1, "retired": 0}
    assert body["offices"]["ganit_sites"]["verified"] == 1


# --------------------------------------------------------------------- a run

def test_a_run_answers_with_every_day_of_every_person_and_the_excel_report(app):
    base, clockins, details, _ = app
    status, _, body = upload(base, {"clockins": clockins, "details": details})
    assert status == 200
    assert (body["month"], body["months"], body["preview"]) == ("", [], False)       # one period: nothing to pick
    assert body["period"] == {"start": "2026-11-01", "end": "2026-11-30", "label": "November 2026"}
    assert (body["radius_m"], body["day_rule"]) == (500, "first_in")
    assert body["day_counts"]["Client office"] == 5 and body["day_counts"]["Review"] == 3
    assert "tables" not in body                                     # the sheets stay in the Excel report

    people = {person["number"]: person for person in body["people"]}
    # everyone in Details, punches or not, then the Ganit office staff: in the export, not in Details
    assert list(people) == ["G1", "G2", "G4", "G3", "X9"]
    assert [p["group"] for p in people.values()] == ["client"] * 4 + ["ganit"]
    counts = {number: (p["checked"], p["days"], p["inside"], p["outside"], p["unchecked"])
              for number, p in people.items()}
    assert counts == {"G1": (True, 5, 5, 0, 0), "G2": (True, 5, 0, 5, 0), "G4": (True, 0, 0, 0, 0),
                      "G3": (False, 1, 0, 0, 1),                    # Kite's only office is not confirmed
                      "X9": (True, 3, 0, 3, 0)}                     # 20 km from the Ganit office, 3 days
    assert (people["G2"]["name"], people["G2"]["client"], people["G2"]["base"]) == ("Bala", "Acme",
                                                                                     "Ganit Office Bengaluru")
    assert (people["X9"]["name"], people["X9"]["client"], people["X9"]["base"]) == ("Person X9", "",
                                                                                     "Ganit Office Bengaluru")
    visit = people["X9"]["day_list"][0]
    assert (visit["state"], visit["office"], visit["distance_m"], visit["ganit_office"]) == ("out", "GANIT-A",
                                                                                            20000, None)
    assert body["ganit_offices"] == [{"name": "GANIT-A"}]
    assert people["G4"]["day_list"] == []

    at_office = people["G1"]["day_list"][0]
    assert at_office["state"] == "in" and (at_office["in"], at_office["out"]) == ("09:30", "18:30")
    assert at_office["office"] == "ACME-01"                         # an office with no name goes by its id
    assert at_office["distance_m"] == 0 and at_office["ganit_office"] is None

    remote, came_later, near, ganit, no_fix = people["G2"]["day_list"]
    assert [day["date"] for day in people["G2"]["day_list"]] == [f"2026-11-0{n}" for n in (2, 3, 4, 5, 6)]
    assert all(day["state"] == "out" for day in people["G2"]["day_list"])
    assert remote["in"] == "09:40" and remote["out"] is None        # no clock-out that day
    assert remote["distance_m"] > 1000 and remote["client_office_at"] is None
    assert came_later["client_office_at"] == "17:00"                # clocked in elsewhere, at the office later
    assert came_later["out"] == "17:00"
    assert near["distance_m"] == 800                                # just outside the 500 m
    assert ganit["ganit_office"] == "GANIT-A" and near["ganit_office"] is None
    assert no_fix["distance_m"] is None and no_fix["client_office_at"] == "19:00"
    assert no_fix["out"] == "00:10"                                 # a clock-out after midnight closes the day
    assert people["G3"]["day_list"][0]["state"] == "unchecked"
    assert body["offices"] == [{"client": "Acme", "name": "ACME-01"}]   # Kite's candidate is not measured from

    assert body["report_name"] == "report_2026-11.xlsx"
    assert body["up_to_date"] is True
    book = load_workbook(io.BytesIO(base64.b64decode(body["report_b64"])))
    assert book.sheetnames == ["Summary", "Clock-in details"]        # the report is these two sheets only
    assert [cell.value for cell in book["Summary"][1]][:6] == [
        "Employee name", "Works at", "Client or Ganit office", "Total clock-ins", "Clock-ins at their office",
        "Clock-ins outside their office"]
    assert [cell.value for cell in book["Summary"][2]][:6] == ["Bala", "Client office", "Acme", 6, 1, 4]
    assert [cell.value for cell in book["Summary"][6]][:6] == ["Person X9", "Ganit office", "Ganit Office Bengaluru",
                                                               3, 0, 3]
    assert book["Clock-in details"].max_row == 1 + 12 + 3      # a row per clock-in of Asha, Bala, Chitra and X9


def test_a_copy_started_before_the_program_changed_says_so(app, monkeypatch):
    base, clockins, details, _ = app
    monkeypatch.setattr(server, "LOADED", "an older set of files")
    status, _, body = upload(base, {"clockins": clockins, "details": details})
    assert status == 200 and body["up_to_date"] is False            # the page then asks for a restart


def test_ganit_office_days_are_outside_unless_the_setting_counts_them(app, tmp_path):
    base, clockins, details, master = app
    lenient = tmp_path / "settings.yaml"
    lenient.write_text(CONFIG.read_text(encoding="utf-8").replace(
        "ganit_counts_as_present: false", "ganit_counts_as_present: true"), encoding="utf-8")
    assert "ganit_counts_as_present: true" in lenient.read_text(encoding="utf-8")
    httpd = server.make_server(master, lenient, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        _, _, body = upload(f"http://127.0.0.1:{httpd.server_address[1]}", {"clockins": clockins, "details": details})
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    bala = next(person for person in body["people"] if person["number"] == "G2")
    assert (bala["inside"], bala["outside"]) == (1, 4)
    ganit_day = next(day for day in bala["day_list"] if day["ganit_office"])
    assert ganit_day["state"] == "in" and ganit_day["date"] == "2026-11-05"


def test_a_second_month_is_offered_only_when_the_export_really_covers_it(app, tmp_path):
    base, clockins, details, _ = app
    frame = read_export(clockins)
    october = frame[frame["Time Stamp"].str.contains("-Nov-", na=False)].copy()
    october["Time Stamp"] = october["Time Stamp"].str.replace("-Nov-", "-Oct-")
    both = write_export(pd.concat([frame, october]), tmp_path / "two months.xlsx", ("01-Oct-2026", "30-Nov-2026"))
    status, _, body = upload(base, {"clockins": both, "details": details})
    assert status == 200 and body["months"] == ["2026-10", "2026-11"]          # two months: one at a time
    assert body["month"] == "2026-10" and body["period"]["label"] == "October 2026"   # a tie: the first
    status, _, body = upload(base, {"clockins": both, "details": details}, month="2026-11")
    assert status == 200 and body["month"] == "2026-11" and body["period"] == {
        "start": "2026-11-01", "end": "2026-11-30", "label": "November 2026"}


def test_a_weekly_export_with_title_lines_answers_for_that_week(app, tmp_path):
    base, clockins, details, _ = app
    frame = read_export(clockins)
    week = frame[frame["Time Stamp"].str.contains("0[2-6]-Nov-2026", na=False, regex=True)]
    weekly = write_export(week, tmp_path / "week.xlsx", ("02-Nov-2026", "06-Nov-2026"))
    status, _, body = upload(base, {"clockins": weekly, "details": details})
    assert status == 200 and (body["month"], body["months"]) == ("", [])
    assert body["period"] == {"start": "2026-11-02", "end": "2026-11-06", "label": "2–6 November 2026"}
    assert body["report_name"] == "report_2026-11-02_to_2026-11-06.xlsx"
    asha = next(person for person in body["people"] if person["number"] == "G1")
    assert [day["date"] for day in asha["day_list"]] == [f"2026-11-0{n}" for n in (2, 3, 4, 5, 6)]
    assert (asha["days"], asha["inside"]) == (5, 5)


def test_a_preview_run_is_marked_as_one(app):
    base, clockins, details, _ = app
    status, _, body = upload(base, {"clockins": clockins, "details": details}, month="2026-11", preview=True)
    assert status == 200 and body["preview"] is True
    assert body["day_counts"][SITE_UNKNOWN] == 0
    assert body["report_name"] == "report_2026-11_PREVIEW.xlsx"


def test_a_changed_export_gives_the_reason_instead_of_a_report(app, tmp_path):
    base, clockins, details, _ = app
    broken = tmp_path / "broken.xlsx"
    read_export(clockins).drop(columns=["Latitude"]).to_excel(broken, index=False)
    status, _, body = upload(base, {"clockins": broken, "details": details})
    assert status == 400 and "Latitude" in body["error"] and "people" not in body

    status, _, body = upload(base, {"clockins": clockins, "details": details}, month="2026-13")
    assert status == 400 and "2026-11" in body["error"]

    status, _, body = upload(base, {"clockins": clockins})
    assert status == 400 and "both files" in body["error"]


# -------------------------------------------------------------- office tables

def test_the_office_tables_can_be_read_changed_and_saved(app):
    base, _, _, master = app
    status, _, before = call(f"{base}/api/master")
    table = before["tables"]["client_sites"]
    assert status == 200 and table["columns"] == gio.SITE_COLUMNS and not table["error"]
    assert [row[0] for row in table["rows"]] == ["ACME-01", "KITE-01"]
    assert before["tables"]["project_aliases"]["rows"] == [["Acme-old name", "Acme"]]
    assert before["clients"] == ["Acme", "Kite"]                     # for the client box, each name once

    rows = table["rows"]
    rows[1][gio.SITE_COLUMNS.index("status")] = "verified"
    rows.append([None] * len(gio.SITE_COLUMNS))                      # a blank row in the grid is dropped
    status, _, body = save(base, "client_sites", rows)
    assert status == 200 and body["saved"] == "client_sites.xlsx" and body["stamp"] != before["stamp"]

    saved = pd.read_excel(master / "client_sites.xlsx")
    assert list(saved["site_id"]) == ["ACME-01", "KITE-01"] and list(saved["status"]) == ["verified", "verified"]
    assert len(list((master / "archive").glob("client_sites_*.xlsx"))) == 2      # the old version and the new
    assert call(f"{base}/api/status")[2]["offices"]["client_sites"]["verified"] == 2


def test_an_office_added_on_the_page_is_used_by_the_next_check(app):
    base, clockins, details, _ = app
    rows = call(f"{base}/api/master")[2]["tables"]["client_sites"]["rows"]
    added = [None] * len(gio.SITE_COLUMNS)
    for column, value in (("site_id", "KITE-02"), ("client", "Kite"), ("site_name", "Kite House"),
                          ("lat", str(OFFICE[0])), ("lon", str(OFFICE[1])), ("radius_m", "300"),
                          ("status", "verified")):
        added[gio.SITE_COLUMNS.index(column)] = value
    assert save(base, "client_sites", rows + [added])[0] == 200

    _, _, body = upload(base, {"clockins": clockins, "details": details})
    chitra = next(person for person in body["people"] if person["number"] == "G3")
    assert chitra["checked"] and (chitra["inside"], chitra["days"]) == (1, 1)
    assert chitra["day_list"][0]["office"] == "Kite House"


def test_a_bad_office_table_is_refused_and_the_file_is_left_alone(app):
    base, _, _, master = app
    path = master / "client_sites.xlsx"
    original = path.read_bytes()
    rows = call(f"{base}/api/master")[2]["tables"]["client_sites"]["rows"]
    rows[1][0] = "acme-01"                                           # the same site_id twice
    rows[0][gio.SITE_COLUMNS.index("lat")] = "north"

    status, _, body = save(base, "client_sites", rows)
    assert status == 400 and "row(s) 2, 3: site_id is used more than once" in body["error"]
    assert "lat is not a number" in body["error"]
    assert path.read_bytes() == original and not (master / "archive").exists()

    assert save(base, "passwords", rows)[0] == 400
    assert save(base, "client_sites", [["too", "short"]])[0] == 400
    assert save(base, "client_sites", "not rows")[0] == 400
    assert path.read_bytes() == original


def ganit_office(**cells) -> list:
    """A Ganit office row as the page sends it: no client (the app fills in "Ganit")."""
    row = [None] * len(gio.SITE_COLUMNS)
    for column, value in cells.items():
        row[gio.SITE_COLUMNS.index(column)] = value
    return row


def test_a_ganit_office_can_be_added_by_hand_confirmed_and_read_back(app):
    base, _, _, master = app
    rows = call(f"{base}/api/master")[2]["tables"]["ganit_sites"]["rows"]
    assert [row[0] for row in rows] == ["GANIT-A"]
    added = ganit_office(site_id="GANIT-01", site_name="Ganit Hyderabad", address="Hitec City, Hyderabad",
                         lat="17.4474", lon="78.3762", radius_m="300", status="candidate")
    assert save(base, "ganit_sites", rows + [added])[0] == 200
    assert call(f"{base}/api/status")[2]["offices"]["ganit_sites"] == {"candidate": 1, "verified": 1, "retired": 0}

    rows = call(f"{base}/api/master")[2]["tables"]["ganit_sites"]["rows"]
    rows[1][gio.SITE_COLUMNS.index("status")] = "verified"                  # confirm it
    rows[1][gio.SITE_COLUMNS.index("verified_on")] = "2026-12-22"
    status, _, body = save(base, "ganit_sites", rows)
    assert status == 200 and body["saved"] == "ganit_sites.xlsx"

    sites = gio.load_sites(master / "ganit_sites.xlsx", "ganit").set_index("site_id")
    hyderabad = sites.loc["GANIT-01"]
    assert (hyderabad["site_name"], hyderabad["address"], hyderabad["status"]) == \
        ("Ganit Hyderabad", "Hitec City, Hyderabad", "verified")
    assert (hyderabad["lat"], hyderabad["lon"], hyderabad["radius_m"]) == (17.4474, 78.3762, 300)
    assert hyderabad["client"] == "Ganit" and hyderabad["verified_on"] == "2026-12-22"
    shown = dict(zip(gio.SITE_COLUMNS, call(f"{base}/api/master")[2]["tables"]["ganit_sites"]["rows"][1]))
    assert (shown["address"], shown["lat"], shown["lon"]) == ("Hitec City, Hyderabad", "17.4474", "78.3762")
    assert call(f"{base}/api/status")[2]["offices"]["ganit_sites"]["verified"] == 2
    assert len(list((master / "archive").glob("ganit_sites_*.xlsx"))) >= 2


@pytest.mark.parametrize("change, reason", [
    ({"status": "verified", "lat": None, "lon": None}, "a verified office needs lat and lon"),
    ({"lat": "95"}, "lat must be -90 to 90 and lon -180 to 180"),
    ({"lon": "east"}, "lon is not a number"),
    ({"lon": None}, "lat and lon must both be filled or both be blank"),
    ({"radius_m": "0"}, "radius_m must be above 0"),
    ({"status": "maybe"}, "status must be one of candidate, verified, retired"),
    ({"site_id": "ganit-a"}, "site_id is used more than once"),
    ({"site_id": None}, "site_id is blank"),
])
def test_a_wrong_ganit_office_is_refused_and_the_file_is_left_alone(app, change, reason):
    base, _, _, master = app
    path = master / "ganit_sites.xlsx"
    original = path.read_bytes()
    rows = call(f"{base}/api/master")[2]["tables"]["ganit_sites"]["rows"]
    added = ganit_office(site_id="GANIT-01", site_name="Ganit Hyderabad", lat="17.4474", lon="78.3762",
                         status="candidate")
    for column, value in change.items():
        added[gio.SITE_COLUMNS.index(column)] = value
    status, _, body = save(base, "ganit_sites", rows + [added])
    assert status == 400 and reason in body["error"]
    assert path.read_bytes() == original


def test_a_ganit_office_confirmed_on_the_page_is_used_for_the_ganit_staff(app):
    """X9 is in the export but not in Details: Ganit office staff. Their clock-ins are at OFFICE."""
    base, clockins, details, _ = app
    before = next(p for p in upload(base, {"clockins": clockins, "details": details})[2]["people"] if p["number"] == "X9")
    assert before["group"] == "ganit" and before["checked"] and before["inside"] == 0

    rows = call(f"{base}/api/master")[2]["tables"]["ganit_sites"]["rows"]
    here = ganit_office(site_id="GANIT-01", site_name="Ganit Pune", lat=str(OFFICE[0]), lon=str(OFFICE[1]),
                        status="verified")
    assert save(base, "ganit_sites", rows + [here])[0] == 200

    _, _, body = upload(base, {"clockins": clockins, "details": details})
    after = next(p for p in body["people"] if p["number"] == "X9")
    assert (after["inside"], after["days"]) == (before["days"], before["days"]) and after["days"] > 0
    assert {day["ganit_office"] for day in after["day_list"]} == {"Ganit Pune"}
    assert "Ganit Pune" in [office["name"] for office in body["ganit_offices"]]


def test_a_missing_or_unreadable_office_table_is_reported_not_fatal(app):
    base, _, _, master = app
    (master / "ganit_sites.xlsx").unlink()
    (master / "project_aliases.xlsx").write_bytes(b"not a workbook")
    status, _, body = call(f"{base}/api/master")
    assert status == 200
    assert body["tables"]["ganit_sites"]["missing"] and body["tables"]["ganit_sites"]["rows"] == []
    assert "project_aliases.xlsx" in body["tables"]["project_aliases"]["error"]
    assert any("ganit_sites.xlsx" in problem for problem in call(f"{base}/api/status")[2]["problems"])


# ------------------------------------------------------------------- pieces

def test_an_upload_form_is_split_into_files_and_text():
    body = (b'--XyZ\r\nContent-Disposition: form-data; name="clockins"; filename="C:\\exports\\Nov clock-ins.xlsx"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\nPK\x03\x04\r\n--not the boundary\r\n\x00\xff\r\n"
            b'--XyZ\r\nContent-Disposition: form-data; name="month"\r\n\r\n2026-11\r\n--XyZ--\r\n')
    fields = server.parse_multipart('multipart/form-data; boundary="XyZ"', body)
    assert fields["month"] == "2026-11"
    assert fields["clockins"].filename == "Nov clock-ins.xlsx"
    assert fields["clockins"].data == b"PK\x03\x04\r\n--not the boundary\r\n\x00\xff"
    with pytest.raises(server.GeofenceError):
        server.parse_multipart("application/json", body)


# ------------------------------------------------- an older copy on the port

def test_the_status_names_the_program_the_copy_was_started_with(app):
    base = app[0]
    assert call(f"{base}/api/status")[2]["code"] == server.LOADED


def test_an_older_copy_stops_when_a_newer_one_asks_and_no_one_else_can_stop_it(month):
    _, _, master = month
    httpd = server.make_server(master, CONFIG, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    try:
        assert call(f"{url}api/stop", b"")[0] == 403                        # a page elsewhere cannot stop it
        assert server._running_copy(url)["app"] == server.APP_NAME
        assert server._stop_running_copy(url, port) is True
        thread.join(timeout=5)
        assert not thread.is_alive() and server._running_copy(url) is None
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_a_port_held_by_another_program_is_never_taken_over(month, capsys):
    _, _, master = month
    with socket.socket() as other:                                          # something that is not this app
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        code = server.main(["--port", str(port), "--no-browser", "--replace-older", "--master", str(master)])
    assert code == 1 and "in use by another program" in capsys.readouterr().err

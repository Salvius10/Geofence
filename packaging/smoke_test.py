"""Check a built app end to end, the way a person uses it, with synthetic files only.

    python packaging/smoke_test.py "dist-folder/Client-office attendance"            (Windows: the folder with the .exe)
    python packaging/smoke_test.py "dist-folder/Client-office attendance.app"        (Mac)
    add --headless where no window can be shown

The app runs with a new, empty folder of its own (GEOFENCE_DATA), never the user's. The check:
  1. a first start makes the three office tables, answers as this app, and stops when asked;
  2. a start with test office tables serves the page, checks a clock-ins export laid out as the HRMS writes
     it (title lines, a 5-day week, client staff and a Ganit office employee) and gives the right days and a
     two-sheet Excel report;
  3. a second start finds the copy already running and leaves it alone;
  4. an office table saved from the Offices page is written;
  5. it stops when asked, cleans up, and its log has no error in it.
Before all that, --self-test makes the app load and run each library it needs.
Prints what it checks and ends with "SMOKE TEST: PASS", or with the app's log and "SMOKE TEST: FAIL".
"""

from __future__ import annotations

import argparse
import base64
import io as stdlib_io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from openpyxl import load_workbook  # noqa: E402

from tests.helpers import (  # noqa: E402
    FAR_AWAY, OFFICE, details_frame, export_frame, north_of, punch, site, write_export, write_masters, write_xlsx,
)

NAME = "Client-office attendance"
APP_NAME = "client-office-attendance"
START_SECONDS = 180         # a first start on a fresh machine, with the virus scanner looking, can be slow
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Failed(Exception):
    pass


def check(condition: bool, what: str) -> None:
    if not condition:
        raise Failed(what)
    print(f"  ok  {what}")


def command(app: Path) -> list[str]:
    """How to start it: the built app, or desktop.py run from source (to check this script itself)."""
    if app.suffix == ".py":
        return [sys.executable, str(app)]
    if app.suffix == ".app":
        return [str(app / "Contents" / "MacOS" / NAME)]
    if app.is_dir():
        return [str(app / f"{NAME}.exe")]
    return [str(app)]


# ------------------------------------------------------------------ talking to the app

def request(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = 120):
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET", headers=headers or {})
    with OPENER.open(req, timeout=timeout) as response:
        return response.status, response.headers.get("Content-Type", ""), response.read()


def get_json(url: str) -> dict:
    status, _, body = request(url)
    check(status == 200, f"GET {url} answers 200")
    return json.loads(body)


def post_json(url: str, payload: dict) -> dict:
    status, _, body = request(url, json.dumps(payload).encode(), {"X-Geofence": "1", "Content-Type": "application/json"})
    return json.loads(body) | {"_status": status}


def post_files(url: str, files: dict[str, Path]) -> dict:
    boundary = uuid.uuid4().hex
    parts = []
    for field, path in files.items():
        parts += [f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{path.name}\"\r\n"
                  "Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n".encode(),
                  path.read_bytes(), b"\r\n"]
    parts.append(f"--{boundary}--\r\n".encode())
    status, _, body = request(url, b"".join(parts), {"X-Geofence": "1",
                                                     "Content-Type": f"multipart/form-data; boundary={boundary}"})
    check(status == 200, "the check of the uploaded files answers 200")
    return json.loads(body)


# ------------------------------------------------------------------ running the app

class Running:
    def __init__(self, start: list[str], data: Path, headless: bool):
        self.data = data
        args = [*start, "--no-browser"] + (["--headless"] if headless else [])
        env = os.environ | {"GEOFENCE_DATA": str(data)}
        self.process = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.url = self._wait_for_url()

    def _wait_for_url(self) -> str:
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise Failed(f"the app stopped by itself while starting (exit code {self.process.returncode})")
            try:
                running = json.loads((self.data / "running.json").read_text(encoding="utf-8"))
                status, _, body = request(f"{running['url']}api/status", timeout=5)
                if status == 200 and json.loads(body).get("app") == APP_NAME:
                    return running["url"]
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.5)
        raise Failed(f"the app did not answer within {START_SECONDS} s")

    def stop(self) -> None:
        status, _, _ = request(f"{self.url}api/stop", b"", {"X-Geofence": "1"})
        check(status == 200, "the app accepts the request to stop")
        try:
            code = self.process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            raise Failed("the app did not stop within 60 s") from None
        check(code == 0, "the app stops with exit code 0")
        check(not (self.data / "running.json").exists(), "the app cleans up its running.json")

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=30)


# ------------------------------------------------------------------ test files

GANIT_OFFICE = north_of(OFFICE, 25_000)


def week_files(folder: Path) -> tuple[Path, Path]:
    """A 5-day week laid out as the HRMS writes it: G1 at the client office every day, G2 at it on 2 days,
    and G3, not in Details (Ganit office staff), at the Ganit office on 4 days."""
    rows = []
    for day in (7, 8, 9, 10, 11):
        stamp = f"{day:02d}-Dec-2026"
        rows += [punch("G1", f"{stamp} 09:30:00", "In", OFFICE), punch("G1", f"{stamp} 18:30:00", "Out", OFFICE)]
        at = north_of(OFFICE, 120) if day in (7, 8) else FAR_AWAY
        rows += [punch("G2", f"{stamp} 10:00:00", "In", at), punch("G2", f"{stamp} 19:00:00", "Out", at)]
        rows += [punch("G3", f"{stamp} 09:00:00", "In", GANIT_OFFICE if day != 9 else FAR_AWAY, name="Chitra")]
    clockins = write_export(export_frame(rows), folder / "Remote clock-ins - test.xlsx", ("07-Dec-2026", "11-Dec-2026"))
    details = write_xlsx(details_frame([("G1", "Asha", "Pune", "Acme"), ("G2", "Bala", "Pune", "Acme")]),
                         folder / "Details.xlsx")
    return clockins, details


# ------------------------------------------------------------------ the check

def run(app: Path, headless: bool) -> None:
    exe = command(app)
    check(Path(exe[-1]).is_file(), f"the app is there: {exe[-1]}")
    work = Path(tempfile.mkdtemp(prefix="attendance-smoke-"))
    data = work / "data"
    running = None
    try:
        print("0. Each library the app needs")
        tested = subprocess.run([*exe, "--self-test"], env=os.environ | {"GEOFENCE_DATA": str(data)},
                                timeout=START_SECONDS, capture_output=True, text=True, errors="replace")
        said = tested.stdout + ((data / "app.log").read_text(encoding="utf-8") if (data / "app.log").exists() else "")
        check(tested.returncode == 0 and "SELF-TEST: OK" in said,
              "the app loads and runs pandas, Excel, scikit-learn, the settings, its pages and Tcl/Tk")

        print("1. First start, with an empty folder")
        running = Running(exe, data, headless)
        status = get_json(f"{running.url}api/status")
        check(status.get("app") == APP_NAME, "it answers as this app")
        for name in ("client_sites.xlsx", "ganit_sites.xlsx", "project_aliases.xlsx"):
            check((data / "master" / name).is_file(), f"the first start made master/{name}")
        running.stop()

        print("2. A 5-day week, with test office tables")
        write_masters(data / "master", client_sites=[site("ACME-01", "Acme", OFFICE)],
                      ganit_sites=[site("GANIT-01", "Ganit", GANIT_OFFICE)])
        clockins, details = week_files(work)
        running = Running(exe, data, headless)
        code, kind, page = request(running.url)
        check(code == 200 and kind.startswith("text/html") and b"app.js" in page, "the page is served")
        for path in ("app.js", "app.css", "favicon.svg"):
            check(request(f"{running.url}{path}")[0] == 200, f"/{path} is served")
        answer = post_files(f"{running.url}api/run", {"clockins": clockins, "details": details})
        check(answer["period"] == {"start": "2026-12-07", "end": "2026-12-11", "label": "7–11 December 2026"},
              f"the period is read from the title line: {answer['period']['label']}")
        people = {person["number"]: person for person in answer["people"]}
        check(set(people) == {"G1", "G2", "G3"}, "all three employees are on the dashboard")
        check([people[n]["group"] for n in ("G1", "G2", "G3")] == ["client", "client", "ganit"],
              "two client staff and one Ganit office employee")
        check((people["G1"]["inside"], people["G1"]["days"]) == (5, 5), "Asha: 5 of 5 days at the client office")
        check((people["G2"]["inside"], people["G2"]["days"]) == (2, 5), "Bala: 2 of 5 days at the client office")
        check((people["G3"]["inside"], people["G3"]["days"]) == (4, 5), "Chitra: 4 of 5 days at a Ganit office")
        check(answer["report_name"] == "report_2026-12-07_to_2026-12-11.xlsx", f"report name {answer['report_name']}")
        book = load_workbook(stdlib_io.BytesIO(base64.b64decode(answer["report_b64"])), read_only=True)
        check(book.sheetnames[:2] == ["Summary", "Clock-in details"], f"the report's sheets: {book.sheetnames}")
        summary = list(book["Summary"].iter_rows(values_only=True))
        header = list(summary[0])
        check(header[:4] == ["Employee name", "Works at", "Client or Ganit office", "Total clock-ins"],
              "the Summary sheet's columns")
        totals = {row[0]: (row[1], row[3], row[4]) for row in summary[1:] if row[0]}
        check(totals == {"Asha": ("Client office", 5, 5), "Bala": ("Client office", 5, 2),
                         "Chitra": ("Ganit office", 5, 4)},
              f"clock-ins and clock-ins at their office per employee in the report: {totals}")

        print("3. A second start while it runs")
        second = subprocess.run([*exe, "--no-browser", "--headless"], env=os.environ | {"GEOFENCE_DATA": str(data)},
                                timeout=120, capture_output=True)
        check(second.returncode == 0, "the second start ends at once without an error")
        check(running.process.poll() is None, "the copy already running keeps running")

        print("4. Saving an office table from the Offices page")
        tables = get_json(f"{running.url}api/master")["tables"]
        rows = tables["client_sites"]["rows"]
        check(len(rows) == 1, "the office table is read")
        saved = post_json(f"{running.url}api/master/client_sites", {"rows": rows})
        check(saved["_status"] == 200 and saved.get("saved") == "client_sites.xlsx", "the office table is saved")
        check(any((data / "master" / "archive").glob("client_sites*.xlsx")), "a dated copy is archived")

        print("5. Stopping")
        running.stop()
        running = None
        log = (data / "app.log").read_text(encoding="utf-8") if (data / "app.log").exists() else ""
        if (data / "app.log").exists():
            check("Traceback" not in log, "the app's log has no error in it")
        if not headless and "No window could be shown" in log:
            print("  note: no window could be shown here, so the app ran without one")
        print("SMOKE TEST: PASS")
    except Exception as exc:
        log = data / "app.log"
        if log.exists():
            print("\n----- app.log -----\n" + log.read_text(encoding="utf-8", errors="replace") + "-------------------")
        print(f"SMOKE TEST: FAIL: {type(exc).__name__}: {exc}")
        raise SystemExit(1) from None
    finally:
        if running is not None:
            running.kill()
        shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    p = argparse.ArgumentParser(description="Check a built app end to end.")
    p.add_argument("app", type=Path, help="the .app (Mac), or the folder with the .exe or the .exe (Windows)")
    p.add_argument("--headless", action="store_true", help="start the app without its window")
    args = p.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    run(args.app.resolve(), args.headless)


if __name__ == "__main__":
    main()

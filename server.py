"""Local web app: the HTML pages in web/ and the small API they call.

    python server.py            (or double-click run_app.bat)

The page uploads the two files to this program on the same computer. It labels
the month with the same code as run.py and answers with every employee's days
at the client office, plus the Excel report. Nothing is kept between
runs. The server listens on 127.0.0.1 only, and the pages are not
allowed to load anything from the internet.
"""

from __future__ import annotations

import argparse
import base64
import io as stdlib_io
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd

from geofence import GANIT_OFFICE, NO_LOCATION, GeofenceError, classify, io, leave, pipeline, report
from geofence.settings import Settings, load_settings

# In the packaged app (desktop.py, built with PyInstaller) the pages and the default settings are unpacked here.
FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
WEB = ROOT / "web"
APP_NAME = "client-office-attendance"
DEFAULT_PORT = 8765
MAX_UPLOAD_BYTES = 50 * 1024 * 1024

# Everything the browser may fetch, and as what. Nothing else in the project is served.
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
HEADERS = {
    # The pages may load their own files and talk to this server, and nothing else.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",      # location history stays out of the browser cache
}

@dataclass
class App:
    master: Path
    config: Path
    lock: threading.Lock = field(default_factory=threading.Lock)   # one run or save at a time


@dataclass
class Upload:
    filename: str
    data: bytes


def code_stamp() -> str:
    """Changes whenever one of the program's own files is changed on disk.

    The packaged app has no source files: a new version is a new executable.
    """
    if FROZEN:
        return f"app.{Path(sys.executable).stat().st_mtime_ns}"
    files = [ROOT / "server.py", *sorted((ROOT / "geofence").glob("*.py"))]
    return ".".join(str(path.stat().st_mtime_ns) for path in files)


LOADED = code_stamp()   # the program as this running copy read it


# ------------------------------------------------------------------ the answers

def master_stamp(master: Path) -> str:
    """Changes whenever a master file is saved, here or in Excel."""
    paths = (master / name for name in io.MASTER_FILES.values())
    return ".".join(str(p.stat().st_mtime_ns) if p.exists() else "0" for p in paths)


def _text(value: object) -> str | None:
    """A cell as text, or None when it is blank."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    return str(value).strip() or None


def _office_names(offices: pd.DataFrame) -> dict[str, str]:
    """site_id -> the office's name, or its id when it has none."""
    if offices.empty:
        return {}
    return {site: _text(name) or site for site, name in zip(offices["site_id"], offices["site_name"])}


def attendance(result: pipeline.Result, settings: Settings) -> list[dict]:
    """One entry per person: the client-deployed employees, then the Ganit office staff (everyone else in
    the export). Every day they clocked in, and whether it was at their office.

    group: "client" or "ganit". client: the client ("" for the Ganit office staff). base: their Location in
    the export, such as "Ganit Office Mumbai". checked: there is an office to measure them from (their
    client's for client staff, any Ganit office for the Ganit office staff). section: "client", or for the
    Ganit office staff "ganit_main" when their Location is one of settings ganit_staff.main_offices and
    "ganit_other" otherwise. no_office: a Ganit office employee whose Location has no Ganit office
    (ganit_staff.no_office): never checked, every day "unchecked", listed with its times and address.

    A day is "in" when it was at their office: Client office for client staff (and Ganit office when
    ganit_counts_as_present is set), Ganit office for the Ganit office staff. Remote, Review and a client
    employee's other Ganit office days are "out". Site unknown and No location days cannot be judged, so
    they are "unchecked" and in neither count. For the Ganit office staff, office and distance_m are the
    nearest Ganit office, and client_office_at is when a later punch that day was at a Ganit office.

    Leave, when a leave file was given: each day carries leave ("full", "half" or None) and leave_type. A
    full day of leave is "leave", whatever was clocked that day, and is in no count; so is a half day with
    no clock-in, which is added to day_list. A half day with a clock-in is judged as usual. days counts the
    days that are not "leave"; leave is the days on leave as the leave export counts them (a half day 0.5).
    """
    client_offices = _office_names(result.client_offices)
    ganit_offices = _office_names(result.ganit_offices)
    checked_clients = set(result.client_offices["client_key"]) if not result.client_offices.empty else set()
    ganit_checked = not result.ganit_offices.empty
    on_leave: dict[str, dict[str, tuple[str, str]]] = {}
    if result.leave_days is not None:
        for emp, day, kind, kinds in zip(result.leave_days["emp_no"], result.leave_days["date"],
                                         result.leave_days["kind"], result.leave_days["leave_type"]):
            on_leave.setdefault(emp, {})[day.strftime("%Y-%m-%d")] = (kind, kinds)
    groups = [
        (classify.CLIENT_GROUP, result.summary, result.daily, client_offices),
        (classify.GANIT_GROUP, result.staff_summary, result.staff_daily, ganit_offices),
    ]
    people = []
    for group, summary, daily, offices in groups:
        if summary.empty:
            continue
        present, away = classify.judged(settings, group)
        by_employee = dict(tuple(daily.groupby("emp_no", sort=False))) if not daily.empty else {}
        for person in summary.itertuples(index=False):
            days = by_employee.get(person.emp_no)
            day_list = [] if days is None else [
                {
                    "date": day.work_date.strftime("%Y-%m-%d"),
                    "state": "in" if day.status in present else "out" if day.status in away else "unchecked",
                    "in": _text(day.first_in),
                    "out": _text(day.last_out),
                    "distance_m": None if pd.isna(day.distance_m) else int(round(day.distance_m)),
                    "office": offices.get(day.nearest_office) if _text(day.nearest_office) else None,
                    "ganit_office": ganit_offices.get(day.ganit_office, day.ganit_office)
                                    if day.status == GANIT_OFFICE else None,
                    "no_location": day.status == NO_LOCATION,
                    "address": _text(day.address),
                    "client_office_at": _text(day.client_office_at),
                }
                for day in days.itertuples(index=False)
            ]
            mine = on_leave.get(person.emp_no, {})
            for day in day_list:
                kind, kinds = mine.get(day["date"], (None, None))
                day["leave"], day["leave_type"] = kind, kinds
                if kind == leave.FULL:
                    day["state"] = "leave"
            clocked = {day["date"] for day in day_list}
            day_list += [{"date": date, "state": "leave", "in": None, "out": None, "distance_m": None, "office": None,
                          "ganit_office": None, "no_location": False, "address": None, "client_office_at": None,
                          "leave": kind, "leave_type": kinds}
                         for date, (kind, kinds) in mine.items() if date not in clocked]
            day_list.sort(key=lambda day: day["date"])
            states = [day["state"] for day in day_list]
            client = _text(person.client) if group == classify.CLIENT_GROUP else None
            base = _text(person.hrms_location) or ""
            no_office = group == classify.GANIT_GROUP and settings.ganit_staff.has_no_office(base)
            section = (classify.CLIENT_GROUP if group == classify.CLIENT_GROUP
                       else "ganit_main" if settings.ganit_staff.is_main(base) else "ganit_other")
            people.append({
                "number": _text(person.emp_no), "name": _text(person.name), "group": group,
                "client": client or "", "base": base, "section": section, "no_office": no_office,
                "checked": io.norm_key(client) in checked_clients if group == classify.CLIENT_GROUP
                           else ganit_checked and not no_office,
                "days": len(day_list) - states.count("leave"),
                "inside": states.count("in"),
                "outside": states.count("out"),
                "unchecked": states.count("unchecked"),
                "leave": sum(1.0 if day["leave"] == leave.FULL else 0.5 for day in day_list if day["leave"]),
                "day_list": day_list,
            })
    return people


def run_month(app: App, clockins: Upload, details: Upload, month: str | None, preview: bool,
              leave_file: Upload | None = None) -> dict:
    """Label the period an uploaded export covers (a week, a month, ...) and answer with every employee's days
    and the Excel report. month ("YYYY-MM") picks one month of an export longer than a month. leave_file: the
    leave requests export, or None."""
    started = time.perf_counter()
    with app.lock:
        settings = load_settings(app.config)
        io.archive_masters(app.master)
        result = pipeline.run(
            stdlib_io.BytesIO(clockins.data), stdlib_io.BytesIO(details.data), app.master, settings,
            month=month, include_candidates=preview,
            clockins_name=clockins.filename, details_name=details.filename,
            leave_file=stdlib_io.BytesIO(leave_file.data) if leave_file else None,
            leave_name=leave_file.filename if leave_file else None,
        )
        workbook = stdlib_io.BytesIO()
        report.write_report(result, workbook)
        stamp = master_stamp(app.master)
    print(f"Checked {result.start:%d-%b-%Y} to {result.end:%d-%b-%Y}{' (unconfirmed offices included)' if preview else ''} "
          f"in {time.perf_counter() - started:.1f} s")
    return {
        "period": {"start": f"{result.start:%Y-%m-%d}", "end": f"{result.end:%Y-%m-%d}", "label": result.label},
        "month": result.month or "",          # the month picked from a long export; "" for one period
        "months": result.months,              # a long export's months, to pick another one
        "preview": result.preview,
        "radius_m": settings.radius_m,
        "day_rule": settings.day_rule,
        "people": attendance(result, settings),
        "offices": [{"client": _text(client), "name": _text(name) or site}       # the offices measured from
                    for site, client, name in zip(result.client_offices.get("site_id", []),
                                                  result.client_offices.get("client", []),
                                                  result.client_offices.get("site_name", []))],
        "ganit_offices": [{"name": _text(name) or site}                         # the Ganit offices measured from
                          for site, name in zip(result.ganit_offices.get("site_id", []),
                                                result.ganit_offices.get("site_name", []))],
        "day_counts": result.day_counts,
        # the leave file: None when none was given; days: the days on leave in the period, for anyone in it
        "leave": None if result.leave_days is None else {
            "name": leave_file.filename if leave_file else "",
            "days": len(result.leave_days),
        },
        "report_name": result.report_name,
        "report_b64": base64.b64encode(workbook.getvalue()).decode("ascii"),
        "stamp": stamp,
        "up_to_date": code_stamp() == LOADED,   # false: the files changed after this copy started, so restart it
    }


def status_payload(app: App) -> dict:
    """What the page needs before a run: the rules in force and how many offices are verified."""
    out: dict = {"app": APP_NAME, "code": LOADED, "stamp": master_stamp(app.master), "rules": None, "offices": {},
                 "problems": []}
    try:
        settings = load_settings(app.config)
        out["rules"] = {"radius_m": settings.radius_m, "review_band_m": settings.review_band_m,
                        "day_rule": settings.day_rule, "day_start": settings.day_start}
    except GeofenceError as exc:
        out["problems"].append(str(exc))
    for kind, sort in (("client_sites", "client"), ("ganit_sites", "ganit")):
        try:
            sites = io.load_sites(app.master / io.MASTER_FILES[kind], sort)
        except GeofenceError as exc:
            out["problems"].append(str(exc))
            continue
        counts = sites["status"].value_counts()
        out["offices"][kind] = {name: int(counts.get(name, 0)) for name in io.SITE_STATUSES}
    return out


def _master_columns(kind: str) -> list[str]:
    return io.ALIAS_COLUMNS if kind == "project_aliases" else io.SITE_COLUMNS


def master_payload(master: Path) -> dict:
    """The three master tables as text, for the editor. A table that cannot be read carries its error.

    clients: every client named in the office table or the project aliases, for the client box.
    """
    tables = {}
    clients: set[str] = set()
    for kind, filename in io.MASTER_FILES.items():
        path, columns = master / filename, _master_columns(kind)
        entry: dict = {"file": filename, "columns": columns, "rows": [], "missing": not path.is_file(), "error": None}
        if not entry["missing"]:
            try:
                raw = io.read_sheet(path, filename)
                lookup = {io.norm_key(c): c for c in raw.columns}
                picked = [raw[lookup[c]].tolist() if c in lookup else [None] * len(raw) for c in columns]
                rows = [[None if pd.isna(v) else str(v) for v in row] for row in zip(*picked)]
                entry["rows"] = [row for row in rows if any(v is not None for v in row)]
            except GeofenceError as exc:
                entry["error"] = str(exc)
        if kind != "ganit_sites" and "client" in columns:
            at = columns.index("client")
            clients.update(" ".join(row[at].split()) for row in entry["rows"] if row[at] and row[at].strip())
        tables[kind] = entry
    unique = {io.norm_key(client): client for client in sorted(clients)}     # one spelling per client
    return {"stamp": master_stamp(master), "statuses": list(io.SITE_STATUSES), "tables": tables,
            "clients": sorted(unique.values(), key=str.casefold)}


def save_master(app: App, kind: str, rows: object) -> dict:
    """Check an edited table and write it. The version being replaced is archived first."""
    if kind not in io.MASTER_FILES:
        raise GeofenceError("There is no such table.")
    columns = _master_columns(kind)
    well_formed = isinstance(rows, list) and all(
        isinstance(row, list) and len(row) == len(columns)
        and all(v is None or isinstance(v, (str, int, float)) for v in row)
        for row in rows
    )
    if not well_formed:
        raise GeofenceError("The table was not understood. Reload the page and try again.")
    frame = pd.DataFrame(rows, columns=columns, dtype=object)
    path = app.master / io.MASTER_FILES[kind]
    if kind == "project_aliases":
        clean = io.validate_aliases(frame, path.name)
    else:
        clean = io.validate_sites(frame, path.name, "client" if kind == "client_sites" else "ganit")
    with app.lock:
        io.archive_if_changed(path)      # keep the version being replaced
        io.write_master(clean[columns], path)
        io.archive_if_changed(path)
    print(f"Saved {path.name} ({len(clean)} rows)")
    return {"saved": path.name, "message": f"{path.name} saved. A dated copy is in master/archive.",
            "stamp": master_stamp(app.master)}


# ------------------------------------------------------------------- the server

def parse_multipart(content_type: str, body: bytes) -> dict[str, Upload | str]:
    """The fields of a multipart/form-data upload: files as Upload, everything else as text."""
    found = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type or "")
    if not found or not content_type.lower().startswith("multipart/form-data"):
        raise GeofenceError("The upload was not understood. Reload the page and try again.")
    delimiter = b"\r\n--" + (found.group(1) or found.group(2)).encode("latin-1")
    fields: dict[str, Upload | str] = {}
    for part in (b"\r\n" + body).split(delimiter)[1:]:
        if part.startswith(b"--"):       # the closing delimiter
            break
        head, separator, data = part.partition(b"\r\n\r\n")
        if not separator:
            continue
        lines = head.decode("utf-8", "replace").split("\r\n")
        disposition = next((line for line in lines if line.lower().startswith("content-disposition:")), "")
        name = re.search(r'\bname="([^"]*)"', disposition)
        filename = re.search(r'\bfilename="([^"]*)"', disposition)
        if name is None:
            continue
        if filename is None:
            fields[name.group(1)] = data.decode("utf-8", "replace")
        else:
            fields[name.group(1)] = Upload(re.split(r"[\\/]", filename.group(1))[-1] or "uploaded file", data)
    return fields


class Handler(BaseHTTPRequestHandler):
    server_version = "Geofence"
    sys_version = ""

    @property
    def app(self) -> App:
        return self.server.app

    def do_GET(self) -> None:
        if not self._from_this_computer():
            return
        path = self.path.partition("?")[0]
        if path in PAGES:
            self._page(*PAGES[path])
        elif path == "/api/status":
            self._answer(lambda: status_payload(self.app))
        elif path == "/api/master":
            self._answer(lambda: master_payload(self.app.master))
        else:
            self._json(404, {"error": "Not found."})

    def do_POST(self) -> None:
        if not self._from_this_computer(writing=True):
            return
        if not self._has_length():
            return
        path = self.path.partition("?")[0]
        if path == "/api/run":
            self._answer(self._run)
        elif path.startswith("/api/master/"):
            self._answer(lambda: self._save(path.rsplit("/", 1)[1]))
        elif path == "/api/stop":
            # A newer copy is starting (run_app.bat --replace-older): stop, so it can take the port.
            self._discard_body()
            self._json(200, {"stopping": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            self._discard_body()
            self._json(404, {"error": "Not found."})

    # -- requests

    def _from_this_computer(self, writing: bool = False) -> bool:
        """Refuse other websites: a page elsewhere must not be able to read location history from this app."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        ok = self.headers.get("Host") in hosts and (origin is None or origin in {f"http://{h}" for h in hosts})
        if writing:
            ok = ok and self.headers.get("X-Geofence") == "1"   # a header only this app's own pages send
        if not ok:
            self._discard_body()
            self._json(403, {"error": "This app only answers its own pages on this computer."})
        return ok

    def _length(self) -> int:
        try:
            return max(int(self.headers.get("Content-Length", "")), 0)
        except ValueError:
            return -1

    def _has_length(self) -> bool:
        if self._length() < 0:
            self._json(411, {"error": "The upload was not understood. Reload the page and try again."})
            return False
        return True

    def _discard_body(self) -> None:
        """Read and drop what was sent, so the sender gets the answer instead of a broken connection."""
        remaining = min(self._length(), 4 * MAX_UPLOAD_BYTES)
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 1 << 20))
            if not chunk:
                break
            remaining -= len(chunk)

    def _body(self) -> bytes:
        if self._length() > MAX_UPLOAD_BYTES:
            self._discard_body()
            raise GeofenceError(f"The upload is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. "
                                "Check that these are the right .xlsx files.")
        return self.rfile.read(self._length())

    def _run(self) -> dict:
        fields = parse_multipart(self.headers.get("Content-Type", ""), self._body())
        clockins, details = fields.get("clockins"), fields.get("details")
        if not (isinstance(clockins, Upload) and clockins.data and isinstance(details, Upload) and details.data):
            raise GeofenceError("Choose both files first: the remote clock-ins export and Details.")
        month = fields.get("month")
        month = month.strip() if isinstance(month, str) else ""
        leave_file = fields.get("leave")              # optional: the leave requests export
        leave_file = leave_file if isinstance(leave_file, Upload) and leave_file.data else None
        return run_month(self.app, clockins, details, month or None, fields.get("preview") == "1", leave_file)

    def _save(self, kind: str) -> dict:
        try:
            payload = json.loads(self._body().decode("utf-8"))
        except ValueError:
            raise GeofenceError("The table was not understood. Reload the page and try again.") from None
        return save_master(self.app, kind, payload.get("rows") if isinstance(payload, dict) else None)

    # -- responses

    def _answer(self, make) -> None:
        try:
            body = json.dumps(make(), allow_nan=False, ensure_ascii=False).encode("utf-8")
        except GeofenceError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:  # a bug, not something the user can fix in a file
            traceback.print_exc()
            self._json(500, {"error": f"The app hit an unexpected problem ({type(exc).__name__}: {exc}). "
                                      "The launcher window has the details."})
        else:
            self._send(200, "application/json; charset=utf-8", body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, "application/json; charset=utf-8", json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _page(self, name: str, content_type: str) -> None:
        try:
            body = (WEB / name).read_bytes()
        except OSError:
            self._json(404, {"error": f"web/{name} is missing from the project."})
        else:
            self._send(200, content_type, body)

    def _send(self, code: int, content_type: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_request(self, code="-", size="-") -> None:
        if not str(code).startswith("2"):     # keep the launcher window quiet unless something was refused
            super().log_request(code, size)


class LocalServer(ThreadingHTTPServer):
    # On Windows, address reuse would let a second copy share the port without an error.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    app: App


def make_server(master: str | Path, config: str | Path, port: int = DEFAULT_PORT) -> LocalServer:
    """A server bound to this computer only. Port 0 picks a free port."""
    server = LocalServer(("127.0.0.1", port), Handler)
    server.app = App(Path(master), Path(config))
    return server


def _warm_up() -> None:
    """Load the slowest library in the background, so the first report does not wait for it."""
    try:
        import sklearn.cluster  # noqa: F401
    except Exception:  # the run itself will report a real problem
        pass


_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# The packaged app has no console: a console program it runs must not flash a black window.
_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _running_copy(url: str) -> dict | None:
    """The status of the copy of this app already answering at url, or None when there is none."""
    try:
        with _LOCAL.open(f"{url}api/status", timeout=3) as response:
            status = json.load(response)
    except (OSError, ValueError):
        return None
    return status if isinstance(status, dict) and status.get("app") == APP_NAME else None


def _listening_pid(port: int) -> int | None:
    """The process listening on 127.0.0.1:port, from netstat (Windows only)."""
    if os.name != "nt":
        return None
    try:
        lines = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                               timeout=15, **_NO_WINDOW).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return None
    for line in lines:
        parts = line.split()
        if len(parts) == 5 and parts[1] == f"127.0.0.1:{port}" and parts[3] == "LISTENING":
            return int(parts[4])
    return None


def _stop_running_copy(url: str, port: int) -> bool:
    """Stop the older copy of this app on the port. True when the port is free afterwards.

    A copy from before /api/stop existed does not know it, so on Windows the
    process holding the port is ended instead. It answered at that port as
    this app, so it is this app.
    """
    request = urllib.request.Request(f"{url}api/stop", data=b"", method="POST", headers={"X-Geofence": "1"})
    try:
        with _LOCAL.open(request, timeout=5):
            pass
    except OSError:
        pid = _listening_pid(port)
        if pid is None or pid == os.getpid():
            return False
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15, **_NO_WINDOW)
    for _ in range(40):                             # up to 10 s for the port to be given back
        if _running_copy(url) is None:
            return True
        time.sleep(0.25)
    return False


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Client-office attendance: the local web app.")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"default {DEFAULT_PORT}")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser")
    p.add_argument("--replace-older", action="store_true",
                   help="if an older copy of the app holds the port, stop it and start this one (run_app.bat)")
    p.add_argument("--master", default=os.environ.get("GEOFENCE_MASTER") or str(ROOT / "master"),
                   help="folder with the master tables")
    p.add_argument("--config", default=os.environ.get("GEOFENCE_CONFIG") or str(ROOT / "config" / "settings.yaml"),
                   help="settings file")
    args = p.parse_args(argv)
    url = f"http://127.0.0.1:{args.port}/"
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)     # show each line at once, also when output is captured

    try:
        server = make_server(args.master, args.config, args.port)
    except OSError:
        running = _running_copy(url)
        if running is None:
            print(f"ERROR: port {args.port} is in use by another program. "
                  f"Try: python server.py --port {args.port + 1}", file=sys.stderr)
            return 1
        if running.get("code") == code_stamp() or not args.replace_older:
            print(f"The app is already running at {url}")
            if not args.no_browser:
                webbrowser.open(url)
            return 0
        print("An older copy of the app is running. Stopping it to start this one.")
        if not _stop_running_copy(url, args.port):
            print(f"ERROR: could not stop the older copy at {url}. Close its window and start again.",
                  file=sys.stderr)
            return 1
        server = make_server(args.master, args.config, args.port)

    print(f"Client-office attendance is running at {url}")
    print("Keep this window open while you use it. Close it to stop. Nothing leaves this computer.")
    threading.Thread(target=_warm_up, daemon=True).start()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Load, check and clean the input workbooks and the master tables.

Every loader stops with a GeofenceError that says what is wrong, so a change
to the HRMS export or a typo in a master table fails loudly instead of
quietly producing wrong labels.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import GeofenceError
from .settings import Settings

TIMESTAMP_FORMAT = "%d-%b-%Y %H:%M:%S"
# A Time Stamp cell that Excel holds as a real date and time reaches the code in this form.
TIMESTAMP_FORMAT_EXCEL = "%Y-%m-%d %H:%M:%S"
# The heading row of an export or Details file is looked for in this many rows from the top: an HRMS
# export can start with a company name and a title line ("Remote clock-ins - 01-Dec-2026 To 21-Dec-2026").
HEADING_SEARCH_ROWS = 20

# Header in the HRMS export -> name used in the code.
CLOCKIN_COLUMNS = {
    "Employee Number": "emp_no",
    "Employee Name": "emp_name",
    "Location": "hrms_location",
    "Time Stamp": "ts_raw",
    "Punch Status": "punch",
    "Latitude": "lat",
    "Longitude": "lon",
    "Address": "address",
}
DETAILS_COLUMNS = {
    "Employee Number": "emp_no",
    "Full Name": "name",
    "Current Location": "city",
    "Project Name": "project",
    "Category": "category",
}
DETAILS_OPTIONAL = {"DOJ": "doj"}
# The leave requests export (Keka "Employees Leave Requests"). Only approved requests count as leave.
LEAVE_COLUMNS = {"Employee Number": "emp_no", "From Date": "from_date", "To Date": "to_date", "Status": "status"}
LEAVE_OPTIONAL = {"Employee Name": "name", "Leave Types": "leave_type",
                  "From Session": "from_session", "To Session": "to_session"}
LEAVE_APPROVED = "approved"
# A date cell: a real Excel date (read as "2026-12-11 00:00:00") or a date typed as text.
_LEAVE_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d-%b-%Y", "%d-%b-%Y %H:%M:%S", "%d %b %Y", "%d-%B-%Y",
                       "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y")

SITE_COLUMNS = [
    "site_id", "client", "site_name", "address", "lat", "lon", "radius_m",
    "status", "source", "verified_by", "verified_on", "notes",
]
SITE_STATUSES = ("candidate", "verified", "retired")
ALIAS_COLUMNS = ["project_raw", "client"]

MASTER_FILES = {
    "client_sites": "client_sites.xlsx",
    "ganit_sites": "ganit_sites.xlsx",
    "project_aliases": "project_aliases.xlsx",
}


# ---------------------------------------------------------------- text helpers

def norm_key(value: object) -> str:
    """Case- and spacing-insensitive key for matching headers, clients and projects."""
    return " ".join(str(value).split()).casefold()


def _clean_cell(value: object) -> object:
    if pd.isna(value):
        return np.nan
    text = " ".join(str(value).split())
    return text if text else np.nan


def clean_text(series: pd.Series) -> pd.Series:
    """Trim, collapse runs of whitespace (stray newlines included); blanks become missing."""
    return pd.Series([_clean_cell(v) for v in series], index=series.index, dtype=object)


def _first_line(value: object) -> object:
    """HRMS addresses repeat themselves over several lines; keep the first."""
    if pd.isna(value):
        return np.nan
    for line in str(value).splitlines():
        text = " ".join(line.split())
        if text:
            return text
    return np.nan


# -------------------------------------------------------------- reading sheets

def read_sheet(source, label: str, header: int | None = 0) -> pd.DataFrame:
    """First sheet of a workbook with every cell as text. `source` is a path or a file-like object.

    header=None reads every row as data, for finding the heading row (read_table).
    """
    if isinstance(source, (str, Path)) and not Path(source).is_file():
        raise GeofenceError(f"{label}: file not found: {source}")
    try:
        return pd.read_excel(source, dtype=str, engine="openpyxl", header=header)
    except PermissionError as exc:
        raise GeofenceError(f"{label}: the file is locked. Close it in Excel and try again.") from exc
    except Exception as exc:  # openpyxl raises many types for a corrupt or non-xlsx file
        raise GeofenceError(f"{label}: could not be read as an .xlsx workbook ({exc}).") from exc


def _row_texts(row: pd.Series) -> list[str]:
    return [" ".join(str(v).split()) for v in row if isinstance(v, str) and str(v).strip()]


def read_table(source, label: str, wanted: list[str]) -> tuple[pd.DataFrame, list[str]]:
    """The table on the first sheet, wherever its heading row is, and the lines of text above it.

    The heading row is the first of the top HEADING_SEARCH_ROWS rows that holds
    every name in `wanted` (in any order, case and spacing ignored). When no
    row holds all of them, the row holding most of them is used, so the error
    about the missing columns names what the file has instead.
    """
    raw = read_sheet(source, label, header=None)
    keys = {norm_key(name) for name in wanted}
    best, best_hits = None, 0
    for index in range(min(HEADING_SEARCH_ROWS, len(raw))):
        hits = len(keys & {norm_key(text) for text in _row_texts(raw.iloc[index])})
        if hits > best_hits:
            best, best_hits = index, hits
        if hits == len(keys):
            break
    if best is None or best_hits < min(2, len(keys)):
        raise GeofenceError(
            f"{label}: no heading row found in the first {HEADING_SEARCH_ROWS} rows. "
            f"Looked for a row with the columns {', '.join(wanted)}. "
            "Check that this is the right file."
        )
    names, seen = [], {}
    for position, value in enumerate(raw.iloc[best]):
        name = " ".join(str(value).split()) if isinstance(value, str) and str(value).strip() else f"Unnamed: {position}"
        count = seen.get(norm_key(name), 0)
        seen[norm_key(name)] = count + 1
        names.append(name if count == 0 else f"{name}.{count}")     # a repeated heading keeps both columns apart
    table = raw.iloc[best + 1:].reset_index(drop=True)
    table.columns = names
    above = [" ".join(texts) for texts in (_row_texts(raw.iloc[i]) for i in range(best)) if texts]
    return table, above


# "Remote clock-ins - 01-Dec-2026 To 21-Dec-2026": the dates an export covers, as its title line gives them.
_DATE = r"\d{1,2}[- ][A-Za-z]{3,9}[- ]\d{4}|\d{1,2}[/.-]\d{1,2}[/.-]\d{4}|\d{4}-\d{2}-\d{2}"
_PERIOD = re.compile(rf"({_DATE})\s*(?:to|till|until|through|-|–|—)\s*({_DATE})", re.IGNORECASE)
_DATE_FORMATS = ("%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%Y-%m-%d")


def _title_date(text: str) -> pd.Timestamp | None:
    text = re.sub(r"[ ]+", "-", text.strip())
    for form in _DATE_FORMATS:
        try:
            return pd.Timestamp(datetime.strptime(text, form))
        except ValueError:
            continue
    return None


def period_from_title(lines: list[str]) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    """(first day, last day) from the first title line that names a date range, or None."""
    for line in lines:
        for found in _PERIOD.finditer(line):
            start, end = _title_date(found.group(1)), _title_date(found.group(2))
            if start is not None and end is not None and start <= end:
                return start, end
    return None


def _pick_columns(raw: pd.DataFrame, wanted: dict[str, str], label: str,
                  optional: dict[str, str] | None = None) -> pd.DataFrame:
    lookup = {norm_key(c): c for c in raw.columns}
    missing = [name for name in wanted if norm_key(name) not in lookup]
    if missing:
        found = ", ".join(str(c) for c in raw.columns) or "(none)"
        raise GeofenceError(
            f"{label}: expected column(s) not found: {', '.join(missing)}.\n"
            f"Columns in the file: {found}.\n"
            "The file layout may have changed, so nothing was labelled."
        )
    out = pd.DataFrame({new: raw[lookup[norm_key(old)]] for old, new in wanted.items()})
    for old, new in (optional or {}).items():
        out[new] = raw[lookup[norm_key(old)]] if norm_key(old) in lookup else np.nan
    return out


# ------------------------------------------------------------ clock-ins export

def load_clockins(source, label: str = "Clock-ins export") -> tuple[pd.DataFrame, dict]:
    """Clean punches for every employee in the export.

    Returns (punches, stats). punches has emp_no, emp_name, hrms_location, ts
    (naive, IST as exported), punch ("In"/"Out"), lat, lon, address.
    """
    table, above = read_table(source, label, list(CLOCKIN_COLUMNS))
    df = _pick_columns(table, CLOCKIN_COLUMNS, label)
    rows_read = len(df)

    for col in ("emp_no", "emp_name", "hrms_location", "ts_raw", "punch", "lat", "lon"):
        df[col] = clean_text(df[col])
    df["address"] = [_first_line(v) for v in df["address"]]

    # Blank rows and the "Generated on ..." footer have no time stamp.
    is_punch = df["emp_no"].notna() & df["ts_raw"].notna()
    df = df[is_punch].copy()
    if df.empty:
        raise GeofenceError(f"{label}: no punches found (no row has both an Employee Number and a Time Stamp).")
    df["emp_no"] = df["emp_no"].str.upper()

    ts = pd.to_datetime(df["ts_raw"], format=TIMESTAMP_FORMAT, errors="coerce")
    ts = ts.fillna(pd.to_datetime(df["ts_raw"], format=TIMESTAMP_FORMAT_EXCEL, errors="coerce"))
    if ts.isna().any():
        examples = ", ".join(repr(v) for v in df.loc[ts.isna(), "ts_raw"].head(3))
        raise GeofenceError(
            f"{label}: {int(ts.isna().sum())} Time Stamp value(s) are not in the expected format "
            f"DD-Mon-YYYY HH:MM:SS, for example {examples}. Nothing was labelled."
        )
    df["ts"] = ts

    punch = df["punch"].map(lambda v: {"in": "In", "out": "Out"}.get(norm_key(v)))
    if punch.isna().any():
        examples = ", ".join(repr(v) for v in df.loc[punch.isna(), "punch"].drop_duplicates().head(5))
        raise GeofenceError(
            f"{label}: Punch Status should be In or Out, but {int(punch.isna().sum())} row(s) have {examples}. "
            "Nothing was labelled."
        )
    df["punch"] = punch

    lat = pd.to_numeric(df["lat"], errors="coerce")
    lon = pd.to_numeric(df["lon"], errors="coerce")
    unreadable = int(((df["lat"].notna() & lat.isna()) | (df["lon"].notna() & lon.isna())).sum())
    # A fix at exactly 0, 0 or off the globe is a device error, not a place.
    usable = lat.between(-90, 90) & lon.between(-180, 180) & ~((lat == 0) & (lon == 0))
    df["lat"] = lat.where(usable)
    df["lon"] = lon.where(usable)

    before = len(df)
    df = df.drop_duplicates(subset=["emp_no", "ts", "punch", "lat", "lon"])
    df = df.sort_values(["emp_no", "ts"], kind="stable").reset_index(drop=True)

    stats = {
        "rows_read": rows_read,
        "non_punch_rows": int(rows_read - before),
        "duplicates_dropped": int(before - len(df)),
        "unreadable_coordinates": unreadable,
        "punches": len(df),
        "punches_without_location": int(df["lat"].isna().sum()),
        "employees": int(df["emp_no"].nunique()),
        "title": above,                                    # the lines above the heading row, if any
        "title_period": period_from_title(above),          # the dates the title line says the export covers
    }
    columns = ["emp_no", "emp_name", "hrms_location", "ts", "punch", "lat", "lon", "address"]
    return df[columns], stats


# --------------------------------------------------------------------- Details

def load_details(source, aliases: dict[str, str], settings: Settings,
                 label: str = "Details") -> tuple[pd.DataFrame, dict]:
    """Client-deployed employees: emp_no, name, city, project, client, client_key, doj.

    `aliases` maps norm_key(project name) -> client. Projects without an alias
    are their own client.
    """
    df = _pick_columns(read_table(source, label, list(DETAILS_COLUMNS))[0], DETAILS_COLUMNS, label, DETAILS_OPTIONAL)
    for col in ("emp_no", "name", "city", "project", "category"):
        df[col] = clean_text(df[col])
    df = df[df["emp_no"].notna()].copy()
    df["emp_no"] = df["emp_no"].str.upper()
    df["doj"] = pd.to_datetime(df["doj"], errors="coerce").dt.date

    wanted = norm_key(settings.client_category)
    in_scope = df["category"].map(lambda v: pd.notna(v) and norm_key(v) == wanted)
    other = df.loc[~in_scope, "category"].fillna("(blank)").value_counts().to_dict()
    df = df[in_scope].copy()
    if df.empty:
        raise GeofenceError(
            f"{label}: no employee has Category '{settings.client_category}'. "
            f"Categories found: {', '.join(other) or '(none)'}."
        )

    df["project"] = df["project"].fillna("(no project)")
    df["client"] = df["project"].map(lambda p: aliases.get(norm_key(p), p))
    df["client_key"] = df["client"].map(norm_key)
    df["name"] = df["name"].fillna(df["emp_no"])

    repeats = df[df.duplicated("emp_no", keep="first")]
    duplicates = [
        {"emp_no": r.emp_no, "name": r.name, "client": r.client}
        for r in repeats.itertuples(index=False)
    ]
    df = df.drop_duplicates("emp_no", keep="first").reset_index(drop=True)

    info = {"employees": len(df), "other_categories": other, "duplicates": duplicates}
    return df[["emp_no", "name", "city", "project", "client", "client_key", "doj"]], info


# -------------------------------------------------------------- leave requests

def _leave_dates(values: pd.Series) -> pd.Series:
    found = pd.Series(pd.NaT, index=values.index, dtype="datetime64[ns]")
    for fmt in _LEAVE_DATE_FORMATS:
        found = found.fillna(pd.to_datetime(values, format=fmt, errors="coerce"))
    return found.dt.normalize()


def load_leave(source, label: str = "Leave requests") -> tuple[pd.DataFrame, dict]:
    """The approved leave requests: emp_no, name, leave_type, from_date, from_session, to_date, to_session.

    Requests that are Cancelled, Rejected or still Pending are left out; stats counts every status.
    A request with no To Date is one day long.
    """
    table, _ = read_table(source, label, list(LEAVE_COLUMNS))
    df = _pick_columns(table, LEAVE_COLUMNS, label, LEAVE_OPTIONAL)
    for col in df.columns:
        df[col] = clean_text(df[col])
    # Blank rows and the "Generated on ..." footer have no Employee Number or no From Date.
    df = df[df["emp_no"].notna() & df["from_date"].notna()].copy()
    if df.empty:
        raise GeofenceError(f"{label}: no leave requests found (no row has both an Employee Number and a From Date).")
    df["emp_no"] = df["emp_no"].str.upper()
    df["to_date"] = df["to_date"].fillna(df["from_date"])
    for col in ("from_date", "to_date"):
        dates = _leave_dates(df[col])
        if dates.isna().any():
            examples = ", ".join(repr(v) for v in df.loc[dates.isna(), col].head(3))
            heading = "From Date" if col == "from_date" else "To Date"
            raise GeofenceError(f"{label}: {int(dates.isna().sum())} {heading} value(s) are not dates, "
                                f"for example {examples}.")
        df[col] = dates
    backwards = df["to_date"] < df["from_date"]
    if backwards.any():
        raise GeofenceError(f"{label}: {int(backwards.sum())} request(s) end before they start "
                            f"(To Date before From Date), for employee {df.loc[backwards, 'emp_no'].iloc[0]}.")
    statuses = df["status"].fillna("(blank)").value_counts().to_dict()
    approved = df[df["status"].map(lambda v: pd.notna(v) and norm_key(v) == LEAVE_APPROVED)]
    stats = {"requests": len(df), "statuses": {str(k): int(v) for k, v in statuses.items()}, "approved": len(approved)}
    columns = ["emp_no", "name", "leave_type", "from_date", "from_session", "to_date", "to_session"]
    return approved[columns].reset_index(drop=True), stats


# --------------------------------------------------------------- master tables

def validate_sites(raw: pd.DataFrame, label: str, kind: str) -> pd.DataFrame:
    """Check and type a sites table. kind is "client" or "ganit".

    Returns SITE_COLUMNS plus client_key and has_coords. Reports every problem
    at once so the table can be fixed in one pass.
    """
    raw = raw.reset_index(drop=True)
    lookup = {norm_key(c): c for c in raw.columns}
    required = ["site_id", "lat", "lon", "status"] + (["client"] if kind == "client" else [])
    missing = [c for c in required if c not in lookup]
    if missing:
        found = ", ".join(str(c) for c in raw.columns) or "(none)"
        raise GeofenceError(f"{label}: expected column(s) not found: {', '.join(missing)}. Columns in the file: {found}.")

    df = pd.DataFrame({
        col: clean_text(raw[lookup[col]]) if col in lookup else pd.Series(np.nan, index=raw.index, dtype=object)
        for col in SITE_COLUMNS
    })
    df = df.dropna(how="all")
    row_no = {idx: pos + 2 for pos, idx in enumerate(raw.index)}  # row number as Excel shows it
    problems: list[str] = []

    def where(mask: pd.Series) -> str:
        return ", ".join(str(row_no[i]) for i in df.index[mask])

    blank_id = df["site_id"].isna()
    if blank_id.any():
        problems.append(f"row(s) {where(blank_id)}: site_id is blank")
    repeated = df["site_id"].notna() & df["site_id"].map(norm_key).duplicated(keep=False)
    if repeated.any():
        problems.append(f"row(s) {where(repeated)}: site_id is used more than once")

    df["status"] = df["status"].map(lambda v: norm_key(v) if pd.notna(v) else v)
    bad_status = ~df["status"].isin(SITE_STATUSES)
    if bad_status.any():
        problems.append(f"row(s) {where(bad_status)}: status must be one of {', '.join(SITE_STATUSES)}")

    numbers = {}
    for col in ("lat", "lon", "radius_m"):
        numbers[col] = pd.to_numeric(df[col], errors="coerce")
        not_number = df[col].notna() & numbers[col].isna()
        if not_number.any():
            problems.append(f"row(s) {where(not_number)}: {col} is not a number")
    lat, lon, radius = numbers["lat"], numbers["lon"], numbers["radius_m"]

    half = lat.notna() ^ lon.notna()
    if half.any():
        problems.append(f"row(s) {where(half)}: lat and lon must both be filled or both be blank")
    off_globe = (lat.notna() & ~lat.between(-90, 90)) | (lon.notna() & ~lon.between(-180, 180))
    if off_globe.any():
        problems.append(f"row(s) {where(off_globe)}: lat must be -90 to 90 and lon -180 to 180")
    has_coords = lat.notna() & lon.notna()
    unplaced = (df["status"] == "verified") & ~has_coords
    if unplaced.any():
        problems.append(f"row(s) {where(unplaced)}: a verified office needs lat and lon")
    bad_radius = radius.notna() & (radius <= 0)
    if bad_radius.any():
        problems.append(f"row(s) {where(bad_radius)}: radius_m must be above 0 (leave blank for the default)")

    if kind == "client":
        no_client = df["client"].isna()
        if no_client.any():
            problems.append(f"row(s) {where(no_client)}: client is blank")
    else:
        df["client"] = df["client"].fillna("Ganit")

    if problems:
        raise GeofenceError(f"{label} has {len(problems)} problem(s):\n  - " + "\n  - ".join(problems))

    df["lat"], df["lon"], df["radius_m"] = lat, lon, radius
    df["client_key"] = df["client"].map(norm_key)
    df["has_coords"] = has_coords
    return df.reset_index(drop=True)


def load_sites(path: str | Path, kind: str) -> pd.DataFrame:
    path = Path(path)
    return validate_sites(read_sheet(path, path.name), path.name, kind)


def usable_sites(sites: pd.DataFrame, statuses: tuple[str, ...]) -> pd.DataFrame:
    """Offices that may be used for labelling: the right status and a position."""
    return sites[sites["status"].isin(statuses) & sites["has_coords"]].reset_index(drop=True)


def validate_aliases(raw: pd.DataFrame, label: str) -> pd.DataFrame:
    raw = raw.reset_index(drop=True)
    lookup = {norm_key(c): c for c in raw.columns}
    missing = [c for c in ALIAS_COLUMNS if c not in lookup]
    if missing:
        found = ", ".join(str(c) for c in raw.columns) or "(none)"
        raise GeofenceError(f"{label}: expected column(s) not found: {', '.join(missing)}. Columns in the file: {found}.")
    df = pd.DataFrame({col: clean_text(raw[lookup[col]]) for col in ALIAS_COLUMNS}).dropna(how="all")
    row_no = {idx: pos + 2 for pos, idx in enumerate(raw.index)}
    half = df["project_raw"].isna() | df["client"].isna()
    if half.any():
        rows = ", ".join(str(row_no[i]) for i in df.index[half])
        raise GeofenceError(f"{label}: row(s) {rows} need both project_raw and client.")
    keys = df["project_raw"].map(norm_key)
    clash = keys.duplicated(keep=False) & (df.groupby(keys)["client"].transform("nunique") > 1)
    if clash.any():
        names = ", ".join(sorted(set(df.loc[clash, "project_raw"])))
        raise GeofenceError(f"{label}: the same project maps to two different clients: {names}.")
    return df.reset_index(drop=True)


def load_aliases(path: str | Path) -> dict[str, str]:
    path = Path(path)
    df = validate_aliases(read_sheet(path, path.name), path.name)
    return {norm_key(p): c for p, c in zip(df["project_raw"], df["client"])}


# ------------------------------------------------- writing and archiving masters

_HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
_HEADER_FONT = Font(bold=True, color="FFFFFF")


def write_master(df: pd.DataFrame, path: str | Path) -> None:
    """Write a master table with a readable header and a drop-down for status."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"~writing_{path.name}")
    try:
        with pd.ExcelWriter(tmp, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name=path.stem)
            ws = writer.sheets[path.stem]
            ws.freeze_panes = "B2"
            for i, name in enumerate(df.columns, start=1):
                cell = ws.cell(row=1, column=i)
                cell.fill, cell.font = _HEADER_FILL, _HEADER_FONT
                cell.alignment = Alignment(vertical="center")
                longest = max([len(str(name))] + [len(str(v)) for v in df[name].dropna()])
                ws.column_dimensions[get_column_letter(i)].width = min(max(longest + 2, 10), 60)
                if name == "status":
                    rule = DataValidation(type="list", formula1='"' + ",".join(SITE_STATUSES) + '"', allow_blank=False)
                    rule.error = "Use candidate, verified or retired."
                    ws.add_data_validation(rule)
                    letter = get_column_letter(i)
                    rule.add(f"{letter}2:{letter}500")
        tmp.replace(path)
    except PermissionError as exc:
        raise GeofenceError(f"{path.name} is locked. Close it in Excel and try again.") from exc
    finally:
        tmp.unlink(missing_ok=True)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def archive_if_changed(path: str | Path) -> Path | None:
    """Keep a dated copy in archive/ whenever a master file differs from its newest archived copy."""
    path = Path(path)
    if not path.is_file():
        return None
    archive = path.parent / "archive"
    archive.mkdir(exist_ok=True)
    copies = sorted(archive.glob(f"{path.stem}_*{path.suffix}"))
    if copies and _digest(copies[-1]) == _digest(path):
        return None
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    target = archive / f"{path.stem}_{stamp}{path.suffix}"
    serial = 1
    while target.exists():
        serial += 1
        target = archive / f"{path.stem}_{stamp}_{serial}{path.suffix}"
    shutil.copy2(path, target)
    return target


def archive_masters(master_dir: str | Path) -> list[Path]:
    """Archive every master file that has changed since its last archived copy."""
    made = (archive_if_changed(Path(master_dir) / name) for name in MASTER_FILES.values())
    return [p for p in made if p is not None]

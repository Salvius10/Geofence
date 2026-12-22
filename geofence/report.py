"""Write the Excel report: each person's clock-ins and hours at the client office and outside it, and every clock-in."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from openpyxl.worksheet.datavalidation import DataValidation

from . import CLIENT_OFFICE, GANIT_OFFICE, LABELS, REMOTE, REVIEW, SITE_UNKNOWN, GeofenceError, classify
from .pipeline import MAP_CHECKABLE, Result

# The report is these two sheets and nothing else.
REPORT_SHEETS = ("clockins", "clockin_details")
# The working tables behind it, written only when asked for (run.py --all-sheets).
WORKING_SHEETS = ("summary", "daily", "punches", "exceptions", "site_health", "proposed", "candidates", "run_info")
# Each is written only when the run filled it in (Result.radius_check / Result.validation are None otherwise).
OPTIONAL_SHEETS = ("radius_check", "validation")

# sheet key -> (sheet name, [(column in the data, header in the report)])
LAYOUT: dict[str, tuple[str, list[tuple[str, str]]]] = {
    # "Their office": the client's offices for client staff, any Ganit office for the Ganit office staff.
    "clockins": ("Summary", [
        ("name", "Employee name"), ("works_at", "Works at"), ("client_office", "Client or Ganit office"),
        ("clockins", "Total clock-ins"),
        ("inside", "Clock-ins at their office"), ("outside", "Clock-ins outside their office"),
        ("no_clock_out", "Clock-ins with no clock-out"),
        ("leave_days", "Days on leave"),
    ]),
    "clockin_details": ("Clock-in details", [
        ("emp_no", "Employee number"), ("name", "Employee name"), ("works_at", "Works at"),
        ("client_office", "Client or Ganit office"),
        ("date", "Date"), ("weekday", "Day"), ("in_time", "Clock-in"), ("counted", "Clock-in counted as"),
        ("leave", "Leave that day"), ("in_where", "Clocked in at"), ("in_address", "Clock-in address"),
        ("distance_km", "Distance from their office (km)"), ("office", "Office measured from"),
        ("lat", "Clock-in latitude"), ("lon", "Clock-in longitude"),
        ("out_time", "Clock-out"), ("out_where", "Clocked out at"), ("out_address", "Clock-out address"),
        ("hours", "Hours, clock-in to clock-out"),
    ]),
    "summary": ("Days by status", [
        ("emp_no", "Employee Number"), ("name", "Employee Name"), ("client", "Client"),
        ("city", "City (Details)"), ("hrms_location", "HRMS location"), ("days", "Days with punches"),
        ("client_days", "Client office days"), ("ganit_days", "Ganit office days"),
        ("remote_days", "Remote days"), ("review_days", "Review days"),
        ("unknown_days", "Site unknown days"), ("noloc_days", "No location days"),
        ("pct_client", "% at client office"),
    ]),
    "daily": ("Daily", [
        ("emp_no", "Employee Number"), ("name", "Employee Name"), ("client", "Client"),
        ("work_date", "Date"), ("weekday", "Day"), ("first_in", "First In"), ("last_out", "Last Out"),
        ("status", "Status"),
        ("nearest_office", "Nearest office"), ("distance_m", "Distance (m)"),
        ("ganit_office", "Ganit office"), ("punches", "Punches"), ("decided_by", "Decided by"),
        ("note", "Note"),
    ]),
    "punches": ("Punches", [
        ("emp_no", "Employee Number"), ("name", "Employee Name"), ("client", "Client"),
        ("work_date", "Working day"), ("ts", "Time Stamp"), ("punch", "In/Out"),
        ("lat", "Latitude"), ("lon", "Longitude"), ("label", "Label"),
        ("nearest_office", "Nearest office"), ("distance_m", "Distance (m)"),
        ("ganit_office", "Ganit office"), ("address", "HRMS address"),
    ]),
    "exceptions": ("Exceptions", [
        ("type", "Type"), ("emp_no", "Employee Number"), ("name", "Employee Name"),
        ("client", "Client"), ("date", "Date"), ("detail", "Detail"),
    ]),
    "site_health": ("Site health", [
        ("site_id", "Site"), ("kind", "Kind"), ("client", "Client"), ("site_name", "Site name"),
        ("status", "Status"), ("used_for_labels", "Used for labels"), ("lat", "Latitude"),
        ("lon", "Longitude"), ("radius_m", "Radius (m)"), ("punches_inside", "Punches inside"),
        ("employees_inside", "Employees inside"), ("p50_m", "p50 distance (m)"),
        ("p95_m", "p95 distance (m)"), ("review_band_punches", "Punches in Review band"),
        ("other_staff_punches", "Punches inside by other staff"),
        ("calib_punches", "Punches near anchor"), ("calib_employees", "Employees near anchor"),
        ("proposed_lat", "Median latitude"), ("proposed_lon", "Median longitude"),
        ("shift_m", "Anchor shift (m)"), ("calibration", "Calibration"),
    ]),
    "proposed": ("Proposed anchor updates", [
        ("site_id", "Site"), ("client", "Client"), ("site_name", "Site name"), ("status", "Status"),
        ("lat", "Current latitude"), ("lon", "Current longitude"),
        ("proposed_lat", "Proposed latitude"), ("proposed_lon", "Proposed longitude"),
        ("shift_m", "Shift (m)"), ("calib_punches", "Punches used"), ("calib_employees", "Employees"),
        ("decision", "Decision (approve / reject)"), ("decided_by", "Decided by"),
        ("decided_on", "Decided on"),
    ]),
    "candidates": ("Office candidates", [
        ("client", "Client"), ("rank", "Rank"), ("lat", "Latitude"), ("lon", "Longitude"),
        ("employees", "Employees"), ("punches", "Morning In punches"), ("days", "Days"),
        ("employee_numbers", "Employee Numbers"), ("address", "Most common HRMS address"),
        ("nearest_office", "Nearest known office"), ("nearest_office_m", "Distance to it (m)"),
        ("note", "Note"),
    ]),
    "run_info": ("Run info", [("item", "Item"), ("value", "Value")]),
    "radius_check": ("Radius check", [
        ("radius_m", "Default radius (m)"), ("configured", "Configured"),
        *[(label, f"{label} days") for label in LABELS], ("days_changed", "Days that change"),
    ]),
    "validation": ("Validation sample", [
        ("emp_no", "Employee Number"), ("name", "Employee Name"), ("client", "Client"),
        ("ts", "Time Stamp"), ("punch", "In/Out"), ("lat", "Latitude"), ("lon", "Longitude"),
        ("map_query", "Paste into Google Maps"), ("address", "HRMS address"),
        ("hand_label", "Hand label"), ("label", "Tool label"), ("nearest_office", "Nearest office"),
        ("distance_m", "Distance (m)"), ("agree", "Agree (1 = yes)"),
    ]),
}

EMPTY_NOTE = {
    "clockins": "No employees: the export and Details list nobody.",
    "clockin_details": "No clock-ins in this period.",
    "exceptions": "No exceptions this month.",
    "proposed": "No anchor would move by more than the calibration threshold. Nothing to approve.",
    "candidates": "No cluster of weekday-morning In punches was found.",
    "daily": "No punches from client-deployed employees this month.",
    "punches": "No punches from client-deployed employees this month.",
}

FORMATS = {
    "distance_km": "#,##0.00", "distance_m": "#,##0", "nearest_office_m": "#,##0", "radius_m": "#,##0",
    "p50_m": "#,##0.0", "p95_m": "#,##0.0", "shift_m": "#,##0.0",
    "lat": "0.00000", "lon": "0.00000", "proposed_lat": "0.00000", "proposed_lon": "0.00000",
    "hours": "[h]:mm",
    "pct_client": "0%", "work_date": "dd-mmm-yyyy", "date": "dd-mmm-yyyy", "ts": "dd-mmm-yyyy hh:mm:ss",
}
# Light tints of the colours the web page uses for the same labels (web/app.css).
LABEL_FILL = {
    CLIENT_OFFICE: "D3E5F9", GANIT_OFFICE: "CCF1EA", REVIEW: "FDE3D6",
    REMOTE: "E3E7EC", SITE_UNKNOWN: "F4F6F9",
}
_HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_WRAPPED = {"note", "detail", "calibration", "address", "value", "place", "in_address", "out_address"}
# The clock-in rows are coloured by what they count as, in light tints of the page's colours.
COUNTED_FILL = {classify.AT_OFFICE: "D5EDE2", classify.AT_GANIT: "D5EDE2",
                classify.OUTSIDE: "FDE6D6", classify.OUTSIDE_GANIT: "FDE6D6", classify.ON_LEAVE: "ECDDF6"}
# Columns that only mean something when a leave file was given: left out of the report otherwise.
LEAVE_COLUMNS = {"leave_days", "leave"}
_MAX_WIDTH = 70


def display_frame(key: str, frame: pd.DataFrame, leave_given: bool = True) -> pd.DataFrame:
    """The columns of one sheet, in report order, with report headers. Without a leave file the leave
    columns are left out."""
    columns = [(c, name) for c, name in LAYOUT[key][1] if leave_given or c not in LEAVE_COLUMNS]
    return frame[[c for c, _ in columns]].rename(columns=dict(columns))


def _style(ws, key: str, frame: pd.DataFrame) -> None:
    columns = [(col, header) for col, header in LAYOUT[key][1] if header in frame.columns]   # the columns written
    last_row = len(frame) + 1
    ws.freeze_panes = "A2" if key == "run_info" else "B2" if key == "clockins" else "C2"
    ws.row_dimensions[1].height = 30
    if len(frame):
        ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{last_row}"

    for i, (col, header) in enumerate(columns, start=1):
        letter = get_column_letter(i)
        head = ws.cell(row=1, column=i)
        head.fill, head.font = _HEADER_FILL, _HEADER_FONT
        head.alignment = Alignment(vertical="center", wrap_text=True)

        number_format = FORMATS.get(col)
        fill_by_label = col in ("label", "status") and key in ("daily", "punches")
        wrap = col in _WRAPPED
        # In the two report sheets a long header wraps onto two lines, so a count column stays narrow.
        longest = len(header) // 2 + 3 if key in REPORT_SHEETS else len(header)
        for row in range(2, last_row + 1):
            cell = ws.cell(row=row, column=i)
            if cell.value is None:
                continue
            if number_format:
                cell.number_format = number_format
            if fill_by_label and cell.value in LABEL_FILL:
                cell.fill = PatternFill("solid", fgColor=LABEL_FILL[cell.value])
            if col == "counted" and cell.value in COUNTED_FILL:
                cell.fill = PatternFill("solid", fgColor=COUNTED_FILL[cell.value])
            if wrap:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            shown = len(str(cell.value))
            if number_format and "yyyy" in number_format:
                shown = 20 if "hh" in number_format else 12     # a date as it is displayed, not as it is stored
            elif number_format == "[h]:mm":
                shown = 6                                       # hours as they are displayed, such as 162:30
            longest = max(longest, shown)
        ws.column_dimensions[letter].width = min(max(longest + 2, 9), _MAX_WIDTH)


def _validation_extras(ws, rows: int) -> None:
    """Hand-label drop-down, agreement formulas, and the tool's answer hidden until the labelling is done."""
    letter = {col: get_column_letter(i) for i, (col, _) in enumerate(LAYOUT["validation"][1], start=1)}
    hand, tool, agree = letter["hand_label"], letter["label"], letter["agree"]
    last = rows + 1
    if rows:
        choices = DataValidation(type="list", formula1='"' + ",".join(MAP_CHECKABLE) + '"', allow_blank=True)
        ws.add_data_validation(choices)
        choices.add(f"{hand}2:{hand}{last}")
    for row in range(2, last + 1):
        ws[f"{agree}{row}"] = f'=IF({hand}{row}="","",IF({hand}{row}={tool}{row},1,0))'
    for col in ("label", "nearest_office", "distance_m"):
        ws.column_dimensions[letter[col]].hidden = True   # so the tool's answer does not sway the hand label
    ws.column_dimensions[hand].width = 16

    note = get_column_letter(len(letter) + 2)
    ws.column_dimensions[note].width = 62
    lines = [
        "How to use this sheet",
        "1. For each row, look up the position on a map and choose the Hand label.",
        f"2. Then unhide columns {tool} to {letter['distance_m']} to compare with the tool.",
        "Agreement so far (target: at least 95%)",
    ]
    for row, line in enumerate(lines, start=1):
        ws[f"{note}{row}"] = line
    ws[f"{note}1"].font = Font(bold=True)
    ws[f"{note}5"] = f'=IF(COUNT({agree}2:{agree}{last})=0,"nothing labelled yet",SUM({agree}2:{agree}{last})/COUNT({agree}2:{agree}{last}))'
    ws[f"{note}5"].number_format = "0%"
    ws[f"{note}5"].alignment = Alignment(horizontal="left")


def write_report(result: Result, target, all_sheets: bool = False) -> None:
    """Write the workbook to a path or to an open binary buffer.

    The report is two sheets. all_sheets adds the working tables after them.
    """
    if isinstance(target, (str, Path)):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    keys = REPORT_SHEETS + (WORKING_SHEETS if all_sheets else ()) + OPTIONAL_SHEETS
    try:
        with pd.ExcelWriter(target, engine="openpyxl") as writer:
            for key in keys:
                sheet, data = LAYOUT[key][0], getattr(result, key)
                if data is None:
                    continue  # an optional sheet that was not asked for
                frame = display_frame(key, data, result.leave_days is not None)
                frame.to_excel(writer, sheet_name=sheet, index=False)
                ws = writer.sheets[sheet]
                _style(ws, key, frame)
                if frame.empty and key in EMPTY_NOTE:
                    ws.cell(row=2, column=1, value=EMPTY_NOTE[key]).font = Font(italic=True)
                if key == "validation":
                    _validation_extras(ws, len(frame))
            if result.preview:
                for ws in writer.sheets.values():
                    ws.sheet_properties.tabColor = "C00000"
    except PermissionError as exc:
        raise GeofenceError(f"Could not write {target}. Close the report in Excel and run again.") from exc

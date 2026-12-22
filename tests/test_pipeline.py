"""End to end on a small synthetic month (the `month` fixture in conftest.py): files in, report out."""

import io as stdlib_io

import pandas as pd
import pytest

import run as cli
from geofence import CLIENT_OFFICE, LABELS, REMOTE, REVIEW, SITE_UNKNOWN, GeofenceError, checks, pipeline, report
from geofence.settings import Settings
from helpers import (OFFICE, details_frame, export_frame, punch, read_export, site, write_export, write_masters,
                     write_xlsx)

SETTINGS = Settings()


def run(files, **kwargs):
    clockins, details, master = files
    return pipeline.run(clockins, details, master, SETTINGS, **kwargs)


def test_every_punch_and_every_employee_day_gets_exactly_one_status(month):
    result = run(month)
    assert (result.start, result.end, result.label) == (pd.Timestamp("2026-11-01"), pd.Timestamp("2026-11-30"),
                                                        "November 2026")   # the dates in the export's title
    assert result.month is None and result.months == []
    assert result.punches["label"].isin(LABELS).all()
    assert result.daily["status"].isin(LABELS).all()
    assert not result.daily.duplicated(["emp_no", "work_date"]).any()
    days = result.punches.groupby(["emp_no", "work_date"]).ngroups
    assert len(result.daily) == days == sum(result.day_counts.values())
    assert sum(result.punch_counts.values()) == len(result.punches) == 19   # the December punch is left out
    assert result.run_info.set_index("item").loc["Punches outside the period, left out", "value"] == 1


def test_the_expected_days_come_out(month):
    daily = run(month).daily.set_index(["emp_no", "work_date"])["status"]
    g2 = daily.loc["G2"]
    assert g2.loc["2026-11-02"] == REMOTE
    assert g2.loc["2026-11-03"] == REVIEW          # remote In, office later
    assert g2.loc["2026-11-04"] == REVIEW          # 800 m away
    assert g2.loc["2026-11-05"] == "Ganit office"
    assert g2.loc["2026-11-06"] == REVIEW          # In with no location, office later
    assert (daily.loc["G1"] == CLIENT_OFFICE).all() and len(daily.loc["G1"]) == 5
    assert daily.loc["G3"].tolist() == [SITE_UNKNOWN]


def test_a_clock_out_just_after_midnight_belongs_to_the_previous_working_day(month):
    daily = run(month).daily
    g2_days = daily.loc[daily["emp_no"] == "G2", "work_date"].dt.day.tolist()
    assert g2_days == [2, 3, 4, 5, 6]
    assert not daily["no_in_punch"].any()

    clockins, details, master = month
    calendar_days = pipeline.run(clockins, details, master, Settings(day_start="00:00")).daily
    extra = calendar_days[(calendar_days["emp_no"] == "G2") & (calendar_days["work_date"].dt.day == 7)]
    assert extra["no_in_punch"].tolist() == [True]


def test_summary_lists_every_details_employee(month):
    summary = run(month).summary.set_index("emp_no")
    assert set(summary.index) == {"G1", "G2", "G3", "G4"}
    assert summary.loc["G1", "pct_client"] == 1
    assert summary.loc["G2", "client"] == "Acme"               # through project_aliases
    assert summary.loc["G4", "days"] == 0 and pd.isna(summary.loc["G4", "pct_client"])
    assert pd.isna(summary.loc["G3", "pct_client"])            # client has no verified office


def test_exceptions_cover_each_check(month):
    exceptions = run(month).exceptions
    by_type = exceptions.groupby("type")["emp_no"].apply(list).to_dict()
    assert by_type[checks.MISSING_FROM_DETAILS] == ["X9"]
    assert by_type[checks.NO_PUNCHES] == ["G4"]
    assert by_type[checks.REVIEW_PUNCH] == ["G2"]
    assert by_type[checks.REVIEW_DAY] == ["G2", "G2"]
    assert by_type[checks.WITHOUT_LOCATION] == ["G2"]
    no_office = exceptions[exceptions["type"] == checks.NO_OFFICE]
    assert no_office["client"].tolist() == ["Kite"]
    joined = exceptions.loc[exceptions["type"] == checks.NO_PUNCHES, "detail"].iloc[0]
    assert "Joined 30-Nov-2026" in joined


def test_candidate_offices_are_used_only_in_a_preview(month):
    strict, preview = run(month), run(month, include_candidates=True)
    assert strict.punches.loc[strict.punches["emp_no"] == "G3", "label"].tolist() == [SITE_UNKNOWN]
    assert preview.punches.loc[preview.punches["emp_no"] == "G3", "label"].tolist() == [CLIENT_OFFICE]
    assert strict.report_name == "report_2026-11.xlsx"
    assert preview.report_name == "report_2026-11_PREVIEW.xlsx"
    assert preview.run_info.iloc[0]["item"] == "PREVIEW RUN"
    assert (strict.exceptions["type"] == checks.NO_OFFICE).sum() == 1
    assert (preview.exceptions["type"] == checks.NO_OFFICE).sum() == 0


def test_an_employee_at_another_clients_office_is_reported(tmp_path):
    rows = [punch("K1", f"{day:02d}-Nov-2026 09:30:00", "In", OFFICE) for day in (2, 3, 4)]
    clockins = write_xlsx(export_frame(rows), tmp_path / "clockins.xlsx")
    details = write_xlsx(details_frame([("K1", "Kavya", "Pune", "Kite"), ("A1", "Arun", "Pune", "Acme")]),
                         tmp_path / "details.xlsx")
    master = write_masters(tmp_path / "master", [site("ACME-01", "Acme", OFFICE)])
    exceptions = pipeline.run(clockins, details, master, SETTINGS).exceptions
    other = exceptions[exceptions["type"] == checks.OTHER_CLIENT]
    assert other["emp_no"].tolist() == ["K1"]
    assert "ACME-01 (Acme), but listed under Kite" in other["detail"].iloc[0]


def test_month_can_be_chosen_and_an_empty_month_is_an_error(month):
    november = run(month, month="2026-11")
    assert len(november.punches) == 19 and november.label == "November 2026"
    with pytest.raises(GeofenceError, match="no punches for 2026-12. It covers November 2026"):
        run(month, month="2026-12")                       # the export's title says it covers November only
    with pytest.raises(GeofenceError, match="must look like"):
        run(month, month="Nov-2026")


# ------------------------------------------------- the dates an export covers

def _export(tmp_path, stamps, covers=None, above=None, name="export.xlsx"):
    """An export of Asha (G1, Acme) clocking in at the office at each "DD-Mon-YYYY HH:MM:SS"."""
    rows = [punch("G1", stamp, "In", OFFICE) for stamp in stamps]
    frame = export_frame(rows)
    if covers is None and above is None:
        return write_xlsx(frame, tmp_path / name)                         # headings on row 1, no title
    return write_export(frame, tmp_path / name, covers, above)


def _days(result):
    return [f"{day:%d-%b}" for day in sorted(result.daily["work_date"].unique())]


def test_a_weekly_export_is_looked_at_as_that_week(month, tmp_path):
    _, details, master = month
    week = [f"{day:02d}-Dec-2026 09:30:00" for day in (7, 8, 9, 10, 11)]
    result = pipeline.run(_export(tmp_path, week, ("07-Dec-2026", "11-Dec-2026")), details, master, SETTINGS)
    assert (result.start, result.end) == (pd.Timestamp("2026-12-07"), pd.Timestamp("2026-12-11"))
    assert result.label == "7–11 December 2026" and result.months == [] and result.month is None
    assert _days(result) == ["07-Dec", "08-Dec", "09-Dec", "10-Dec", "11-Dec"]
    assert result.report_name == "report_2026-12-07_to_2026-12-11.xlsx"
    asha = result.clockins.set_index("name").loc["Asha"]
    assert (asha["clockins"], asha["inside"], asha["outside"]) == (5, 5, 0)


def test_a_week_that_runs_into_the_next_month_stays_one_period(month, tmp_path):
    _, details, master = month
    stamps = ["27-Nov-2026 09:30:00", "30-Nov-2026 09:30:00", "01-Dec-2026 09:30:00", "02-Dec-2026 09:30:00",
              "03-Dec-2026 09:30:00", "04-Dec-2026 09:30:00"]
    result = pipeline.run(_export(tmp_path, stamps, ("28-Nov-2026", "04-Dec-2026")), details, master, SETTINGS)
    assert result.label == "28 November – 4 December 2026" and result.months == []
    assert _days(result) == ["30-Nov", "01-Dec", "02-Dec", "03-Dec", "04-Dec"]    # 27 Nov is before the title's dates
    assert result.run_info.set_index("item").loc["Punches outside the period, left out", "value"] == 1


def test_an_export_without_a_title_covers_the_days_of_its_punches(month, tmp_path):
    _, details, master = month
    stamps = ["01-Dec-2026 00:20:00",                       # a clock-in just after midnight: the day before
              "01-Dec-2026 09:30:00", "02-Dec-2026 09:30:00", "21-Dec-2026 09:30:00", "22-Dec-2026 01:30:00"]
    result = pipeline.run(_export(tmp_path, stamps), details, master, SETTINGS)
    assert (result.start, result.end, result.label) == (pd.Timestamp("2026-12-01"), pd.Timestamp("2026-12-21"),
                                                        "1–21 December 2026")
    assert _days(result) == ["01-Dec", "02-Dec", "21-Dec"]          # 22 Dec 01:30 belongs to the 21st
    assert result.run_info.set_index("item").loc["Punches outside the period, left out", "value"] == 1


def test_the_title_can_sit_over_more_lines_and_the_headings_further_down(month, tmp_path):
    _, details, master = month
    above = ["Ganit Business Solutions Private Limited", "Remote clock-ins - 01-Dec-2026 To 05-Dec-2026",
             "Downloaded by HR"]                                        # the headings on row 4
    result = pipeline.run(_export(tmp_path, ["02-Dec-2026 09:30:00"], above=above), details, master, SETTINGS)
    assert result.label == "1–5 December 2026" and _days(result) == ["02-Dec"]


def test_an_export_longer_than_a_month_is_looked_at_one_month_at_a_time(month, tmp_path):
    _, details, master = month
    stamps = [f"{day:02d}-Nov-2026 09:30:00" for day in (2, 3)] + [f"{day:02d}-Dec-2026 09:30:00" for day in (1, 2, 3)]
    export = _export(tmp_path, stamps, ("01-Nov-2026", "31-Dec-2026"))
    result = pipeline.run(export, details, master, SETTINGS)
    assert result.months == ["2026-11", "2026-12"] and result.month == "2026-12"   # the month with most punches
    assert result.label == "December 2026" and result.report_name == "report_2026-12.xlsx"
    november = pipeline.run(export, details, master, SETTINGS, month="2026-11")
    assert november.label == "November 2026" and _days(november) == ["02-Nov", "03-Nov"]


def test_a_title_whose_dates_hold_no_punch_is_an_error(month, tmp_path):
    _, details, master = month
    export = _export(tmp_path, ["02-Nov-2026 09:30:00"], ("01-Dec-2026", "07-Dec-2026"))
    with pytest.raises(GeofenceError, match="says it covers 1–7 December 2026, but none of its punches"):
        pipeline.run(export, details, master, SETTINGS)


@pytest.mark.parametrize("start, end, label", [
    ("2026-11-01", "2026-11-30", "November 2026"),
    ("2026-12-01", "2026-12-21", "1–21 December 2026"),
    ("2026-12-07", "2026-12-07", "7 December 2026"),
    ("2026-11-28", "2026-12-04", "28 November – 4 December 2026"),
    ("2026-12-28", "2027-01-03", "28 December 2026 – 3 January 2027"),
    ("2026-02-01", "2026-02-28", "February 2026"),
])
def test_a_period_is_named_as_people_say_it(start, end, label):
    assert pipeline.period_label(pd.Timestamp(start), pd.Timestamp(end)) == label


def test_radius_check_counts_days_that_change(month):
    clockins, details, master = month
    prep = pipeline.prepare(clockins, details, master, SETTINGS)
    table = pipeline.radius_check(prep, SETTINGS, [300, 900]).set_index("radius_m")
    assert table.index.tolist() == [300, 500, 900]
    assert table.loc[500, "days_changed"] == 0
    assert table.loc[900, "days_changed"] == 1          # the 800 m day becomes Client office
    assert table.loc[900, CLIENT_OFFICE] == table.loc[500, CLIENT_OFFICE] + 1


def _rows(sheet):
    return [[cell.value for cell in row] for row in sheet.iter_rows()]


def _hm(value):
    """An h:mm cell as openpyxl reads it back, as (hours, minutes)."""
    return divmod(round(value.total_seconds() / 60), 60)


def test_the_report_is_a_summary_and_every_clock_in(month):
    from openpyxl import load_workbook

    buffer = stdlib_io.BytesIO()
    report.write_report(run(month), buffer)
    book = load_workbook(stdlib_io.BytesIO(buffer.getvalue()))
    assert book.sheetnames == ["Summary", "Clock-in details"]

    summary = _rows(book["Summary"])
    assert summary[0] == ["Employee name", "Works at", "Client or Ganit office", "Total clock-ins",
                          "Clock-ins at their office", "Clock-ins outside their office", "Clock-ins with no clock-out"]
    bala, asha, dev, chitra, visitor = summary[1:6]             # client staff first, most outside first
    assert [bala[:3], asha[:3], dev[:3], chitra[:3]] == [
        ["Bala", "Client office", "Acme"], ["Asha", "Client office", "Acme"], ["Dev", "Client office", "Acme"],
        ["Chitra", "Client office", "Kite (no confirmed office)"]]
    assert bala[3:] == [6, 1, 4, 4]          # 6 clock-ins: 1 at the office, 4 outside, 1 with no location (in neither)
    assert asha[3:] == [5, 5, 0, 0]
    assert dev[3:] == [0, 0, 0, 0]                                          # Dev has no punches at all
    assert chitra[3:] == [1, None, None, 1]                                 # Kite has no verified office
    # X9 is in the export but not in Details: Ganit office staff, judged against the Ganit offices
    assert visitor == ["Person X9", "Ganit office", "Ganit Office Bengaluru", 3, 0, 3, 3]
    assert len(summary) == 6

    details = _rows(book["Clock-in details"])
    assert details[0] == ["Employee number", "Employee name", "Works at", "Client or Ganit office", "Date", "Day",
                          "Clock-in", "Clock-in counted as", "Clocked in at", "Clock-in address",
                          "Distance from their office (km)", "Office measured from", "Clock-in latitude",
                          "Clock-in longitude", "Clock-out", "Clocked out at", "Clock-out address",
                          "Hours, clock-in to clock-out"]
    assert len(details) - 1 == 5 + 6 + 1 + 3                                # one row per clock-in, X9's too
    rows = [row[:2] + row[3:] for row in details[1:] if row[1] == "Bala"]   # without Works at: as before
    assert all(row[2] == "Client office" for row in details[1:] if row[1] == "Bala")
    assert [row[3].day for row in rows] == [2, 3, 4, 5, 6, 6] and rows[0][4] == "Mon"
    assert [row[5] for row in rows] == ["09:40"] * 5 + ["19:00"]
    assert [row[6] for row in rows] == ["Outside client office"] * 4 + ["No location", "At client office"]
    assert [row[7] for row in rows] == ["Away from the client office", "Away from the client office",
                                        "Just outside the client office", "Ganit office, GANIT-A",
                                        "No location in the export", "Client office, ACME-01"]
    assert rows[0][8] == "1 Test Road, Pune" and rows[0][9] > 50 and rows[2][9] == 0.8
    assert rows[2][10] == "ACME-01"                                         # no site name in the table: the id
    assert rows[0][11:13] == [18.9, 73.2] and rows[4][11] is None
    assert rows[1][13:15] == ["17:00", "Client office, ACME-01"] and _hm(rows[1][16]) == (7, 20)
    assert rows[5][13:15] == ["00:10 (next day)", "Away from the client office"] and _hm(rows[5][16]) == (5, 10)
    assert not rows[0][13] and rows[0][16] is None                         # no clock-out that day
    visits = [row for row in details[1:] if row[1] == "Person X9"]
    assert [row[2:4] for row in visits] == [["Ganit office", "Ganit Office Bengaluru"]] * 3
    assert [row[7] for row in visits] == ["Outside Ganit office"] * 3
    assert [row[8] for row in visits] == ["Away from the Ganit offices"] * 3
    assert [row[11] for row in visits] == ["GANIT-A"] * 3 and visits[0][10] == 20.0   # 20 km from the Ganit office
    assert details[-1][1] == "Person X9"                                    # client staff first
    assert book["Clock-in details"]["H2"].fill.fgColor.rgb.endswith("D5EDE2")   # Asha, at the client office
    assert book["Clock-in details"][f"H{len(details)}"].fill.fgColor.rgb.endswith("FDE6D6")   # X9, outside


def test_the_working_sheets_are_written_only_when_asked_for(month):
    result = run(month)
    buffer = stdlib_io.BytesIO()
    report.write_report(result, buffer, all_sheets=True)
    sheets = pd.read_excel(stdlib_io.BytesIO(buffer.getvalue()), sheet_name=None)
    assert list(sheets) == ["Summary", "Clock-in details", "Days by status", "Daily", "Punches", "Exceptions",
                            "Site health", "Proposed anchor updates", "Office candidates", "Run info"]
    assert len(sheets["Days by status"]) == 4
    assert len(sheets["Daily"]) == len(result.daily)
    assert len(sheets["Punches"]) == len(result.punches)
    assert sheets["Daily"]["Status"].isin(LABELS).all()
    assert "% at client office" in sheets["Days by status"].columns


def test_optional_sheets_are_written_only_when_asked_for(month, capsys):
    from openpyxl import load_workbook

    clockins, details, master = month
    code = cli.main(["--clockins", str(clockins), "--details", str(details), "--master", str(master),
                     "--compare-radii", "300,900", "--validation-sample", "5"])
    assert code == 0
    book = load_workbook(clockins.parent / "report_2026-11.xlsx")
    assert book.sheetnames == ["Summary", "Clock-in details", "Radius check", "Validation sample"]

    radius = [[c.value for c in row] for row in book["Radius check"].iter_rows()]
    assert radius[0][0] == "Default radius (m)" and [r[0] for r in radius[1:]] == [300, 500, 900]

    sheet = book["Validation sample"]
    header = [c.value for c in sheet[1]]
    assert sheet.max_row == 6                                   # header + 5 sampled punches
    hand, tool, agree = (header.index(h) + 1 for h in ("Hand label", "Tool label", "Agree (1 = yes)"))
    assert all(sheet.cell(row=r, column=hand).value is None for r in range(2, 7))     # left for a person
    assert all(sheet.cell(row=r, column=tool).value in pipeline.MAP_CHECKABLE for r in range(2, 7))
    assert str(sheet.cell(row=2, column=agree).value).startswith("=IF(")
    assert sheet.column_dimensions[sheet.cell(row=1, column=tool).column_letter].hidden   # not shown while labelling


def test_the_validation_sample_is_the_same_on_every_run(month):
    result = run(month)
    first, second = pipeline.validation_sample(result, 5), pipeline.validation_sample(result, 5)
    assert first[["emp_no", "ts"]].equals(second[["emp_no", "ts"]])
    assert first["label"].isin(pipeline.MAP_CHECKABLE).all()
    assert len(pipeline.validation_sample(result, 500)) == result.punches["label"].isin(pipeline.MAP_CHECKABLE).sum()


def test_command_line_writes_the_report_next_to_the_export(month, capsys):
    clockins, details, master = month
    code = cli.main(["--clockins", str(clockins), "--details", str(details), "--master", str(master)])
    out = capsys.readouterr().out
    assert code == 0
    assert (clockins.parent / "report_2026-11.xlsx").is_file()
    assert "Client office" in out and "Report:" in out
    assert list((master / "archive").glob("client_sites_*.xlsx"))   # the masters used were archived


def test_command_line_fails_loudly_on_a_changed_export(month, capsys):
    clockins, details, master = month
    broken = write_xlsx(read_export(clockins).drop(columns=["Longitude"]), clockins.parent / "broken.xlsx")
    code = cli.main(["--clockins", str(broken), "--details", str(details), "--master", str(master)])
    assert code == 1
    assert "Longitude" in capsys.readouterr().err
    assert not (clockins.parent / "report_2026-11.xlsx").exists()

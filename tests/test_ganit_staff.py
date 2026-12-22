"""The Ganit office staff: everyone in the clock-ins export who is not a client-deployed employee in Details.

They are judged against the Ganit offices (any one of them counts), the way client staff are judged
against their client's offices, and they are in the dashboard and the report next to the client staff.
"""

from __future__ import annotations

import io as stdlib_io

import numpy as np
import pandas as pd
import pytest
from helpers import (FAR_AWAY, OFFICE, details_frame, export_frame, north_of, punch, site, write_export,
                     write_masters, write_xlsx)

import server
from geofence import (CLIENT_OFFICE, GANIT_OFFICE, NO_LOCATION, REMOTE, REVIEW, SITE_UNKNOWN, classify, pipeline,
                      report)
from geofence.settings import Settings

PUNE = north_of(OFFICE, 30_000)            # a second Ganit office, 30 km from the first
MUMBAI = OFFICE                            # the first Ganit office (client staff use other places below)
CLIENT = north_of(OFFICE, -60_000)         # Acme's office, far from both Ganit offices


def sites(rows, kind="ganit"):
    frame = pd.DataFrame(rows, columns=["site_id", "site_name", "lat", "lon", "radius_m"])
    frame["client_key"] = "ganit" if kind == "ganit" else "acme"
    return frame


def staff_punches(rows):
    """rows: (emp_no, ts, punch, (lat, lon) or None)."""
    frame = pd.DataFrame([{"emp_no": e, "name": e, "ts": pd.Timestamp(t), "punch": p,
                           "lat": np.nan if at is None else at[0], "lon": np.nan if at is None else at[1],
                           "address": None} for e, t, p, at in rows])
    frame["work_date"] = (frame["ts"] - pd.Timedelta(hours=4)).dt.normalize()
    return frame


GANIT = sites([("GANIT-MUM", "Mumbai office", *MUMBAI, None), ("GANIT-PUN", "Pune office", *PUNE, None)])


# ------------------------------------------------------------------ who they are

def test_the_ganit_staff_are_everyone_in_the_export_who_is_not_client_deployed():
    punches = pd.DataFrame({
        "emp_no": ["G1", "G9", "G9", "G9", "G8"],
        "emp_name": ["Asha", "Ravi K", "Ravi K", "Ravi", None],
        "hrms_location": ["Ganit Office Mumbai", "Ganit Office Pune", None, "Ganit Office Pune", None],
    })
    employees = pd.DataFrame({"emp_no": ["G1"]})
    staff = classify.ganit_staff(punches, employees)
    assert staff["emp_no"].tolist() == ["G8", "G9"]
    assert staff["name"].tolist() == ["G8", "Ravi K"]           # no name in the export: the number; else the most common
    assert pd.isna(staff["base"].iloc[0]) and staff["base"].iloc[1] == "Ganit Office Pune"
    assert classify.ganit_staff(punches[punches["emp_no"] == "G1"], employees).empty


# ------------------------------------------------------------------ their labels

def test_any_ganit_office_counts_and_the_rest_is_review_remote_or_no_location():
    punches = staff_punches([
        ("G9", "2026-12-07 09:30", "In", PUNE),                         # at the other Ganit office: counts
        ("G9", "2026-12-08 09:30", "In", north_of(MUMBAI, 800)),        # 300 m beyond the 500 m radius
        ("G9", "2026-12-09 09:30", "In", FAR_AWAY),
        ("G9", "2026-12-10 09:30", "In", None),
        ("G9", "2026-12-11 09:30", "In", MUMBAI),
    ])
    out = classify.label_staff_punches(punches, GANIT, Settings())
    assert out["label"].tolist() == [GANIT_OFFICE, REVIEW, REMOTE, NO_LOCATION, GANIT_OFFICE]
    assert [None if pd.isna(v) else v for v in out["ganit_office"]] == ["GANIT-PUN", None, None, None, "GANIT-MUM"]
    assert out["nearest_office"].tolist()[:3] == ["GANIT-PUN", "GANIT-MUM", "GANIT-PUN"]   # FAR_AWAY: nearer Pune
    assert out["distance_m"].iloc[1] == pytest.approx(800, abs=0.5)
    assert np.isnan(out["distance_m"].iloc[3])


def test_with_no_usable_ganit_office_nothing_can_be_judged():
    punches = staff_punches([("G9", "2026-12-07 09:30", "In", MUMBAI), ("G9", "2026-12-08 09:30", "In", None)])
    out = classify.label_staff_punches(punches, GANIT.iloc[0:0], Settings())
    assert out["label"].tolist() == [SITE_UNKNOWN, SITE_UNKNOWN]
    assert out["nearest_office"].isna().all()


def test_an_office_with_its_own_radius_is_used():
    wide = GANIT.assign(radius_m=[1000.0, None])
    punches = staff_punches([("G9", "2026-12-08 09:30", "In", north_of(MUMBAI, 800))])
    assert classify.label_staff_punches(punches, wide, Settings())["label"].tolist() == [GANIT_OFFICE]


# ------------------------------------------------------------------ their days

def day_of(rows, settings=Settings()):
    labelled = classify.label_staff_punches(staff_punches(rows), GANIT, settings)
    return classify.daily_status(labelled, settings, office=GANIT_OFFICE).iloc[0]


def test_a_later_clock_in_at_a_ganit_office_makes_the_day_review():
    day = day_of([("G9", "2026-12-07 09:30", "In", FAR_AWAY), ("G9", "2026-12-07 14:00", "In", PUNE)])
    assert day["status"] == REVIEW and day["client_office_at"] == "14:00"
    assert day["client"] is None


def test_with_the_any_rule_one_clock_in_at_a_ganit_office_is_enough():
    day = day_of([("G9", "2026-12-07 09:30", "In", FAR_AWAY), ("G9", "2026-12-07 14:00", "In", PUNE)],
                 Settings(day_rule="any"))
    assert day["status"] == GANIT_OFFICE and day["decided_by"] == "Any punch at a Ganit office"


def test_a_clock_out_after_midnight_closes_the_day_before():
    day = day_of([("G9", "2026-12-07 09:30", "In", MUMBAI), ("G9", "2026-12-08 00:20", "Out", FAR_AWAY)])
    assert (day["work_date"], day["status"], day["last_out"]) == (pd.Timestamp("2026-12-07"), GANIT_OFFICE, "00:20")


def test_their_present_and_away_labels():
    assert classify.judged(Settings(), "ganit") == ({GANIT_OFFICE}, {REMOTE, REVIEW})
    assert classify.judged(Settings()) == ({CLIENT_OFFICE}, {REMOTE, REVIEW, GANIT_OFFICE})


def test_their_summary_is_blank_when_no_ganit_office_is_usable():
    staff = pd.DataFrame({"emp_no": ["G9"], "name": ["Ravi"], "base": ["Ganit Office Pune"]})
    labelled = classify.label_staff_punches(staff_punches([("G9", "2026-12-07 09:30", "In", PUNE),
                                                           ("G9", "2026-12-08 09:30", "In", FAR_AWAY)]),
                                            GANIT, Settings())
    daily = classify.daily_status(labelled, Settings(), office=GANIT_OFFICE)
    row = classify.summarise_staff(daily, staff, GANIT).iloc[0]
    assert (row["days"], row["ganit_days"], row["remote_days"], row["pct_client"]) == (2, 1, 1, 0.5)
    assert row["hrms_location"] == "Ganit Office Pune"
    assert pd.isna(classify.summarise_staff(daily, staff, GANIT.iloc[0:0]).iloc[0]["pct_client"])


# ------------------------------------------------------------------ the whole run

@pytest.fixture
def week(tmp_path):
    """A week: Asha (client staff, Acme), Ravi and Meera (Ganit office staff, not in Details)."""
    rows = []
    for day in (7, 8, 9, 10, 11):
        stamp = f"{day:02d}-Dec-2026"
        rows += [punch("G1", f"{stamp} 09:30:00", "In", CLIENT, name="Asha"),
                 punch("G1", f"{stamp} 18:00:00", "Out", CLIENT, name="Asha")]
        rows += [punch("G9", f"{stamp} 10:00:00", "In", MUMBAI if day < 10 else FAR_AWAY, name="Ravi")]
    rows += [punch("G7", "09-Dec-2026 10:00:00", "In", PUNE, name="Meera")]
    rows[-1]["Location"] = "Ganit Office Pune"
    clockins = write_export(export_frame(rows), tmp_path / "clockins.xlsx", ("07-Dec-2026", "11-Dec-2026"))
    details = write_xlsx(details_frame([("G1", "Asha", "Pune", "Acme")]), tmp_path / "details.xlsx")

    def master(ganit_status="verified"):
        return write_masters(tmp_path / f"master-{ganit_status}", client_sites=[site("ACME-01", "Acme", CLIENT)],
                             ganit_sites=[site("GANIT-MUM", "Ganit", MUMBAI, ganit_status),
                                          site("GANIT-PUN", "Ganit", PUNE, ganit_status)])
    return clockins, details, master


def test_the_dashboard_has_both_groups_and_the_ganit_staff_days(week):
    clockins, details, master = week
    result = pipeline.run(clockins, details, master(), Settings())
    people = {p["number"]: p for p in server.attendance(result, Settings())}
    assert [(p["group"], p["client"], p["base"]) for p in people.values()] == [
        ("client", "Acme", "Ganit Office Bengaluru"), ("ganit", "", "Ganit Office Pune"),
        ("ganit", "", "Ganit Office Bengaluru")]                          # Meera before Ravi: by name
    counts = {n: (p["checked"], p["days"], p["inside"], p["outside"], p["unchecked"]) for n, p in people.items()}
    assert counts == {"G1": (True, 5, 5, 0, 0), "G7": (True, 1, 1, 0, 0), "G9": (True, 5, 3, 2, 0)}
    first = people["G9"]["day_list"][0]
    assert (first["state"], first["office"], first["ganit_office"], first["distance_m"]) == (
        "in", "GANIT-MUM", "GANIT-MUM", 0)                             # an office with no name goes by its id
    far = people["G9"]["day_list"][-1]
    assert (far["state"], far["ganit_office"]) == ("out", None) and far["distance_m"] > 10_000


def test_unconfirmed_ganit_offices_are_used_only_in_a_preview(week):
    clockins, details, master = week
    folder = master("candidate")
    result = pipeline.run(clockins, details, folder, Settings())
    staff = [p for p in server.attendance(result, Settings()) if p["group"] == "ganit"]
    assert all(not p["checked"] and p["unchecked"] == p["days"] and p["inside"] == 0 for p in staff)
    preview = pipeline.run(clockins, details, folder, Settings(), include_candidates=True)
    staff = {p["number"]: p for p in server.attendance(preview, Settings()) if p["group"] == "ganit"}
    assert (staff["G9"]["checked"], staff["G9"]["inside"], staff["G9"]["outside"]) == (True, 3, 2)


def test_adding_the_ganit_staff_changes_nothing_for_the_client_staff(week, tmp_path):
    clockins, details, master = week
    folder = master()
    everyone = pipeline.run(clockins, details, folder, Settings())
    only_client = export_frame([punch("G1", f"{d:02d}-Dec-2026 {t}", s, CLIENT, name="Asha")
                                for d in (7, 8, 9, 10, 11) for t, s in (("09:30:00", "In"), ("18:00:00", "Out"))])
    alone = pipeline.run(write_export(only_client, tmp_path / "alone.xlsx", ("07-Dec-2026", "11-Dec-2026")),
                         details, folder, Settings())
    assert everyone.day_counts == alone.day_counts and everyone.punch_counts == alone.punch_counts
    pd.testing.assert_frame_equal(everyone.summary, alone.summary)
    pd.testing.assert_frame_equal(everyone.daily, alone.daily)
    assert len(everyone.staff_summary) == 2 and alone.staff_summary.empty


def test_a_client_employee_at_a_ganit_office_is_still_outside_the_client_office(week, tmp_path):
    clockins, details, master = week
    rows = export_frame([punch("G1", "07-Dec-2026 09:30:00", "In", MUMBAI, name="Asha")])
    result = pipeline.run(write_export(rows, tmp_path / "one.xlsx", ("07-Dec-2026", "07-Dec-2026")),
                          details, master(), Settings())
    asha = server.attendance(result, Settings())[0]
    assert (asha["group"], asha["inside"], asha["outside"]) == ("client", 0, 1)
    assert asha["day_list"][0]["ganit_office"] == "GANIT-MUM"


def test_someone_in_details_under_another_category_is_ganit_staff(week, tmp_path):
    clockins, _, master = week
    details = write_xlsx(details_frame([("G1", "Asha", "Pune", "Acme"), ("G9", "Ravi", "Pune", "", "Ganit Office")]),
                         tmp_path / "details-2.xlsx")
    result = pipeline.run(clockins, details, master(), Settings())
    assert {p["number"]: p["group"] for p in server.attendance(result, Settings())} == {
        "G1": "client", "G7": "ganit", "G9": "ganit"}


def test_the_report_has_everyone_client_staff_first(week):
    from openpyxl import load_workbook

    clockins, details, master = week
    buffer = stdlib_io.BytesIO()
    report.write_report(pipeline.run(clockins, details, master(), Settings()), buffer)
    book = load_workbook(stdlib_io.BytesIO(buffer.getvalue()))
    summary = [[c.value for c in row] for row in book["Summary"].iter_rows()]
    assert summary[1:] == [["Asha", "Client office", "Acme", 5, 5, 0, 0],
                           ["Ravi", "Ganit office", "Ganit Office Bengaluru", 5, 3, 2, 5],
                           ["Meera", "Ganit office", "Ganit Office Pune", 1, 1, 0, 1]]   # most outside first
    details_rows = [[c.value for c in row] for row in book["Clock-in details"].iter_rows()][1:]
    ravi = [row for row in details_rows if row[1] == "Ravi"]
    assert [row[7] for row in ravi] == ["At Ganit office"] * 3 + ["Outside Ganit office"] * 2
    assert [row[8] for row in ravi] == ["Ganit office, GANIT-MUM"] * 3 + ["Away from the Ganit offices"] * 2
    assert [row[11] for row in ravi] == ["GANIT-MUM"] * 3 + ["GANIT-PUN"] * 2   # the nearest office measured from
    assert {row[7] for row in details_rows if row[1] == "Asha"} == {"At client office"}


def test_one_name_in_both_groups_is_told_apart_in_the_report(week, tmp_path):
    clockins, _, master = week
    details = write_xlsx(details_frame([("G1", "Ravi", "Pune", "Acme")]), tmp_path / "details-3.xlsx")
    result = pipeline.run(clockins, details, master(), Settings())
    names = result.clockins["name"].tolist()
    assert "Ravi (G1)" in names and "Ravi (G9)" in names


def test_a_period_with_only_client_staff_has_no_ganit_rows(tmp_path):
    rows = export_frame([punch("G1", "07-Dec-2026 09:30:00", "In", CLIENT, name="Asha")])
    clockins = write_export(rows, tmp_path / "c.xlsx", ("07-Dec-2026", "07-Dec-2026"))
    details = write_xlsx(details_frame([("G1", "Asha", "Pune", "Acme")]), tmp_path / "d.xlsx")
    master = write_masters(tmp_path / "m", client_sites=[site("ACME-01", "Acme", CLIENT)])
    result = pipeline.run(clockins, details, master, Settings())
    assert result.staff_summary.empty and result.staff_daily.empty
    assert [p["group"] for p in server.attendance(result, Settings())] == ["client"]
    assert result.clockins["works_at"].tolist() == ["Client office"]


# ------------------------------------------------------------------ locations with no Ganit office, and the sections

def test_the_ganit_staff_settings_have_defaults_and_match_any_case_and_spacing():
    from geofence import GeofenceError
    from geofence.settings import GanitStaff, describe, settings_from_dict

    assert Settings().ganit_staff == GanitStaff(("Ganit Office Bengaluru", "Ganit Delhi NCR"), ("Ganit Office Mumbai",))
    staff = settings_from_dict({"ganit_staff": {"main_offices": ["Ganit Office Pune"], "no_office": []}}).ganit_staff
    assert staff == GanitStaff(("Ganit Office Pune",), ())
    assert staff.is_main("  ganit   OFFICE pune ") and not staff.is_main("Ganit Office Bengaluru")
    assert not staff.has_no_office("Ganit Office Mumbai")              # nobody is left unjudged
    assert not Settings().ganit_staff.has_no_office(None) and not Settings().ganit_staff.is_main(float("nan"))
    assert settings_from_dict({"ganit_staff": {"no_office": None}}).ganit_staff.no_office == ()
    assert ("ganit_staff.main_offices", "Ganit Office Bengaluru, Ganit Delhi NCR") in describe(Settings())
    for wrong in ({"no_office": "Ganit Office Mumbai"}, {"main_offices": [""]}, {"main_offices": [3]}):
        with pytest.raises(GeofenceError, match="ganit_staff"):
            settings_from_dict({"ganit_staff": wrong})
    with pytest.raises(GeofenceError, match="unknown key"):
        settings_from_dict({"ganit_staff": {"offices": []}})


def test_staff_with_no_ganit_office_are_listed_never_judged():
    punches = staff_punches([("G5", "2026-12-07 09:30", "In", MUMBAI), ("G5", "2026-12-08 09:30", "In", None),
                             ("G9", "2026-12-07 09:30", "In", MUMBAI)])
    out = classify.label_staff_punches(punches, GANIT, Settings(), unjudged={"G5"})
    assert out["label"].tolist() == [SITE_UNKNOWN, SITE_UNKNOWN, GANIT_OFFICE]   # even at an office, or with no location
    assert out["nearest_office"].iloc[:2].isna().all() and out["distance_m"].iloc[:2].isna().all()
    assert [None if pd.isna(v) else v for v in out["ganit_office"]] == [None, None, "GANIT-MUM"]
    staff = pd.DataFrame({"emp_no": ["G5", "G9", "G4"], "name": ["Kiran", "Ravi", "Uma"],
                          "base": [" ganit office MUMBAI", "Ganit Office Pune", None]})
    assert classify.no_office_staff(staff, Settings()) == {"G5"}
    daily = classify.daily_status(out, Settings(), office=GANIT_OFFICE)
    summary = classify.summarise_staff(daily, staff, GANIT, {"G5"}).set_index("emp_no")
    assert pd.isna(summary.loc["G5", "pct_client"]) and summary.loc["G9", "pct_client"] == 1.0


@pytest.fixture
def mixed(tmp_path):
    """Asha (client staff), Ravi (Ganit Office Bengaluru), Kiran (Ganit Office Mumbai: no office, but clocks in
    at one), Uma (no Location) and Devi (Ganit Office Chennai)."""
    rows = []
    for day in (7, 8, 9):
        stamp = f"{day:02d}-Dec-2026"
        rows += [punch("G1", f"{stamp} 09:30:00", "In", CLIENT, name="Asha")]
        rows += [punch("G9", f"{stamp} 10:00:00", "In", MUMBAI, name="Ravi"),
                 punch("G9", f"{stamp} 18:00:00", "Out", MUMBAI, name="Ravi")]
        kiran_in = punch("G5", f"{stamp} 10:00:00", "In", MUMBAI if day == 7 else FAR_AWAY, name="Kiran")
        kiran_out = punch("G5", f"{stamp} 17:30:00", "Out", FAR_AWAY, name="Kiran")
        kiran_in["Location"] = kiran_out["Location"] = "Ganit Office Mumbai"
        rows += [kiran_in, kiran_out]
    uma = punch("G4", "07-Dec-2026 10:00:00", "In", FAR_AWAY, name="Uma")
    uma["Location"] = None
    devi = punch("G3", "08-Dec-2026 10:00:00", "In", PUNE, name="Devi")
    devi["Location"] = "Ganit Office Chennai"
    rows += [uma, devi]
    clockins = write_export(export_frame(rows), tmp_path / "clockins.xlsx", ("07-Dec-2026", "09-Dec-2026"))
    details = write_xlsx(details_frame([("G1", "Asha", "Pune", "Acme")]), tmp_path / "details.xlsx")
    master = write_masters(tmp_path / "master", client_sites=[site("ACME-01", "Acme", CLIENT)],
                           ganit_sites=[site("GANIT-MUM", "Ganit", MUMBAI), site("GANIT-PUN", "Ganit", PUNE)])
    return clockins, details, master


def test_the_dashboard_answer_has_each_persons_section_and_no_office(mixed):
    clockins, details, master = mixed
    result = pipeline.run(clockins, details, master, Settings())
    people = {p["number"]: p for p in server.attendance(result, Settings())}
    assert {n: (p["group"], p["section"], p["no_office"]) for n, p in people.items()} == {
        "G1": ("client", "client", False), "G3": ("ganit", "ganit_other", False),
        "G5": ("ganit", "ganit_other", True), "G4": ("ganit", "ganit_other", False),
        "G9": ("ganit", "ganit_main", False)}
    counts = {n: (p["checked"], p["days"], p["inside"], p["outside"], p["unchecked"]) for n, p in people.items()}
    assert counts["G5"] == (False, 3, 0, 0, 3)                  # listed: 3 days, never at or outside an office
    assert counts["G9"] == (True, 3, 3, 0, 0) and counts["G3"] == (True, 1, 1, 0, 0) and counts["G4"] == (True, 1, 0, 1, 0)
    first = people["G5"]["day_list"][0]
    assert (first["state"], first["office"], first["distance_m"], first["ganit_office"]) == ("unchecked", None, None, None)
    assert (first["in"], first["out"], first["address"]) == ("10:00", "17:30", "1 Test Road, Pune")


def test_no_office_staff_change_nothing_for_anyone_else(mixed, tmp_path):
    clockins, details, master = mixed
    judged_all = Settings(ganit_staff=Settings().ganit_staff.__class__(no_office=()))
    usual = pipeline.run(clockins, details, master, Settings())
    every = pipeline.run(clockins, details, master, judged_all)
    pd.testing.assert_frame_equal(usual.summary, every.summary)
    pd.testing.assert_frame_equal(usual.daily, every.daily)
    assert usual.day_counts == every.day_counts and usual.punch_counts == every.punch_counts
    kiran = {p["number"]: p for p in server.attendance(every, judged_all)}["G5"]
    assert (kiran["no_office"], kiran["checked"], kiran["inside"], kiran["outside"]) == (False, True, 1, 2)
    others = lambda result, settings: [p for p in server.attendance(result, settings) if p["number"] != "G5"]  # noqa: E731
    assert others(usual, Settings()) == others(every, judged_all)


def test_the_report_lists_no_office_staff_without_judging_them(mixed):
    from openpyxl import load_workbook

    clockins, details, master = mixed
    buffer = stdlib_io.BytesIO()
    report.write_report(pipeline.run(clockins, details, master, Settings()), buffer)
    book = load_workbook(stdlib_io.BytesIO(buffer.getvalue()))
    summary = {row[0]: row for row in book["Summary"].iter_rows(values_only=True)}
    assert summary["Kiran"] == ("Kiran", "Ganit office", "Ganit Office Mumbai (no Ganit office)", 3, None, None, 0)
    assert summary["Ravi"] == ("Ravi", "Ganit office", "Ganit Office Bengaluru", 3, 3, 0, 0)
    assert summary["Uma"][2:6] == ("Ganit office", 1, 0, 1)
    sheet = book["Clock-in details"]
    head = [cell.value for cell in sheet[1]]
    rows = [dict(zip(head, (cell.value for cell in row))) for row in sheet.iter_rows(min_row=2)]
    kiran = [row for row in rows if row["Employee name"] == "Kiran"]
    assert {row["Clock-in counted as"] for row in kiran} == {"Clocked in (no Ganit office)"}
    assert {row["Clocked in at"] for row in kiran} == {"No Ganit office"} and {row["Clocked out at"] for row in kiran} == {"No Ganit office"}
    assert all(row["Distance from their office (km)"] is None and not row["Office measured from"] for row in kiran)
    assert [row["Hours, clock-in to clock-out"].total_seconds() / 3600 for row in kiran] == [7.5] * 3
    fills = {cell.fill.fgColor.rgb for row in sheet.iter_rows(min_row=2) if row[1].value == "Kiran"
             for cell in row if head[cell.column - 1] == "Clock-in counted as"}
    assert fills == {"00000000"}                                   # no colour: neither at nor outside

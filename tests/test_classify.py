from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from geofence import CLIENT_OFFICE, GANIT_OFFICE, NO_LOCATION, REMOTE, REVIEW, SITE_UNKNOWN
from geofence.classify import clockin_report, daily_status, label_punches, summarise
from geofence.settings import Settings
from helpers import FAR_AWAY, OFFICE, north_of, site, sites

SETTINGS = Settings()
NO_SITES = sites([])
ACME = sites([site("ACME-01", "Acme", OFFICE)])


def punches(rows):
    """rows: (emp, client, "YYYY-MM-DD HH:MM", In/Out, (lat, lon) or None)."""
    frame = pd.DataFrame([
        {"emp_no": emp, "name": f"Person {emp}", "client": client, "client_key": client.casefold(),
         "ts": pd.Timestamp(when), "punch": status,
         "lat": np.nan if at is None else at[0], "lon": np.nan if at is None else at[1],
         "hrms_location": "Ganit Office Mumbai"}
        for emp, client, when, status, at in rows
    ])
    frame["work_date"] = frame["ts"].dt.normalize()
    return frame


def label_at(point, client_sites=ACME, ganit_sites=NO_SITES, settings=SETTINGS):
    one = punches([("E1", "Acme", "2026-11-02 09:30", "In", point)])
    return label_punches(one, client_sites, ganit_sites, settings).iloc[0]


# ------------------------------------------------------------------ punch labels

@pytest.mark.parametrize("metres, expected", [
    (0, CLIENT_OFFICE),
    (500, CLIENT_OFFICE),   # exactly on the radius counts as inside
    (501, REVIEW),
    (1000, REVIEW),         # exactly on the edge of the review band
    (1001, REMOTE),
])
def test_distance_decides_the_label(metres, expected):
    row = label_at(north_of(OFFICE, metres))
    assert row["label"] == expected
    assert row["nearest_office"] == "ACME-01"
    assert row["distance_m"] == pytest.approx(metres, abs=0.01)


def test_client_with_no_usable_office_is_site_unknown_never_remote():
    other_client_only = sites([site("OTHER-01", "Other", OFFICE)])
    assert label_at(OFFICE, client_sites=other_client_only)["label"] == SITE_UNKNOWN
    assert label_at(None, client_sites=other_client_only)["label"] == SITE_UNKNOWN


def test_blank_coordinates_are_no_location():
    row = label_at(None)
    assert row["label"] == NO_LOCATION
    assert pd.isna(row["distance_m"])


def test_ganit_office_beats_review_and_remote_but_not_client_office():
    ganit_near = sites([site("GANIT-A", "Ganit", north_of(OFFICE, 800))], kind="ganit")
    # 700 m from the client office (review band) and 100 m from the Ganit office.
    assert label_at(north_of(OFFICE, 700), ganit_sites=ganit_near)["label"] == GANIT_OFFICE
    # 400 m from the client office and 400 m from the Ganit office: client office wins.
    both = label_at(north_of(OFFICE, 400), ganit_sites=ganit_near)
    assert both["label"] == CLIENT_OFFICE
    assert both["ganit_office"] == "GANIT-A"

    ganit_far = sites([site("GANIT-B", "Ganit", FAR_AWAY)], kind="ganit")
    assert label_at(FAR_AWAY, ganit_sites=ganit_far)["label"] == GANIT_OFFICE


def test_any_office_of_the_client_counts():
    two = sites([site("ACME-01", "Acme", OFFICE), site("ACME-02", "Acme", FAR_AWAY)])
    row = label_at(north_of(FAR_AWAY, 120), client_sites=two)
    assert (row["label"], row["nearest_office"]) == (CLIENT_OFFICE, "ACME-02")


def test_another_clients_office_does_not_count():
    two = sites([site("ACME-01", "Acme", OFFICE), site("OTHER-01", "Other", FAR_AWAY)])
    assert label_at(FAR_AWAY, client_sites=two)["label"] == REMOTE


def test_an_office_can_override_the_radius():
    wide = sites([site("ACME-01", "Acme", OFFICE, radius_m=800)])
    assert label_at(north_of(OFFICE, 700), client_sites=wide)["label"] == CLIENT_OFFICE
    assert label_at(north_of(OFFICE, 1300), client_sites=wide)["label"] == REVIEW   # band starts at 800
    assert label_at(north_of(OFFICE, 1301), client_sites=wide)["label"] == REMOTE


def test_default_radius_comes_from_settings():
    assert label_at(north_of(OFFICE, 400), settings=replace(SETTINGS, radius_m=300))["label"] == REVIEW


def test_every_punch_gets_exactly_one_label():
    many = punches([("E1", "Acme", f"2026-11-02 {9 + i}:00", "In", north_of(OFFICE, 260 * i)) for i in range(6)]
                   + [("E2", "Nowhere", "2026-11-02 09:00", "In", OFFICE)])
    out = label_punches(many, ACME, NO_SITES, SETTINGS)
    assert len(out) == len(many)
    assert out["label"].notna().all()


# -------------------------------------------------------------------- day status

HOME = FAR_AWAY


def day(rows, rule="first_in"):
    labelled = label_punches(punches(rows), ACME, NO_SITES, SETTINGS)
    daily = daily_status(labelled, replace(SETTINGS, day_rule=rule))
    assert len(daily) == 1
    return daily.iloc[0]


def test_first_in_decides_the_day():
    row = day([("E1", "Acme", "2026-11-02 09:30", "In", OFFICE),
               ("E1", "Acme", "2026-11-02 18:30", "Out", HOME)])
    assert row["status"] == CLIENT_OFFICE
    assert row["first_in"] == "09:30"
    assert not row["upgraded_to_review"]


def test_remote_first_in_with_a_later_client_office_punch_goes_to_review():
    row = day([("E1", "Acme", "2026-11-02 09:30", "In", HOME),
               ("E1", "Acme", "2026-11-02 18:30", "Out", OFFICE)])
    assert row["status"] == REVIEW
    assert row["upgraded_to_review"]
    assert "18:30" in row["note"]


def test_remote_all_day_stays_remote():
    row = day([("E1", "Acme", "2026-11-02 09:30", "In", HOME),
               ("E1", "Acme", "2026-11-02 18:30", "Out", HOME)])
    assert row["status"] == REMOTE


def test_a_client_office_punch_before_the_first_in_does_not_upgrade_the_day():
    row = day([("E1", "Acme", "2026-11-02 08:00", "Out", OFFICE),
               ("E1", "Acme", "2026-11-02 09:30", "In", HOME)])
    assert row["status"] == REMOTE


def test_any_rule_counts_a_client_office_punch_at_any_time():
    rows = [("E1", "Acme", "2026-11-02 09:30", "In", HOME),
            ("E1", "Acme", "2026-11-02 18:30", "Out", OFFICE)]
    row = day(rows, rule="any")
    assert row["status"] == CLIENT_OFFICE
    assert row["nearest_office"] == "ACME-01"
    assert row["distance_m"] == pytest.approx(0, abs=0.01)


def test_a_day_with_only_out_punches_is_flagged_and_decided_by_the_earliest():
    row = day([("E1", "Acme", "2026-11-02 12:00", "Out", OFFICE),
               ("E1", "Acme", "2026-11-02 18:30", "Out", HOME)])
    assert row["no_in_punch"]
    assert row["status"] == CLIENT_OFFICE
    assert row["first_in"] == ""


def test_one_row_per_employee_per_working_day():
    labelled = label_punches(punches([
        ("E1", "Acme", "2026-11-02 09:30", "In", OFFICE),
        ("E1", "Acme", "2026-11-03 09:30", "In", HOME),
        ("E2", "Acme", "2026-11-02 09:30", "In", HOME),
        ("E2", "Acme", "2026-11-02 13:30", "In", HOME),
    ]), ACME, NO_SITES, SETTINGS)
    daily = daily_status(labelled, SETTINGS)
    assert len(daily) == 3
    assert not daily.duplicated(["emp_no", "work_date"]).any()


# ----------------------------------------------------------------------- summary

def employees(rows):
    return pd.DataFrame([{"emp_no": emp, "name": f"Person {emp}", "client": client,
                          "client_key": client.casefold(), "city": "Pune"} for emp, client in rows])


def test_summary_counts_days_and_leaves_percent_blank_when_it_cannot_be_known():
    ganit = sites([site("GANIT-A", "Ganit", FAR_AWAY)], kind="ganit")
    labelled = label_punches(punches([
        ("E1", "Acme", "2026-11-02 09:30", "In", OFFICE),
        ("E1", "Acme", "2026-11-03 09:30", "In", FAR_AWAY),      # Ganit office
        ("E1", "Acme", "2026-11-04 09:30", "In", north_of(OFFICE, 5000)),
        ("E1", "Acme", "2026-11-05 09:30", "In", OFFICE),
        ("E3", "Nowhere", "2026-11-02 09:30", "In", OFFICE),     # client has no office
    ]), ACME, ganit, SETTINGS)
    daily = daily_status(labelled, SETTINGS)
    staff = employees([("E1", "Acme"), ("E2", "Acme"), ("E3", "Nowhere")])

    summary = summarise(daily, staff, labelled, ACME, SETTINGS).set_index("emp_no")
    assert summary.loc["E1", ["days", "client_days", "ganit_days", "remote_days"]].tolist() == [4, 2, 1, 1]
    assert summary.loc["E1", "pct_client"] == pytest.approx(0.5)
    assert summary.loc["E2", "days"] == 0 and pd.isna(summary.loc["E2", "pct_client"])      # no punches
    assert summary.loc["E3", "unknown_days"] == 1 and pd.isna(summary.loc["E3", "pct_client"])

    counted = summarise(daily, staff, labelled, ACME, replace(SETTINGS, ganit_counts_as_present=True))
    assert counted.set_index("emp_no").loc["E1", "pct_client"] == pytest.approx(0.75)


# ---------------------------------------------------------- clock-ins in the report

def people(rows):
    """rows: (emp, name, client)."""
    return pd.DataFrame([{"emp_no": emp, "name": name, "client": client, "client_key": client.casefold()}
                         for emp, name, client in rows])


def report_for(rows, staff, client_sites=ACME, ganit_sites=NO_SITES, settings=SETTINGS):
    labelled = label_punches(punches(rows).assign(address="1 Test Road"), client_sites, ganit_sites, settings)
    return clockin_report(labelled, people(staff), client_sites, settings, ganit_sites)


def hours(value) -> float:
    """A duration the report keeps as a fraction of a day, in hours."""
    return round(value * 24, 4)


def test_the_report_counts_clock_ins_not_days_and_not_clock_outs():
    counts, details = report_for([
        ("E1", "Acme", "2026-11-02 09:30", "In", OFFICE),
        ("E1", "Acme", "2026-11-02 13:00", "Out", OFFICE),
        ("E1", "Acme", "2026-11-02 14:00", "In", FAR_AWAY),      # a second clock-in the same day, outside
        ("E1", "Acme", "2026-11-02 18:00", "Out", FAR_AWAY),
        ("E1", "Acme", "2026-11-03 09:30", "In", north_of(OFFICE, 500)),
        ("E1", "Acme", "2026-11-04 09:30", "In", north_of(OFFICE, 501)),
    ], [("E1", "Asha", "Acme")])
    row = counts.iloc[0]
    assert (row["name"], row["client_office"], row["clockins"], row["inside"], row["outside"]) == ("Asha", "Acme", 4, 2, 2)
    assert (row["unplaced"], row["no_clock_out"]) == (0, 2)                 # the 3rd and the 4th were never closed
    assert len(details) == row["clockins"]                                 # one row per clock-in
    away = details[details["counted"] == "Outside client office"]
    assert list(away["in_time"]) == ["14:00", "09:30"] and list(away["date"].dt.day) == [2, 4]
    assert away["distance_km"].iloc[1] == 0.5 and away["distance_km"].iloc[0] > 50
    assert list(details["out_time"]) == ["13:00", "18:00", "", ""]


def test_hours_run_from_each_clock_in_to_its_clock_out_and_go_where_the_clock_in_was():
    counts, details = report_for([
        ("E1", "Acme", "2026-11-02 09:30", "In", OFFICE),
        ("E1", "Acme", "2026-11-02 13:00", "Out", FAR_AWAY),     # left the office: still the office's hours
        ("E1", "Acme", "2026-11-02 14:00", "In", FAR_AWAY),
        ("E1", "Acme", "2026-11-02 18:15", "Out", OFFICE),
        ("E1", "Acme", "2026-11-03 09:00", "In", OFFICE),
        ("E1", "Acme", "2026-11-03 10:00", "In", OFFICE),        # a second In before any Out: the first is open
        ("E1", "Acme", "2026-11-03 17:00", "Out", OFFICE),
        ("E1", "Acme", "2026-11-04 18:00", "Out", OFFICE),       # an Out with no clock-in before it that day
    ], [("E1", "Asha", "Acme")])
    row = counts.iloc[0]
    assert hours(row["hours_inside"]) == 3.5 + 7 and hours(row["hours_outside"]) == 4.25
    assert (row["clockins"], row["no_clock_out"]) == (4, 1)
    assert [hours(value) if value == value else None for value in details["hours"]] == [3.5, 4.25, None, 7.0, None]
    lone = details.iloc[-1]
    assert (lone["in_time"], lone["out_time"]) == ("", "18:00")
    assert lone["counted"] == "No clock-in before this clock-out"


def test_a_clock_out_after_midnight_closes_the_day_before():
    rows = [("E1", "Acme", "2026-11-02 20:00", "In", OFFICE), ("E1", "Acme", "2026-11-03 01:30", "Out", OFFICE)]
    frame = punches(rows)
    frame["work_date"] = (frame["ts"] - pd.Timedelta(hours=4)).dt.normalize()   # day_start 04:00, as the pipeline does
    labelled = label_punches(frame.assign(address="1 Test Road"), ACME, NO_SITES, SETTINGS)
    counts, details = clockin_report(labelled, people([("E1", "Asha", "Acme")]), ACME, SETTINGS)
    assert hours(counts["hours_inside"].iloc[0]) == 5.5
    assert details["out_time"].iloc[0] == "01:30 (next day)" and details["date"].iloc[0].day == 2


def test_people_are_listed_most_outside_first_and_same_names_are_told_apart():
    counts, details = report_for([
        ("E1", "Acme", "2026-11-02 09:30", "In", OFFICE),
        ("E2", "Acme", "2026-11-02 09:30", "In", FAR_AWAY),
        ("E3", "Acme", "2026-11-02 09:30", "In", FAR_AWAY),
        ("E3", "Acme", "2026-11-03 09:30", "In", FAR_AWAY),
    ], [("E1", "Asha", "Acme"), ("E2", "Ravi", "Acme"), ("E3", "ravi", "Acme"), ("E4", "Dev", "Acme")])
    assert list(counts["name"]) == ["ravi (E3)", "Ravi (E2)", "Asha", "Dev"]
    assert list(counts["outside"]) == [2, 1, 0, 0]
    assert list(details["name"]) == ["Asha", "Ravi (E2)", "ravi (E3)", "ravi (E3)"]
    assert counts.set_index("name").loc["Dev", ["clockins", "hours_inside"]].tolist() == [0, 0]


def test_a_client_without_an_office_and_a_clock_in_without_a_location_are_not_counted():
    counts, details = report_for([
        ("E1", "Kite", "2026-11-02 09:30", "In", FAR_AWAY),      # Kite has no office to measure from
        ("E2", "Acme", "2026-11-02 09:30", "In", None),          # no location
        ("E2", "Acme", "2026-11-03 09:30", "In", OFFICE),
    ], [("E1", "Chitra", "Kite"), ("E2", "Bala", "Acme")])
    by_name = counts.set_index("name")
    assert by_name.loc["Chitra", "client_office"] == "Kite (no confirmed office)"
    assert by_name.loc["Chitra", "clockins"] == 1
    assert by_name.loc["Chitra", ["inside", "outside", "hours_inside", "hours_outside"]].isna().all()
    assert by_name.loc["Bala", ["clockins", "inside", "outside", "unplaced"]].tolist() == [2, 1, 0, 1]
    assert list(details["counted"]) == ["No location", "At client office", "Not checked: no confirmed office"]
    assert list(details["in_where"]) == ["No location in the export", "Client office, ACME-01",
                                         "Client has no confirmed office"]


def test_a_ganit_office_clock_in_is_outside_unless_the_setting_counts_it():
    ganit = sites([site("GANIT-A", "Ganit", FAR_AWAY)], kind="ganit")
    rows = [("E1", "Acme", "2026-11-02 09:30", "In", FAR_AWAY)]
    counts, details = report_for(rows, [("E1", "Asha", "Acme")], ganit_sites=ganit)
    assert (counts["inside"].iloc[0], counts["outside"].iloc[0]) == (0, 1)
    assert details["in_where"].iloc[0] == "Ganit office, GANIT-A"

    lenient = replace(SETTINGS, ganit_counts_as_present=True)
    counts, details = report_for(rows, [("E1", "Asha", "Acme")], ganit_sites=ganit, settings=lenient)
    assert (counts["inside"].iloc[0], counts["outside"].iloc[0]) == (1, 0)
    assert details["counted"].iloc[0] == "At client office"

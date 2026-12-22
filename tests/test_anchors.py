import numpy as np
import pandas as pd
import pytest

from geofence.anchors import discover_offices, proposed_updates, site_health
from geofence.geo import haversine_m
from geofence.settings import Settings
from helpers import FAR_AWAY, OFFICE, north_of, site, sites

SETTINGS = Settings()
NO_SITES = sites([])
VERIFIED = ("verified",)


def staff(rows):
    return pd.DataFrame([{"emp_no": emp, "name": emp, "client": client, "client_key": client.casefold()}
                         for emp, client in rows])


def punches(rows):
    """rows: (emp, "YYYY-MM-DD HH:MM", In/Out, (lat, lon))."""
    frame = pd.DataFrame([
        {"emp_no": emp, "ts": pd.Timestamp(when), "punch": status, "lat": at[0], "lon": at[1],
         "address": "Tower A, Business Park"}
        for emp, when, status, at in rows
    ])
    frame["work_date"] = frame["ts"].dt.normalize()
    return frame


def scatter(centre, count, spread_m=20, seed=0):
    """Points within a few metres of `centre`, the same every run."""
    rng = np.random.default_rng(seed)
    return [north_of((centre[0], centre[1] + east / 105_000), north)
            for north, east in rng.uniform(-spread_m, spread_m, size=(count, 2))]


def mornings(emp, points, skip=0):
    """One weekday-morning In punch per point on consecutive weekdays of November 2026, after `skip` of them."""
    days = [d for d in pd.date_range("2026-11-02", "2026-11-30") if d.day_of_week < 5]
    return [(emp, f"{days[skip + i]:%Y-%m-%d} 09:{10 + i % 40:02d}", "In", p) for i, p in enumerate(points)]


def health_for(rows, employees, client_sites, ganit_sites=NO_SITES):
    return site_health(punches(rows), employees, client_sites, ganit_sites, SETTINGS, VERIFIED).set_index("site_id")


# ------------------------------------------------------------------ calibration

def test_an_anchor_in_the_right_place_is_reported_stable():
    acme = sites([site("ACME-01", "Acme", OFFICE)])
    rows = mornings("E1", scatter(OFFICE, 6, seed=1)) + mornings("E2", scatter(OFFICE, 6, seed=2))
    health = health_for(rows, staff([("E1", "Acme"), ("E2", "Acme")]), acme)
    row = health.loc["ACME-01"]
    assert row["punches_inside"] == 12 and row["employees_inside"] == 2
    assert row["shift_m"] < 50
    assert proposed_updates(health.reset_index(), SETTINGS).empty


def test_an_anchor_that_is_off_gets_a_proposed_update_near_the_real_spot():
    real = north_of(OFFICE, 120)   # the anchor in the table is 120 m south of where people punch
    acme = sites([site("ACME-01", "Acme", OFFICE)])
    rows = mornings("E1", scatter(real, 8, seed=1)) + mornings("E2", scatter(real, 8, seed=2))
    health = health_for(rows, staff([("E1", "Acme"), ("E2", "Acme")]), acme)

    proposed = proposed_updates(health.reset_index(), SETTINGS)
    assert proposed["site_id"].tolist() == ["ACME-01"]
    row = proposed.iloc[0]
    assert row["shift_m"] == pytest.approx(120, abs=20)
    assert haversine_m(row["proposed_lat"], row["proposed_lon"], *real) < 20
    assert row["decision"] == ""   # a person decides; nothing is applied


def test_one_bad_fix_does_not_move_the_median():
    acme = sites([site("ACME-01", "Acme", OFFICE)])
    good = scatter(OFFICE, 14, spread_m=10, seed=3)
    rows = mornings("E1", good[:7]) + mornings("E2", good[7:] + [north_of(OFFICE, 290)])
    row = health_for(rows, staff([("E1", "Acme"), ("E2", "Acme")]), acme).loc["ACME-01"]
    assert row["calib_punches"] == 15
    assert row["shift_m"] < 15


@pytest.mark.parametrize("employees, per_employee, client_headcount, checked", [
    (2, 5, 2, True),     # 10 punches from 2 employees
    (2, 4, 2, False),    # 8 punches: too few
    (1, 12, 2, False),   # enough punches, but one employee of a two-person client
    (1, 15, 1, True),    # the client's only employee needs 15
    (1, 14, 1, False),
])
def test_calibration_needs_enough_punches_and_people(employees, per_employee, client_headcount, checked):
    acme = sites([site("ACME-01", "Acme", OFFICE)])
    rows = []
    for i in range(employees):
        rows += mornings(f"E{i + 1}", scatter(OFFICE, per_employee, seed=i))
    people = staff([(f"E{i + 1}", "Acme") for i in range(client_headcount)])
    row = health_for(rows, people, acme).loc["ACME-01"]
    assert pd.notna(row["shift_m"]) == checked
    assert ("Not enough punches" in row["calibration"]) == (not checked)


def test_site_health_separates_own_staff_from_other_staff_and_skips_retired_offices():
    table = sites([site("ACME-01", "Acme", OFFICE), site("ACME-OLD", "Acme", FAR_AWAY, "retired"),
                   site("ACME-TBD", "Acme", None, "candidate")])
    rows = mornings("E1", scatter(OFFICE, 5)) + mornings("X9", scatter(OFFICE, 3, seed=9)) \
        + [("E1", "2026-11-27 09:00", "In", north_of(OFFICE, 700))]
    health = health_for(rows, staff([("E1", "Acme")]), table)
    assert "ACME-OLD" not in health.index
    assert health.loc["ACME-01", ["punches_inside", "other_staff_punches", "review_band_punches"]].tolist() == [5, 3, 1]
    assert health.loc["ACME-01", "used_for_labels"] == "yes"
    assert health.loc["ACME-TBD", "used_for_labels"] == "no"
    assert "No coordinates yet" in health.loc["ACME-TBD", "calibration"]


def test_a_ganit_office_is_measured_against_everyone():
    ganit = sites([site("GANIT-A", "Ganit", OFFICE)], kind="ganit")
    rows = mornings("E1", scatter(OFFICE, 5)) + mornings("X9", scatter(OFFICE, 6, seed=9))
    row = health_for(rows, staff([("E1", "Acme")]), NO_SITES, ganit).loc["GANIT-A"]
    assert row["punches_inside"] == 11 and row["employees_inside"] == 2


# -------------------------------------------------------------------- discovery

def deployed(rows, employees):
    frame = punches(rows)
    return frame.merge(employees[["emp_no", "client", "client_key"]], on="emp_no")


def test_discovery_ranks_the_shared_cluster_first_and_flags_a_single_employee_cluster():
    people = staff([("E1", "Acme"), ("E2", "Acme")])
    home = north_of(OFFICE, 9000)
    rows = (mornings("E1", scatter(OFFICE, 5, seed=1)) + mornings("E2", scatter(OFFICE, 5, seed=2))
            + mornings("E1", scatter(home, 9, seed=3), skip=7))
    found = discover_offices(deployed(rows, people), people, NO_SITES, NO_SITES, SETTINGS)

    assert found["rank"].tolist() == [1, 2]
    office, house = found.iloc[0], found.iloc[1]
    assert (office["employees"], office["punches"]) == (2, 10)
    assert haversine_m(office["lat"], office["lon"], *OFFICE) < 30
    assert office["note"] == "Not in client_sites."
    assert house["employees"] == 1 and "probably a home" in house["note"]


def test_discovery_says_when_a_cluster_is_already_a_known_office():
    people = staff([("E1", "Acme"), ("E2", "Acme")])
    known = sites([site("ACME-01", "Acme", north_of(OFFICE, 40), "candidate")])
    rows = mornings("E1", scatter(OFFICE, 5, seed=1)) + mornings("E2", scatter(OFFICE, 5, seed=2))
    found = discover_offices(deployed(rows, people), people, known, NO_SITES, SETTINGS)
    assert found.iloc[0]["nearest_office"] == "ACME-01"
    assert "Matches ACME-01 (candidate)" in found.iloc[0]["note"]


def test_discovery_points_out_a_cluster_inside_another_clients_office():
    people = staff([("E1", "Acme"), ("K1", "Kite")])
    known = sites([site("ACME-01", "Acme", OFFICE)])
    rows = mornings("K1", scatter(north_of(OFFICE, 150), 6, seed=4))
    found = discover_offices(deployed(rows, people), people, known, NO_SITES, SETTINGS)
    assert found["client"].tolist() == ["Kite"]
    assert "inside ACME-01 (Acme)" in found.iloc[0]["note"]


def test_discovery_drops_ganit_offices_and_ignores_afternoons_weekends_and_out_punches():
    people = staff([("E1", "Acme"), ("E2", "Acme")])
    ganit = sites([site("GANIT-A", "Ganit", FAR_AWAY, "candidate")], kind="ganit")
    at_ganit = mornings("E1", scatter(FAR_AWAY, 6, seed=1)) + mornings("E2", scatter(FAR_AWAY, 6, seed=2))
    noise = ([("E1", f"2026-11-{d:02d} 15:00", "In", OFFICE) for d in range(2, 7)]        # afternoons
             + [("E1", f"2026-11-{d:02d} 09:00", "Out", OFFICE) for d in range(9, 14)]    # Out punches
             + [("E2", f"2026-11-{d:02d} 09:00", "In", OFFICE) for d in (7, 8, 14, 15, 21, 22)])  # weekends
    found = discover_offices(deployed(at_ganit + noise, people), people, NO_SITES, ganit, SETTINGS)
    assert found.empty

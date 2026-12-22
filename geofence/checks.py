"""Exception checks: everything a person should look at before trusting the month."""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import CLIENT_OFFICE, NO_LOCATION, REVIEW, SITE_UNKNOWN
from .geo import haversine_m
from .settings import Settings

EXCEPTION_COLUMNS = ["type", "emp_no", "name", "client", "date", "detail"]

NO_OFFICE = "Client has no usable office"
MISSING_FROM_DETAILS = "Possibly missing from Details"
OTHER_CLIENT = "Punches at another client's office"
NO_PUNCHES = "No punches"
REVIEW_DAY = "Day sent to Review"
REVIEW_PUNCH = "Punch in Review band"
NO_IN_PUNCH = "No In punch"
WITHOUT_LOCATION = "Punches without location"
DUPLICATE_IN_DETAILS = "Listed twice in Details"

# Most consequential first.
TYPE_ORDER = [NO_OFFICE, MISSING_FROM_DETAILS, OTHER_CLIENT, NO_PUNCHES, DUPLICATE_IN_DETAILS,
              REVIEW_DAY, REVIEW_PUNCH, NO_IN_PUNCH, WITHOUT_LOCATION]


def _count(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _inside_by_client(punches: pd.DataFrame, client_sites: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Long table of (punch row, client_key, site_id) for every punch inside a usable client office."""
    located = punches.dropna(subset=["lat", "lon"])
    if located.empty or client_sites.empty:
        return pd.DataFrame(columns=["row", "client_key", "site_id"])
    dist = np.round(haversine_m(
        located["lat"].to_numpy(dtype=float)[:, None], located["lon"].to_numpy(dtype=float)[:, None],
        client_sites["lat"].to_numpy(dtype=float)[None, :], client_sites["lon"].to_numpy(dtype=float)[None, :],
    ), 3)
    radius = client_sites["radius_m"].fillna(settings.radius_m).to_numpy(dtype=float)
    p, s = np.nonzero(dist <= radius[None, :])
    return pd.DataFrame({
        "row": located.index.to_numpy()[p],
        "client_key": client_sites["client_key"].to_numpy()[s],
        "site_id": client_sites["site_id"].to_numpy()[s],
    })


def _office_visits(hits: pd.DataFrame, punches: pd.DataFrame, min_punches: int) -> pd.DataFrame:
    """Per employee and client: punches and days inside that client's offices, at or above the threshold."""
    if hits.empty:
        return pd.DataFrame(columns=["emp_no", "client_key", "punches", "days", "sites"])
    hits = hits.join(punches[["emp_no", "work_date"]], on="row")
    grouped = hits.groupby(["emp_no", "client_key"]).agg(
        punches=("row", "nunique"),
        days=("work_date", "nunique"),
        sites=("site_id", lambda s: ", ".join(sorted(set(s)))),
    ).reset_index()
    return grouped[grouped["punches"] >= min_punches]


def build_exceptions(labelled: pd.DataFrame, daily: pd.DataFrame, all_punches: pd.DataFrame,
                     employees: pd.DataFrame, client_sites: pd.DataFrame, settings: Settings,
                     details_duplicates: list[dict]) -> pd.DataFrame:
    """
    labelled:     client-deployed punches with labels.
    all_punches:  every employee's punches for the month.
    client_sites: the offices used for labelling.
    """
    rows: list[dict] = []
    month_end = all_punches["work_date"].max()
    client_name = dict(zip(client_sites["client_key"], client_sites["client"]))
    client_name.update(zip(employees["client_key"], employees["client"]))

    def add(kind: str, detail: str, emp_no="", name="", client="", date=pd.NaT) -> None:
        rows.append({"type": kind, "emp_no": emp_no, "name": name, "client": client, "date": date, "detail": detail})

    # Clients that cannot be labelled at all.
    with_office = set(client_sites["client_key"])
    for key, staff in employees[~employees["client_key"].isin(with_office)].groupby("client_key", sort=False):
        punches = int((labelled["client_key"] == key).sum())
        add(NO_OFFICE, client=staff["client"].iloc[0],
            detail=(f"{_count(len(staff), 'employee', 'employees')} ({', '.join(staff['emp_no'])}), "
                    f"{_count(punches, 'punch', 'punches')} labelled {SITE_UNKNOWN}. "
                    "Add an office for this client to client_sites.xlsx and mark it verified."))

    # Who is inside which client's offices.
    hits = _inside_by_client(all_punches, client_sites, settings)
    listed = employees.set_index("emp_no")
    threshold = settings.exceptions.unlisted_min_punches

    unlisted_hits = hits[~hits["row"].map(all_punches["emp_no"]).isin(listed.index)]
    names = all_punches.drop_duplicates("emp_no").set_index("emp_no")["emp_name"]
    for v in _office_visits(unlisted_hits, all_punches, threshold).itertuples(index=False):
        add(MISSING_FROM_DETAILS, emp_no=v.emp_no, name=names.get(v.emp_no, ""), client=client_name[v.client_key],
            detail=(f"{_count(v.punches, 'punch', 'punches')} on {_count(v.days, 'day', 'days')} inside "
                    f"{v.sites}, but not in Details."))

    # Listed employees inside another client's office while not inside one of their own.
    own_client = hits["row"].map(all_punches["emp_no"]).map(listed["client_key"])
    at_own = set(labelled.loc[labelled["label"] == CLIENT_OFFICE, "source_row"])
    elsewhere = hits[own_client.notna() & (own_client != hits["client_key"]) & ~hits["row"].isin(at_own)]
    for v in _office_visits(elsewhere, all_punches, threshold).itertuples(index=False):
        add(OTHER_CLIENT, emp_no=v.emp_no, name=listed.at[v.emp_no, "name"], client=listed.at[v.emp_no, "client"],
            detail=(f"{_count(v.punches, 'punch', 'punches')} on {_count(v.days, 'day', 'days')} inside "
                    f"{v.sites} ({client_name[v.client_key]}), but listed under {listed.at[v.emp_no, 'client']}."))

    # Listed employees who never punched.
    silent = employees[~employees["emp_no"].isin(set(all_punches["emp_no"]))]
    for e in silent.itertuples(index=False):
        joined = ""
        if pd.notna(e.doj):
            late = " (after the last punch in this export)" if pd.Timestamp(e.doj) > month_end else ""
            joined = f" Joined {e.doj:%d-%b-%Y}{late}."
        add(NO_PUNCHES, emp_no=e.emp_no, name=e.name, client=e.client,
            detail=f"No remote clock-ins in this export.{joined}")

    for d in details_duplicates:
        add(DUPLICATE_IN_DETAILS, emp_no=d["emp_no"], name=d["name"], client=d["client"],
            detail=f"A second Details row for this employee (client {d['client']}) was ignored; the first row was used.")

    for d in daily[daily["upgraded_to_review"]].itertuples(index=False):
        add(REVIEW_DAY, emp_no=d.emp_no, name=d.name, client=d.client, date=d.work_date, detail=d.note)

    for p in labelled[labelled["label"] == REVIEW].itertuples(index=False):
        add(REVIEW_PUNCH, emp_no=p.emp_no, name=p.name, client=p.client, date=p.work_date,
            detail=(f"{p.punch} at {p.ts:%H:%M}, {p.distance_m:,.0f} m from {p.nearest_office}. "
                    f"Location {p.lat:.5f}, {p.lon:.5f}."))

    for d in daily[daily["no_in_punch"]].itertuples(index=False):
        add(NO_IN_PUNCH, emp_no=d.emp_no, name=d.name, client=d.client, date=d.work_date,
            detail=f"{_count(d.punches, 'punch', 'punches')} that day, none of them In. The earliest punch decided the day: {d.status}.")

    # Site unknown punches have no label to lose, so only count blanks that cost a label.
    no_location = labelled[labelled["label"] == NO_LOCATION]
    totals = labelled.groupby("emp_no").size()
    for emp_no, group in no_location.groupby("emp_no"):
        first = group.iloc[0]
        add(WITHOUT_LOCATION, emp_no=emp_no, name=first["name"], client=first["client"],
            detail=f"{len(group)} of {_count(int(totals[emp_no]), 'punch', 'punches')} have no latitude/longitude.")

    out = pd.DataFrame(rows, columns=EXCEPTION_COLUMNS)
    out["_order"] = out["type"].map({t: i for i, t in enumerate(TYPE_ORDER)})
    out = out.sort_values(["_order", "client", "emp_no", "date"], kind="stable").drop(columns="_order")
    return out.reset_index(drop=True)

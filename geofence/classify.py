"""Label each punch, decide one status per employee per working day, and count clock-ins for the report."""

from __future__ import annotations

from itertools import groupby

import numpy as np
import pandas as pd

from . import CLIENT_OFFICE, GANIT_OFFICE, LABELS, NO_LOCATION, REMOTE, REVIEW, SITE_UNKNOWN
from . import leave
from .geo import best_site
from .settings import Settings


def _radii(sites: pd.DataFrame, settings: Settings) -> np.ndarray:
    """Per-office radius, falling back to the default where the column is blank."""
    return sites["radius_m"].fillna(settings.radius_m).to_numpy(dtype=float)


def label_punches(punches: pd.DataFrame, client_sites: pd.DataFrame, ganit_sites: pd.DataFrame,
                  settings: Settings) -> pd.DataFrame:
    """Give every punch exactly one label.

    punches: client-deployed punches with client_key, lat, lon.
    client_sites / ganit_sites: only the offices allowed for labelling.

    Adds label, nearest_office and distance_m (the client office the punch was
    judged against) and ganit_office (set when the punch is inside a Ganit
    office, whatever the label).

    Precedence: Client office, then Ganit office, then Review, then Remote.
    A client with no usable office gives Site unknown, never Remote.
    """
    out = punches.reset_index(drop=True).copy()
    n = len(out)
    lat = out["lat"].to_numpy(dtype=float)
    lon = out["lon"].to_numpy(dtype=float)
    located = ~np.isnan(lat) & ~np.isnan(lon)

    label = np.full(n, SITE_UNKNOWN, dtype=object)
    office = np.full(n, None, dtype=object)
    distance = np.full(n, np.nan)
    ganit_office = np.full(n, None, dtype=object)

    if len(ganit_sites) and located.any():
        rows = np.flatnonzero(located)
        index, _, excess = best_site(lat[rows], lon[rows], ganit_sites["lat"], ganit_sites["lon"],
                                     _radii(ganit_sites, settings))
        inside = excess <= 0
        ganit_office[rows[inside]] = ganit_sites["site_id"].to_numpy()[index[inside]]
    at_ganit = np.array([g is not None for g in ganit_office], dtype=bool)

    client_keys = out["client_key"].to_numpy()
    for key in pd.unique(client_keys):
        sites = client_sites[client_sites["client_key"] == key]
        if sites.empty:
            continue  # stays Site unknown, with or without a location
        mine = client_keys == key
        label[mine & ~located] = NO_LOCATION
        rows = np.flatnonzero(mine & located)
        if not len(rows):
            continue
        index, dist, excess = best_site(lat[rows], lon[rows], sites["lat"], sites["lon"], _radii(sites, settings))
        office[rows] = sites["site_id"].to_numpy()[index]
        distance[rows] = dist
        label[rows] = np.where(
            excess <= 0, CLIENT_OFFICE,
            np.where(at_ganit[rows], GANIT_OFFICE,
                     np.where(excess <= settings.review_band_m, REVIEW, REMOTE)),
        )

    out["label"] = label
    out["nearest_office"] = office
    out["distance_m"] = distance
    out["ganit_office"] = ganit_office
    return out


STAFF_COLUMNS = ["emp_no", "name", "base"]
CLIENT_GROUP, GANIT_GROUP = "client", "ganit"          # who a person is judged as: client staff or Ganit office staff
WORKS_AT = {CLIENT_GROUP: "Client office", GANIT_GROUP: "Ganit office"}


def _most_common(values: pd.Series) -> str | None:
    found = values.dropna().astype(str).str.strip()
    found = found[found != ""]
    return found.mode().iloc[0] if len(found) else None


def ganit_staff(punches: pd.DataFrame, employees: pd.DataFrame) -> pd.DataFrame:
    """The Ganit office staff: everyone with punches in the export who is not a client-deployed employee.

    name is the export's Employee Name (the number when it has none) and base the export's Location
    (e.g. "Ganit Office Mumbai"), each the most common one when the export has several.
    """
    others = punches[~punches["emp_no"].isin(set(employees["emp_no"]))]
    if others.empty:
        return pd.DataFrame(columns=STAFF_COLUMNS)
    grouped = others.groupby("emp_no", sort=False)
    staff = pd.DataFrame({
        "name": grouped["emp_name"].agg(_most_common),
        "base": grouped["hrms_location"].agg(_most_common),
    }).reset_index()
    staff["name"] = staff["name"].fillna(staff["emp_no"])
    return staff[STAFF_COLUMNS].sort_values("name", key=lambda s: s.str.casefold(), kind="stable").reset_index(drop=True)


def no_office_staff(staff: pd.DataFrame, settings: Settings) -> set[str]:
    """The Ganit office staff whose Location has no Ganit office (settings ganit_staff.no_office): their
    clock-ins and clock-outs are listed, never judged."""
    if staff.empty:
        return set()
    return set(staff.loc[staff["base"].map(settings.ganit_staff.has_no_office).astype(bool), "emp_no"])


def label_staff_punches(punches: pd.DataFrame, ganit_sites: pd.DataFrame, settings: Settings,
                        unjudged: set[str] | frozenset[str] = frozenset()) -> pd.DataFrame:
    """Give every punch of the Ganit office staff exactly one label, judged against the Ganit offices.

    Being inside any Ganit office counts: Ganit office. Up to review_band_m beyond the nearest office's edge:
    Review. Further: Remote. With no usable Ganit office every punch is Site unknown; a punch with no
    location is No location. nearest_office and distance_m are the Ganit office judged against;
    ganit_office is set when the punch is inside one.

    unjudged: employee numbers of staff with no Ganit office (no_office_staff). Every punch of theirs is
    Site unknown, with no office and no distance: it is listed, not judged.
    """
    out = punches.reset_index(drop=True).copy()
    n = len(out)
    lat = out["lat"].to_numpy(dtype=float)
    lon = out["lon"].to_numpy(dtype=float)
    judge = ~out["emp_no"].isin(set(unjudged)).to_numpy(dtype=bool) if n else np.zeros(0, dtype=bool)
    located = ~np.isnan(lat) & ~np.isnan(lon)

    label = np.full(n, SITE_UNKNOWN, dtype=object)
    office = np.full(n, None, dtype=object)
    distance = np.full(n, np.nan)
    ganit_office = np.full(n, None, dtype=object)
    if len(ganit_sites):
        label[~located & judge] = NO_LOCATION
        rows = np.flatnonzero(located & judge)
        if len(rows):
            index, dist, excess = best_site(lat[rows], lon[rows], ganit_sites["lat"], ganit_sites["lon"],
                                            _radii(ganit_sites, settings))
            ids = ganit_sites["site_id"].to_numpy()[index]
            inside = excess <= 0
            office[rows] = ids
            distance[rows] = dist
            ganit_office[rows[inside]] = ids[inside]
            label[rows] = np.where(inside, GANIT_OFFICE, np.where(excess <= settings.review_band_m, REVIEW, REMOTE))

    out["label"] = label
    out["nearest_office"] = office
    out["distance_m"] = distance
    out["ganit_office"] = ganit_office
    return out


DAILY_COLUMNS = [
    "emp_no", "name", "client", "work_date", "weekday", "first_in", "last_out", "status", "nearest_office",
    "distance_m", "ganit_office", "punches", "decided_by", "note", "no_in_punch", "upgraded_to_review",
    "time", "address", "client_office_at",
]


def _hhmm(ts: pd.Timestamp) -> str:
    return ts.strftime("%H:%M")


def daily_status(punches: pd.DataFrame, settings: Settings, office: str = CLIENT_OFFICE) -> pd.DataFrame:
    """One status per employee per working day.

    office: the label that means "at their office": Client office for client staff, Ganit office for the
            Ganit office staff (whose punches carry no client).
    first_in: the earliest In punch decides. If it is not at their office
              but a later punch that day is, the day becomes Review.
    any:      the day is at their office if any punch that day is.
    A day with no In punch is decided by its earliest punch and flagged.
    """
    where = "client office" if office == CLIENT_OFFICE else "a Ganit office"
    # Plain records, in order, instead of a small table per day: a month has hundreds of days.
    ordered = punches.sort_values(["emp_no", "work_date", "ts"], kind="stable").to_dict("records")
    rows = []
    for (emp_no, day), found in groupby(ordered, key=lambda punch: (punch["emp_no"], punch["work_date"])):
        group = list(found)
        ins = [punch for punch in group if punch["punch"] == "In"]
        outs = [punch for punch in group if punch["punch"] == "Out"]
        decider = ins[0] if ins else group[0]
        shown = decider  # the punch whose office and distance are reported
        status = decider["label"]
        decided_by = "First In" if ins else "Earliest punch (no In punch)"
        note = ""
        upgraded = False
        client_office_at = ""   # when a later punch that day was at the client office

        at_office = [punch for punch in group if punch["label"] == office]
        if status != office and settings.day_rule == "any" and at_office:
            shown = at_office[0]
            note = (f"{decider['punch']} at {_hhmm(decider['ts'])} was {status}; counted because the "
                    f"{shown['punch']} punch at {_hhmm(shown['ts'])} was at {shown['nearest_office']}.")
            status, decided_by = office, f"Any punch at {where}"
        elif status != office and settings.day_rule == "first_in":
            later = [punch for punch in at_office if punch["ts"] > decider["ts"]]
            if later:
                hit = later[0]
                note = (f"{decider['punch']} at {_hhmm(decider['ts'])} was {status}; the "
                        f"{hit['punch']} punch at {_hhmm(hit['ts'])} was at {hit['nearest_office']}.")
                status, upgraded = REVIEW, True
                client_office_at = _hhmm(hit["ts"])

        rows.append({
            "emp_no": emp_no,
            "name": decider["name"],
            "client": decider.get("client"),
            "work_date": day,
            "weekday": day.strftime("%a"),
            "first_in": _hhmm(ins[0]["ts"]) if ins else "",
            "last_out": _hhmm(outs[-1]["ts"]) if outs else "",
            "status": status,
            "nearest_office": shown["nearest_office"],
            "distance_m": shown["distance_m"],
            "ganit_office": shown["ganit_office"],
            "punches": len(group),
            "decided_by": decided_by,
            "note": note,
            "no_in_punch": not ins,
            "upgraded_to_review": upgraded,
            "time": _hhmm(decider["ts"]),
            "address": decider.get("address"),
            "client_office_at": client_office_at,
        })
    return pd.DataFrame(rows, columns=DAILY_COLUMNS)


SUMMARY_DAY_COLUMNS = {
    CLIENT_OFFICE: "client_days",
    GANIT_OFFICE: "ganit_days",
    REMOTE: "remote_days",
    REVIEW: "review_days",
    SITE_UNKNOWN: "unknown_days",
    NO_LOCATION: "noloc_days",
}
SUMMARY_COLUMNS = [
    "emp_no", "name", "client", "city", "hrms_location", "days", "client_days", "ganit_days",
    "remote_days", "review_days", "unknown_days", "noloc_days", "pct_client",
]


def summarise(daily: pd.DataFrame, employees: pd.DataFrame, punches: pd.DataFrame,
              client_sites: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """One row per client-deployed employee, including those with no punches.

    pct_client is client-office days over days with punches. It is blank when
    the employee has no punches or the client has no usable office, because 0%
    would read as "never there".
    """
    counts = daily.groupby(["emp_no", "status"]).size().unstack(fill_value=0)
    counts = counts.reindex(index=employees["emp_no"], columns=list(LABELS), fill_value=0)
    counts = counts.rename(columns=SUMMARY_DAY_COLUMNS)
    out = employees[["emp_no", "name", "client", "client_key", "city"]].merge(
        counts, left_on="emp_no", right_index=True, how="left")
    out["days"] = out[list(SUMMARY_DAY_COLUMNS.values())].sum(axis=1)

    hrms = punches.dropna(subset=["hrms_location"]).groupby("emp_no")["hrms_location"].agg(lambda s: s.mode().iloc[0])
    out["hrms_location"] = out["emp_no"].map(hrms)

    present = out["client_days"] + (out["ganit_days"] if settings.ganit_counts_as_present else 0)
    measurable = (out["days"] > 0) & out["client_key"].isin(set(client_sites["client_key"]))
    out["pct_client"] = (present / out["days"].where(out["days"] > 0)).where(measurable)

    out = out.sort_values(["client", "name"], key=lambda s: s.str.casefold(), kind="stable")
    return out[SUMMARY_COLUMNS].reset_index(drop=True)


def summarise_staff(daily: pd.DataFrame, staff: pd.DataFrame, ganit_sites: pd.DataFrame,
                    unjudged: set[str] | frozenset[str] = frozenset()) -> pd.DataFrame:
    """One row per Ganit office employee, with the columns of summarise. client and city are blank,
    hrms_location is their base, and pct_client is their Ganit-office days over days with punches,
    blank when no Ganit office is usable or they have none (unjudged)."""
    counts = daily.groupby(["emp_no", "status"]).size().unstack(fill_value=0)
    counts = counts.reindex(index=staff["emp_no"], columns=list(LABELS), fill_value=0)
    counts = counts.rename(columns=SUMMARY_DAY_COLUMNS)
    out = staff.rename(columns={"base": "hrms_location"}).merge(counts, left_on="emp_no", right_index=True, how="left")
    out["client"] = None
    out["city"] = None
    out["days"] = out[list(SUMMARY_DAY_COLUMNS.values())].sum(axis=1)
    measurable = (out["days"] > 0) & (len(ganit_sites) > 0) & ~out["emp_no"].isin(set(unjudged))
    out["pct_client"] = (out["ganit_days"] / out["days"].where(out["days"] > 0)).where(measurable)
    return out[SUMMARY_COLUMNS].reset_index(drop=True)


def judged(settings: Settings, group: str = CLIENT_GROUP) -> tuple[set[str], set[str]]:
    """(labels that count as at their office, labels that count as outside it), for client staff or the
    Ganit office staff.

    Site unknown and No location are in neither set: such a punch cannot be judged.
    """
    if group == GANIT_GROUP:
        return {GANIT_OFFICE}, {REMOTE, REVIEW}
    present = {CLIENT_OFFICE} | ({GANIT_OFFICE} if settings.ganit_counts_as_present else set())
    return present, {REMOTE, REVIEW, GANIT_OFFICE} - present


CLOCKIN_COLUMNS = ["emp_no", "name", "works_at", "client_office", "clockins", "inside", "outside",
                   "hours_inside", "hours_outside", "unplaced", "no_clock_out", "leave_days"]
DETAIL_COLUMNS = ["emp_no", "name", "works_at", "client_office", "date", "weekday", "in_time", "counted",
                  "leave", "in_where", "in_address", "distance_km", "office", "lat", "lon", "out_time", "out_where",
                  "out_address", "hours"]

# What a clock-in counts as in the report, for client staff and for the Ganit office staff.
AT_OFFICE, OUTSIDE, UNPLACED, NOT_CHECKED = ("At client office", "Outside client office", "No location",
                                             "Not checked: no confirmed office")
AT_GANIT, OUTSIDE_GANIT = "At Ganit office", "Outside Ganit office"
# Ganit office staff whose Location has no Ganit office: listed, not judged.
CLOCKED_NO_OFFICE, NO_GANIT_OFFICE = "Clocked in (no Ganit office)", "No Ganit office"
# A clock-in on a day of full-day approved leave: in neither count, as the leave day is not a working day.
ON_LEAVE = "On leave that day"
COUNTED_AT = {AT_OFFICE, AT_GANIT}
COUNTED_OUTSIDE = {OUTSIDE, OUTSIDE_GANIT}
_DAY = pd.Timedelta(days=1)


def _by_name(names: pd.Series) -> pd.Series:
    return names.str.casefold()


def _sessions(punches: pd.DataFrame) -> list[tuple[dict | None, dict | None]]:
    """Each clock-in with the clock-out that closes it, as (In, Out) pairs of punch rows.

    A clock-in is closed by the next punch of the same person on the same working
    day when that punch is an Out. A clock-in followed by another clock-in, or by
    nothing, has no clock-out (None). An Out with no open clock-in before it is
    kept as (None, Out), so no punch is lost.
    """
    rows = punches.sort_values(["emp_no", "ts"], kind="stable").to_dict("records")
    pairs: list[tuple[dict | None, dict | None]] = []
    for _, day in groupby(rows, key=lambda row: (row["emp_no"], row["work_date"])):
        open_in = None
        for row in day:
            if row["punch"] == "In":
                if open_in is not None:
                    pairs.append((open_in, None))
                open_in = row
            elif open_in is not None:
                pairs.append((open_in, row))
                open_in = None
            else:
                pairs.append((None, row))
        if open_in is not None:
            pairs.append((open_in, None))
    return pairs


def clockin_report(punches: pd.DataFrame, employees: pd.DataFrame, client_sites: pd.DataFrame,
                   settings: Settings, ganit_sites: pd.DataFrame | None = None,
                   staff: pd.DataFrame | None = None,
                   leave_days: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The two sheets of the report. They count clock-ins (In punches), not days.

    punches: the labelled punches of everyone in the report, with a "group" column (client staff when it is
    missing). employees: the client-deployed employees (Details); staff: the Ganit office staff (ganit_staff).

    First table: one row per person, client staff first. Their clock-ins, how many were at their office and
    how many outside it (the client's offices for client staff, any Ganit office for the Ganit office staff),
    and the hours from each of those clock-ins to its clock-out. A clock-in is at their office or outside it
    by where it was made. The counts and hours are blank when there is no usable office to measure from. A
    clock-in with no location is in neither count (`unplaced`), and a clock-in with no clock-out adds no
    hours (`no_clock_out`), so each table says how many there were.

    Second table: one row per clock-in with its clock-out: when, where, the address, how far from their
    office and the time between the two. Its rows add up to the first table.

    leave_days (leave.leave_days), when a leave file was given: each person's days on approved leave
    (`leave_days`, a half day 0.5), and each clock-in's leave that day (`leave`). A clock-in on a full day
    of leave counts as ON_LEAVE, in neither count. With no leave file both are blank.
    """
    ganit_sites = ganit_sites if ganit_sites is not None else pd.DataFrame(columns=["site_id", "site_name"])
    staff = staff if staff is not None else pd.DataFrame(columns=STAFF_COLUMNS)
    on_leave = {} if leave_days is None else {
        (emp, day): (kind, kinds) for emp, day, kind, kinds in
        zip(leave_days["emp_no"], leave_days["date"], leave_days["kind"], leave_days["leave_type"])}
    rules = {group: judged(settings, group) for group in (CLIENT_GROUP, GANIT_GROUP)}
    texts = {CLIENT_GROUP: (AT_OFFICE, OUTSIDE), GANIT_GROUP: (AT_GANIT, OUTSIDE_GANIT)}
    client_names = client_sites.set_index("site_id")["site_name"] if len(client_sites) else pd.Series(dtype=object)
    ganit_names = ganit_sites.set_index("site_id")["site_name"] if len(ganit_sites) else pd.Series(dtype=object)
    office_names = {CLIENT_GROUP: client_names, GANIT_GROUP: ganit_names}

    def name_of(names: pd.Series, site) -> str:
        if not isinstance(site, str) or not site:
            return ""
        found = names.get(site)
        return found if isinstance(found, str) and found.strip() else site      # an office with no name: its id

    # Everyone in the report: client staff, then the Ganit office staff.
    client = employees["client"].fillna("").astype(str)
    client_checked = employees["client_key"].isin(set(client_sites["client_key"]))
    ganit_checked = len(ganit_sites) > 0
    unjudged = no_office_staff(staff, settings)
    no_office = staff["emp_no"].isin(unjudged)
    base = staff["base"].fillna("").astype(str).str.strip()
    base = base.where(base != "", WORKS_AT[GANIT_GROUP])
    ganit_place = base if ganit_checked else base + " (no confirmed Ganit office)"
    ganit_place = ganit_place.where(~no_office, base + " (no Ganit office)")
    people = pd.concat([
        pd.DataFrame({"emp_no": employees["emp_no"], "group": CLIENT_GROUP,
                      "shown": employees["name"].fillna(employees["emp_no"]).astype(str),
                      "client_office": client.where(client_checked, client + " (no confirmed office)"),
                      "checked": client_checked}),
        pd.DataFrame({"emp_no": staff["emp_no"], "group": GANIT_GROUP,
                      "shown": staff["name"].fillna(staff["emp_no"]).astype(str),
                      "client_office": ganit_place,
                      "checked": ganit_checked & ~no_office}),
    ], ignore_index=True)
    shared = people["shown"].str.casefold().duplicated(keep=False)      # two people with one name: tell them apart
    people["name"] = people["shown"].where(~shared, people["shown"] + " (" + people["emp_no"].astype(str) + ")")
    people["works_at"] = people["group"].map(WORKS_AT)
    people["checked"] = people["checked"].astype(bool)
    listed = people.set_index("emp_no")
    group_of = listed["group"].to_dict()

    def counted(row: dict, group: str) -> str:
        if on_leave.get((row["emp_no"], row["work_date"]), ("",))[0] == leave.FULL:
            return ON_LEAVE
        if row["emp_no"] in unjudged:
            return CLOCKED_NO_OFFICE
        label = row["label"]
        present, away = rules[group]
        if label in present:
            return texts[group][0]
        if label in away:
            return texts[group][1]
        return UNPLACED if label == NO_LOCATION else NOT_CHECKED

    def where(row: dict, group: str) -> str:
        if row["emp_no"] in unjudged:
            return NO_GANIT_OFFICE
        label = row["label"]
        if label == CLIENT_OFFICE:
            return f"Client office, {name_of(client_names, row['nearest_office'])}".rstrip(", ")
        if label == GANIT_OFFICE:
            return f"Ganit office, {name_of(ganit_names, row['ganit_office'])}".rstrip(", ")
        if group == GANIT_GROUP:
            return {REVIEW: "Just outside a Ganit office", REMOTE: "Away from the Ganit offices",
                    SITE_UNKNOWN: "No confirmed Ganit office", NO_LOCATION: "No location in the export"}.get(label, label)
        return {REVIEW: "Just outside the client office", REMOTE: "Away from the client office",
                SITE_UNKNOWN: "Client has no confirmed office", NO_LOCATION: "No location in the export"}.get(label, label)

    def text(value) -> str:
        return value if isinstance(value, str) else ""

    def leave_text(emp_no, day) -> str:
        found = on_leave.get((emp_no, day))
        if found is None:
            return ""
        kind, kinds = found
        return f"{'Full day' if kind == leave.FULL else 'Half day'}: {kinds}"

    def number(value):
        return None if value is None or pd.isna(value) else float(value)

    records = []
    for clock_in, clock_out in _sessions(punches[punches["emp_no"].isin(group_of)]):
        first = clock_in or clock_out
        group = group_of[first["emp_no"]]
        hours = None
        if clock_in is not None and clock_out is not None:
            hours = (clock_out["ts"] - clock_in["ts"]) / _DAY            # a fraction of a day: Excel shows it as h:mm
        out_time = ""
        if clock_out is not None:
            out_time = clock_out["ts"].strftime("%H:%M")
            if clock_out["ts"].normalize() > first["work_date"]:
                out_time += " (next day)"
        distance = number(clock_in["distance_m"]) if clock_in is not None else None
        records.append({
            "emp_no": first["emp_no"],
            "date": first["work_date"],
            "weekday": first["work_date"].strftime("%a"),
            "ts": first["ts"],
            "in_time": clock_in["ts"].strftime("%H:%M") if clock_in is not None else "",
            "counted": counted(clock_in, group) if clock_in is not None else "No clock-in before this clock-out",
            "leave": leave_text(first["emp_no"], first["work_date"]),
            "in_where": where(clock_in, group) if clock_in is not None else "",
            "in_address": text(clock_in["address"]) if clock_in is not None else "",
            "distance_km": None if distance is None else round(distance / 1000, 2),
            "office": name_of(office_names[group], clock_in["nearest_office"]) if clock_in is not None else "",
            "lat": number(clock_in["lat"]) if clock_in is not None else None,
            "lon": number(clock_in["lon"]) if clock_in is not None else None,
            "out_time": out_time,
            "out_where": where(clock_out, group) if clock_out is not None else "",
            "out_address": text(clock_out["address"]) if clock_out is not None else "",
            "hours": hours,
        })
    details = pd.DataFrame(records, columns=[*DETAIL_COLUMNS, "ts"])
    for column in ("hours", "distance_km", "lat", "lon"):
        details[column] = pd.to_numeric(details[column]).astype(float)
    for column in ("name", "works_at", "client_office", "group"):
        details[column] = details["emp_no"].map(listed[column])

    ins = details[details["in_time"] != ""]
    at = ins[ins["counted"].isin(COUNTED_AT)]
    away = ins[ins["counted"].isin(COUNTED_OUTSIDE)]

    def per_person(rows: pd.DataFrame, column: str | None = None) -> pd.Series:
        found = rows.groupby("emp_no").size() if column is None else rows.groupby("emp_no")[column].sum()
        return people["emp_no"].map(found).fillna(0)

    checked = people["checked"]
    people["clockins"] = per_person(ins).astype("Int64")
    people["inside"] = per_person(at).astype("Int64").where(checked)
    people["outside"] = per_person(away).astype("Int64").where(checked)
    people["hours_inside"] = per_person(at, "hours").where(checked)
    people["hours_outside"] = per_person(away, "hours").where(checked)
    people["unplaced"] = per_person(ins[ins["counted"] == UNPLACED]).astype("Int64")
    people["no_clock_out"] = per_person(ins[ins["out_time"] == ""]).astype("Int64")
    people["leave_days"] = (people["emp_no"].map(leave.leave_totals(leave_days)).fillna(0.0)
                            if leave_days is not None else pd.Series(float("nan"), index=people.index))
    order = {CLIENT_GROUP: 0, GANIT_GROUP: 1}
    people = people.sort_values("name", key=_by_name, kind="stable")
    people = people.sort_values("outside", ascending=False, na_position="last", kind="stable")
    people = people.sort_values("group", key=lambda s: s.map(order), kind="stable")   # client staff first

    details = details.sort_values("ts", kind="stable")
    details = details.sort_values("name", key=_by_name, kind="stable")   # each person's clock-ins stay in time order
    details = details.sort_values("group", key=lambda s: s.map(order), kind="stable")
    return people[CLOCKIN_COLUMNS].reset_index(drop=True), details[DETAIL_COLUMNS].reset_index(drop=True)

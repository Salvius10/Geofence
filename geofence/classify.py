"""Label each punch, decide one status per employee per working day, and count clock-ins for the report."""

from __future__ import annotations

from itertools import groupby

import numpy as np
import pandas as pd

from . import CLIENT_OFFICE, GANIT_OFFICE, LABELS, NO_LOCATION, REMOTE, REVIEW, SITE_UNKNOWN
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


DAILY_COLUMNS = [
    "emp_no", "name", "client", "work_date", "weekday", "first_in", "last_out", "status", "nearest_office",
    "distance_m", "ganit_office", "punches", "decided_by", "note", "no_in_punch", "upgraded_to_review",
    "time", "address", "client_office_at",
]


def _hhmm(ts: pd.Timestamp) -> str:
    return ts.strftime("%H:%M")


def daily_status(punches: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """One status per employee per working day.

    first_in: the earliest In punch decides. If it is not at the client office
              but a later punch that day is, the day becomes Review.
    any:      the day is Client office if any punch that day is.
    A day with no In punch is decided by its earliest punch and flagged.
    """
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

        at_client = [punch for punch in group if punch["label"] == CLIENT_OFFICE]
        if status != CLIENT_OFFICE and settings.day_rule == "any" and at_client:
            shown = at_client[0]
            note = (f"{decider['punch']} at {_hhmm(decider['ts'])} was {status}; counted because the "
                    f"{shown['punch']} punch at {_hhmm(shown['ts'])} was at {shown['nearest_office']}.")
            status, decided_by = CLIENT_OFFICE, "Any punch at client office"
        elif status != CLIENT_OFFICE and settings.day_rule == "first_in":
            later = [punch for punch in at_client if punch["ts"] > decider["ts"]]
            if later:
                hit = later[0]
                note = (f"{decider['punch']} at {_hhmm(decider['ts'])} was {status}; the "
                        f"{hit['punch']} punch at {_hhmm(hit['ts'])} was at {hit['nearest_office']}.")
                status, upgraded = REVIEW, True
                client_office_at = _hhmm(hit["ts"])

        rows.append({
            "emp_no": emp_no,
            "name": decider["name"],
            "client": decider["client"],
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


def judged(settings: Settings) -> tuple[set[str], set[str]]:
    """(labels that count as at the client office, labels that count as outside it).

    Site unknown and No location are in neither set: such a punch cannot be judged.
    """
    present = {CLIENT_OFFICE} | ({GANIT_OFFICE} if settings.ganit_counts_as_present else set())
    return present, {REMOTE, REVIEW, GANIT_OFFICE} - present


CLOCKIN_COLUMNS = ["emp_no", "name", "client_office", "clockins", "inside", "outside",
                   "hours_inside", "hours_outside", "unplaced", "no_clock_out"]
DETAIL_COLUMNS = ["emp_no", "name", "client_office", "date", "weekday", "in_time", "counted", "in_where",
                  "in_address", "distance_km", "office", "lat", "lon", "out_time", "out_where", "out_address",
                  "hours"]

# What a clock-in counts as in the Summary sheet.
AT_OFFICE, OUTSIDE, UNPLACED, NOT_CHECKED = ("At client office", "Outside client office", "No location",
                                             "Not checked: no confirmed office")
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
                   settings: Settings, ganit_sites: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The two sheets of the report. They count clock-ins (In punches), not days.

    First table: one row per client-deployed employee. Their clock-ins, how many
    were at the client office and how many outside it, and the hours from each
    of those clock-ins to its clock-out. A clock-in is at the client office or
    outside it by where it was made. The counts and hours are blank when the
    client has no usable office. A clock-in with no location is in neither
    count (`unplaced`), and a clock-in with no clock-out adds no hours
    (`no_clock_out`), so each table says how many there were.

    Second table: one row per clock-in with its clock-out: when, where, the
    address, how far from the client office and the time between the two. Its
    rows add up to the first table.
    """
    present, away = judged(settings)
    client_names = client_sites.set_index("site_id")["site_name"] if len(client_sites) else pd.Series(dtype=object)
    ganit_names = (ganit_sites.set_index("site_id")["site_name"]
                   if ganit_sites is not None and len(ganit_sites) else pd.Series(dtype=object))

    def name_of(names: pd.Series, site) -> str:
        if not isinstance(site, str) or not site:
            return ""
        found = names.get(site)
        return found if isinstance(found, str) and found.strip() else site      # an office with no name: its id

    people = employees[["emp_no", "client_key"]].copy()
    shown = employees["name"].fillna(employees["emp_no"]).astype(str)
    shared = shown.str.casefold().duplicated(keep=False)      # two people with one name: tell them apart
    people["name"] = shown.where(~shared, shown + " (" + employees["emp_no"].astype(str) + ")")
    client = employees["client"].fillna("").astype(str)
    checked = people["client_key"].isin(set(client_sites["client_key"]))
    people["client_office"] = client.where(checked, client + " (no confirmed office)")
    listed = people.set_index("emp_no")

    def counted(label) -> str:
        if label in present:
            return AT_OFFICE
        if label in away:
            return OUTSIDE
        return UNPLACED if label == NO_LOCATION else NOT_CHECKED

    def where(row: dict) -> str:
        label = row["label"]
        if label == CLIENT_OFFICE:
            return f"Client office, {name_of(client_names, row['nearest_office'])}".rstrip(", ")
        if label == GANIT_OFFICE:
            return f"Ganit office, {name_of(ganit_names, row['ganit_office'])}".rstrip(", ")
        return {REVIEW: "Just outside the client office", REMOTE: "Away from the client office",
                SITE_UNKNOWN: "Client has no confirmed office", NO_LOCATION: "No location in the export"}.get(label, label)

    def text(value) -> str:
        return value if isinstance(value, str) else ""

    def number(value):
        return None if value is None or pd.isna(value) else float(value)

    records = []
    for clock_in, clock_out in _sessions(punches):
        first = clock_in or clock_out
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
            "counted": counted(clock_in["label"]) if clock_in is not None else "No clock-in before this clock-out",
            "in_where": where(clock_in) if clock_in is not None else "",
            "in_address": text(clock_in["address"]) if clock_in is not None else "",
            "distance_km": None if distance is None else round(distance / 1000, 2),
            "office": name_of(client_names, clock_in["nearest_office"]) if clock_in is not None else "",
            "lat": number(clock_in["lat"]) if clock_in is not None else None,
            "lon": number(clock_in["lon"]) if clock_in is not None else None,
            "out_time": out_time,
            "out_where": where(clock_out) if clock_out is not None else "",
            "out_address": text(clock_out["address"]) if clock_out is not None else "",
            "hours": hours,
        })
    details = pd.DataFrame(records, columns=[*DETAIL_COLUMNS, "ts"])
    for column in ("hours", "distance_km", "lat", "lon"):
        details[column] = pd.to_numeric(details[column]).astype(float)
    details["name"] = details["emp_no"].map(listed["name"])
    details["client_office"] = details["emp_no"].map(listed["client_office"])

    ins = details[details["in_time"] != ""]

    def per_person(rows: pd.DataFrame, column: str | None = None) -> pd.Series:
        found = rows.groupby("emp_no").size() if column is None else rows.groupby("emp_no")[column].sum()
        return people["emp_no"].map(found).fillna(0)

    people["clockins"] = per_person(ins).astype("Int64")
    people["inside"] = per_person(ins[ins["counted"] == AT_OFFICE]).astype("Int64").where(checked)
    people["outside"] = per_person(ins[ins["counted"] == OUTSIDE]).astype("Int64").where(checked)
    people["hours_inside"] = per_person(ins[ins["counted"] == AT_OFFICE], "hours").where(checked)
    people["hours_outside"] = per_person(ins[ins["counted"] == OUTSIDE], "hours").where(checked)
    people["unplaced"] = per_person(ins[ins["counted"] == UNPLACED]).astype("Int64")
    people["no_clock_out"] = per_person(ins[ins["out_time"] == ""]).astype("Int64")
    people = people.sort_values("name", key=_by_name, kind="stable")
    people = people.sort_values("outside", ascending=False, na_position="last", kind="stable")

    details = details.sort_values("ts", kind="stable")
    details = details.sort_values("name", key=_by_name, kind="stable")   # each person's clock-ins stay in time order
    return people[CLOCKIN_COLUMNS].reset_index(drop=True), details[DETAIL_COLUMNS].reset_index(drop=True)

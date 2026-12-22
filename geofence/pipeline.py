"""The whole run: load and clean, label, summarise, check. Used by run.py and server.py."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import (CLIENT_OFFICE, GANIT_OFFICE, LABELS, REMOTE, REVIEW, SITE_UNKNOWN, GeofenceError, anchors, checks,
               classify, io, leave)
from .settings import Settings, describe, parse_hhmm


# Labels a person can confirm by looking at a map.
MAP_CHECKABLE = (CLIENT_OFFICE, GANIT_OFFICE, REVIEW, REMOTE)


# An export covering this many days or fewer is one period, whatever months it touches (a week, a
# fortnight, part of a month or a whole one). A longer export is looked at one calendar month at a time.
ONE_PERIOD_DAYS = 31


def period_label(start: pd.Timestamp, end: pd.Timestamp) -> str:
    """"November 2026" for a whole month, else "1–21 December 2026" or "28 November – 4 December 2026"."""
    if start.day == 1 and end == start + pd.offsets.MonthEnd(0):
        return f"{start:%B %Y}"
    if start == end:
        return f"{start.day} {start:%B %Y}"
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day}–{end.day} {end:%B %Y}"
    if start.year == end.year:
        return f"{start.day} {start:%B} – {end.day} {end:%B %Y}"
    return f"{start.day} {start:%B %Y} – {end.day} {end:%B %Y}"


@dataclass
class Prepared:
    """Cleaned inputs. Labelling can be repeated on this with different settings."""
    month: str | None            # "YYYY-MM" when a long export is looked at one month at a time, else None
    start: pd.Timestamp          # the first and last working day looked at
    end: pd.Timestamp
    punches: pd.DataFrame        # every employee's punches on those days, with work_date
    employees: pd.DataFrame      # client-deployed employees from Details
    client_sites: pd.DataFrame   # every row of client_sites.xlsx, validated
    ganit_sites: pd.DataFrame
    stats: dict
    details_info: dict
    clockins_name: str
    details_name: str
    leave_days: pd.DataFrame | None = None   # the days on approved leave in the period (leave.leave_days); None: no file
    leave_stats: dict = field(default_factory=dict)
    leave_name: str = ""


@dataclass
class Result:
    month: str | None            # the month chosen from a long export, else None
    start: pd.Timestamp          # the first and last working day of the period
    end: pd.Timestamp
    preview: bool
    clockins: pd.DataFrame          # the report: one row per employee, clock-ins and hours at and outside the office
    clockin_details: pd.DataFrame   # the report: every clock-in with its clock-out, where and how long
    summary: pd.DataFrame           # client-deployed employees (the working sheets are about them)
    daily: pd.DataFrame
    punches: pd.DataFrame
    exceptions: pd.DataFrame
    site_health: pd.DataFrame
    proposed: pd.DataFrame
    candidates: pd.DataFrame
    run_info: pd.DataFrame
    punch_counts: dict[str, int]
    day_counts: dict[str, int]
    offices_used: int
    radius_check: pd.DataFrame | None = None   # optional sheets, filled in on request
    validation: pd.DataFrame | None = None
    months: list[str] = field(default_factory=list)   # a long export's months, for choosing another one
    client_offices: pd.DataFrame = field(default_factory=pd.DataFrame)   # the offices the labels were measured from
    ganit_offices: pd.DataFrame = field(default_factory=pd.DataFrame)
    # The Ganit office staff: everyone in the export who is not client-deployed, judged against the Ganit offices
    staff_summary: pd.DataFrame = field(default_factory=pd.DataFrame)    # the columns of summary
    staff_daily: pd.DataFrame = field(default_factory=pd.DataFrame)      # the columns of daily
    staff_punches: pd.DataFrame = field(default_factory=pd.DataFrame)
    # The days on approved leave in the period (emp_no, date, kind, leave_type); None when no leave file was given
    leave_days: pd.DataFrame | None = None

    @property
    def label(self) -> str:
        return period_label(self.start, self.end)

    @property
    def report_name(self) -> str:
        whole_month = self.start.day == 1 and self.end == self.start + pd.offsets.MonthEnd(0)
        dates = f"{self.start:%Y-%m}" if whole_month else f"{self.start:%Y-%m-%d}_to_{self.end:%Y-%m-%d}"
        return f"report_{dates}{'_PREVIEW' if self.preview else ''}.xlsx"


def _source_name(source, given: str | None) -> str:
    if given:
        return given
    if isinstance(source, (str, Path)):
        return Path(source).name
    return getattr(source, "name", "uploaded file")


def prepare(clockins, details, master_dir: str | Path, settings: Settings, month: str | None = None,
            clockins_name: str | None = None, details_name: str | None = None,
            leave_file=None, leave_name: str | None = None) -> Prepared:
    """Load everything and keep the punches of the period looked at.

    The period is the dates the export covers: those its title line names
    ("Remote clock-ins - 01-Dec-2026 To 21-Dec-2026"), or else from the day of
    its first punch to its last working day. Up to ONE_PERIOD_DAYS days it is looked at
    whole, so a weekly export gives a week. A longer export is looked at one
    calendar month at a time: `month` ("YYYY-MM"), or the month with the most
    punches. `month` also narrows a short export to that month.

    clockins / details: a path or an open file. leave_file: the leave requests export, or None; its
    approved leave on the period's weekdays becomes leave_days.
    """
    master_dir = Path(master_dir)
    aliases = io.load_aliases(master_dir / io.MASTER_FILES["project_aliases"])
    client_sites = io.load_sites(master_dir / io.MASTER_FILES["client_sites"], "client")
    ganit_sites = io.load_sites(master_dir / io.MASTER_FILES["ganit_sites"], "ganit")
    punches, stats = io.load_clockins(clockins)
    employees, details_info = io.load_details(details, aliases, settings)
    requests, leave_stats = io.load_leave(leave_file) if leave_file is not None else (None, {})

    # A punch before day_start belongs to the previous working day.
    day_start = parse_hhmm(settings.day_start, "day_start")
    shifted = punches["ts"] - pd.Timedelta(hours=day_start.hour, minutes=day_start.minute)
    punches["work_date"] = shifted.dt.normalize()
    work = punches["work_date"]

    # The dates the export covers: its title's, or the calendar days of its punches. A clock-out just after
    # midnight on the first day closes the day before, which the export does not cover, so it is left out.
    titled = stats["title_period"]
    if titled:
        start, end = titled
    else:
        start = punches["ts"].min().normalize()
        end = max(work.max(), start)
    covered = work.between(start, end)
    if not covered.any():
        raise GeofenceError(
            f"The clock-ins export says it covers {period_label(start, end)}, but none of its punches fall on "
            f"those dates. They run from {punches['ts'].min():%d-%b-%Y} to {punches['ts'].max():%d-%b-%Y}."
            if titled else "The clock-ins export has no punch on a working day it covers."
        )
    covers = period_label(start, end)
    in_months = work[covered].dt.strftime("%Y-%m")
    long = (end - start).days + 1 > ONE_PERIOD_DAYS

    # One period, or one month of a long export.
    if month is not None and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise GeofenceError(f"The month must look like 2026-11. Found: {month!r}.")
    if month is None and long:
        month = in_months.value_counts().sort_index(kind="stable").idxmax()   # the month with the most punches
    if month is not None:
        first = pd.Timestamp(f"{month}-01")
        start, end = max(start, first), min(end, first + pd.offsets.MonthEnd(0))
        if start > end or not work.between(start, end).any():
            raise GeofenceError(
                f"The clock-ins export has no punches for {month}. "
                f"It covers {covers}."
            )
    kept = work.between(start, end)
    stats["outside_period"] = int((~kept).sum())
    stats["months"] = sorted(set(in_months)) if long else []
    punches = punches[kept].reset_index(drop=True)

    return Prepared(
        month=month, start=start, end=end,
        punches=punches, employees=employees, client_sites=client_sites, ganit_sites=ganit_sites,
        stats=stats, details_info=details_info,
        clockins_name=_source_name(clockins, clockins_name), details_name=_source_name(details, details_name),
        leave_days=None if requests is None else leave.leave_days(requests, start, end),
        leave_stats=leave_stats,
        leave_name=_source_name(leave_file, leave_name) if leave_file is not None else "",
    )


def _label(prep: Prepared, settings: Settings, statuses: tuple[str, ...]):
    client_sites = io.usable_sites(prep.client_sites, statuses)
    ganit_sites = io.usable_sites(prep.ganit_sites, statuses)
    deployed = prep.punches.reset_index(names="source_row").merge(
        prep.employees[["emp_no", "name", "client", "client_key"]], on="emp_no", how="inner")
    labelled = classify.label_punches(deployed, client_sites, ganit_sites, settings)
    daily = classify.daily_status(labelled, settings)
    return client_sites, ganit_sites, labelled, daily


def _label_staff(prep: Prepared, settings: Settings, ganit_sites: pd.DataFrame):
    """The Ganit office staff, their labelled punches and their days, judged against the usable Ganit offices."""
    staff = classify.ganit_staff(prep.punches, prep.employees)
    mine = prep.punches[prep.punches["emp_no"].isin(set(staff["emp_no"]))].reset_index(names="source_row")
    mine = mine.merge(staff[["emp_no", "name"]], on="emp_no", how="left")
    # staff with no Ganit office (settings ganit_staff.no_office) are listed, not judged
    labelled = classify.label_staff_punches(mine, ganit_sites, settings, classify.no_office_staff(staff, settings))
    daily = classify.daily_status(labelled, settings, office=GANIT_OFFICE)
    return staff, labelled, daily


def _counts(series: pd.Series) -> dict[str, int]:
    found = series.value_counts()
    return {label: int(found.get(label, 0)) for label in LABELS}


def evaluate(prep: Prepared, settings: Settings, include_candidates: bool = False) -> Result:
    """Label the prepared month and build the report tables and the working tables.

    include_candidates: also use offices still marked `candidate`. The result
    is a preview and must not be shared as attendance.
    """
    statuses = ("verified", "candidate") if include_candidates else ("verified",)
    client_sites, ganit_sites, labelled, daily = _label(prep, settings, statuses)

    summary = classify.summarise(daily, prep.employees, labelled, client_sites, settings)
    staff, staff_labelled, staff_daily = _label_staff(prep, settings, ganit_sites)
    staff_summary = classify.summarise_staff(staff_daily, staff, ganit_sites, classify.no_office_staff(staff, settings))
    everyone = pd.concat([labelled.assign(group=classify.CLIENT_GROUP),
                          staff_labelled.assign(group=classify.GANIT_GROUP)], ignore_index=True)
    clockins, clockin_details = classify.clockin_report(everyone, prep.employees, client_sites, settings,
                                                        ganit_sites, staff, prep.leave_days)
    health = anchors.site_health(prep.punches, prep.employees, prep.client_sites, prep.ganit_sites,
                                 settings, statuses)
    proposed = anchors.proposed_updates(health, settings)
    candidates = anchors.discover_offices(labelled, prep.employees, prep.client_sites, prep.ganit_sites, settings)
    exceptions = checks.build_exceptions(labelled, daily, prep.punches, prep.employees, client_sites,
                                         settings, prep.details_info["duplicates"])

    result = Result(
        month=prep.month, start=prep.start, end=prep.end,
        preview=include_candidates, clockins=clockins, clockin_details=clockin_details,
        summary=summary, daily=daily, punches=labelled,
        exceptions=exceptions, site_health=health, proposed=proposed, candidates=candidates,
        run_info=pd.DataFrame(), punch_counts=_counts(labelled["label"]), day_counts=_counts(daily["status"]),
        offices_used=len(client_sites), months=prep.stats["months"],
        client_offices=client_sites, ganit_offices=ganit_sites,
        staff_summary=staff_summary, staff_daily=staff_daily, staff_punches=staff_labelled,
        leave_days=prep.leave_days,
    )
    result.run_info = _run_info(prep, settings, result, statuses, len(ganit_sites))
    return result


def run(clockins, details, master_dir: str | Path, settings: Settings, month: str | None = None,
        include_candidates: bool = False, clockins_name: str | None = None,
        details_name: str | None = None, leave_file=None, leave_name: str | None = None) -> Result:
    prep = prepare(clockins, details, master_dir, settings, month, clockins_name, details_name,
                   leave_file, leave_name)
    return evaluate(prep, settings, include_candidates)


def radius_check(prep: Prepared, settings: Settings, radii: list[float],
                 include_candidates: bool = False) -> pd.DataFrame:
    """Day statuses at several default radii, and how many days differ from the configured radius.

    Offices with their own radius_m keep it; only the default changes.
    """
    statuses = ("verified", "candidate") if include_candidates else ("verified",)
    key = ["emp_no", "work_date"]
    base = _label(prep, settings, statuses)[3].set_index(key)["status"]
    rows = []
    for radius in sorted(set(radii) | {settings.radius_m}):
        daily = _label(prep, replace(settings, radius_m=radius), statuses)[3].set_index(key)["status"]
        row = {"radius_m": radius, "configured": "yes" if radius == settings.radius_m else ""}
        row.update(_counts(daily))
        row["days_changed"] = int((daily != base).sum())
        rows.append(row)
    return pd.DataFrame(rows)


def validation_sample(result: Result, size: int = 50, seed: int = 2026) -> pd.DataFrame:
    """Random punches to label by hand on a map, to measure how often the tool agrees.

    The same seed gives the same sample, so a rerun does not throw away labelling already done.
    """
    checkable = result.punches[result.punches["label"].isin(MAP_CHECKABLE)]
    sample = checkable.sample(n=min(size, len(checkable)), random_state=seed)
    sample = sample.sort_values(["client", "emp_no", "ts"], kind="stable").reset_index(drop=True)
    sample["map_query"] = [f"{lat:.6f}, {lon:.6f}" for lat, lon in zip(sample["lat"], sample["lon"])]
    sample["hand_label"] = ""
    sample["agree"] = ""
    return sample


def _run_info(prep: Prepared, settings: Settings, result: Result, statuses: tuple[str, ...],
              ganit_used: int) -> pd.DataFrame:
    stats, info = prep.stats, prep.details_info
    rows: list[tuple[str, object]] = []
    if result.preview:
        rows.append(("PREVIEW RUN", "Offices still marked candidate were used. Do not share this as attendance."))
    elif result.offices_used == 0:
        rows.append(("NOTE", f"No client office is marked verified yet, so every punch is {SITE_UNKNOWN}."))
    rows += [
        ("Period", period_label(prep.start, prep.end)),
        ("Export title", " | ".join(stats["title"]) or "(none)"),
        ("Generated", datetime.now().strftime("%d-%b-%Y %H:%M")),
        ("Clock-ins file", prep.clockins_name),
        ("Details file", prep.details_name),
        ("Office statuses used for labels", ", ".join(statuses)),
        ("Client offices used", result.offices_used),
        ("Ganit offices used", ganit_used),
        ("Rows in the export", stats["rows_read"]),
        ("Blank or footer rows dropped", stats["non_punch_rows"]),
        ("Duplicate punches dropped", stats["duplicates_dropped"]),
        ("Punches outside the period, left out", stats["outside_period"]),
        ("Punches in the period, all employees", len(prep.punches)),
        ("Employees in the export", int(prep.punches["emp_no"].nunique())),
        ("Client-deployed employees in Details", info["employees"]),
        ("Their punches (the Punches sheet)", len(result.punches)),
        ("Their employee-days (the Daily sheet)", len(result.daily)),
        ("Ganit office staff (in the export, not client-deployed)", len(result.staff_summary)),
        ("Their punches", len(result.staff_punches)),
        ("Their employee-days", len(result.staff_daily)),
    ]
    if prep.leave_days is not None:
        statuses = ", ".join(f"{name} {n}" for name, n in prep.leave_stats["statuses"].items())
        rows += [
            ("Leave file", prep.leave_name),
            ("Leave requests in the file", f"{prep.leave_stats['requests']} ({statuses}); only Approved counts"),
            ("Weekdays on approved leave in the period", len(prep.leave_days)),
            ("Of them half days", int((prep.leave_days["kind"] == leave.HALF).sum())),
        ]
    if stats["unreadable_coordinates"]:
        rows.append(("Punches with unreadable coordinates", stats["unreadable_coordinates"]))
    if info["other_categories"]:
        left_out = ", ".join(f"{name} ({n})" for name, n in info["other_categories"].items())
        rows.append(("Details rows left out by Category", left_out))
    rows += [(f"Punch label: {label}", n) for label, n in result.punch_counts.items()]
    rows += [(f"Day status: {label}", n) for label, n in result.day_counts.items()]
    rows += [(f"Setting: {name}", value) for name, value in describe(settings)]
    return pd.DataFrame(rows, columns=["item", "value"])

"""Leave: the days each employee was on approved leave, from the leave requests export (io.load_leave)."""

from __future__ import annotations

import re

import pandas as pd

FULL, HALF = "full", "half"
LEAVE_DAY_COLUMNS = ["emp_no", "date", "kind", "leave_type"]
_FIRST, _SECOND = "firsthalf", "secondhalf"


def _session(value: object) -> str:
    """"FirstHalf", "First Half" and "first-half" alike."""
    return re.sub(r"[^a-z]", "", str(value).casefold()) if isinstance(value, str) else ""


def leave_days(leave: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """One row per employee and weekday on leave between start and end: emp_no, date, kind, leave_type.

    Only weekdays are leave days, as the leave export counts them (a request from Friday to Monday is two
    days). kind is FULL, or HALF when only one half of the day is on leave: the first day of a request that
    starts in its second half, the last day of one that ends after its first half. Two requests on one day
    add up: a first half and a second half make a full day. leave_type lists the leave types that day.
    """
    halves: dict[tuple[str, pd.Timestamp], set[str]] = {}
    types: dict[tuple[str, pd.Timestamp], list[str]] = {}
    for row in leave.itertuples(index=False):
        first, last = max(row.from_date, start), min(row.to_date, end)
        if first > last:
            continue
        for day in pd.bdate_range(first, last):
            covered = {_FIRST, _SECOND}
            if day == row.from_date and _session(row.from_session) == _SECOND:
                covered.discard(_FIRST)
            if day == row.to_date and _session(row.to_session) == _FIRST:
                covered.discard(_SECOND)
            if not covered:                   # from the second half to the first half of one day: nothing
                continue
            key = (row.emp_no, day)
            halves.setdefault(key, set()).update(covered)
            kind = row.leave_type if isinstance(row.leave_type, str) and row.leave_type.strip() else "Leave"
            if kind not in types.setdefault(key, []):
                types[key].append(kind)
    rows = [(emp, day, FULL if len(covered) == 2 else HALF, ", ".join(types[(emp, day)]))
            for (emp, day), covered in halves.items()]
    days = pd.DataFrame(rows, columns=LEAVE_DAY_COLUMNS)
    return days.sort_values(["emp_no", "date"], kind="stable").reset_index(drop=True)


def leave_totals(days: pd.DataFrame) -> pd.Series:
    """Days on leave per employee, as the leave export counts them: a full day 1, a half day 0.5."""
    if days.empty:
        return pd.Series(dtype=float)
    return days.assign(n=days["kind"].map({FULL: 1.0, HALF: 0.5})).groupby("emp_no")["n"].sum()

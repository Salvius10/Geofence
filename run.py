"""Command line: label the period of remote clock-ins an export covers (a week, a month, ...) and write the Excel report.

    python run.py --clockins "Remote clock-ins Nov.xlsx" --details "Details.xlsx" --month 2026-11
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import replace
from pathlib import Path

from geofence import GeofenceError, io, pipeline, report
from geofence.settings import load_settings

ROOT = Path(__file__).resolve().parent


def _radii(text: str) -> list[float]:
    try:
        values = [float(part) for part in text.split(",") if part.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError("use numbers separated by commas, for example 300,500,750") from None
    if not values or min(values) <= 0:
        raise argparse.ArgumentTypeError("use radii above 0, for example 300,500,750")
    return values


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Label remote clock-ins by client office, fully offline.")
    p.add_argument("--clockins", required=True, help="HRMS remote clock-ins export (.xlsx)")
    p.add_argument("--details", required=True, help="Details.xlsx: the client-deployed employees")
    p.add_argument("--leave", help="optional: the leave requests export (.xlsx); approved leave days are marked")
    p.add_argument("--month", help="YYYY-MM. Default: the whole export when it covers a month or less "
                                   "(a week works too), else the month with the most punches")
    p.add_argument("--out", help="folder for the report. Default: the folder of the clock-ins file")
    p.add_argument("--preview", action="store_true",
                   help="also use offices still marked 'candidate' (not for sharing as attendance)")
    p.add_argument("--radius-m", type=float, help="override the default radius from settings.yaml")
    p.add_argument("--all-sheets", action="store_true",
                   help="also write the working sheets: days by status, daily, punches, exceptions, site health, "
                        "office candidates and run info")
    p.add_argument("--compare-radii", type=_radii, metavar="300,500,750",
                   help="add a 'Radius check' sheet: day statuses at each of these default radii")
    p.add_argument("--validation-sample", type=int, nargs="?", const=50, metavar="N",
                   help="add a 'Validation sample' sheet: N random punches (default 50) to label by hand")
    p.add_argument("--config", default=str(ROOT / "config" / "settings.yaml"), help="settings file")
    p.add_argument("--master", default=str(ROOT / "master"), help="folder with the master tables")
    return p


def _line(title: str, counts: dict[str, int]) -> str:
    shown = " | ".join(f"{name} {n:,}" for name, n in counts.items() if n) or "none"
    return f"{title:<14}{shown}"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    started = time.perf_counter()
    try:
        settings = load_settings(args.config)
        if args.radius_m is not None:
            if args.radius_m <= 0:
                raise GeofenceError("--radius-m must be above 0.")
            settings = replace(settings, radius_m=args.radius_m)
        io.archive_masters(args.master)
        prep = pipeline.prepare(args.clockins, args.details, args.master, settings, args.month,
                                leave_file=args.leave)
        result = pipeline.evaluate(prep, settings, include_candidates=args.preview)
        if args.compare_radii:
            result.radius_check = pipeline.radius_check(prep, settings, args.compare_radii, args.preview)
        if args.validation_sample is not None:
            if args.validation_sample < 1:
                raise GeofenceError("--validation-sample must be 1 or more.")
            result.validation = pipeline.validation_sample(result, args.validation_sample)
        out_dir = Path(args.out) if args.out else Path(args.clockins).resolve().parent
        out_path = out_dir / result.report_name
        report.write_report(result, out_path, all_sheets=args.all_sheets)
    except GeofenceError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    employees = result.punches["emp_no"].nunique()
    print(f"{result.label}: {len(prep.punches):,} punches in the export, {len(result.punches):,} from "
          f"{employees} of the {len(prep.employees)} client-deployed employees in Details.")
    for works_at, rows in result.clockins.groupby("works_at", sort=False):
        counted = rows[["inside", "outside"]].sum()
        checked = rows["inside"].notna().sum()
        print(f"{works_at} staff: {len(rows)} | " + (
            f"clock-ins {int(counted['inside']):,} at their office, {int(counted['outside']):,} outside it"
            + (f" ({len(rows) - checked} not checked: no confirmed office)" if checked < len(rows) else "")
            if checked else "not checked: no confirmed office to measure from"))
    print(_line("Punch labels:", result.punch_counts))
    print(_line("Day statuses:", result.day_counts))
    print(_line("Exceptions:", result.exceptions["type"].value_counts(sort=False).to_dict()))
    if result.radius_check is not None:
        print("\nRadius check (day statuses by default radius):")
        print(result.radius_check.to_string(index=False))
    if result.preview:
        print("\nPREVIEW: offices still marked 'candidate' were used. Do not share this as attendance.")
    elif result.offices_used == 0:
        print("\nNOTE: no client office is marked 'verified' in client_sites.xlsx, so every punch is "
              "'Site unknown'.\n      Verify the offices, or add --preview to try the candidate offices.")
    print(f"\nReport: {out_path}  ({time.perf_counter() - started:.1f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

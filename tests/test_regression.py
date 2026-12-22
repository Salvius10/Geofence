"""Regression check against the real November 2026 files.

The files hold personal data, so they are not in the repository. Point the two
environment variables at them to run this check; otherwise it is skipped.

    $env:GEOFENCE_NOV_CLOCKINS = "C:\\path\\Remote clock-ins Nov.xlsx"
    $env:GEOFENCE_NOV_DETAILS  = "C:\\path\\Details.xlsx"

Set GEOFENCE_UPDATE_BASELINE=1 to accept the current counts as the new baseline.
"""

import io as stdlib_io
import json
import os
import time
from pathlib import Path

import pytest

from geofence import pipeline, report
from geofence.settings import Settings
from helpers import site, write_masters

BASELINE = Path(__file__).parent / "baseline" / "november_2026.json"
CLOCKINS = os.environ.get("GEOFENCE_NOV_CLOCKINS", "")
DETAILS = os.environ.get("GEOFENCE_NOV_DETAILS", "")

pytestmark = pytest.mark.skipif(
    not (CLOCKINS and DETAILS and Path(CLOCKINS).is_file() and Path(DETAILS).is_file()),
    reason="set GEOFENCE_NOV_CLOCKINS and GEOFENCE_NOV_DETAILS to the November 2026 files",
)


@pytest.fixture
def november(tmp_path):
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    master = write_masters(
        tmp_path / "master",
        client_sites=[site(sid, client, (lat, lon), "candidate") for sid, client, lat, lon in baseline["client_sites"]],
        ganit_sites=[site(sid, client, (lat, lon), "candidate") for sid, client, lat, lon in baseline["ganit_sites"]],
        aliases=[tuple(pair) for pair in baseline["project_aliases"]],
    )
    return baseline, master


def test_november_label_counts_match_the_saved_baseline(november):
    baseline, master = november
    result = pipeline.run(CLOCKINS, DETAILS, master, Settings(), month=baseline["month"], include_candidates=True)
    found = {"punch_labels": result.punch_counts, "day_statuses": result.day_counts}

    if os.environ.get("GEOFENCE_UPDATE_BASELINE") == "1":
        baseline["expected"] = found
        BASELINE.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
        pytest.skip("baseline rewritten with the current counts")

    assert found == baseline["expected"]
    # Every client employee-day has exactly one status.
    assert not result.daily.duplicated(["emp_no", "work_date"]).any()
    assert len(result.daily) == result.punches.groupby(["emp_no", "work_date"]).ngroups


def test_november_anchors_come_back_within_50_m(november):
    baseline, master = november
    result = pipeline.run(CLOCKINS, DETAILS, master, Settings(), month=baseline["month"], include_candidates=True)
    assert result.proposed.empty
    checked = result.site_health.dropna(subset=["shift_m"])
    assert len(checked) >= 6
    assert checked["shift_m"].max() < 50


def test_november_report_is_written_in_under_ten_seconds(november):
    baseline, master = november
    started = time.perf_counter()
    result = pipeline.run(CLOCKINS, DETAILS, master, Settings(), month=baseline["month"], include_candidates=True)
    report.write_report(result, stdlib_io.BytesIO())
    assert time.perf_counter() - started < 10

"""Office anchors: health of each office, calibration suggestions, and finding new offices.

Nothing here changes a master table. Calibration only proposes; a person
approves or rejects each move.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .geo import EARTH_RADIUS_M, best_site, haversine_m
from .settings import Settings, parse_hhmm

HEALTH_COLUMNS = [
    "site_id", "kind", "client", "site_name", "status", "used_for_labels", "lat", "lon", "radius_m",
    "punches_inside", "employees_inside", "p50_m", "p95_m", "review_band_punches", "other_staff_punches",
    "calib_punches", "calib_employees", "proposed_lat", "proposed_lon", "shift_m", "calibration",
]
PROPOSED_COLUMNS = [
    "site_id", "client", "site_name", "status", "lat", "lon", "proposed_lat", "proposed_lon", "shift_m",
    "calib_punches", "calib_employees", "decision", "decided_by", "decided_on",
]
CANDIDATE_COLUMNS = [
    "client", "rank", "lat", "lon", "employees", "punches", "days", "employee_numbers", "address",
    "nearest_office", "nearest_office_m", "note",
]


def _count(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _calibrate(lat: np.ndarray, lon: np.ndarray, emp: np.ndarray, anchor: tuple[float, float],
               single_employee_client: bool, settings: Settings) -> dict:
    """Median of the punches near an anchor, if there are enough of them to trust."""
    cal = settings.calibration
    punches, employees = len(lat), len(set(emp))
    result = {"calib_punches": punches, "calib_employees": employees,
              "proposed_lat": np.nan, "proposed_lon": np.nan, "shift_m": np.nan}
    if single_employee_client:
        enough = punches >= cal.min_punches_single_employee
        need = f"{cal.min_punches_single_employee} from the client's one employee"
    else:
        enough = punches >= cal.min_punches and employees >= cal.min_employees
        need = f"{cal.min_punches} from {cal.min_employees} employees"
    if not enough:
        got = f"{_count(punches, 'punch', 'punches')} from {_count(employees, 'employee', 'employees')}"
        result["calibration"] = f"Not enough punches within {cal.window_m:g} m to check the anchor: {got} (needs {need})."
        return result
    new_lat, new_lon = float(np.median(lat)), float(np.median(lon))
    shift = float(haversine_m(anchor[0], anchor[1], new_lat, new_lon))
    result.update(proposed_lat=round(new_lat, 5), proposed_lon=round(new_lon, 5), shift_m=round(shift, 1))
    if shift > cal.min_shift_m:
        result["calibration"] = f"Anchor looks {shift:.0f} m off. See Proposed anchor updates."
    else:
        result["calibration"] = f"Anchor is stable (median of nearby punches is {shift:.0f} m away)."
    return result


def site_health(punches: pd.DataFrame, employees: pd.DataFrame, client_sites: pd.DataFrame,
                ganit_sites: pd.DataFrame, settings: Settings, statuses: tuple[str, ...]) -> pd.DataFrame:
    """One row per office that is not retired.

    punches: every employee's punches for the month. A client office is
    measured against that client's employees; a Ganit office against everyone.
    """
    located = punches.dropna(subset=["lat", "lon"])
    lat = located["lat"].to_numpy(dtype=float)
    lon = located["lon"].to_numpy(dtype=float)
    emp = located["emp_no"].to_numpy()
    client_of = located["emp_no"].map(employees.set_index("emp_no")["client_key"]).to_numpy()
    headcount = employees.groupby("client_key")["emp_no"].nunique()

    rows = []
    for kind, sites in (("Client", client_sites), ("Ganit", ganit_sites)):
        for site in sites.itertuples(index=False):
            if site.status == "retired":
                continue
            radius = site.radius_m if pd.notna(site.radius_m) else settings.radius_m
            row = {
                "site_id": site.site_id, "kind": kind, "client": site.client, "site_name": site.site_name,
                "status": site.status,
                "used_for_labels": "yes" if site.status in statuses and site.has_coords else "no",
                "lat": site.lat, "lon": site.lon, "radius_m": radius,
            }
            if not site.has_coords:
                row["calibration"] = "No coordinates yet. Fill in lat and lon."
                rows.append(row)
                continue

            dist = np.round(haversine_m(lat, lon, site.lat, site.lon), 3)
            own = np.ones(len(located), dtype=bool) if kind == "Ganit" else client_of == site.client_key
            inside = dist <= radius
            own_inside = dist[own & inside]
            row.update(
                punches_inside=len(own_inside),
                employees_inside=len(set(emp[own & inside])),
                p50_m=round(float(np.percentile(own_inside, 50)), 1) if len(own_inside) else np.nan,
                p95_m=round(float(np.percentile(own_inside, 95)), 1) if len(own_inside) else np.nan,
                review_band_punches=int((own & ~inside & (dist <= radius + settings.review_band_m)).sum()),
                other_staff_punches=int((~own & inside).sum()),
            )
            near = own & (dist <= settings.calibration.window_m)
            single = kind == "Client" and headcount.get(site.client_key, 0) == 1
            row.update(_calibrate(lat[near], lon[near], emp[near], (site.lat, site.lon), single, settings))
            rows.append(row)
    return pd.DataFrame(rows, columns=HEALTH_COLUMNS)


def proposed_updates(health: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Offices whose anchor would move more than min_shift_m. Suggestions only."""
    moved = health[health["shift_m"] > settings.calibration.min_shift_m].copy()
    for col in ("decision", "decided_by", "decided_on"):
        moved[col] = ""
    return moved[PROPOSED_COLUMNS].sort_values("shift_m", ascending=False).reset_index(drop=True)


def discover_offices(punches: pd.DataFrame, employees: pd.DataFrame, client_sites: pd.DataFrame,
                     ganit_sites: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Likely office locations per client, from where its employees clock in on weekday mornings.

    punches: client-deployed punches with client_key. Offices of any status
    except retired are used to say whether a cluster is already known, and
    clusters at a Ganit office are dropped.
    """
    from sklearn.cluster import DBSCAN  # imported here: slow to load, used once per run

    cfg = settings.discovery
    start, end = (parse_hhmm(v, "discovery.in_window") for v in cfg.in_window)
    time_of_day = punches["ts"].dt.time
    morning_ins = punches[
        (punches["punch"] == "In")
        & punches["lat"].notna() & punches["lon"].notna()
        & (punches["ts"].dt.day_of_week < 5)
        & (time_of_day >= start) & (time_of_day <= end)
    ]

    known = client_sites[(client_sites["status"] != "retired") & client_sites["has_coords"]].reset_index(drop=True)
    ganit = ganit_sites[(ganit_sites["status"] != "retired") & ganit_sites["has_coords"]].reset_index(drop=True)
    known_radius = known["radius_m"].fillna(settings.radius_m).to_numpy(dtype=float)
    ganit_radius = ganit["radius_m"].fillna(settings.radius_m).to_numpy(dtype=float)

    headcount = employees.groupby("client_key")["emp_no"].nunique()
    rows = []
    clients = employees.drop_duplicates("client_key").sort_values("client", key=lambda s: s.str.casefold())
    for client in clients.itertuples(index=False):
        mine = morning_ins[morning_ins["client_key"] == client.client_key]
        if len(mine) < cfg.min_samples:
            continue
        cluster = DBSCAN(eps=cfg.eps_m / EARTH_RADIUS_M, min_samples=cfg.min_samples,
                         metric="haversine", algorithm="ball_tree").fit_predict(
            np.radians(mine[["lat", "lon"]].to_numpy(dtype=float)))

        found = []
        for cluster_id in sorted(set(cluster) - {-1}):
            group = mine[cluster == cluster_id]
            centre = (float(group["lat"].median()), float(group["lon"].median()))
            point = ([centre[0]], [centre[1]])
            if len(ganit) and best_site(*point, ganit["lat"], ganit["lon"], ganit_radius)[2][0] <= 0:
                continue  # a Ganit office, not a client office

            staff = sorted(group["emp_no"].unique())
            notes = []
            if len(staff) == 1 and headcount[client.client_key] > 1:
                notes.append(f"Only one of the client's {headcount[client.client_key]} employees: "
                             "probably a home. Check by hand.")
            elif len(staff) == 1:
                notes.append("The client's only employee, so this is an office or a home. Check by hand.")
            own = known[known["client_key"] == client.client_key]
            nearest_id, nearest_m, matched = None, np.nan, False
            if len(own):
                i, d, excess = best_site(*point, own["lat"], own["lon"],
                                         own["radius_m"].fillna(settings.radius_m).to_numpy(dtype=float))
                nearest_id, nearest_m, matched = own["site_id"].iloc[i[0]], round(float(d[0])), excess[0] <= 0
                if matched:
                    notes.append(f"Matches {nearest_id} ({own['status'].iloc[i[0]]}).")
            if not matched:
                elsewhere = None
                if len(known):
                    i, _, excess = best_site(*point, known["lat"], known["lon"], known_radius)
                    if excess[0] <= 0:
                        elsewhere = known.iloc[i[0]]
                if elsewhere is not None:
                    notes.append(f"Not an office of {client.client} in client_sites, but inside "
                                 f"{elsewhere['site_id']} ({elsewhere['client']}).")
                else:
                    notes.append("Not in client_sites.")

            address = group["address"].dropna()
            found.append({
                "client": client.client,
                "lat": round(centre[0], 5), "lon": round(centre[1], 5),
                "employees": len(staff), "punches": len(group),
                "days": int(group["work_date"].nunique()),
                "employee_numbers": ", ".join(staff),
                "address": address.mode().iloc[0] if len(address) else "",
                "nearest_office": nearest_id, "nearest_office_m": nearest_m,
                "note": " ".join(notes),
            })

        found.sort(key=lambda r: (-r["employees"], -r["punches"]))
        for rank, row in enumerate(found[: cfg.top_n], start=1):
            rows.append({**row, "rank": rank})
    return pd.DataFrame(rows, columns=CANDIDATE_COLUMNS)

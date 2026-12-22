"""Builders for small, synthetic inputs. No real employee data lives in the tests."""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd

from geofence import io
from geofence.geo import EARTH_RADIUS_M

# An arbitrary office position and a place far from it.
OFFICE = (18.5000, 73.9000)
FAR_AWAY = (18.9000, 73.2000)

EXPORT_COLUMNS = [
    "Employee Number", "Employee Name", "Job Title", "Business Unit", "Department", "Sub Department",
    "Location", "Cost Center", "Reporting Manager", "Time Stamp", "Note", "Punch Status",
    "Device Identifier", "Geo-Location Name", "Latitude", "Longitude", "Address",
]
DETAILS_COLUMNS = ["Employee Number", "Full Name", "Band", "Email", "DOJ", "Current Location",
                   "Project Name", "Category", "Departement"]


def north_of(point: tuple[float, float], metres: float) -> tuple[float, float]:
    """The point exactly `metres` north of `point` along the meridian."""
    return (point[0] + math.degrees(metres / EARTH_RADIUS_M), point[1])


def punch(emp: str, when: str, status: str = "In", at: tuple[float, float] | None = None,
          name: str | None = None, address: str = "1 Test Road, Pune\n\nPune Maharashtra\nIN 411001") -> dict:
    """One export row. `when` is "02-Nov-2026 09:30:00". Coordinates are text, as in the real export."""
    row = dict.fromkeys(EXPORT_COLUMNS)
    row.update({
        "Employee Number": emp, "Employee Name": name or f"Person {emp}", "Location": "Ganit Office Mumbai",
        "Time Stamp": when, "Punch Status": status, "Address": address,
        "Latitude": None if at is None else repr(at[0]), "Longitude": None if at is None else repr(at[1]),
    })
    return row


def export_frame(punches: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(punches, columns=EXPORT_COLUMNS)


def details_frame(rows: list[tuple]) -> pd.DataFrame:
    """rows: (employee number, full name, city, project[, category[, doj]])."""
    out = []
    for row in rows:
        emp, name, city, project, *rest = row
        record = dict.fromkeys(DETAILS_COLUMNS)
        record.update({"Employee Number": emp, "Full Name": name, "Current Location": city,
                       "Project Name": project, "Category": rest[0] if rest else "Client Office",
                       "DOJ": rest[1] if len(rest) > 1 else None})
        out.append(record)
    return pd.DataFrame(out, columns=DETAILS_COLUMNS)


def site(site_id: str, client: str, at: tuple[float, float] | None, status: str = "verified",
         radius_m: float | None = None) -> dict:
    row = dict.fromkeys(io.SITE_COLUMNS)
    row.update({"site_id": site_id, "client": client, "status": status, "radius_m": radius_m,
                "lat": None if at is None else at[0], "lon": None if at is None else at[1]})
    return row


def sites(rows: list[dict], kind: str = "client") -> pd.DataFrame:
    """A validated sites table, as the loaders return it."""
    return io.validate_sites(pd.DataFrame(rows, columns=io.SITE_COLUMNS), "test sites", kind)


def write_xlsx(frame: pd.DataFrame, path: Path) -> Path:
    frame.to_excel(path, index=False)
    return path


def write_masters(folder: Path, client_sites: list[dict], ganit_sites: list[dict] | None = None,
                  aliases: list[tuple[str, str]] | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    io.write_master(pd.DataFrame(client_sites, columns=io.SITE_COLUMNS), folder / "client_sites.xlsx")
    io.write_master(pd.DataFrame(ganit_sites or [], columns=io.SITE_COLUMNS), folder / "ganit_sites.xlsx")
    io.write_master(pd.DataFrame(aliases or [], columns=io.ALIAS_COLUMNS), folder / "project_aliases.xlsx")
    return folder

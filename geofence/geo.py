"""Distances on the Earth's surface. Pure maths: no network, no geocoding."""

from __future__ import annotations

import numpy as np

EARTH_RADIUS_M = 6_371_000


def haversine_m(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres between points in decimal degrees. Broadcasts like numpy."""
    lat1, lon1, lat2, lon2 = (np.asarray(v, dtype=float) for v in (lat1, lon1, lat2, lon2))
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(lon2 - lon1)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def best_site(lat, lon, site_lat, site_lon, site_radius):
    """Pick, for each point, the office it is judged against.

    That is the office whose edge is closest: the one with the smallest
    (distance - radius). When every office has the same radius this is simply
    the nearest office; with per-office radii it makes "inside any office"
    win over "nearer to the centre of a smaller office".

    Returns (site_index, distance_m, excess_m). excess_m <= 0 means inside.
    Distances are rounded to the millimetre so a punch exactly on the radius
    counts as inside.
    """
    lat, lon = np.asarray(lat, dtype=float), np.asarray(lon, dtype=float)
    site_lat, site_lon = np.asarray(site_lat, dtype=float), np.asarray(site_lon, dtype=float)
    site_radius = np.asarray(site_radius, dtype=float)
    dist = np.round(haversine_m(lat[:, None], lon[:, None], site_lat[None, :], site_lon[None, :]), 3)
    excess = dist - site_radius[None, :]
    index = excess.argmin(axis=1)
    rows = np.arange(len(index))
    return index, dist[rows, index], excess[rows, index]

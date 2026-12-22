import numpy as np
import pytest

from geofence.geo import best_site, haversine_m
from helpers import OFFICE, north_of


def test_same_point_is_zero():
    assert haversine_m(13.0827, 80.2707, 13.0827, 80.2707) == 0


def test_a_thousandth_of_a_degree_of_latitude_is_about_111_m():
    assert haversine_m(12.0, 77.0, 12.001, 77.0) == pytest.approx(111.2, abs=0.1)


def test_chennai_to_bengaluru_is_about_290_km():
    km = haversine_m(13.0827, 80.2707, 12.9716, 77.5946) / 1000
    assert km == pytest.approx(290, abs=2)


def test_north_of_helper_gives_the_distance_it_promises():
    lat, lon = north_of(OFFICE, 500)
    assert haversine_m(*OFFICE, lat, lon) == pytest.approx(500, abs=1e-6)


def test_haversine_broadcasts_points_against_sites():
    dist = haversine_m(np.array([12.0, 12.001])[:, None], 77.0, np.array([12.0, 12.002])[None, :], 77.0)
    assert dist.shape == (2, 2)
    assert dist[0, 0] == 0


def test_best_site_prefers_the_office_the_point_is_inside():
    # 600 m from a wide office (radius 700) and 550 m from a normal one (radius 500):
    # the point is inside the wide office even though the other centre is nearer.
    point = north_of(OFFICE, 600)
    wide, normal = OFFICE, north_of(OFFICE, 1150)
    index, dist, excess = best_site([point[0]], [point[1]], [normal[0], wide[0]], [normal[1], wide[1]], [500, 700])
    assert index[0] == 1
    assert dist[0] == pytest.approx(600, abs=0.01)
    assert excess[0] <= 0

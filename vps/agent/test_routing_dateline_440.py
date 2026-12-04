"""#440: the Pi engine's route helpers across 180°.

A bundle path runs past 180 (#436) while fixes, marks and zones may come in -180..180, so the
zone and island checks, the deviation reader and the plan-gap reader compare longitudes on one
axis. An ordinary course gives the same numbers as before (checked against the plain formulas).
No network, no files.
"""
import math

import pytest

from app import deviation, navigator, plangap, routing

LAT = 10.0


def test_near_lon():
    assert navigator.near_lon(-179.9, 179.9) == pytest.approx(180.1)
    assert navigator.near_lon(180.1, -179.9) == pytest.approx(-179.9)
    assert navigator.near_lon(-82.0, -81.0) == -82.0


# --- island disks ----------------------------------------------------------------------------------
@pytest.mark.parametrize("plon", [180.0, -180.0])
@pytest.mark.parametrize("a,b", [(179.9, 180.1), (179.9, -179.9), (-179.9, 179.9)])
def test_point_to_segment_across_the_line(plon, a, b):
    assert routing._pt_to_seg_nm(LAT, plon, LAT, a, LAT, b) == pytest.approx(0.0, abs=1e-6)
    off = routing._pt_to_seg_nm(LAT + 0.1, plon, LAT, a, LAT, b)
    assert off == pytest.approx(6.0, abs=1e-6)


def test_island_disk_on_the_line_blocks_either_way():
    rock = [(LAT, -179.99, 0.5)]
    assert routing._seg_blocked(LAT, 179.9, LAT, 180.1, rock)
    assert routing._seg_blocked(LAT, 179.9, LAT, -179.9, rock)
    assert not routing._seg_blocked(LAT + 0.1, 179.9, LAT + 0.1, -179.9, rock)


# --- zones -----------------------------------------------------------------------------------------
ACROSS = [(179.98, LAT - 0.03), (-179.98, LAT - 0.03), (-179.98, LAT + 0.03),
          (179.98, LAT + 0.03)]
EAST = [(-179.9, LAT - 0.03), (-179.8, LAT - 0.03), (-179.8, LAT + 0.03), (-179.9, LAT + 0.03)]


@pytest.mark.parametrize("a,b", [(179.9, 180.1), (179.9, -179.9), (-179.9, 179.9),
                                 (179.99, 179.995), (-179.99, -179.995)])
def test_zone_drawn_across_the_line(a, b):
    assert routing._seg_crosses_poly(LAT, a, LAT, b, [ACROSS])
    assert not routing._seg_crosses_poly(LAT + 0.1, a, LAT + 0.1, b, [ACROSS])


@pytest.mark.parametrize("a,b", [(179.9, 180.15), (179.9, -179.85), (180.12, 180.15)])
def test_zone_east_of_the_line_on_a_path_past_180(a, b):
    assert routing._seg_crosses_poly(LAT, a, LAT, b, [EAST])


def _plain_pt_to_seg(plat, plon, alat, alon, blat, blon):
    coslat = math.cos(math.radians(alat))
    px, py = (plon - alon) * 60.0 * coslat, (plat - alat) * 60.0
    bx, by = (blon - alon) * 60.0 * coslat, (blat - alat) * 60.0
    L2 = bx * bx + by * by
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, (px * bx + py * by) / L2))
    return math.hypot(px - bx * t, py - by * t)


def test_ordinary_course_same_numbers():
    pts = [(44.0 + i * 0.013, -82.0 + (i % 7) * 0.021) for i in range(40)]
    for (pa, po), (aa, ao), (ba, bo) in zip(pts, pts[1:], pts[2:]):
        assert routing._pt_to_seg_nm(pa, po, aa, ao, ba, bo) == _plain_pt_to_seg(pa, po, aa, ao,
                                                                                ba, bo)
    ring = [(-82.0, 44.1), (-81.9, 44.1), (-81.9, 44.2), (-82.0, 44.2)]
    assert routing._ring_near(ring, -81.95) is ring
    assert routing._seg_crosses_poly(44.0, -81.95, 44.15, -81.95, [ring])
    assert not routing._seg_crosses_poly(44.0, -82.05, 44.3, -82.05, [ring])


# --- the deviation reader ------------------------------------------------------------------------
PATH = [{"lat": LAT, "lon": 179.8, "t": 0}, {"lat": LAT, "lon": 180.2, "t": 3600},
        {"lat": LAT, "lon": 180.6, "t": 7200}]


@pytest.mark.parametrize("blon", [180.0, -180.0, 180.4, -179.6])
def test_deviation_projects_a_fix_given_either_way(blon):
    fix = deviation._project(LAT + 0.05, blon, PATH)
    assert fix["perp"] == pytest.approx(3.0, abs=0.01)
    assert fix["side"] == "left"
    expect = deviation._hav_nm(LAT, 179.8, LAT, navigator.near_lon(blon, 179.8))
    assert fix["along"] == pytest.approx(expect, abs=0.05)


def test_deviation_path_given_in_minus_180():
    path = [dict(p, lon=navigator.near_lon(p["lon"], 0.0)) for p in PATH]   # 179.8, -179.8, ..
    fix = deviation._project(LAT - 0.05, 180.0, path)
    assert fix["perp"] == pytest.approx(3.0, abs=0.01) and fix["side"] == "right"
    assert fix["idx"] == 0


# --- the plan-gap reader ---------------------------------------------------------------------------
def test_plan_promise_interpolates_across_the_line():
    pts = [{"t": 0, "tws": 10.0, "twd": 0.0, "lat": LAT, "lon": 179.9},
           {"t": 3600, "tws": 12.0, "twd": 10.0, "lat": LAT, "lon": -179.9}]
    p = plangap._promise_at(pts, 1800)
    assert p["lon"] == pytest.approx(180.0)
    pts[1]["lon"] = 180.1
    assert plangap._promise_at(pts, 1800)["lon"] == pytest.approx(180.0)


def test_a_zone_across_180_doesnt_block_a_leg_at_greenwich():
    # Codex on #441: a zone at 179.98..-179.98 read as spanning the globe blocked legs at 0
    ring = [(179.98, -1.0), (-179.98, -1.0), (-179.98, 1.0), (179.98, 1.0)]
    assert not routing._seg_crosses_poly(0.0, -0.5, 0.0, 0.5, [ring])
    assert routing._seg_crosses_poly(0.0, 179.9, 0.0, -179.9, [ring])

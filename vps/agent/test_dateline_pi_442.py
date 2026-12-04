"""#442: the Pi's AIS / fleet position maths, the weather nearest-cell distance and the route_leg
path across 180°.

AIS targets, fleet boats and forecast cells across the line are near, not a globe away. A Pi
route leg (and the re-route's chain of legs) runs on ONE longitude axis, the start's, so its path
never mixes 179.9 and -179.9; the GPS export wraps it back to -180..180 for the plotter. An
ordinary position gives the same numbers as before (checked against the old formulas).
No network, no files.
"""
import math
import time

import pytest

from app import ais, deviation, fleet, gpsout, navigator, reoptimize, routing, weather

LAT = 10.0
NM_PER_DEG = 60.0 * math.cos(math.radians(LAT))
ORDINARY = [(44.0 + i * 0.013, -82.0 + (i % 7) * 0.021) for i in range(40)]


# --- the old formulas, for "same numbers as before" ------------------------------------------------
def _old_enu(lat0, lon0, lat, lon):
    return (lon - lon0) * 60.0 * math.cos(math.radians(lat0)), (lat - lat0) * 60.0


def _old_reckon(lat, lon, sog, cog, age_s):
    ve, vn = ais._vel_nm_h(sog, cog)
    h = age_s / 3600.0
    return (lat + vn * h / 60.0,
            lon + ve * h / (60.0 * max(0.01, math.cos(math.radians(lat)))))


# --- AIS ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("own,tgt", [(179.99, -179.99), (-179.99, 179.99), (179.99, 180.01)])
def test_ais_target_across_the_line_is_close(own, tgt):
    de, dn = ais._enu_nm(LAT, own, LAT, tgt)
    assert dn == 0.0
    assert abs(de) == pytest.approx(0.02 * NM_PER_DEG, abs=1e-6)
    assert (de > 0) == (navigator.near_lon(tgt, own) > own)


def test_ais_cpa_across_the_line():
    own = {"lat": LAT, "lon": 179.99, "sog": 6.0, "cog": 90.0}
    tgt = {"lat": LAT, "lon": -179.99, "sog": 6.0, "cog": 270.0}
    rng, brg, cpa, tcpa, closing = ais._cpa(own, tgt)
    assert rng == pytest.approx(0.02 * NM_PER_DEG, abs=1e-6)
    assert brg == pytest.approx(90.0)
    assert closing and cpa == pytest.approx(0.0, abs=1e-6) and tcpa > 0


def test_ais_ordinary_same_numbers():
    for (a, b), (c, d) in zip(ORDINARY, ORDINARY[1:]):
        assert ais._enu_nm(a, b, c, d) == _old_enu(a, b, c, d)
        assert ais._dead_reckon(a, b, 7.3, 123.0, 95.0) == _old_reckon(a, b, 7.3, 123.0, 95.0)


def test_dead_reckon_across_the_line_stays_in_range():
    lat, lon = ais._dead_reckon(LAT, 179.99, 6.0, 90.0, 600.0)      # 1 nm east, over the line
    assert -180.0 <= lon < -179.0
    assert navigator.near_lon(lon, 179.99) == pytest.approx(179.99 + 1.0 / NM_PER_DEG)
    lat, lon = ais._dead_reckon(LAT, -179.99, 6.0, 270.0, 600.0)
    assert -180.0 <= lon <= 180.0 and lon > 179.0


# --- fleet -------------------------------------------------------------------------------------------
def test_fleet_frame_across_the_line():
    de, dn = fleet._nm(LAT, 179.9, LAT, -179.9)
    assert de == pytest.approx(0.2 * NM_PER_DEG, abs=1e-6) and dn == 0.0
    de, _ = fleet._nm(LAT, -179.9, LAT, 179.9)
    assert de == pytest.approx(-0.2 * NM_PER_DEG, abs=1e-6)


def test_fleet_ordinary_same_numbers():
    o = ORDINARY[0]
    for p in ORDINARY:
        assert fleet._nm(o[0], o[1], p[0], p[1]) == _old_enu(o[0], o[1], p[0], p[1])


# --- weather -----------------------------------------------------------------------------------------
def test_cell_past_180_is_its_twin():
    assert weather._cell(LAT, 180.12) == weather._cell(LAT, -179.88) == (LAT, -179.9)
    assert weather._cell(LAT, -180.12) == weather._cell(LAT, 179.88) == (LAT, 179.9)
    for a, b in ORDINARY:
        assert weather._cell(a, b) == (round(a, 1), round(b, 1))


def _cell_entry(tws, twd):
    now = time.time()
    return {"fetched": now, "hours": [(now - 3600, tws, twd), (now + 3600, tws, twd)]}


@pytest.mark.parametrize("qlon", [179.98, -179.98, 180.02])
def test_nearest_cell_across_the_line(monkeypatch, qlon):
    monkeypatch.setattr(weather, "_cache", {(LAT, -180.0): _cell_entry(11.0, 45.0),
                                            (LAT + 0.1, 179.0): _cell_entry(22.0, 200.0)})
    w, fresh, _age = weather.nearest_cached_wind(LAT, qlon, time.time())
    assert fresh and w is not None and w[0] == pytest.approx(11.0)


def test_nearest_cell_ordinary_unchanged(monkeypatch):
    monkeypatch.setattr(weather, "_cache", {(44.0, -82.0): _cell_entry(11.0, 45.0),
                                            (44.1, -82.1): _cell_entry(22.0, 200.0)})
    assert weather.nearest_cached_wind(44.02, -82.03, time.time())[0][0] == pytest.approx(11.0)
    assert weather.nearest_cached_wind(44.08, -82.07, time.time())[0][0] == pytest.approx(22.0)


# --- route_leg ---------------------------------------------------------------------------------------
@pytest.fixture
def boat(monkeypatch):
    """6 kn at any TWA of 40° or more; a 12 kn wind from the north everywhere."""
    monkeypatch.setattr(routing, "_polar_speed", lambda tws, twa: 6.0 if twa >= 40 else 0.0)
    return lambda la, lo, t: (12.0, 0.0)


def _one_axis(path):
    return all(abs(b["lon"] - a["lon"]) < 1.0 for a, b in zip(path, path[1:]))


@pytest.mark.parametrize("slon,dlon,end", [(179.9, -179.9, 180.1), (-179.9, 179.9, -180.1),
                                          (179.9, 180.1, 180.1)])
def test_route_leg_across_the_line_on_one_axis(boat, slon, dlon, end):
    leg = routing.route_leg(LAT, slon, LAT, dlon, boat, 0.0)
    assert leg["reached"]
    assert leg["path"][0]["lon"] == slon
    assert leg["path"][-1]["lon"] == pytest.approx(end)
    assert _one_axis(leg["path"])
    assert leg["sailed_nm"] == pytest.approx(leg["direct_nm"], rel=0.05)
    assert leg["direct_nm"] == pytest.approx(0.2 * NM_PER_DEG, rel=0.01)


def test_route_leg_ordinary_ends_at_the_mark_as_given(boat):
    leg = routing.route_leg(44.0, -82.0, 44.0, -81.8, boat, 0.0)
    assert leg["reached"] and leg["path"][-1]["lon"] == -81.8
    assert navigator.near_lon(-81.8, -82.0) == -81.8


def test_chain_across_the_line_on_one_axis(boat):
    marks = [{"name": "A", "lat": LAT, "lon": 179.95}, {"name": "B", "lat": LAT, "lon": -179.95},
             {"name": "C", "lat": LAT, "lon": -179.85}]
    nav = {"route": "race"}
    wind = routing.WindField(False, (12.0, 0.0))
    out = reoptimize._chain(nav, marks, LAT, 179.85, wind, None, [], [])
    assert out["available"]
    path = out["path"]
    assert _one_axis(path)
    ends = [path[i]["lon"] for i in out["leg_end_idx"]]
    assert ends == pytest.approx([179.95, 180.05, 180.15])
    assert out["sailed_nm"] == pytest.approx(0.3 * NM_PER_DEG, rel=0.05)


# --- the readers of a route path ---------------------------------------------------------------------
def test_gps_export_wraps_to_range():
    path = [{"lat": LAT, "lon": 179.95, "t": 1}, {"lat": LAT, "lon": 180.05, "t": 2},
            {"lat": LAT, "lon": -180.2}]
    out = gpsout._wrap_path(path)
    assert [p["lon"] for p in out] == pytest.approx([179.95, -179.95, 179.8])
    assert out[0] is path[0] and out[1]["t"] == 2
    ordinary = [{"lat": a, "lon": b} for a, b in ORDINARY]
    assert all(x is y for x, y in zip(gpsout._wrap_path(ordinary), ordinary))


def test_deviation_reads_a_one_axis_route_against_a_plan_in_range():
    route = [{"lat": LAT, "lon": 179.9}, {"lat": LAT, "lon": 180.05}, {"lat": LAT, "lon": 180.2}]
    plan = [{"lat": LAT + 0.01, "lon": 179.8, "t": 0}, {"lat": LAT + 0.01, "lon": -179.8,
                                                         "t": 3600}]
    for p in route:
        fix = deviation._project(p["lat"], p["lon"], plan)
        assert fix and abs(fix["perp"]) == pytest.approx(0.6, abs=0.01)

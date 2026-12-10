"""#390: layline bounds and current-adjusted laylines in the engine's navigator.

Synthetic history, answers worked by hand:
  * bounds: TWD swinging 350..010 over 10 min -> the 10th..90th percentile 352..008; with a 45 deg
    beat the starboard layline from the mark spans 127..143 (180 + TWD - 45), port 217..233;
  * current: heading 000 at 6 kn through the water while the GPS tracks 6 north + 1 east = a 1 kn
    current setting 090. Starboard (315 at 6 kn) then makes good 322.6 over the ground, port 051.0;
  * no STW, no GPS track, a slow boat or a tiny current: no current-adjusted lines, and the note
    says why; old or thin history: no fan;
  * end to end on the engine: /navigator carries the fan and the ground lines on a beat.
"""
import math
import os
import sys
import tempfile
import time

import pytest

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "pi", "engine"))
_tmp = tempfile.mkdtemp()
os.environ["ENGINE_DB"] = os.path.join(_tmp, "engine", "engine.db")

from fastapi.testclient import TestClient  # noqa: E402

import engine_app  # noqa: E402
from app import datasource  # noqa: E402
from app import navigator as NAV  # noqa: E402

KN = 1.0 / 1.943844          # knots -> m/s, the archive's raw SI
NOW = 1_800_000_000.0


def near(a, b, tol=0.15):
    return a is not None and abs((a - b + 180.0) % 360.0 - 180.0) <= tol


class FakeSource:
    """series(path, minutes) from per-path functions of the second; one sample per second."""

    def __init__(self, fns, polar=None, now=NOW):
        self.fns, self.polar, self.now = fns, polar or [], now

    def series(self, path, minutes):
        fn = self.fns.get(path)
        if fn is None:
            return []
        n = int(minutes * 60)
        return [(self.now - n + i + 1, fn(i, n)) for i in range(n)]

    def polars_stw(self):
        return self.polar


def steady(deg=None, kn=None):
    v = math.radians(deg) if deg is not None else kn * KN
    return lambda i, n: v


def swing(i, n):
    """TWD 350..010 evenly over the window (radians)."""
    return math.radians((350.0 + 20.0 * i / (n - 1)) % 360.0)


def boat(current=True, stw=6.0, drift_e=1.0):
    cog, sog = (math.degrees(math.atan2(drift_e, stw)) % 360, math.hypot(drift_e, stw)) \
        if current else (0.0, stw)
    return {"navigation.headingTrue": steady(0.0), "navigation.speedThroughWater": steady(kn=stw),
            "navigation.courseOverGroundTrue": steady(cog),
            "navigation.speedOverGround": steady(kn=sog),
            "environment.wind.directionTrue": swing}


@pytest.fixture
def src(monkeypatch):
    def use(fns, polar=None, now=NOW):
        s = FakeSource(fns, polar, now)
        monkeypatch.setattr(NAV.datasource, "active", lambda: s)
        return s
    return use


def test_bounds_fan_from_the_measured_wind(src):
    src(boat())
    out = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)
    b = out["bounds"]
    assert near(b["twd_lo"], 352.0) and near(b["twd_hi"], 8.0)
    assert near(b["starboard_from_mark"][0], 127.0) and near(b["starboard_from_mark"][1], 143.0)
    assert near(b["port_from_mark"][0], 217.0) and near(b["port_from_mark"][1], 233.0)
    assert b["window_min"] == NAV.LAYLINE_BOUNDS_MIN and b["pct"] == NAV.LAYLINE_BOUNDS_PCT


def test_current_adjusted_laylines_with_a_known_current(src):
    src(boat())                                    # no polar: the measured 6 kn is the speed
    out = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)
    c = out["current"]
    assert near(c["set_deg"], 90.0) and abs(c["drift_kn"] - 1.0) < 0.02
    g = out["ground"]
    assert near(g["starboard_course"], 322.6) and near(g["port_course"], 51.0)
    assert near(g["starboard_from_mark"], 142.6) and near(g["port_from_mark"], 231.0)
    assert "current_note" not in out


def test_the_polar_speed_is_used_when_there_is_one(src):
    # polar 4 kn at 45 deg: starboard (-2.828 + 1, 2.828) -> 327.1 over the ground
    src(boat(), polar=[(12.0, 45.0, 4.0), (12.0, 90.0, 5.0)])
    g = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)["ground"]
    assert near(g["starboard_course"], math.degrees(math.atan2(-2.8284 + 1.0, 2.8284)) % 360, 0.2)


@pytest.mark.parametrize("drop,note", [
    ("navigation.speedThroughWater", "no heading or water speed"),
    ("navigation.courseOverGroundTrue", "no GPS track"),
])
def test_unknown_current_falls_back_to_plain_and_says_so(src, drop, note):
    fns = boat()
    del fns[drop]
    src(fns)
    out = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None and out["ground"] is None
    assert note in out["current_note"]
    assert out["bounds"] is not None               # the fan does not need the current


def test_no_current_and_a_slow_boat(src):
    src(boat(current=False))
    out = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None and out["current_note"] == "No current measured."
    src(boat(stw=0.5, drift_e=0.5))
    assert "too slow" in NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)["current_note"]


def test_gps_and_water_speed_from_different_parts_of_the_window_are_not_a_current(src):
    # Still water. The boat sails 350, tacks to 010 at 60% of the window. GPS reads 0..60% and the
    # last 5% (fresh, 65% covered); heading/STW read 40..100%. All four channels together only at
    # 40..60% and the last 5%, and there they agree: no current. Each pair averaged over its own
    # samples read the tack as a ~1 kn current and drew false solid laylines (Codex on #467).
    def part(spans, fn):
        return lambda i, n: fn(i, n) if any(lo <= i / n < hi for lo, hi in spans) else None
    course = lambda i, n: math.radians(350.0 if i / n < 0.6 else 10.0)     # noqa: E731
    fns = boat(current=False)
    fns.update({
        "navigation.courseOverGroundTrue": part([(0.0, 0.6), (0.95, 1.01)], course),
        "navigation.speedOverGround": part([(0.0, 0.6), (0.95, 1.01)], steady(kn=6.0)),
        "navigation.headingTrue": part([(0.4, 1.01)], course),
        "navigation.speedThroughWater": part([(0.4, 1.01)], steady(kn=6.0)),
    })
    src(fns)
    out = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None and out["ground"] is None, out
    assert "not enough readings" in out["current_note"]


def test_paired_readings_that_are_all_old_are_not_a_live_current(src):
    # A 1 kn current, all four channels together for the first 55% of the window. After that each
    # channel stays fresh but on its own seconds (never all four within 1 s): the newest paired
    # reading is over 2 min old, so no current lines (Codex round 2 on #467).
    def part(k, fn):
        return lambda i, n: fn(i, n) if i / n < 0.55 or i % 4 == k else None
    fns = boat()
    for k, path in enumerate(["navigation.headingTrue", "navigation.speedThroughWater",
                              "navigation.courseOverGroundTrue", "navigation.speedOverGround"]):
        fns[path] = part(k, fns[path])
    src(fns)
    out = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None and out["ground"] is None, out
    assert out["current_note"] == "Current unknown: readings too old."


def test_current_is_averaged_per_paired_reading(monkeypatch):
    # a known current with the GPS a fraction of a second behind the compass: still paired
    class Late(FakeSource):
        def series(self, path, minutes):
            rows = super().series(path, minutes)
            if path in ("navigation.courseOverGroundTrue", "navigation.speedOverGround"):
                rows = [(t - 0.4, v) for t, v in rows]
            return rows

    s = Late(boat())
    monkeypatch.setattr(NAV.datasource, "active", lambda: s)
    c = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)["current"]
    assert c and near(c["set_deg"], 90.0) and abs(c["drift_kn"] - 1.0) < 0.02


def test_old_history_gives_no_fan_and_no_current(src):
    src(boat(), now=NOW - 600)                     # the newest reading is 10 min old
    out = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)
    assert out["bounds"] is None and out["bounds_note"]
    assert out["current"] is None


def test_navigator_endpoint_carries_the_fan_and_ground_lines(src, monkeypatch):
    client = TestClient(engine_app.app)
    L, W = 44.0, 44.05
    d = {"race_id": "b", "name": "B", "courses": [{
        "id": "c", "start": {"lat": L, "lon": -82.0},
        "marks": [{"name": "Top", "type": "buoy", "lat": W, "lon": -82.0}],
        "finish": {"points": [{"lat": L, "lon": -82.0}]}}]}
    assert client.post("/course/load", json={"definition": d, "course_id": "c"}).json().get("loaded")
    now = time.time()
    monkeypatch.setattr(NAV, "_latest", lambda: {
        "lat": 44.001, "lon": -82.0, "twd": 0.0, "tws": 12.0, "heading": 0.0, "cog": None,
        "sog": None, "fix_t": now, "ages": {}})
    monkeypatch.setattr(NAV, "_best_angles", lambda tws: (45.0, 150.0))
    monkeypatch.setattr(NAV, "_smoothed_wind", lambda minutes=None: (None, None))
    real = datasource.active()

    class Mixed(FakeSource):                       # the real store, with synthetic series
        def __getattr__(self, k):
            return getattr(real, k)

    s = Mixed(boat(), now=now)
    monkeypatch.setattr(NAV.datasource, "active", lambda: s)
    client.post("/navigator/mark", json={"index": 1})
    nav = client.get("/navigator").json()
    assert nav["leg"]["type"] == "beat", nav
    lay = nav["leg"]["laylines"]
    assert lay["bounds"] and near(lay["bounds"]["twd_lo"], 352.0)
    assert lay["current"] and near(lay["ground"]["starboard_course"], 322.6)


# --- leeway (#469) -----------------------------------------------------------------------------
# A beat on starboard: wind from 045, heading 000 at 6 kn, 20 deg of heel. The generic model
# (coeff 10) gives 10 * 20 / 36 = 5.56 deg of leeway, so in still water the boat tracks 354.4 over
# the ground. Heading taken as the course through the water read that as a 0.58 kn current.
LEE = 10.0 * 20.0 / 36.0


def beat(heel=20.0, lee=None, drift_e=0.0, track=LEE, twd=45.0, hdg=0.0, stw=6.0):
    """A boat on `hdg` sliding `track` deg to port, plus `drift_e` kn of current setting east."""
    ce = stw * math.sin(math.radians(hdg - track)) + drift_e
    cn = stw * math.cos(math.radians(hdg - track))
    fns = {"navigation.headingTrue": steady(hdg), "navigation.speedThroughWater": steady(kn=stw),
           "navigation.courseOverGroundTrue": steady(math.degrees(math.atan2(ce, cn)) % 360),
           "navigation.speedOverGround": steady(kn=math.hypot(ce, cn)),
           "environment.wind.directionTrue": steady(twd)}
    if heel is not None:
        fns["navigation.attitude.roll"] = steady(heel)
    if lee is not None:
        fns["navigation.leewayAngle"] = steady(lee)
    return fns


@pytest.fixture(autouse=True)
def generic_boat(monkeypatch):
    """No boat profile: the generic leeway coefficient."""
    from app import boatinfo
    monkeypatch.setattr(boatinfo, "profile", lambda: None)
    monkeypatch.setattr(NAV, "LEEWAY_COEFF_DEFAULT", 10.0)


def test_still_water_upwind_with_leeway_is_not_a_current(src):
    src(beat())
    out = NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None and out["ground"] is None, out
    assert out["current_note"] == "No current measured."


def test_measured_leeway_is_used_when_the_boat_has_one(src):
    src(beat(heel=None, lee=-5.0, track=5.0))      # sign ignored: leeway is always to leeward
    out = NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None, out


def test_the_boat_profile_coefficient_is_used(src, monkeypatch):
    from app import boatinfo
    monkeypatch.setattr(boatinfo, "profile", lambda: {"leeway_coeff": 20.0})
    src(beat(track=2 * LEE))                         # twice the leeway: still no current
    assert NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)["current"] is None
    monkeypatch.setattr(boatinfo, "profile", lambda: None)
    c = NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)["current"]   # generic: half left as current
    assert c and abs(c["drift_kn"] - 6.0 * math.sin(math.radians(LEE))) < 0.03


def test_a_real_current_is_still_found_with_leeway_taken_off(src):
    src(beat(drift_e=1.0))
    c = NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)["current"]
    assert c and near(c["set_deg"], 90.0) and abs(c["drift_kn"] - 1.0) < 0.02, c
    assert c["leeway"] == "model" and c["rough"] is False


def test_upwind_with_no_heel_raises_the_floor_and_marks_it_rough(src):
    # no heel, no leeway sensor: 5.56 deg of leeway reads as 0.58 kn, under the rough floor
    src(beat(heel=None))
    out = NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None and out["current_note"] == "No current measured.", out
    # a real 1 kn current on top still shows, marked rough
    src(beat(heel=None, track=0.0, drift_e=1.0))
    c = NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)["current"]
    assert c and c["rough"] is True and c["leeway"] == "none" and abs(c["drift_kn"] - 1.0) < 0.02


def test_downwind_is_unaffected(src):
    # running: heading 180, wind from 000, no heel. A 0.5 kn current is over the normal floor.
    src(beat(heel=None, hdg=180.0, twd=0.0, track=0.0, drift_e=0.5))
    c = NAV._layline_extras(0.0, 12.0, 150.0, now=NOW)["current"]
    assert c and c["rough"] is False and abs(c["drift_kn"] - 0.5) < 0.02 and near(c["set_deg"], 90.0)


def test_rolling_downwind_is_not_read_as_leeway(src):
    # running at 6 kn with 20 deg of roll in still water: the heel model must not apply (#471)
    src(beat(heel=20.0, hdg=180.0, twd=0.0, track=0.0))
    out = NAV._layline_extras(0.0, 12.0, 150.0, now=NOW)
    assert out["current"] is None and out["current_note"] == "No current measured.", out
    # and a real current downwind with roll still reads true
    src(beat(heel=20.0, hdg=180.0, twd=0.0, track=0.0, drift_e=0.5))
    c = NAV._layline_extras(0.0, 12.0, 150.0, now=NOW)["current"]
    assert c and c["rough"] is False and abs(c["drift_kn"] - 0.5) < 0.02 and near(c["set_deg"], 90.0)


def test_a_reach_with_no_heel_is_rough_too(src):
    # TWA 100, no heel: 5 deg of leeway reads as ~0.52 kn, under the rough floor (#471 round 5)
    src(beat(heel=None, hdg=0.0, twd=100.0, track=5.0))
    out = NAV._layline_extras(100.0, 12.0, 100.0, now=NOW)
    assert out["current"] is None and out["current_note"] == "No current measured.", out


def test_a_wind_shift_across_the_bow_keeps_each_moment_on_its_own_side(src):
    # Still water, heading 000, 20 deg heel. The wind is 045 for 70% of the window (sliding to
    # port, tracking 354.4) and 315 for the rest (sliding to starboard, 005.6). One window-mean TWD
    # (about 022) slid every moment to port, and the last 30% read as 0.35 kn of false current
    # (Codex on #471): each moment must take the wind nearest it.
    def half(a, b):
        return lambda i, n: a(i, n) if i < 0.7 * n else b(i, n)
    port, stbd = beat(twd=45.0), beat(twd=315.0, track=-LEE)
    fns = dict(port)
    for k in ("environment.wind.directionTrue", "navigation.courseOverGroundTrue"):
        fns[k] = half(port[k], stbd[k])
    src(fns)
    out = NAV._layline_extras(0.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None and out["current_note"] == "No current measured.", out


def test_upwind_moments_with_no_heel_are_left_out_when_the_rest_are_enough(src):
    # Still water upwind, 10 deg of leeway at 6 kn. Heel reads for 51% of the window (the start
    # and the last few seconds, so the newest is fresh). Kept in, the other 49% carried 0.51 kn of
    # leeway as current: under the rough switch, over the plain floor (Codex round 2 on #471).
    # The heel moments alone cover enough: use only them.
    track = 10.0
    fns = beat(heel=track * 36.0 / 10.0, track=track)       # model: 10 * 36 / 36 = 10 deg
    roll = fns["navigation.attitude.roll"]
    fns["navigation.attitude.roll"] = lambda i, n: roll(i, n) if i < 0.51 * n or i >= n - 5 else None
    src(fns)
    out = NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)
    assert out["current"] is None and out["current_note"] == "No current measured.", out
    # a real 1 kn current on the same boat is found from the heel moments, and is not rough
    fns2 = beat(heel=track * 36.0 / 10.0, track=track, drift_e=1.0)
    fns2["navigation.attitude.roll"] = fns["navigation.attitude.roll"]
    src(fns2)
    c = NAV._layline_extras(45.0, 12.0, 45.0, now=NOW)["current"]
    assert c and c["rough"] is False and c["leeway"] == "model" and abs(c["drift_kn"] - 1.0) < 0.02, c

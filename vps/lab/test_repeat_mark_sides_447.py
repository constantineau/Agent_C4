"""#447: a course that rounds the same named mark twice, once to port and later to starboard,
rounds each one on its own side. The side used to be looked up by the mark's NAME, so the last
rounding's side won for both. It is now looked up by the mark's place in the course.

Made-up geometry and wind (no network, no chart data):
  Start (south) -> Twin, port (turn left, west) -> Other -> Twin again, starboard (turn right,
  south) -> Finish back at the start.
"""
import os
import tempfile

import pytest  # noqa: F401  (CI runs a file under pytest only when it imports pytest)

_tmp = tempfile.mkdtemp()
os.environ.setdefault("INGESTED_DIR", _tmp)
os.environ.pop("ANTHROPIC_API_KEY", None)

from app import optimizer as OPT  # noqa: E402
import polar_fixture  # noqa: E402
from shared import race_def  # noqa: E402

polar_fixture.install()
T0 = 1_780_000_000.0
S = (44.0, -82.0)
TWIN = (44.1, -82.0)
OTHER = (44.1, -82.15)

COURSE = {"race_id": "twice", "name": "Twice", "zones": [], "courses": [{
    "id": "c", "start": {"lat": S[0], "lon": S[1]},
    "marks": [{"name": "Twin", "type": "buoy", "lat": TWIN[0], "lon": TWIN[1], "rounding": "port"},
              {"name": "Other", "type": "buoy", "lat": OTHER[0], "lon": OTHER[1], "rounding": "none"},
              {"name": "Twin", "type": "buoy", "lat": TWIN[0], "lon": TWIN[1],
               "rounding": "starboard"}],
    "finish": {"points": [{"lat": S[0], "lon": S[1]}]}}]}


class WF:
    loaded = True

    def wind_at(self, lat, lon, t):
        return (12.0, 200.0)

    def detail_at(self, lat, lon, t):
        return {"tws": 12.0, "twd": 200.0, "confidence": 1.0}

    def status(self):
        return {"models": []}


def test_sides_are_per_rounding_not_per_name():
    marks, _skip, _cid = race_def.course_to_marks(COURSE, "c")
    sides = race_def.course_sides(COURSE, "c")
    assert [(n, sides[s]) for s, n, _a, _o in marks] == [
        ("Start", "none"), ("Twin", "port"), ("Other", "none"), ("Twin", "starboard"),
        ("Finish", "none")]


def test_sides_skip_islands_and_unplaced_marks_like_the_marks_do():
    d = {"courses": [{"id": "c", "start": {"lat": 44.0, "lon": -82.0}, "marks": [
        {"name": "Rock", "type": "island", "lat": 44.05, "lon": -82.0, "rounding": "port"},
        {"name": "Lost", "type": "buoy", "rounding": "port"},
        {"name": "G", "type": "gate", "lat": 44.1, "lon": -82.0, "lat2": 44.1, "lon2": -81.9,
         "rounding": "gate"},
        {"name": "A", "type": "buoy", "lat": 44.2, "lon": -82.0, "rounding": "starboard"}],
        "finish": {"points": [{"lat": 44.3, "lon": -82.0}, {"lat": 44.3, "lon": -81.9}]}}]}
    marks, skipped, _ = race_def.course_to_marks(d, "c")
    sides = race_def.course_sides(d, "c")
    assert skipped == ["Lost"]
    assert sorted(sides) == [s for s, *_ in marks]
    assert [sides[s] for s, *_ in marks] == ["none", "gate", "starboard", "none"]


def _leg(r, k):
    ends = r["leg_end_idx"]
    pts = [(p["lat"], p["lon"]) for p in r["path"]]
    return pts[(0 if k == 0 else ends[k - 1]):ends[k] + 1]


def test_each_rounding_of_a_repeated_mark_is_routed_on_its_own_side():
    r = OPT.optimize_course(COURSE, "c", T0, WF(), avoid=False, emit_exploration=False)
    assert r["available"] and r["complete"], r.get("note")
    assert len(r["leg_end_idx"]) == 4
    around_1 = _leg(r, 0) + _leg(r, 1)[1:]          # in to and out of the first rounding
    around_2 = _leg(r, 2) + _leg(r, 3)[1:]          # ... and the second
    assert not OPT._wrong_side(around_1, *TWIN, "port"), "first rounding left Twin to starboard"
    assert not OPT._wrong_side(around_2, *TWIN, "starboard"), "second rounding left Twin to port"
    # this geometry really tells the sides apart: each rounding would fail the other side's check
    assert OPT._wrong_side(around_1, *TWIN, "starboard")
    assert OPT._wrong_side(around_2, *TWIN, "port")
    # and the route's own side check agrees
    assert not [p for p in r["safety"]["problems"] if p["code"] == "side"], r["safety"]["problems"]


# a hand-drawn path: Twin left to port going north then west, and to starboard going east then south
PATH = [S, (44.1, -81.995), (44.104, -82.0), OTHER, (44.104, -82.0), (44.1, -81.995), S]
ENDS = [2, 3, 5, 6]


def _safety(path):
    marks, _skip, _cid = race_def.course_to_marks(COURSE, "c")
    full = [{"lat": a, "lon": o, "t": T0} for a, o in path]
    return OPT.route_safety(COURSE, "c", marks, full, ENDS, None, None, None, False)


def test_route_check_judges_each_rounding_by_its_own_side():
    assert not [p for p in _safety(PATH)["problems"] if p["code"] == "side"]


def test_route_check_still_catches_a_wrong_rounding_of_the_repeated_mark():
    # the second rounding passes Twin to port (west side) instead of starboard
    bad = PATH[:4] + [(44.104, -82.0), (44.1, -82.005), S]
    side = [p for p in _safety(bad)["problems"] if p["code"] == "side"]
    assert [p["mark"] for p in side] == ["Twin"]

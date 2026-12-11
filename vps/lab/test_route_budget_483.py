"""#483 (c): the route's time budget grows with the course.

The Resolution presets budget 60 / 90 / 200 s whatever the course. A leg's search grows about with
the square of its length, so a long ocean leg could stop on "time budget" before it finished. Now a
course keeps the preset up to BUDGET_REF_NM (as the root of its summed squared legs) and gets the
preset times (that / BUDGET_REF_NM) squared past it, capped at BUDGET_MAX_S. A budget the caller
pins (the playbook fan, the per-model fan) is left alone. The Orin scales its own cap the same way
(pi/orin/reroute/test_reroute.py).
"""
import math

import pytest

from app import optimizer as OPT

import polar_fixture  # noqa: E402

polar_fixture.install()     # bare optimizer calls route on sr33's own polar (#303)


class WF:
    loaded = True

    def wind_at(self, lat, lon, t):
        return (12.0, 0.0)

    def detail_at(self, lat, lon, t):
        return {"tws": 12.0, "twd": 0.0, "confidence": 1.0}

    def status(self):
        return {"models": []}


def course(*pts):
    """A course through `pts` (lat, lon): start, marks, finish."""
    (slat, slon), *mid, (flat, flon) = pts
    return {"courses": [{"id": "x", "start": {"lat": slat, "lon": slon},
                         "marks": [{"name": f"M{i}", "type": "buoy", "lat": a, "lon": o,
                                    "rounding": "none"} for i, (a, o) in enumerate(mid, 1)],
                         "finish": {"points": [{"lat": flat, "lon": flon}]}}]}


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    monkeypatch.setattr(OPT, "BUDGET_REF_NM", 250.0)
    monkeypatch.setattr(OPT, "BUDGET_MAX_S", 3600.0)


@pytest.mark.parametrize("legs", [[], [1.0], [10.0, 10.0], [250.0], [30.0] * 60])
def test_short_courses_keep_the_preset(legs):
    # sixty 30 nm legs (1800 nm in all) are still short legs: the root of their squares is 232 nm
    assert OPT.scaled_budget_s(90, legs) == 90.0


def test_a_long_leg_scales_with_its_square():
    assert OPT.scaled_budget_s(90, [500.0]) == pytest.approx(360.0)
    assert OPT.scaled_budget_s(60, [300.0, 400.0]) == pytest.approx(60 * 4.0)   # root of squares 500


def test_capped_and_never_below_the_preset():
    assert OPT.scaled_budget_s(200, [5000.0]) == 3600.0
    assert OPT.scaled_budget_s(5000, [5000.0]) == 5000.0       # a preset above the cap stays


def test_off_when_the_reference_is_zero(monkeypatch):
    monkeypatch.setattr(OPT, "BUDGET_REF_NM", 0.0)
    assert OPT.scaled_budget_s(90, [2000.0]) == 90.0


def test_course_budget_reads_the_course_and_from_mark():
    # ~600 nm north, then ~6 nm east: about 600 nm in squares
    d = course((40.0, -60.0), (50.0, -60.0), (50.0, -59.85))
    full = OPT.course_budget_s(d, "x", 90)
    assert full == pytest.approx(90 * (600.0 / 250.0) ** 2, rel=0.01)
    assert OPT.course_budget_s(d, "x", 90, from_mark=1) == 90.0     # only the short leg left


def test_a_short_course_routes_on_the_preset_budget():
    d = course((44.0, -82.0), (44.0, -81.9), (44.1, -81.9))
    r = OPT.optimize_course(d, "x", 0, WF(), avoid=False, emit_exploration=False, resolution="fast")
    assert r["complete"] is True
    assert r["time_budget_s"] == OPT.RESOLUTIONS["fast"]["budget"]


def test_a_long_course_gets_the_scaled_budget(monkeypatch):
    seen = {}
    real = OPT.route_leg

    def spy(*a, deadline=None, **k):
        seen.setdefault("left", deadline - OPT.time.time())
        return real(*a, deadline=deadline, **k)

    monkeypatch.setattr(OPT, "route_leg", spy)
    monkeypatch.setattr(OPT, "BUDGET_REF_NM", 2.0)     # a ~8.5 nm course counts as long here
    d = course((44.0, -82.0), (44.1, -82.0), (44.1, -81.82))
    r = OPT.optimize_course(d, "x", 0, WF(), avoid=False, emit_exploration=False, resolution="fast")
    want = OPT.course_budget_s(d, "x", 60)
    assert want > 60
    assert r["time_budget_s"] == round(want)
    assert math.isclose(seen["left"], want, abs_tol=5)


def test_a_pinned_budget_is_left_alone(monkeypatch):
    monkeypatch.setattr(OPT, "BUDGET_REF_NM", 2.0)
    d = course((44.0, -82.0), (44.1, -82.0), (44.1, -81.82))
    r = OPT.optimize_course(d, "x", 0, WF(), avoid=False, emit_exploration=False,
                            resolution="fast", time_budget_s=30)
    assert r["time_budget_s"] == 30

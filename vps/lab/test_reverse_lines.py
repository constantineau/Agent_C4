"""#479 part 1: reverse isochrone lines (lines of equal time to finish from the reverse grid).

Made-up wind (no network), the test polar via polar_fixture:
  1) contours: marching squares on small hand grids (a straight line, a ring, holes, a saddle);
  2) line spacing from the route's length;
  3) optimize_course: off by default (no keys); "lines" sends lines and no band; "both" sends
     both, and the band is the same as the band alone; time to finish is ~ the route's at the
     start and ~0 at the finish, and grows away from the mark.
"""
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ.setdefault("INGESTED_DIR", _tmp)
os.environ.pop("ANTHROPIC_API_KEY", None)

from app import criticality as CRIT  # noqa: E402
from app import optimizer as OPT  # noqa: E402
import polar_fixture  # noqa: E402

polar_fixture.install()
T0 = 1_780_000_000.0
S = (44.0, -82.0)
M = (44.25, -82.0)


class WF:
    loaded = True

    def __init__(self, tws=12.0, twd=0.0):
        self.tws, self.twd = tws, twd

    def wind_at(self, lat, lon, t):
        return (self.tws, self.twd)

    def detail_at(self, lat, lon, t):
        return {"tws": self.tws, "twd": self.twd, "confidence": 1.0}

    def status(self):
        return {"models": []}


COURSE = {"race_id": "rl", "name": "RL", "zones": [], "courses": [{
    "id": "c", "start": {"lat": S[0], "lon": S[1]},
    "marks": [{"name": "Top", "type": "buoy", "lat": M[0], "lon": M[1], "rounding": "none"}],
    "finish": {"points": [{"lat": 44.25, "lon": -81.8}]}}]}


def test_straight_contour_across_a_ramp():
    nx, ny = 4, 3
    vals = [float(i) for j in range(ny) for i in range(nx)]      # value = column
    got = CRIT.contours(vals, nx, ny, [1.5])[1.5]
    assert len(got) == 1, got
    pl = got[0]
    assert len(pl) == ny
    assert all(abs(x - 1.5) < 1e-9 for x, _y in pl)
    assert sorted(y for _x, y in pl) == [0, 1, 2]


def test_ring_around_a_peak_is_closed():
    nx = ny = 5
    vals = [max(abs(i - 2), abs(j - 2)) * 1.0 for j in range(ny) for i in range(nx)]
    got = CRIT.contours(vals, nx, ny, [1.5])[1.5]
    assert len(got) == 1
    pl = got[0]
    assert pl[0] == pl[-1], "a ring closes on itself"
    assert len(pl) == 13, "12 cells around the peak, one segment each"


def test_holes_break_lines():
    nx, ny = 4, 3
    vals = [float(i) for j in range(ny) for i in range(nx)]
    vals[1 * nx + 1] = None                                         # a hole on the line
    # both cells the 1.5 line crosses (columns 1-2, rows 0-1 and 1-2) touch the hole: no line
    assert CRIT.contours(vals, nx, ny, [1.5])[1.5] == []
    # the 0.5 line (columns 0-1) loses the same two cells: nothing; the 2.5 line keeps its own
    assert CRIT.contours(vals, nx, ny, [0.5])[0.5] == []
    assert CRIT.contours(vals, nx, ny, [2.5])[2.5] == [[(2.5, 0.0), (2.5, 1.0), (2.5, 2.0)]]
    assert CRIT.contours([None] * 9, 3, 3, [1.0])[1.0] == []


def test_saddle_splits_by_the_centre():
    # a=0 b=1 / d=1 c=0: centre 0.5 >= 0.4, so b and d join through the middle (a, c cut off)
    vals = [0.0, 1.0, 1.0, 0.0]
    got = CRIT.contours(vals, 2, 2, [0.4])[0.4]
    assert len(got) == 2
    for pl in got:                              # each line cuts off one low corner: a or c
        xs = [x for x, _ in pl]
        ys = [y for _, y in pl]
        assert (max(xs) < 0.5 and max(ys) < 0.5) or (min(xs) > 0.5 and min(ys) > 0.5), pl


@pytest.mark.parametrize("minutes,step", [(60, 15), (240, 15), (241, 30), (720, 30),
                                          (2000, 60), (3 * 24 * 60, 120), (None, 15)])
def test_line_step_from_route_length(minutes, step):
    assert CRIT.line_step_min(minutes) == step


def test_optimize_course_lines_opt_in():
    off = OPT.optimize_course(COURSE, "c", T0, WF(), avoid=False, emit_exploration=False)
    assert "reverse_lines" not in off and "criticality" not in off
    only = OPT.optimize_course(COURSE, "c", T0, WF(), avoid=False, emit_exploration=False,
                               criticality="lines")
    assert only["finish_epoch"] == off["finish_epoch"], "the route itself doesn't change"
    assert "criticality" not in only, "lines alone: no band"
    rl = only["reverse_lines"]
    total = (only["finish_epoch"] - only["start_epoch"]) / 60.0
    assert rl["step_min"] == CRIT.line_step_min(total)
    assert rl["finish_epoch"] == only["finish_epoch"]
    assert [lg["to"] for lg in rl["legs"]] == [lg["to"] for lg in only["legs"]]
    for lg in rl["legs"]:
        assert len(lg["to_finish_min"]) == lg["nx"] * lg["ny"]
        assert lg["lines"], "every leg has lines"
        for ln in lg["lines"]:
            assert ln["min"] % rl["step_min"] == 0 and len(ln["path"]) >= 2
    # time to finish at the start ~ the route's time; it shrinks toward the finish
    first = rl["legs"][0]

    def ttf(lg, lat, lon):
        i = round((lon - lg["lon0"]) / lg["dlon"])
        j = round((lat - lg["lat0"]) / lg["dlat"])
        return lg["to_finish_min"][j * lg["nx"] + i]
    at_start = ttf(first, *S)
    assert at_start is not None and 0.8 * total <= at_start <= 1.2 * total, (at_start, total)
    near_mark = ttf(first, M[0] - 0.02, M[1])
    assert near_mark < at_start
    last = rl["legs"][-1]
    assert min(v for v in last["to_finish_min"] if v is not None) < 0.2 * total

    both = OPT.optimize_course(COURSE, "c", T0, WF(), avoid=False, emit_exploration=False,
                               criticality="both")
    band = OPT.optimize_course(COURSE, "c", T0, WF(), avoid=False, emit_exploration=False,
                               criticality=True)
    assert "reverse_lines" not in band
    assert both["reverse_lines"]["legs"] and both["criticality"]["legs"]
    for a, b in zip(both["criticality"]["legs"], band["criticality"]["legs"]):
        assert "to_mark_min" not in a
        # the wider reverse search can only find more (or earlier-pruned) points: where the band
        # alone has a value, it is the same
        diff = [(k, x, y) for k, (x, y) in enumerate(zip(a["loss_min"], b["loss_min"]))
                if y is not None and (x is None or abs(x - y) > 0.05)]
        assert not diff, diff[:5]


def test_lines_follow_the_grid_values():
    """Every point of a line sits where the grid's time to finish equals the line's minutes."""
    r = OPT.optimize_course(COURSE, "c", T0, WF(), avoid=False, emit_exploration=False,
                            criticality="lines")
    lg = r["reverse_lines"]["legs"][0]
    nx = lg["nx"]
    for ln in lg["lines"][:5]:
        for lat, lon in ln["path"]:
            x = (lon - lg["lon0"]) / lg["dlon"]
            y = (lat - lg["lat0"]) / lg["dlat"]
            # a line point sits on a grid edge: its two ends bracket the value
            if abs(x - round(x)) < 1e-3:
                ends = [(round(x), int(y)), (round(x), int(y) + 1)]
            else:
                ends = [(int(x), round(y)), (int(x) + 1, round(y))]
            corners = [lg["to_finish_min"][j * nx + i] for i, j in ends]
            assert None not in corners
            assert min(corners) - 0.2 <= ln["min"] <= max(corners) + 0.2, (ln["min"], corners)


def test_unknown_mode_adds_nothing():
    assert CRIT.course_result("nope", None, None, [], T0, T0 + 60) == {}
    assert CRIT.course_result("lines", None, None, None, T0, T0 + 60) == {"reverse_lines": None}
    assert CRIT.course_result(True, None, None, None, T0, T0 + 60) == {"criticality": None}


def test_incomplete_route_gets_a_note_not_lines(monkeypatch):
    """A route that stops short of a mark: its end is where it stalled, not the finish, so time
    to it isn't time to finish. No lines, a note instead; the band (if asked) is unaffected."""
    assert CRIT.course_result("lines", None, None, [], T0, T0 + 60, complete=False) == \
        {"reverse_lines": {"note": CRIT.LINES_INCOMPLETE, "legs": []}}
    seen = {}
    real = CRIT.course_bands

    def spy(*a, **kw):
        seen["lines"] = kw.get("lines")
        return real(*a, **kw)
    monkeypatch.setattr(CRIT, "course_bands", spy)
    out = CRIT.course_result("both", WF(), None, [], T0, T0 + 60, complete=False)
    assert seen["lines"] is False, "no wider reverse search for lines that won't be sent"
    assert out["reverse_lines"]["note"] == CRIT.LINES_INCOMPLETE
    assert out["criticality"]["legs"] == []


class _WFNoWindUp(WF):
    """Wind only south of 44.1: the beat to Top stalls, the route stops short."""

    def wind_at(self, lat, lon, t):
        return (self.tws, self.twd) if lat < 44.1 else None


def test_optimize_course_incomplete_says_so():
    r = OPT.optimize_course(COURSE, "c", T0, _WFNoWindUp(), avoid=False, emit_exploration=False,
                            criticality="lines")
    if r.get("complete", True):
        pytest.skip("this made-up wind didn't stall the route")
    assert r["reverse_lines"] == {"note": CRIT.LINES_INCOMPLETE, "legs": []}


def test_optimize_course_passes_completeness(monkeypatch):
    seen = {}
    real = CRIT.course_result

    def spy(*a, **kw):
        seen["complete"] = kw.get("complete")
        return real(*a, **kw)
    monkeypatch.setattr(CRIT, "course_result", spy)
    r = OPT.optimize_course(COURSE, "c", T0, WF(), avoid=False, emit_exploration=False,
                            criticality="lines")
    assert r["complete"] and seen["complete"] is True

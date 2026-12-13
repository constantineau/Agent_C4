"""#501 part 3: the router follows the sail chart, and says what that costs.

Single source, part 1: with no race lock the boat's current chart routes ("Unlocked chart v7");
a lock still wins.

Cole's decision: a step may only fly a sail whose chart shape holds that step's TWS/TWA; inside
an overlap the faster polar sail of the allowed ones; a cell no shape covers flies the polar's
best sail and the route says so. #483's peel cost and hold rule still apply. Without a locked
chart the route is exactly what it was, to the second. The Lab routes the course once more on
the polar alone (same loaded wind) to say "Chart costs N min vs polar". The playbook routes on
the race's lock (the copy it freezes); the debrief's best route on the copy frozen with the
playbook, never the lock as it stands now.
"""
import json
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ.setdefault("INGESTED_DIR", _tmp)
HERE = os.path.dirname(os.path.abspath(__file__))

from app import optimizer as OPT  # noqa: E402
from app import routerun  # noqa: E402
from app.current import ZeroCurrent  # noqa: E402
from app.wave import ZeroWave  # noqa: E402
from shared import chart_route as CR  # noqa: E402

import polar_fixture  # noqa: E402

polar_fixture.install()     # bare optimizer calls route on sr33's own polar (#303)

SLAT, SLON = 44.0, -82.0
RUN = (SLAT - 10.0 / 60.0, SLON)        # 10 nm dead downwind in a northerly


class Const:
    """Steady wind (12 kn from the north by default)."""
    loaded = True

    def __init__(self, tws=12.0, twd=0.0):
        self.tws, self.twd = tws, twd

    def wind_at(self, lat, lon, t):
        return (self.tws, self.twd)

    def detail_at(self, lat, lon, t):
        return {"tws": self.tws, "twd": self.twd, "confidence": 0.8}

    def status(self):
        return {"models": [], "loaded": True}


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


def chart(*sails, locked=True, version=3, boat_id="sr33"):
    c = {"version": version, "sails": [{"name": n, "color": "#336699", "polygon": p}
                                       for n, p in sails]}
    if locked:
        c["locked"] = {"race_id": "r1", "race_name": "Race 1", "at": 1, "boat_id": boat_id}
    return c


def course(dlat, dlon, **extra):
    return dict({"courses": [{"id": "x", "start": {"lat": SLAT, "lon": SLON}, "marks": [],
                              "finish": {"points": [{"lat": dlat, "lon": dlon}]}}]}, **extra)


def opt(definition=None, wf=None, **kw):
    d = definition or course(*RUN)
    return OPT.optimize_course(d, "x", 0, wf or Const(), avoid=False, emit_exploration=False,
                               resolution="fast", **kw)


def flown(r):
    return {s["sail"] for s in r.get("sail_plan") or []}


def same_route(a, b):
    return (a["finish_epoch"] == b["finish_epoch"] and a["path"] == b["path"]
            and a["sail_plan"] == b["sail_plan"] and a["legs"] == b["legs"]
            and a["total_peels"] == b["total_peels"])


ONLY_J1 = chart(("J1", sq(0, 180, 0, 40)))
UPWIND_ONLY = chart(("J1", sq(0, 90, 0, 40)))
NO_S1 = chart(("J1", sq(0, 180, 0, 40)), ("A3", sq(90, 180, 0, 40)))
OVERLAP = chart(("J1", sq(0, 100, 0, 40)), ("A3", sq(90, 180, 0, 40)), ("S1", sq(90, 180, 0, 40)))


# ---- no chart: the route is exactly what it was -------------------------------------------------
def test_no_chart_gives_an_identical_route():
    before = opt()
    assert before["available"] and before["complete"] and "sail_chart" not in before
    for kw in ({"sail_chart": None},
               {"sail_chart": {"version": 1, "sails": "nonsense", "locked": {"race_id": "r"}}}):
        r = opt(**kw)
        assert same_route(r, before), kw
        assert "sail_chart" not in r
    with OPT.route_chart(None):
        assert same_route(opt(), before)


def test_a_lock_on_the_race_definition_is_never_read_by_the_router():
    """The router reads only the chart it is handed (the playbook's frozen copy in the debrief),
    never `definition["sail_chart"]`, the race's lock as it stands now."""
    before = opt()
    r = opt(course(*RUN, sail_chart=ONLY_J1))
    assert same_route(r, before) and "sail_chart" not in r


def test_an_injected_polar_never_takes_our_chart():
    """The fleet retro routes other boats on their own cert polar: our chart isn't theirs."""
    P = OPT.POL.polars_stw()
    a = opt(polar=P)
    b = opt(polar=P, sail_chart=ONLY_J1)
    assert same_route(a, b) and "sail_chart" not in b


# ---- a chart that forbids the polar's best sail ----------------------------------------------
def test_a_chart_that_forbids_the_polar_sail_makes_the_route_fly_the_chart_sail():
    free = opt()
    assert "S1" in flown(free), "fixture drifted: the polar no longer runs under S1"
    r = opt(sail_chart=ONLY_J1)
    assert r["complete"] and flown(r) == {"J1"}
    assert r["finish_epoch"] > free["finish_epoch"]           # the jib is slower downwind
    sc = r["sail_chart"]
    assert sc["version"] == 3 and sc["label"] == "Locked for Race 1 (v3)"
    assert sc["forced"] and sc["forced"][0]["sail"] == "J1" and sc["forced"][0]["polar"] == "S1"
    t = sc["forced"][0]["text"]
    assert t.startswith("J1 at ") and " in 12 kn: polar says S1, " in t and t.endswith("kn faster.")
    assert sc["forced"][0]["lost_min"] > 0 and not sc["uncovered"]
    assert all(c["twa_min"] < c["twa_max"] <= 180 for c in sc["forced"])


def test_the_leg_sail_follows_the_chart():
    r = opt(sail_chart=ONLY_J1)
    assert all(lg["sail"] == "J1" for lg in r["legs"])


def test_peel_and_hold_still_apply_on_the_chart(monkeypatch):
    """#483: carrying a jib into a run where the chart allows only the A3 changes once (a peel,
    with its clock cost), and the A3 is then held."""
    monkeypatch.setattr(OPT, "SAIL_AWARE", True)
    P, SP = OPT.POL.polars_stw(), OPT.POL.sail_polars()
    only_a3 = chart(("J1", sq(0, 60, 0, 40)), ("A3", sq(60, 180, 0, 40)))
    with OPT.route_chart(only_a3):
        with OPT.boat_costs(peel_s=30):
            cheap = OPT.route_leg(Const(), P, SLAT, SLON, 0.0, *RUN, sail_polars=SP,
                                  start_sail="J1")
        with OPT.boat_costs(peel_s=330):
            dear = OPT.route_leg(Const(), P, SLAT, SLON, 0.0, *RUN, sail_polars=SP,
                                 start_sail="J1")
    assert cheap["sail_end"] == "A3" and cheap["peels"] >= 1
    assert {s["sail"] for s in cheap["sail_track"]} <= {"J1", "A3"}
    assert dear["eta"] - cheap["eta"] == pytest.approx(300.0 * dear["peels"], abs=1.0)


def test_a_held_sail_the_chart_forbids_is_changed():
    """The hold tolerance never keeps a sail the chart doesn't allow (A3 up, chart says S1)."""
    P, SP = OPT.POL.polars_stw(), OPT.POL.sail_polars()
    only_s1 = chart(("J1", sq(0, 90, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    with OPT.route_chart(only_s1):
        r = OPT.route_leg(Const(), P, SLAT, SLON, 0.0, *RUN, sail_polars=SP, start_sail="A3")
    assert r["sail_end"] == "S1" and r["peels"] >= 1


# ---- overlaps --------------------------------------------------------------------------------
def test_an_overlap_takes_the_faster_allowed_sail():
    """A3 and S1 both allowed downwind: the polar's S1 (faster) is flown, the route is the free
    one, and the chart cost nothing."""
    free = opt()
    r = opt(sail_chart=OVERLAP)
    assert same_route({k: v for k, v in r.items() if k != "sail_chart"}, free)
    assert r["sail_chart"]["forced"] == [] and r["sail_chart"]["uncovered"] == []


def test_an_overlap_without_the_polar_sail_takes_the_faster_of_the_others():
    """S1 not drawn: J1 and A3 overlap downwind; the A3 is faster there, so the A3 is flown."""
    r = opt(sail_chart=NO_S1)
    assert "A3" in flown(r) and "S1" not in flown(r)
    assert r["finish_epoch"] < opt(sail_chart=ONLY_J1)["finish_epoch"]
    assert any(c["sail"] == "A3" and c["polar"] == "S1" for c in r["sail_chart"]["forced"])


# ---- uncovered cells -------------------------------------------------------------------------
def test_an_uncovered_cell_falls_back_to_the_polar_and_says_so():
    free = opt()
    r = opt(sail_chart=UPWIND_ONLY)
    assert same_route({k: v for k, v in r.items() if k != "sail_chart"}, free)
    sc = r["sail_chart"]
    assert sc["forced"] == [] and sc["uncovered"] and sc["uncovered"][0]["polar"] == "S1"
    assert sc["notes"][0].startswith("Chart has no sail at 12 kn / ")
    assert sc["notes"][0].endswith("°.") and sc["uncovered_min"] > 0


# ---- what the chart costs: the Lab's second route -------------------------------------------
def boat():
    with open(os.path.join(HERE, "boats", "sr33.json")) as f:
        return json.load(f)


def run(sail_chart, compare=True, wf=None):
    return routerun.run_course(course(*RUN), "x", 0, [], boat=boat(),
                               boat_polar=polar_fixture.sr33(), windfield=wf or Const(),
                               currents=ZeroCurrent(), seastate=ZeroWave(), avoid=False,
                               resolution="fast", briefing=False, grids=False, model_skill=False,
                               sail_chart=sail_chart, chart_compare=compare)


def test_the_cost_is_the_chart_route_against_the_polar_route():
    free = run(None)
    assert free["available"] and "sail_chart" not in free
    r = run(ONLY_J1)
    sc = r["sail_chart"]
    assert sc["compared"] is True and sc["polar_finish_epoch"] == free["finish_epoch"]
    want = round((r["finish_epoch"] - free["finish_epoch"]) / 60.0, 1)
    assert sc["cost_min"] == want and want > 0
    assert sc["text"] == f"Chart costs {round(want)} min vs polar."
    assert sc["compare_s"] >= 0


def test_the_polar_route_runs_whenever_a_chart_applies_and_never_aboard():
    """Even a route that flew no forbidden sail is compared: the chart can push the search onto a
    slower way whose sails it allows (Codex on #509). The Orin (compare off): one route."""
    calls = []
    real = OPT.optimize_course

    def count(*a, **k):
        calls.append(k.get("sail_chart"))
        return real(*a, **k)

    OPT.optimize_course, saved = count, OPT.optimize_course
    try:
        r = run(OVERLAP)
        assert r["sail_chart"]["forced"] == []
        assert len(calls) == 2 and calls[1] is None            # the second on the polar alone
        assert r["sail_chart"]["compared"] is True and r["sail_chart"]["cost_min"] == 0
        assert r["sail_chart"]["text"] == "Chart costs nothing vs polar."
        calls.clear()
        r = run(ONLY_J1, compare=False)             # the Orin: no comparison, one route
        assert len(calls) == 1 and "cost_min" not in r["sail_chart"]
        calls.clear()
        run(None)                                   # no chart: one route
        assert len(calls) == 1
    finally:
        OPT.optimize_course = saved


def test_compare_chart_words():
    assert CR.cost_text(None) is None
    assert CR.cost_text(0.2) == "Chart costs nothing vs polar."
    assert CR.cost_text(4.4) == "Chart costs 4 min vs polar."
    assert CR.cost_text(135) == "Chart costs 2 h 15 min vs polar."
    res = {"complete": False, "finish_epoch": None, "sail_chart": {"forced": [{"x": 1}]}}
    routerun.compare_chart(res, lambda: pytest.fail("no second route for an unfinished one"))
    assert res["sail_chart"]["cost_min"] is None
    res = {"complete": True, "finish_epoch": 5000, "sail_chart": {"forced": [{"x": 1}]}}
    routerun.compare_chart(res, lambda: {"available": True, "complete": False})
    assert res["sail_chart"]["cost_min"] is None
    assert res["sail_chart"]["text"] == "No chart cost: the polar route doesn't finish."
    res = {"complete": True, "finish_epoch": 5000, "sail_chart": {"forced": [{"x": 1}]}}
    routerun.compare_chart(res, lambda: {"available": True, "complete": True,
                                         "finish_epoch": 5060})   # search noise: never negative
    assert res["sail_chart"]["cost_min"] == 0.0


CURRENT = chart(("J1", sq(0, 180, 0, 40)), ("S1", sq(90, 180, 0, 40)), locked=False, version=7)


def test_the_lab_gameplan_routes_on_the_race_lock_and_compares(monkeypatch):
    """A lock wins; no lock (or one for another boat): the boat's current chart (#501)."""
    from app import boats, main
    seen = {}
    monkeypatch.setattr(boats, "active_boat", lambda: {"boat_id": "sr33", "sail_chart": CURRENT})
    monkeypatch.setattr(routerun, "run_course",
                        lambda *a, **k: seen.update(k) or {"available": False})
    monkeypatch.setattr("app.coursecheck.refusal", lambda *a: None)
    d = course(*RUN, race_id="r1", sail_chart=ONLY_J1)
    main._run_optimize(d, "x", 0, [], 0)
    assert seen["sail_chart"] == ONLY_J1 and seen["chart_compare"] is True
    main._run_optimize(course(*RUN, race_id="r1", sail_chart=chart(("J1", sq(0, 180, 0, 40)),
                                                                   boat_id="other")), "x", 0, [], 0)
    assert seen["sail_chart"] == CURRENT                    # locked for another boat: ours
    main._run_optimize(course(*RUN, race_id="r1"), "x", 0, [], 0)
    assert seen["sail_chart"] == CURRENT


def test_an_unlocked_chart_drives_the_route_and_says_so():
    """#501 single source: the boat's current chart routes when the race locked none."""
    r = opt(sail_chart=chart(("J1", sq(0, 180, 0, 40)), locked=False, version=7))
    assert flown(r) == {"J1"}
    sc = r["sail_chart"]
    assert sc["label"] == "Unlocked chart v7" and sc["version"] == 7 and sc["locked"] is False
    assert opt(sail_chart=ONLY_J1)["sail_chart"]["locked"] is True


# ---- the playbook and the debrief ------------------------------------------------------------
def test_the_playbook_routes_on_the_lock_it_freezes(monkeypatch):
    from app import synthesis
    seen = {}

    def fake(*a, **k):
        rule = OPT.run_chart()
        seen["version"] = rule.version if rule else None
        return {}

    monkeypatch.setattr(synthesis, "_synthesize", fake)
    synthesis.synthesize({"courses": [], "sail_chart": ONLY_J1}, "c", 0, [],
                         boat={"boat_id": "sr33", "draft_m": 2.0}, boat_polar={"x": 1})
    assert seen["version"] == 3
    # no lock: the boat's current chart (#501)
    synthesis.synthesize({"courses": []}, "c", 0, [],
                         boat={"boat_id": "sr33", "draft_m": 2.0, "sail_chart": CURRENT},
                         boat_polar={"x": 1})
    assert seen["version"] == 7
    # a lock still wins over the current chart
    synthesis.synthesize({"courses": [], "sail_chart": ONLY_J1}, "c", 0, [],
                         boat={"boat_id": "sr33", "draft_m": 2.0, "sail_chart": CURRENT},
                         boat_polar={"x": 1})
    assert seen["version"] == 3
    assert OPT.run_chart() is None                          # nothing left set after the run


def test_the_debrief_routes_on_the_chart_frozen_with_the_playbook():
    from app import judge
    frozen = chart(("J1", sq(0, 180, 0, 40)), version=2)
    kw, _ = judge._oracle_boat_kwargs({"boat_id": "sr33"}, {"routing": {"helm_factor": 1},
                                                           "sail_chart": frozen})
    assert kw["sail_chart"] == frozen
    kw, _ = judge._oracle_boat_kwargs({"boat_id": "sr33"}, {"routing": {"helm_factor": 1}})
    assert kw["sail_chart"] is None                         # frozen without one: as today
    kw, _ = judge._oracle_boat_kwargs({"boat_id": "sr33"}, {"sail_chart": None})
    assert kw["sail_chart"] is None


def test_the_debrief_route_follows_the_frozen_chart_not_the_current_lock():
    """The oracle's definition still carries the race's lock as it stands now; only the frozen
    copy it is handed counts."""
    d = course(*RUN, sail_chart=OVERLAP)                    # today's lock: the polar's sails
    frozen = opt(d, sail_chart=ONLY_J1)
    assert flown(frozen) == {"J1"} and frozen["sail_chart"]["version"] == 3
    none = opt(d, sail_chart=None)
    assert "sail_chart" not in none and "S1" in flown(none)


# ---- the rule itself (shared/chart_route.py) -------------------------------------------------
def test_rule_allowed_folds_and_memoises():
    rule = CR.Rule(NO_S1)
    assert rule.allowed(12, 150) == ("J1", "A3")
    assert rule.allowed(12, -150) == ("J1", "A3") and rule.allowed(12, 210) == ("J1", "A3")
    assert rule.allowed(12, 45) == ("J1",)
    assert rule.allowed(None, 45) == ()
    assert rule.allows("a3", 12, 150) and not rule.allows("S1", 12, 150)
    assert CR.Rule(UPWIND_ONLY).allows("S1", 12, 150)       # uncovered: the polar's sail is fine


def test_locked_only():
    assert CR.locked(ONLY_J1) is ONLY_J1
    assert CR.locked(chart(("J1", sq(0, 180, 0, 40)), locked=False)) is None
    assert CR.locked(None) is None and CR.locked({"locked": {"race_id": "r"}}) is None
    assert CR.locked(ONLY_J1, "sr33") is ONLY_J1 and CR.locked(ONLY_J1, "bravo") is None


def test_vs_polar_names_the_worst_cells():
    P, SP = OPT.POL.polars_stw(), OPT.POL.sail_polars()
    dom = OPT._sail_domains(SP)

    def speed(s, tws, twa):
        return OPT._sail_speed(SP, dom, s, tws, twa)

    out = CR.vs_polar(ONLY_J1, speed, list(SP))
    assert out["worse"] and out["worse"][0]["sail"] == "J1"
    assert out["worse"][0]["polar"] in ("A3", "S1") and out["worse"][0]["kn"] > 0.5
    assert out["worse_cells"] > 0 and out["uncovered_cells"] == 0
    out = CR.vs_polar(UPWIND_ONLY, speed, list(SP))
    assert out["uncovered"] and out["uncovered_cells"] > 0
    assert out["uncovered"][0]["text"].startswith("Chart has no sail at ")


# ---- the editor's "Chart vs polar" card --------------------------------------------------------
@pytest.fixture()
def lab(monkeypatch):
    import shutil
    from fastapi.testclient import TestClient
    from app import auth, boats, labstate, main
    labstate._PATH = os.path.join(_tmp, "_labstate.json")
    root = tempfile.mkdtemp(dir=_tmp)
    monkeypatch.setattr(boats, "EDITED_DIR", os.path.join(root, "edited"))
    monkeypatch.setattr(boats, "BUNDLED_DIR", os.path.join(root, "bundled"))
    os.makedirs(boats.BUNDLED_DIR)
    shutil.copy(os.path.join(HERE, "testdata", "boats", "bravo.json"), boats.BUNDLED_DIR)
    shutil.copy(os.path.join(HERE, "boats", "sr33.json"), boats.BUNDLED_DIR)
    c = TestClient(main.app)
    c.headers.update({"Authorization": "Bearer " + auth.issue_token()})
    return c


def test_vs_polar_endpoint(lab):
    sails = ONLY_J1["sails"]
    r = lab.post("/api/boats/sr33/sail-chart/vs-polar", json={"chart": {"sails": sails}})
    assert r.status_code == 200
    j = r.json()
    assert j["worse"][0]["sail"] == "J1" and j["worse"][0]["text"].startswith("J1 at ")
    assert j["worse_cells"] > 0
    # every sail allowed everywhere: the polar's fastest is always allowed, the chart costs nothing
    free = [{"name": n, "polygon": sq(0, 180, 0, 40)} for n in ("J1", "A3", "S1")]
    j = lab.post("/api/boats/sr33/sail-chart/vs-polar", json={"chart": {"sails": free}}).json()
    assert j["worse"] == [] and j["uncovered"] == [] and j["worse_cells"] == 0
    assert lab.post("/api/boats/sr33/sail-chart/vs-polar",
                    json={"chart": {"sails": "x"}}).status_code == 400
    assert lab.post("/api/boats/nobody/sail-chart/vs-polar",
                    json={"chart": {"sails": sails}}).status_code == 404
    r = lab.post("/api/boats/bravo/sail-chart/vs-polar", json={"chart": {"sails": sails}})
    assert r.status_code == 400 and "no sail polars" in r.json()["detail"]


# ---- Codex round 1 on #509 ---------------------------------------------------------------------
def test_rule_is_exact_at_the_real_wind_near_an_edge():
    """10.1 kn is past a shape ending at 10 kn, and 89.9° short of one starting at 90°: the
    memo never rounds a point across an edge."""
    two = chart(("J1", sq(0, 180, 0, 10)), ("J2", sq(0, 180, 10, 20)), ("A3", sq(90, 180, 0, 20)))
    rule = CR.Rule(two)
    assert rule.allowed(10.1, 45) == ("J2",)
    assert rule.allowed(9.9, 45) == ("J1",)
    assert rule.allowed(10.0, 45) == ("J1", "J2")              # on both edges: both, like inside()
    assert rule.allowed(15, 89.9) == ("J2",)
    assert rule.allowed(15, 90.1) == ("J2", "A3")
    assert rule.allowed(15, -90.1) == ("J2", "A3")


def test_rule_matches_the_geometry_everywhere():
    import random
    from shared import sail_chart as SC
    odd = chart(("J1", [[30.3, 0], [30.3, 13.7], [97.1, 11.2], [104.9, 0]]),
                ("A3", [[88.8, 3.3], [92.2, 21.9], [171.1, 17.4], [160.6, 2.1]]),
                ("S1", [[120.2, 6.6], [140.4, 30.1], [180, 33.3], [180, 5.5]]))
    rule, rnd = CR.Rule(odd), random.Random(501)
    for _ in range(20000):
        t, a = rnd.uniform(0, 40), rnd.uniform(-180, 360)
        assert rule.allowed(t, a) == tuple(SC.sails_at(odd, t, a)), (t, a)


def test_a_charted_sail_the_polar_cannot_sail_flies_the_polar_sail_and_warns():
    """A kite drawn on the beat (a drawing mistake): the route isn't blocked, it beats under the
    polar's sail, and the warning names the chart's sail, the wind and the sail flown."""
    up = course(SLAT + 10.0 / 60.0, SLON)                    # 10 nm dead upwind
    kite_on_beat = chart(("A3", sq(0, 90, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    free = opt(up)
    r = opt(up, sail_chart=kite_on_beat)
    assert r["complete"] and r["finish_epoch"] == free["finish_epoch"]
    assert flown(r) == flown(free) == {"J1"}
    assert [lg["sail"] for lg in r["legs"]] == [lg["sail"] for lg in free["legs"]] == ["J1"]
    sc = r["sail_chart"]
    assert sc["unsailable"] and sc["unsailable"][0]["sails"] == ["A3"]
    t = sc["unsailable"][0]["text"]
    assert t.startswith("Chart's A3 has no polar speed at 12 kn / ") and t.endswith("°. Flew J1.")
    assert t in r["warnings"] and t in sc["notes"]
    assert not any(n.startswith("Chart has no sail") for n in sc["notes"])


def test_unsailable_words_for_several_sails():
    c = {"tws": 8.0, "twa_c0": 8, "twa_c1": 8, "sail": ("A3", "S1"), "polar": "J1"}
    assert CR.unsailable_text(c) == "Chart's A3 and S1 have no polar speed at 8 kn / 42°. Flew J1."


def test_vs_polar_names_unsailable_cells():
    P, SP = OPT.POL.polars_stw(), OPT.POL.sail_polars()
    dom = OPT._sail_domains(SP)
    kite_on_beat = chart(("A3", sq(0, 90, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    out = CR.vs_polar(kite_on_beat, lambda s, t, a: OPT._sail_speed(SP, dom, s, t, a), list(SP))
    assert out["unsailable_cells"] > 0
    assert out["unsailable"][0]["text"].startswith("Chart's A3 has no polar speed at ")


def test_choose_is_one_rule():
    speeds = {"J1": 7.0, "A3": 0.0, "S1": 6.0}
    sp = speeds.get
    assert CR.choose((), "J1", sp) == ("J1", None, "uncovered")
    assert CR.choose(("A3", "J1"), "J1", sp) == ("J1", 7.0, "polar")
    assert CR.choose(("A3", "S1"), "J1", sp) == ("S1", 6.0, "chart")
    assert CR.choose(("A3",), "J1", sp) == ("J1", None, "unsailable")
    assert CR.choose(("A3", "S1"), "J1", lambda s: None) == ("A3", None, "chart")   # no curves


def test_sail_speeds_price_like_the_router():
    P, SP = OPT.POL.polars_stw(), OPT.POL.sail_polars()
    dom = OPT._sail_domains(SP)
    fn = CR.sail_speeds(SP)
    for s in ("J1", "J3", "C0", "A3", "S1", "SS"):
        for tws, twa in ((6, 40), (12, 100), (16, 150), (20, 60), (12, 178)):
            assert fn(s, tws, twa) == pytest.approx(OPT._sail_speed(SP, dom, s, tws, twa)), (s, tws, twa)
    assert CR.sail_speeds({}) is None

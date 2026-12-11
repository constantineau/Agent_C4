"""#474: router wind + wave limits.

A boat profile may set `route_limits` (max gust, min/max TWS upwind, min/max TWS downwind, max Hs);
a race may override any of them (`definition["route_limits"]`: a number replaces, false turns it
off, null keeps the boat's). None set = the route is exactly what it was. A step that breaks a
limit isn't sailed unless a node has no other way on; a leg with no way inside the limits is
routed breaking them, and the result says so. Gust isn't checked (no gust data, #385), and the
wave limit only with wave data: both are said.
"""
import contextlib
import json
import os
import shutil
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
HERE = os.path.dirname(os.path.abspath(__file__))

from app import boats, routerun  # noqa: E402
from app import optimizer as OPT  # noqa: E402
from shared import boat_profile  # noqa: E402
from shared import route_limits as RL  # noqa: E402

import polar_fixture  # noqa: E402

polar_fixture.install()     # bare optimizer calls route on sr33's own polar (#303)

SLAT, SLON = 44.0, -82.0
DLAT, DLON = 44.0, -81.6              # ~17 nm due east: a beam reach in a northerly
BLOB = (43.94, 44.06, -81.9, -81.7)   # a patch of 30 kn sitting on the rhumb line


class Blob:
    """12 kn from the north, 30 kn inside BLOB."""
    loaded = True

    def wind_at(self, lat, lon, t):
        s, n, w, e = BLOB
        return (30.0 if s <= lat <= n and w <= lon <= e else 12.0, 0.0)

    def detail_at(self, lat, lon, t):
        return {"tws": self.wind_at(lat, lon, t)[0], "twd": 0.0, "confidence": 1.0}

    def status(self):
        return {"models": []}


class Waves:
    loaded = True
    label = "test"

    def __init__(self, hs):
        self.hs = hs

    def wave_at(self, lat, lon, t):
        return self.hs

    def status(self):
        return {"source": "test"}


@contextlib.contextmanager
def run_limits(lim):
    tok = OPT._RUN_LIMITS.set(RL.clean(lim))
    try:
        yield
    finally:
        OPT._RUN_LIMITS.reset(tok)


def leg(wf=None, **kw):
    return OPT.route_leg(wf or Blob(), OPT.POL.polars_stw(), SLAT, SLON, 0.0, DLAT, DLON, **kw)


def in_blob(p):
    s, n, w, e = BLOB
    return s <= p["lat"] <= n and w <= p["lon"] <= e


def course(limits=None):
    d = {"courses": [{"id": "x", "start": {"lat": SLAT, "lon": SLON}, "marks": [],
                      "finish": {"points": [{"lat": DLAT, "lon": DLON}]}}]}
    if limits is not None:
        d["route_limits"] = limits
    return d


# ---- the limits themselves (shared/route_limits.py) --------------------------------------------
@pytest.mark.parametrize("lim", [None, {}, {"max_tws_up_kn": 25}, {"max_hs_m": 0},
                                 {"min_tws_down_kn": 4, "max_tws_down_kn": 30, "max_gust_kn": 40,
                                  "max_hs_m": 4.5, "min_tws_up_kn": None}])
def test_good_limits(lim):
    assert RL.errors(lim) == []
    assert boat_profile.validate({"boat_id": "b", "draft_m": 2, "route_limits": lim})[0] == []
    assert boat_profile.shape_errors({"boat_id": "b", "draft_m": 2.0, "route_limits": lim}) == []


@pytest.mark.parametrize("lim", [[], "x", {"max_tws_up_kn": -1}, {"max_tws_up_kn": 81},
                                 {"max_hs_m": "big"}, {"max_hs_m": True}, {"wind": 3},
                                 {"max_hs_m": float("nan")}, {"max_tws_up_kn": False},
                                 {"min_tws_up_kn": 20, "max_tws_up_kn": 10}])
def test_bad_limits_refused(lim):
    assert RL.errors(lim)
    assert boat_profile.validate({"boat_id": "b", "draft_m": 2, "route_limits": lim})[0]


def test_a_race_may_turn_one_off():
    assert RL.errors({"max_tws_up_kn": False}, race=True) == []


def test_merge_race_over_boat():
    boat = {"max_tws_up_kn": 30, "max_hs_m": 4, "min_tws_down_kn": 3}
    eff, src = RL.merge(boat, {"max_tws_up_kn": 25, "max_hs_m": False, "min_tws_down_kn": None})
    assert eff == {"max_tws_up_kn": 25.0, "min_tws_down_kn": 3.0}
    assert src == {"max_tws_up_kn": "race", "min_tws_down_kn": "boat"}
    assert RL.merge(None, None) == ({}, {})
    assert RL.merge(boat, None)[0] == RL.clean(boat)
    # a race min above the boat's max: the race's wins, the boat's max goes
    eff, _ = RL.merge({"max_tws_up_kn": 10}, {"min_tws_up_kn": 15})
    assert eff == {"min_tws_up_kn": 15.0}


def test_check_by_point_of_sail():
    lim = {"max_tws_up_kn": 25, "min_tws_down_kn": 6, "max_hs_m": 3, "max_gust_kn": 1}
    assert RL.check(lim, 30, 45) == "max_tws_up_kn"
    assert RL.check(lim, 30, 120) is None                   # downwind has no max here
    assert RL.check(lim, 4, 150) == "min_tws_down_kn"
    assert RL.check(lim, 4, 45) is None
    assert RL.check(lim, 12, 45, hs=3.5) == "max_hs_m"
    assert RL.check(lim, 12, 45, hs=None) is None           # no wave data: not checked
    assert RL.check({}, 99, 45, hs=9) is None


def test_boat_accessor_and_boat_inputs():
    assert boats.route_limits(None) == {}
    assert boats.route_limits({"route_limits": {"max_hs_m": 3, "max_tws_up_kn": "x"}}) == {"max_hs_m": 3.0}
    assert routerun.boat_inputs({"boat_id": "b", "route_limits": {"max_hs_m": 3}})["route_limits"] \
        == {"max_hs_m": 3.0}
    assert boat_profile.summary({"boat_id": "b", "draft_m": 2})["route_limits"] == {}


# ---- the router --------------------------------------------------------------------------------
def test_no_limits_routes_exactly_as_before():
    """The blob is the fastest water, so the free route sails through it; {} changes nothing."""
    before = leg()
    assert before["reached"] and any(in_blob(p) for p in before["path"])
    with run_limits({}):
        same = leg()
    assert same["path"] == before["path"] and same["eta"] == before["eta"]
    assert "limits" not in same
    # limits nobody would hit change nothing either
    with run_limits({"max_tws_up_kn": 60, "max_tws_down_kn": 60}):
        loose = leg()
    assert loose["path"] == before["path"] and loose["eta"] == before["eta"]


def test_a_limit_keeps_the_route_out_of_the_blob():
    with run_limits({"max_tws_up_kn": 25, "max_tws_down_kn": 25}):
        r = leg()
    assert r["reached"]
    assert not any(in_blob(p) for p in r["path"])
    assert r["limits"]["hits"] and not r["limits"]["broken_s"] and not r["limits"]["relaxed"]


def test_no_way_inside_the_limits_still_routes_and_says_so():
    """All the wind is under a light-air minimum: a route anyway, with the time outside counted."""
    lim = {"min_tws_up_kn": 35, "min_tws_down_kn": 35}
    with run_limits(lim):
        r = leg()
    assert r["reached"]
    assert sum(r["limits"]["broken_s"].values()) == pytest.approx(r["eta"] - 0.0, rel=0.02)


def test_wave_limit_needs_waves():
    with run_limits({"max_hs_m": 2}):
        flat = leg()
        rough = leg(waves=Waves(3.0))
    assert not flat["limits"]["broken_s"]                    # no wave data: nothing judged
    assert rough["reached"] and "max_hs_m" in rough["limits"]["broken_s"]


# ---- optimize_course: boat + race, and the words -----------------------------------------------
def opt(definition, **kw):
    return OPT.optimize_course(definition, "x", 0, Blob(), avoid=False, emit_exploration=False,
                               resolution="fast", **kw)


def test_course_with_no_limits_has_no_limits_block():
    r = opt(course())
    assert r["available"] and "limits" not in r


def test_boat_limits_with_race_override_and_plain_words():
    r = opt(course({"max_tws_down_kn": 25, "max_gust_kn": False}),
            route_limits={"max_tws_up_kn": 25, "max_tws_down_kn": 40, "max_gust_kn": 35,
                          "max_hs_m": 3})
    lim = r["limits"]
    assert lim["set"] == {"max_tws_up_kn": 25.0, "max_tws_down_kn": 25.0, "max_hs_m": 3.0}
    assert lim["from"]["max_tws_down_kn"] == "race" and lim["from"]["max_tws_up_kn"] == "boat"
    assert not any(in_blob(p) for p in r["path"])
    kept = [n for n in lim["notes"] if n.startswith("Kept out of")]
    assert kept and "downwind over 25 kn" in kept[0]
    assert RL.WAVES_NOT_CHECKED in lim["notes"]
    assert RL.GUST_NOT_CHECKED not in lim["notes"]           # the race turned gust off
    assert not any(w.startswith("Breaks") for w in r["warnings"])


def test_gust_limit_is_kept_but_not_checked():
    r = opt(course(), route_limits={"max_gust_kn": 30})
    assert r["limits"]["set"] == {"max_gust_kn": 30.0}
    assert RL.GUST_NOT_CHECKED in r["limits"]["notes"]
    assert any(in_blob(p) for p in r["path"])                 # nothing else changed


def test_a_broken_limit_is_a_warning():
    r = opt(course({"min_tws_down_kn": 35, "min_tws_up_kn": 35}))
    assert r["available"] and r["complete"]
    assert any(w.startswith("Breaks your limits: ") and "under 35 kn for " in w
               for w in r["warnings"])


def test_boat_limits_context_reaches_nested_runs():
    with OPT.boat_limits({"max_tws_down_kn": 25, "max_tws_up_kn": 25}):
        r = opt(course())
    assert r["limits"]["from"] == {"max_tws_down_kn": "boat", "max_tws_up_kn": "boat"}
    assert OPT._BOAT_LIMITS.get() == {}


# ---- the playbook keeps them, the debrief routes on them ---------------------------------------
def test_playbook_freezes_the_limits(monkeypatch):
    from app import synthesis
    seen = {}

    def fake(definition, *a, **k):
        seen["lim"] = synthesis._route_limits(definition)
        return {}

    monkeypatch.setattr(synthesis, "_synthesize", fake)
    boat = {"boat_id": "b", "draft_m": 2.0, "route_limits": {"max_tws_up_kn": 30, "max_hs_m": 4}}
    synthesis.synthesize({"courses": [], "route_limits": {"max_hs_m": 3}}, "c", 0, [], boat=boat,
                         boat_polar={"x": 1})
    assert seen["lim"] == {"max_tws_up_kn": 30.0, "max_hs_m": 3.0}
    synthesis.synthesize({"courses": []}, "c", 0, [], boat={"boat_id": "b", "draft_m": 2.0},
                         boat_polar={"x": 1})
    assert seen["lim"] == {}


def test_debrief_oracle_routes_on_the_frozen_limits():
    from app import judge
    kw, src = judge._oracle_boat_kwargs({"route_limits": {"max_hs_m": 1}},
                                        {"routing": {"helm_factor": 1.0,
                                                     "route_limits": {"max_tws_up_kn": 30.0}}})
    assert src == "plan" and kw["route_limits"] == {"max_tws_up_kn": 30.0}
    kw, _ = judge._oracle_boat_kwargs({"route_limits": {"max_hs_m": 1}},
                                      {"routing": {"helm_factor": 1.0}})
    assert kw["route_limits"] == {}          # frozen before limits: none, as it was routed
    kw, src = judge._oracle_boat_kwargs({"route_limits": {"max_hs_m": 1}}, {})
    assert src == "now" and kw["route_limits"] == {}     # no routing block at all: none either


# ---- the Lab endpoints -------------------------------------------------------------------------
@pytest.fixture()
def lab(monkeypatch):
    from fastapi.testclient import TestClient
    from app import auth, main
    root = tempfile.mkdtemp(dir=_tmp)
    monkeypatch.setattr(boats, "EDITED_DIR", os.path.join(root, "edited"))
    monkeypatch.setattr(boats, "BUNDLED_DIR", os.path.join(root, "bundled"))
    os.makedirs(boats.BUNDLED_DIR)
    shutil.copy(os.path.join(HERE, "testdata", "boats", "bravo.json"), boats.BUNDLED_DIR)
    main._write_race({"race_id": "r1", "name": "R1", "courses": []})
    c = TestClient(main.app)
    c.headers.update({"Authorization": "Bearer " + auth.issue_token()})
    return c, main


def stored(bid="bravo"):
    with open(os.path.join(boats.EDITED_DIR, f"{bid}.json")) as f:
        return json.load(f)


def test_boat_limits_endpoint(lab):
    c, _main = lab
    r = c.post("/api/boats/bravo/route-limits", json={"limits": {"max_tws_up_kn": 28,
                                                                 "max_hs_m": None}})
    assert r.status_code == 200, r.text
    assert stored()["route_limits"] == {"max_tws_up_kn": 28}
    assert r.json()["summary"]["route_limits"] == {"max_tws_up_kn": 28}
    assert c.post("/api/boats/bravo/route-limits", json={"limits": None}).status_code == 200
    assert "route_limits" not in stored()
    for bad in ({"max_tws_up_kn": 200}, {"max_tws_up_kn": False}, {"nope": 1}, "x"):
        assert c.post("/api/boats/bravo/route-limits", json={"limits": bad}).status_code == 400
    assert c.post("/api/boats/nobody/route-limits", json={"limits": {}}).status_code == 404


def test_race_limits_endpoint_and_other_saves_keep_them(lab):
    c, main = lab
    from app import store
    r = c.post("/api/races/r1/route-limits", json={"limits": {"max_tws_up_kn": 22,
                                                              "max_gust_kn": False}})
    assert r.status_code == 200, r.text
    assert store.get_race("r1")["route_limits"] == {"max_tws_up_kn": 22, "max_gust_kn": False}
    # another tab saving its copy of the race (from before the limits) can't undo them
    main._write_race({"race_id": "r1", "name": "R1 renamed", "courses": []})
    assert store.get_race("r1")["route_limits"] == {"max_tws_up_kn": 22, "max_gust_kn": False}
    main._write_race({"race_id": "r1", "name": "R1", "courses": [], "route_limits": {"x": 1}})
    assert store.get_race("r1")["route_limits"] == {"max_tws_up_kn": 22, "max_gust_kn": False}
    assert c.post("/api/races/r1/route-limits", json={"limits": {"max_hs_m": -1}}).status_code == 400
    assert c.post("/api/races/nope/route-limits", json={"limits": None}).status_code == 404
    assert c.post("/api/races/r1/route-limits", json={"limits": None}).status_code == 200
    assert "route_limits" not in store.get_race("r1")


class Gale:
    """30 kn from the north everywhere."""
    loaded = True

    def wind_at(self, lat, lon, t):
        return (30.0, 0.0)

    def detail_at(self, lat, lon, t):
        return {"tws": 30.0, "twd": 0.0, "confidence": 1.0}

    def status(self):
        return {"models": []}


def test_mark_upwind_in_wind_over_the_limit_is_routed_and_said_quickly():
    """The only way to the mark is upwind in 30 kn, over a 25 kn limit: the search notices it's
    boxed in (not the whole time budget), routes it breaking the limit, and says so."""
    import time
    with run_limits({"max_tws_up_kn": 25}):
        t = time.time()
        r = OPT.route_leg(Gale(), OPT.POL.polars_stw(), SLAT, SLON, 0.0, SLAT + 10 / 60.0, SLON,
                          deadline=time.time() + 60)
    assert time.time() - t < 30
    assert r["reached"] and r["limits"]["relaxed"]
    assert r["limits"]["broken_s"].get("max_tws_up_kn", 0) > 0
    d = {"courses": [{"id": "x", "start": {"lat": SLAT, "lon": SLON}, "marks": [],
                      "finish": {"points": [{"lat": SLAT + 10 / 60.0, "lon": SLON}]}}],
         "route_limits": {"max_tws_up_kn": 25}}
    res = OPT.optimize_course(d, "x", 0, Gale(), avoid=False, emit_exploration=False,
                              resolution="fast")
    assert res["complete"] and res["limits"]["no_route_inside"] == ["Finish"]
    assert res["warnings"][0] == "No route inside your limits to Finish. This one breaks them."
    assert res["warnings"][1].startswith("Breaks your limits: upwind over 25 kn for ")


# ---- Codex on #500 -----------------------------------------------------------------------------
class Field:
    """12 kn from the north, `strong` kn where `inside(lat, lon, t)`; waves `hs(lat, lon)`."""
    loaded = True

    def __init__(self, inside, strong=30.0):
        self.inside, self.strong = inside, strong

    def wind_at(self, lat, lon, t):
        return (self.strong if self.inside(lat, lon, t) else 12.0, 0.0)

    def detail_at(self, lat, lon, t):
        return {"tws": self.wind_at(lat, lon, t)[0], "twd": 0.0, "confidence": 1.0}

    def status(self):
        return {"models": []}


class PatchWaves(Waves):
    def __init__(self, hs_at):
        self.hs_at = hs_at

    def wave_at(self, lat, lon, t):
        return self.hs_at(lat, lon)


def test_layline_tack_boards_stay_inside_the_limits():
    """A beat to a mark with 30 kn to one side of it, near the laylines: the tack point and the
    second board are checked on the wind there, not only where the step starts."""
    mlat, mlon = SLAT + 2 / 60.0, SLON        # 2 nm dead upwind; 30 kn east of it, upper half

    def east(lat, lon, t):
        return lon > SLON + 0.002 and lat > SLAT + 1 / 60.0

    with run_limits({"max_tws_up_kn": 25, "max_tws_down_kn": 25}):
        r = OPT.route_leg(Field(east), OPT.POL.polars_stw(), SLAT, SLON, 0.0, mlat, mlon)
    assert r["reached"] and not r["limits"]["relaxed"]
    assert not any(east(p["lat"], p["lon"], 0) for p in r["path"])
    assert not r["limits"]["broken_s"]


def test_every_limit_at_either_end_of_a_segment_is_counted():
    """Big sea only at the mark (a segment's end, never a start), and the wind over a limit
    everywhere: both are reported, not just the first one found at the segment start."""
    near = lambda lat, lon: 5.0 if OPT._hav_nm(lat, lon, DLAT, DLON) < 0.5 else 1.0  # noqa: E731
    with run_limits({"max_hs_m": 3, "max_tws_down_kn": 10, "max_tws_up_kn": 10}):
        r = OPT.route_leg(Field(lambda *a: False), OPT.POL.polars_stw(), SLAT, SLON, 0.0,
                          DLAT, DLON, waves=PatchWaves(near))
    br = r["limits"]["broken_s"]
    assert "max_hs_m" in br and ("max_tws_down_kn" in br or "max_tws_up_kn" in br)


def test_a_boxed_in_branch_does_not_win_over_a_compliant_detour():
    """30 kn appears on the rhumb line an hour in, over the boats sailing there: those nodes are
    boxed in, but the ones beside the band still have a way on inside the limits. The route goes
    round the band instead of the boxed branch sailing on through it."""
    def band(lat, lon, t):
        return t >= 3600.0 and abs(lat - SLAT) < 0.05 and -81.9 <= lon <= -81.7

    with run_limits({"max_tws_up_kn": 25, "max_tws_down_kn": 25}):
        r = OPT.route_leg(Field(band), OPT.POL.polars_stw(), SLAT, SLON, 0.0, DLAT, DLON)
    assert r["reached"] and not r["limits"]["relaxed"]
    assert not r["limits"]["broken_s"]
    assert not any(band(p["lat"], p["lon"], p["t"]) for p in r["path"])



# ---- Codex round 2 on #500 ---------------------------------------------------------------------
def _fine(path, step_nm=0.02):
    """Points every `step_nm` along a path (the patches below are narrower than a step)."""
    out = []
    for a, b in zip(path, path[1:]):
        n = max(1, int(OPT._hav_nm(a["lat"], a["lon"], b["lat"], b["lon"]) / step_nm))
        out += [(a["lat"] + (b["lat"] - a["lat"]) * k / n, a["lon"] + (b["lon"] - a["lon"]) * k / n)
                for k in range(n + 1)]
    return out


def test_the_board_into_the_mark_keeps_out_of_big_seas():
    """A mark under a mile away, fetched in one board, with a wall of 5 m sea across the middle of
    that board and smaller sea round it: the route goes round, not straight through."""
    mlat, mlon = SLAT, SLON + 0.8 / (60.0 * 0.7193)       # 0.8 nm east (cos 44 deg)

    def patch(lat, lon):        # a wall of big sea 1.2 nm tall across the middle of the board
        return abs(lat - SLAT) < 0.01 and SLON + 0.3 * (mlon - SLON) < lon < SLON + 0.7 * (mlon - SLON)

    sea = PatchWaves(lambda lat, lon: 5.0 if patch(lat, lon) else 0.5)
    free = OPT.route_leg(Field(lambda *a: False), OPT.POL.polars_stw(), SLAT, SLON, 0.0, mlat, mlon,
                         waves=sea)
    assert any(patch(*p) for p in _fine(free["path"]))     # unlimited: straight through it
    with run_limits({"max_hs_m": 3}):
        r = OPT.route_leg(Field(lambda *a: False), OPT.POL.polars_stw(), SLAT, SLON, 0.0,
                          mlat, mlon, waves=sea)
    assert r["reached"] and not r["limits"]["relaxed"]
    # round it: nothing through its core (the checks sample a board every LIMIT_SAMPLE_NM, so a
    # corner can be clipped by less than that)
    core = lambda lat, lon: patch(lat, lon) and abs(lat - SLAT) < 0.005    # noqa: E731
    assert not any(core(*p) for p in _fine(r["path"]))
    assert not r["limits"]["broken_s"]


def test_every_check_reads_the_wind_over_the_water():
    """26 kn from the north over the ground, a 2 kn stream running south: 24 kn over the water,
    which the boat sails in. A 25 kn limit is never hit, at the step start or its end."""
    from app import current as CUR

    class North26(Field):
        def wind_at(self, lat, lon, t):
            return (26.0, 0.0)

    with run_limits({"max_tws_up_kn": 25, "max_tws_down_kn": 25}):
        r = OPT.route_leg(North26(lambda *a: False), OPT.POL.polars_stw(), SLAT, SLON, 0.0,
                          DLAT, DLON, cur=CUR.ConstantCurrent(180.0, 2.0))
    assert r["reached"] and r["limits"]["hits"] == {} and r["limits"]["broken_s"] == {}


def test_debrief_routes_on_the_frozen_limits_without_todays_race_override(monkeypatch):
    from app import judge as JD
    from app import current as CURMOD, wave as WAVEMOD
    seen = []
    t0 = 1_752_840_000.0
    path = [{"lat": SLAT, "lon": SLON, "t": t0}, {"lat": DLAT, "lon": DLON, "t": t0 + 3600}]
    oracle = {"available": True, "complete": True, "total_hours": 1.0, "path": path, "legs": []}

    def spy(definition, *a, **k):
        seen.append((definition.get("route_limits"), k.get("route_limits")))
        return dict(oracle)

    monkeypatch.setattr(JD, "_oracle_windfield", lambda *a, **k: (Blob(), "analyses"))
    monkeypatch.setattr(JD.optimizer, "estimate_hours", lambda *a, **k: 4.0)
    monkeypatch.setattr(JD.optimizer, "optimize_course", spy)
    monkeypatch.setattr(CURMOD, "build_currentfield", lambda *a, **k: CURMOD.ConstantCurrent(0, 0))
    monkeypatch.setattr(WAVEMOD, "build_wavefield", lambda *a, **k: WAVEMOD.ConstantWave(0.0))
    race = dict(course(), route_limits={"max_tws_up_kn": 10})     # changed since the freeze
    pb = {"course_id": "x", "start_epoch": t0, "recommended": "m",
          "variants": [{"id": "m", "total_hours": 1.0, "route": {"path": path}}],
          "routing": {"helm_factor": 1.0, "route_limits": {"max_hs_m": 3.0}}}
    JD._tactics(race, "r", pb, None, lambda *_: None, boat={"boat_id": "b"})
    assert seen and all(s == (None, {"max_hs_m": 3.0}) for s in seen)
    seen.clear()
    pb["routing"].pop("route_limits")                              # frozen before limits
    JD._tactics(race, "r", pb, None, lambda *_: None, boat={"boat_id": "b"})
    assert seen and all(s == (None, {}) for s in seen)


def test_a_stop_at_the_mark_is_judged_only_up_to_the_mark():
    """Big sea just past the mark, none before it, in a current (where a board that passes the
    mark stops there). The part of a step beyond the mark is never sailed, so it mustn't turn the
    arrival away: the limited route arrives like the free one, inside the limits (Codex on #500)."""
    from app import current as CUR
    mlat, mlon = SLAT + 3.0 / 60.0, SLON                    # 3 nm north: a beat in the northerly
    past = mlat + 0.1 / 60.0                                 # big sea from 0.1 nm past the mark
    sea = PatchWaves(lambda lat, lon: 5.0 if lat > past else 0.5)
    cur = CUR.ConstantCurrent(0.0, 0.5)
    free = OPT.route_leg(Field(lambda *a: False), OPT.POL.polars_stw(), SLAT, SLON, 0.0,
                         mlat, mlon, waves=sea, cur=cur)
    with run_limits({"max_hs_m": 3}):
        r = OPT.route_leg(Field(lambda *a: False), OPT.POL.polars_stw(), SLAT, SLON, 0.0,
                          mlat, mlon, waves=sea, cur=cur)
    assert free["reached"] and r["reached"]
    assert not r["limits"]["relaxed"] and not r["limits"]["broken_s"]
    assert r["path"][-1]["t"] <= free["path"][-1]["t"] + 60     # no detour forced by the far side

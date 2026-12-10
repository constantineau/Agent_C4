"""#483 (b): a boat's own sail-change cost.

`peel_cost_s` (seconds a sail change costs on a route) and `peel_hold_tol` (how far the sail up may
fall off the best sail before the route changes it) were host-wide env values. Now a boat profile
may set its own; unset (None) is the env value, so every boat that doesn't say routes exactly as
before. They reach the optimizer the way the boat's tack cost does (#305): boats → routerun's
boat_inputs → optimize_course → one per-run context.
"""
import pytest

from app import boats, routerun, sailplan
from app import optimizer as OPT
from app import polars as POL
from shared import boat_profile

import polar_fixture  # noqa: E402

polar_fixture.install()     # bare optimizer calls route on sr33's own polar (#303)


class Const:
    """Steady 12 kn from the north."""

    def __init__(self, tws=12.0, twd=0.0):
        self.tws, self.twd = tws, twd

    def wind_at(self, lat, lon, t):
        return (self.tws, self.twd)

    def detail_at(self, lat, lon, t):
        return {"tws": self.tws, "twd": self.twd, "confidence": 0.7}


W = Const()
SLAT, SLON = 44.0, -82.0


@pytest.fixture()
def sail_aware(monkeypatch):
    monkeypatch.setattr(OPT, "SAIL_AWARE", True)
    return POL.polars_stw(), POL.sail_polars()


def leg(P, SP, dlat, dlon, start_sail):
    return OPT.route_leg(W, P, SLAT, SLON, 0.0, dlat, dlon, sail_polars=SP,
                         jib_crossovers=None, start_sail=start_sail)


# ---- the profile -------------------------------------------------------------------------------
BASE = {"boat_id": "b1", "name": "B1", "draft_m": 2.0}


@pytest.mark.parametrize("fields", [{}, {"peel_cost_s": None, "peel_hold_tol": None},
                                    {"peel_cost_s": 0}, {"peel_cost_s": 120.0},
                                    {"peel_cost_s": 600, "peel_hold_tol": 0.5},
                                    {"peel_hold_tol": 0}])
def test_profile_accepts_good_values_and_none(fields):
    d = dict(BASE, **fields)
    assert boat_profile.validate(d)[0] == []
    assert boat_profile.shape_errors(d) == []


@pytest.mark.parametrize("key,value", [("peel_cost_s", -1), ("peel_cost_s", 601),
                                       ("peel_cost_s", "slow"), ("peel_cost_s", float("nan")),
                                       ("peel_cost_s", True), ("peel_hold_tol", 0.6),
                                       ("peel_hold_tol", -0.1), ("peel_hold_tol", "x")])
def test_profile_refuses_bad_values(key, value):
    assert boat_profile.validate(dict(BASE, **{key: value}))[0]


def test_shape_errors_catch_a_wrong_type():
    assert "bad peel_cost_s" in boat_profile.shape_errors(dict(BASE, peel_cost_s="90"))
    assert "bad peel_hold_tol" in boat_profile.shape_errors(dict(BASE, peel_hold_tol=[1]))


def test_accessors_and_boat_inputs():
    assert boats.peel_cost_s(BASE) is None and boats.peel_hold_tol(BASE) is None
    assert boats.peel_cost_s(None) is None
    assert boats.peel_cost_s(dict(BASE, peel_cost_s=150)) == 150.0
    assert boats.peel_cost_s(dict(BASE, peel_cost_s=9999)) is None     # out of range → default
    assert boats.peel_hold_tol(dict(BASE, peel_hold_tol=0.1)) == 0.1
    ins = routerun.boat_inputs(dict(BASE, peel_cost_s=150, peel_hold_tol=0.02))
    assert ins["peel_cost_s"] == 150.0 and ins["peel_hold_tol"] == 0.02
    ins = routerun.boat_inputs(BASE)
    assert ins["peel_cost_s"] is None and ins["peel_hold_tol"] is None


def test_summary_shows_the_cost():
    assert boat_profile.summary(dict(BASE, peel_cost_s=120))["peel_cost_s"] == 120
    assert boat_profile.summary(BASE)["peel_cost_s"] is None


# ---- the per-run context -----------------------------------------------------------------------
def test_context_defaults_nesting_and_tack_cost_kept():
    assert OPT.peel_cost_s() == OPT.PEEL_COST_S
    assert OPT.peel_hold_tol() == OPT.PEEL_HOLD_TOL
    with OPT.boat_tack_cost(45):
        with OPT.boat_costs(peel_s=200):
            assert OPT.tack_cost_s() == 45 and OPT.peel_cost_s() == 200
            with OPT.boat_costs(None, None, None):          # None keeps what's set
                assert OPT.tack_cost_s() == 45 and OPT.peel_cost_s() == 200
            with OPT.boat_costs(peel_tol=0.0):
                assert OPT.peel_hold_tol() == 0.0 and OPT.peel_cost_s() == 200
        assert OPT.peel_cost_s() == OPT.PEEL_COST_S and OPT.tack_cost_s() == 45
    assert OPT.tack_cost_s() == OPT.TACK_COST_S
    with OPT.boat_costs(peel_s="nonsense", peel_tol=-1):    # bad values → the default
        assert OPT.peel_cost_s() == OPT.PEEL_COST_S and OPT.peel_hold_tol() == OPT.PEEL_HOLD_TOL


# ---- it reaches the router ---------------------------------------------------------------------
def test_peel_cost_is_what_a_sail_change_costs_on_the_clock(sail_aware):
    P, SP = sail_aware
    dlat, dlon = SLAT - 12.0 / 60.0, SLON          # 12 nm dead downwind, carrying a jib → a peel
    with OPT.boat_costs(peel_s=30):
        cheap = leg(P, SP, dlat, dlon, "J1")
    with OPT.boat_costs(peel_s=330):
        dear = leg(P, SP, dlat, dlon, "J1")
    assert cheap["peels"] >= 1 and dear["peels"] == cheap["peels"]
    assert dear["eta"] - cheap["eta"] == pytest.approx(300.0 * dear["peels"], abs=1.0)


def test_hold_tolerance_decides_how_long_a_sail_is_held(sail_aware):
    """A broad reach where the A3 is a little slower than the best sail: held on the default
    tolerance, changed at once when the boat says hold none."""
    P, SP = sail_aware
    twa = 150.0
    dom = OPT._sail_domains(SP)
    a3 = OPT._sail_speed(SP, dom, "A3", 12, twa)
    env = OPT._polar_speed(P, 12, twa)
    assert sailplan.optimal_sail(12, twa) != "A3" and a3 < env, "fixture drifted: re-pick the TWA"
    assert a3 >= env * (1.0 - OPT.PEEL_HOLD_TOL), "fixture drifted: A3 no longer within the tol"
    dlat, dlon = OPT._advance(SLAT, SLON, twa, 12.0)
    held = leg(P, SP, dlat, dlon, "A3")
    with OPT.boat_costs(peel_tol=0.0):
        changed = leg(P, SP, dlat, dlon, "A3")
    assert held["peels"] == 0 and held.get("sail_end") == "A3"
    assert changed["peels"] >= 1 and changed.get("sail_end") != "A3"


def test_defaults_route_exactly_as_before(sail_aware):
    """No boat value, or the env values given explicitly: the same route to the second."""
    P, SP = sail_aware
    dlat, dlon = SLAT - 12.0 / 60.0, SLON
    before = leg(P, SP, dlat, dlon, "J1")
    with OPT.boat_costs(None, None, None):
        none = leg(P, SP, dlat, dlon, "J1")
    with OPT.boat_costs(peel_s=OPT.PEEL_COST_S, peel_tol=OPT.PEEL_HOLD_TOL):
        same = leg(P, SP, dlat, dlon, "J1")
    for r in (none, same):
        assert r["eta"] == before["eta"] and r["peels"] == before["peels"]
        assert r["sailed_nm"] == before["sailed_nm"]


def test_optimize_course_takes_the_boat_values(monkeypatch):
    seen = {}

    def fake(*a, **k):
        seen.update(tack=OPT.tack_cost_s(), peel=OPT.peel_cost_s(), tol=OPT.peel_hold_tol())
        return {}

    monkeypatch.setattr(OPT, "_optimize_course", fake)
    OPT.optimize_course({}, "c", 0, W, tack_cost_s=40, peel_cost_s=150, peel_hold_tol=0.02)
    assert seen == {"tack": 40.0, "peel": 150.0, "tol": 0.02}
    OPT.optimize_course({}, "c", 0, W)
    assert seen == {"tack": OPT.TACK_COST_S, "peel": OPT.PEEL_COST_S, "tol": OPT.PEEL_HOLD_TOL}


def test_a_free_sail_change_is_still_counted(sail_aware):
    """Cost 0 means the change costs no clock, not that it didn't happen (Codex on #486)."""
    P, SP = sail_aware
    dlat, dlon = SLAT - 12.0 / 60.0, SLON
    with OPT.boat_costs(peel_s=0):
        free = leg(P, SP, dlat, dlon, "J1")
    paid = leg(P, SP, dlat, dlon, "J1")
    assert free["peels"] >= 1 and free.get("sail_end") != "J1"
    assert free["peels"] == paid["peels"]


def test_clearing_the_field_means_the_default_even_if_the_seed_sets_one(tmp_path, monkeypatch):
    """A bundled profile with its own sail change cost: an edited copy without one (the Lab field
    cleared) routes on the router's default, not the seed's (Codex on #486)."""
    import json
    bundled, edited = tmp_path / "bundled", tmp_path / "edited"
    bundled.mkdir()
    edited.mkdir()
    monkeypatch.setattr(boats, "BUNDLED_DIR", str(bundled))
    monkeypatch.setattr(boats, "EDITED_DIR", str(edited))
    (bundled / "b1.json").write_text(json.dumps(dict(BASE, peel_cost_s=200, peel_hold_tol=0.1)))
    assert boats.get_boat("b1")["peel_cost_s"] == 200            # the seed alone: its own value
    (edited / "b1.json").write_text(json.dumps(BASE))
    b = boats.get_boat("b1")
    assert "peel_cost_s" not in b and "peel_hold_tol" not in b
    assert routerun.boat_inputs(b)["peel_cost_s"] is None


# ---- the playbook keeps them, and the debrief's best route pays the same (Codex on #486) ------
def test_playbook_freezes_the_costs_it_routed_with(monkeypatch):
    from app import synthesis
    seen = {}

    def fake(*a, **k):
        seen.update(synthesis._maneuver_costs())
        return {}

    monkeypatch.setattr(synthesis, "_synthesize", fake)
    synthesis.synthesize({"courses": []}, "c", 0, [], boat=dict(BASE, peel_cost_s=600,
                                                                  peel_hold_tol=0.1,
                                                                  tack_cost_s=40),
                         boat_polar={"x": 1})
    assert seen == {"tack_cost_s": 40.0, "peel_cost_s": 600.0, "peel_hold_tol": 0.1}
    synthesis.synthesize({"courses": []}, "c", 0, [], boat=dict(BASE), boat_polar={"x": 1})
    assert seen == {"tack_cost_s": OPT.TACK_COST_S, "peel_cost_s": OPT.PEEL_COST_S,
                    "peel_hold_tol": OPT.PEEL_HOLD_TOL}


def test_debrief_oracle_routes_on_the_frozen_costs():
    from app import judge
    routing = {"helm_factor": 1.0, "tack_cost_s": 40.0, "peel_cost_s": 600.0, "peel_hold_tol": 0.1}
    kw, src = judge._oracle_boat_kwargs(dict(BASE, peel_cost_s=30), {"routing": routing})
    assert src == "plan"
    assert (kw["tack_cost_s"], kw["peel_cost_s"], kw["peel_hold_tol"]) == (40.0, 600.0, 0.1)
    # a bundle frozen before the costs were kept: the router's defaults, as it was routed
    kw, _ = judge._oracle_boat_kwargs(dict(BASE, peel_cost_s=30), {"routing": {"helm_factor": 1}})
    assert kw["tack_cost_s"] is None and kw["peel_cost_s"] is None and kw["peel_hold_tol"] is None

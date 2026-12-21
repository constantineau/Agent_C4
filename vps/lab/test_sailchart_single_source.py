"""#501 single source, part 1: the sail chart decides every sail the router and the race plan pick.

  * ties and gaps: overlapping shapes fly the fastest sail by the polar, chart order on a tie;
    a cell no shape covers flies the polar's fastest sail, never the old crossover table's
  * the playbook's sail zones (boat_model) and its "sail guidance" plays come from the chart

The no-lock → current chart, lock-beats-current, seeding and playbook-freeze rules are in
test_chart_route_501.py and test_sail_chart_501.py.
"""
import os
import tempfile

import pytest

os.environ.setdefault("INGESTED_DIR", tempfile.mkdtemp())

from app import optimizer as OPT  # noqa: E402
from app import sailplan, synthesis  # noqa: E402
from shared import chart_route as CR  # noqa: E402
from shared import sail_chart as SC  # noqa: E402

import polar_fixture  # noqa: E402

polar_fixture.install()

SLAT, SLON = 44.0, -82.0
UP = (SLAT + 10.0 / 60.0, SLON)              # 10 nm dead upwind in a northerly
# ~8 nm on a broad reach (100°): the old table says J1 there, the polar's fastest is the A3
REACH = (SLAT - 8.0 * 0.17365 / 60.0, SLON + 8.0 * 0.98481 / 60.0 / 0.71934)


class Const:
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


def chart(*sails, version=5):
    return {"version": version, "sails": [{"name": n, "color": "#336699", "polygon": p}
                                          for n, p in sails]}


def course(dlat, dlon):
    return {"courses": [{"id": "x", "start": {"lat": SLAT, "lon": SLON}, "marks": [],
                         "finish": {"points": [{"lat": dlat, "lon": dlon}]}}]}


def opt(to, **kw):
    return OPT.optimize_course(course(*to), "x", 0, Const(), avoid=False, emit_exploration=False,
                               resolution="fast", **kw)


def flown(r):
    return {s["sail"] for s in r.get("sail_plan") or []}


# ---- ties: chart order -------------------------------------------------------------------------
@pytest.mark.parametrize("order", [("J2", "J1"), ("J1", "J2")])
def test_a_tie_in_an_overlap_goes_to_chart_order(order):
    """J1 and J2 share one curve (a jib change-down): equally fast, so the first in the chart
    wins, never the crossover table's (or jib change-down's) pick."""
    c = chart(*((n, sq(0, 90, 0, 40)) for n in order), ("S1", sq(90, 180, 0, 40)))
    jibs = [{"sail": "J3"}]                  # the old jib change-down says J3: ignored
    r = opt(UP, sail_chart=c, jib_crossovers=jibs)
    assert r["complete"] and flown(r) == {order[0]}
    assert {lg["sail"] for lg in r["legs"]} == {order[0]}
    assert r["sail_chart"]["forced"] == []   # no time lost: same curve


@pytest.mark.parametrize("order", [("S1", "A3"), ("A3", "S1")])
def test_an_overlap_takes_the_fastest_by_the_polar_whatever_the_order(order):
    c = chart(("J1", sq(0, 90, 0, 40)), *((n, sq(90, 180, 0, 40)) for n in order))
    r = opt((SLAT - 10.0 / 60.0, SLON), sail_chart=c)
    assert "S1" in flown(r) and "A3" not in flown(r)


# ---- gaps: the polar's fastest sail, never the crossover table ---------------------------------
def test_a_gap_flies_the_polars_fastest_sail_not_the_crossover_table():
    """On a 100° reach the old crossover table says J1, but the A3 is faster by the polar. With a
    chart that draws nothing on the reach, the route flies the A3 and says the chart has no sail
    there."""
    xo = sailplan.of(polar_fixture.sr33())
    assert sailplan.optimal_sail(12, 100, None, None, xo=xo) == "J1", "fixture drifted"
    gap = chart(("J1", sq(0, 60, 0, 40)), ("S1", sq(130, 180, 0, 40)))
    r = opt(REACH, sail_chart=gap)
    assert r["complete"] and "A3" in flown(r) and "J1" not in flown(r)
    assert all(lg["sail"] == "A3" for lg in r["legs"])
    sc = r["sail_chart"]
    assert sc["uncovered"] and sc["uncovered"][0]["polar"] == "A3"
    assert sc["notes"][0].startswith("Chart has no sail at 12 kn / ")


def test_choose_for_the_router_breaks_ties_by_chart_order():
    sp = {"J1": 7.0, "J2": 7.0, "S1": 6.0}.get
    assert CR.choose(("J2", "J1"), "J1", sp, prefer_polar=False) == ("J2", 7.0, "chart")
    assert CR.choose(("J1", "J2"), "J1", sp, prefer_polar=False) == ("J1", 7.0, "polar")
    assert CR.choose(("J2", "J1"), "J1", sp) == ("J1", 7.0, "polar")      # the advice: as before
    assert CR.choose((), "A3", sp, prefer_polar=False) == ("A3", None, "uncovered")


def test_routable_and_effective():
    cur = chart(("J1", sq(0, 180, 0, 40)), version=7)
    lock = SC.locked_copy(chart(("J1", sq(0, 90, 0, 40)), version=3), "r1", "Race 1", 1, "b")
    assert CR.routable(cur) is cur and CR.locked(cur) is None
    assert CR.effective(lock, cur, "b") is lock                 # a lock wins
    assert CR.effective(None, cur, "b") is cur                  # none: the current chart
    assert CR.effective(lock, cur, "other") is cur              # another boat's lock: ours
    assert CR.effective(None, None, "b") is None
    assert CR.routable({"version": 1, "sails": []}) is None
    assert SC.chart_label(cur) == "Unlocked chart v7"
    assert SC.chart_label(lock) == "Locked for Race 1 (v3)"


# ---- the race plan from the chart --------------------------------------------------------------
UPWIND = chart(("J1", sq(0, 90, 0, 10)), ("J3", sq(0, 90, 10, 40)),
               ("A3", sq(90, 140, 0, 40)), ("S1", sq(140, 180, 0, 40)), version=9)


def test_boat_model_sail_zones_come_from_the_chart():
    pol = polar_fixture.sr33()
    boat = {"boat_id": "sr33", "jib_crossovers": [{"sail": "J1", "tws_max": 14},
                                                  {"sail": "J2", "tws_min": 14}]}
    old = synthesis._boat_model(boat, pol)
    bm = synthesis._boat_model(boat, pol, UPWIND)
    assert "sail_zones_from" not in old
    assert bm["sail_zones_from"] == "Unlocked chart v9"
    xo = sailplan.of(pol)
    assert sorted(bm["crossovers"], key=float) == [str(b) for b in xo["tws_buckets"]]
    up = {z["sail"] for z in bm["crossovers"]["12"] if z["twa_min"] < 60}
    assert up == {"J3"}                                        # the chart's, not J1/J2's table
    assert {z["sail"] for z in bm["crossovers"]["8"] if z["twa_min"] < 60} == {"J1"}
    assert all(z["sail"] in {"J1", "J3", "A3", "S1"} for zs in bm["crossovers"].values() for z in zs)
    # #544 step 5: the jib change-downs are read off the chart (J1 to 10 kn, J3 from 10), not
    # the profile's J1/J2; no chart: the profile's stand
    assert bm["jib_crossovers"] == [{"sail": "J1", "tws_min": None, "tws_max": 10.0},
                                    {"sail": "J3", "tws_min": 10.0, "tws_max": 40.0}]
    assert bm["sail_settings_from"] == "Unlocked chart v9"
    assert old["jib_crossovers"] == boat["jib_crossovers"]


def leg(sail, tws, pos):
    return {"sail": sail, "wind": {"tws": tws}, "point_of_sail": pos}


def test_sail_guidance_plays_come_from_the_chart():
    """A beat in 8 kn under the J1: the chart changes to the J3 at 10 kn (the old table and jib
    change-downs would say J2 at 14). The play says so and names the chart."""
    pol = polar_fixture.sr33()
    jibs = [{"sail": "J1", "tws_max": 14}, {"sail": "J2", "tws_min": 14}]
    cons = {"legs": [leg("J1", 8.0, "beat")]}
    plays = synthesis._sail_guidance_plays(cons, jibs, None, pol, sail_chart=UPWIND)
    over = [p for p in plays if p["params"]["direction"] == "over"]
    assert over and over[0]["params"]["change_to"] == "J3"
    assert 10 <= over[0]["params"]["tws_threshold"] <= 11
    assert "From the sail chart (Unlocked chart v9)" in over[0]["guidance"]
    old = synthesis._sail_guidance_plays(cons, jibs, None, pol)
    assert all(p["params"]["change_to"] != "J3" for p in old)    # the old table never says J3
    assert all("sail chart" not in p["guidance"] for p in old)


def test_sail_guidance_plays_downwind_follow_the_chart():
    pol = polar_fixture.sr33()
    cons = {"legs": [leg("A3", 12.0, "reach")]}
    two = chart(("A3", sq(90, 180, 0, 14)), ("S1", sq(90, 180, 14, 40)), ("J1", sq(0, 90, 0, 40)))
    plays = synthesis._sail_guidance_plays(cons, None, None, pol, sail_chart=two)
    assert [(p["params"]["change_to"], p["params"]["tws_threshold"]) for p in plays
            if p["params"]["direction"] == "over"] == [("S1", 15.0)]


def test_chart_calls_never_pick_a_sail_outside_its_rated_angles():
    """Codex on #540: a J1 rated only to 90° must not 'beat' a valid S1 at 150° in the playbook's
    chart call (the plain polar lookup held the J1's last speed past its span; the router
    prices it 0 there)."""
    pol = {"sail_polars": {"J1": [(t, a, 9.0) for t in (6, 12, 20) for a in (40, 60, 90)],
                           "S1": [(t, a, 6.0) for t in (6, 12, 20) for a in (100, 150, 180)]}}
    both = chart(("J1", sq(0, 180, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    SP = {k: [tuple(p) for p in v] for k, v in pol["sail_polars"].items()}
    assert synthesis._chart_call(both, SP, 12.0, 150.0) == "S1"
    assert synthesis._chart_call(chart(("J1", sq(0, 60, 0, 40))), SP, 12.0, 150.0) == "S1"  # gap
    assert synthesis._chart_call(both, SP, 12.0, 60.0) == "J1"


# ---- Codex round 2 on #540 ---------------------------------------------------------------------
ENV6 = [(t, a, 6.0) for t in (4, 8, 12, 16, 20, 25) for a in range(30, 181, 10)]
CURVES = {"J1": [(t, a, 6.0) for t in (4, 12, 25) for a in (30, 60, 90)],
          "A3": [(t, a, 8.0) for t in (4, 12, 25) for a in (90, 135, 180)],
          "S1": [(t, a, 7.0) for t in (4, 12, 25) for a in (90, 135, 180)]}
RUN = (SLAT - 10.0 / 60.0, SLON)


def test_an_overlap_compares_sails_on_their_own_curves_not_the_envelope():
    """Envelope 6 kn, A3's curve 8, S1's 7, both allowed: the A3, whatever the chart order (the
    polar's sail used to be priced at the envelope's 6 and lose to the S1's 7)."""
    for order in (("S1", "A3"), ("A3", "S1")):
        c = chart(("J1", sq(0, 90, 0, 40)), *((n, sq(90, 180, 0, 40)) for n in order))
        with OPT.route_chart(c):
            r = OPT.route_leg(Const(), ENV6, SLAT, SLON, 0.0, *RUN, sail_polars=CURVES,
                              start_sail="A3")
        assert r["sail_end"] == "A3" and {s["sail"] for s in r["sail_track"]} == {"A3"}, order


def test_the_hold_keeps_a_slower_allowed_sail_only_within_the_tolerance():
    """#483's hold is deliberate hysteresis (no flapping, peel cost): a slower sail the chart
    ALLOWS is held while it is within the tolerance of the chart's fastest; past it, a change.
    A sail the chart doesn't allow is never held, whatever the tolerance."""
    both = chart(("J1", sq(0, 90, 0, 40)), ("A3", sq(90, 180, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    only_a3 = chart(("J1", sq(0, 90, 0, 40)), ("A3", sq(90, 180, 0, 40)))

    def end(c, tol):
        with OPT.route_chart(c), OPT.boat_costs(peel_tol=tol):
            return OPT.route_leg(Const(), ENV6, SLAT, SLON, 0.0, *RUN, sail_polars=CURVES,
                                 start_sail="S1")["sail_end"]
    assert end(both, 0.2) == "S1"            # 7 kn is within 20% of 8: held
    assert end(both, 0.05) == "A3"           # not within 5%: changed
    assert end(only_a3, 0.5) == "A3"         # not allowed: changed, whatever the tolerance


def test_guidance_plays_scan_the_legs_own_angle():
    """A J1 reach at 80° in a chart whose J1 runs to 90°: no 'change to A3' play (the fixed
    100° 'reach' angle used to find one). An older bundle without the leg's angle keeps it."""
    pol = polar_fixture.sr33()
    c = chart(("J1", sq(0, 90, 0, 40)), ("A3", sq(90, 180, 0, 40)))
    at80 = dict(leg("J1", 12.0, "reach"), twa=80.0)
    assert synthesis._sail_guidance_plays({"legs": [at80]}, None, None, pol, sail_chart=c) == []
    old = synthesis._sail_guidance_plays({"legs": [leg("J1", 12.0, "reach")]}, None, None, pol,
                                         sail_chart=c)
    assert old and all(p["params"]["change_to"] == "A3" for p in old)


def test_route_legs_carry_their_rhumb_twa():
    r = opt(REACH, sail_chart=chart(("J1", sq(0, 180, 0, 40))))
    assert abs(r["legs"][0]["twa"] - 100.0) < 1.5


# ---- Codex round 3 on #540 ---------------------------------------------------------------------
def test_the_hold_compares_the_two_sails_own_curves():
    """Envelope 10, the call's (A3) curve 8, the S1 up at 7.5, tolerance 10%: 7.5 is within 10%
    of 8, so the S1 is held (it used to be compared with the envelope's 10 and peeled)."""
    env10 = [(t, a, 10.0) for t, a, _v in ENV6]
    curves = dict(CURVES, S1=[(t, a, 7.5) for t, a, _v in CURVES["S1"]])
    both = chart(("J1", sq(0, 90, 0, 40)), ("A3", sq(90, 180, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    with OPT.route_chart(both), OPT.boat_costs(peel_tol=0.1):
        r = OPT.route_leg(Const(), env10, SLAT, SLON, 0.0, *RUN, sail_polars=curves,
                          start_sail="S1")
    assert r["sail_end"] == "S1" and r["peels"] == 0


def route_up(c, start, peel_s=300):
    with OPT.route_chart(c), OPT.boat_costs(peel_s=peel_s):
        return OPT.route_leg(Const(), ENV6, SLAT, SLON, 0.0, *UP, sail_polars=CURVES,
                             start_sail=start)


def test_a_curve_mate_up_is_kept_and_a_forced_change_down_pays_the_peel():
    """J2 up, J1 and J2 on one curve: with both allowed (J1 first in the chart) the J2 stays, no
    change for nothing. When the chart no longer allows the J2, the change to the J1 is a sail
    change and pays the peel cost."""
    both = chart(("J1", sq(0, 90, 0, 40)), ("J2", sq(0, 90, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    kept = route_up(both, "J2")
    assert {s["sail"] for s in kept["sail_track"]} == {"J2"} and kept["peels"] == 0
    only_j1 = chart(("J1", sq(0, 90, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    forced, cheap = route_up(only_j1, "J2", 300), route_up(only_j1, "J2", 0)
    assert forced["sail_end"] == "J1" and forced["peels"] >= 1
    assert forced["eta"] - cheap["eta"] == pytest.approx(300.0 * forced["peels"], abs=1.0)


# ---- Codex round 4 on #540 ---------------------------------------------------------------------
def test_a_cell_no_shape_covers_uses_the_same_hold_rule():
    """No shape downwind: every sail is allowed, and the S1 up (7.5) is held within 10% of the
    polar's A3 (8) although the envelope says 10 (the legacy rule compared with the envelope)."""
    env10 = [(t, a, 10.0) for t, a, _v in ENV6]
    curves = dict(CURVES, S1=[(t, a, 7.5) for t, a, _v in CURVES["S1"]])
    with OPT.route_chart(chart(("J1", sq(0, 90, 0, 40)))), OPT.boat_costs(peel_tol=0.1):
        r = OPT.route_leg(Const(), env10, SLAT, SLON, 0.0, *RUN, sail_polars=curves,
                          start_sail="S1")
    assert r["sail_end"] == "S1" and r["peels"] == 0


def test_a_gear_loss_never_flies_the_excluded_sail_the_chart_calls():
    """J2 out of service: a chart that calls only the J2 upwind can't fly it (it would be priced
    on the J1's curve); the polar's remaining sail goes, on the route and the leg's sail."""
    c = chart(("J2", sq(0, 90, 0, 40)), ("S1", sq(90, 180, 0, 40)))
    assert flown(opt(UP, sail_chart=c)) == {"J2"}
    r = opt(UP, sail_chart=c, exclude_sails=["J2"])
    assert r["complete"] and "J2" not in flown(r)
    assert all(lg["sail"] != "J2" for lg in r["legs"])
    with OPT.route_chart(c):
        held = OPT.route_leg(Const(), ENV6, SLAT, SLON, 0.0, *UP, sail_polars=CURVES,
                             start_sail="J2", exclude_sails=["J2"])
    assert held["sail_end"] != "J2" and held["peels"] >= 1


def test_an_envelope_only_boat_pays_for_a_change_the_chart_forces():
    """No per-sail curves: J1 up, the chart allows only the S1 downwind. Changing is a sail
    change (peel cost), not a free first set; a sail the chart allows is kept."""
    only_s1 = chart(("J1", sq(0, 90, 0, 40)), ("S1", sq(90, 180, 0, 40)))

    def run(start, peel_s):
        with OPT.route_chart(only_s1), OPT.boat_costs(peel_s=peel_s):
            return OPT.route_leg(Const(), ENV6, SLAT, SLON, 0.0, *RUN, start_sail=start)
    dear, cheap = run("J1", 300), run("J1", 0)
    assert dear["sail_end"] == "S1" and dear["peels"] >= 1
    assert dear["eta"] - cheap["eta"] == pytest.approx(300.0 * dear["peels"], abs=1.0)
    kept = run("S1", 300)
    assert kept["sail_end"] == "S1" and kept["peels"] == 0

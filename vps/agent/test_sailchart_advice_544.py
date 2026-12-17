"""#544 step 6: the sensor computer's sail advice fully on the sail chart aboard.

With a chart aboard the advice calls the sail by the ROUTER's rule (shared/chart_route.choose with
prefer_polar=False, as the Lab optimizer and the GPU re-route do), so the advice names the sail the
route flies:
  * an overlap: the fastest allowed sail on its own curve, never the speed guide's pick;
  * a gap (no shape): the polar's fastest sail by its curves;
  * sails marked out of service are dropped;
  * the crew-set sail is held while the chart allows it and its curve is within the hold
    tolerance of the best's, else a change call (the route's hysteresis);
  * the zones (dial, tile look-ahead) and the next crossover are the chart's.
No chart aboard: exactly the old advice.
"""
import json
import os

import pytest

os.environ["BOAT_ID"] = "sr33"     # the shore agent's sail guide is its own boat's (#304)

from app import sails  # noqa: E402
from shared import boat_polar as BP  # noqa: E402
from shared import chart_route as CR  # noqa: E402
from shared import sail_chart as SC  # noqa: E402

BOAT = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "..", "lab", "boats", "sr33.json")))
LOCK = {"race_id": "r1", "race_name": "Race 1", "at": 1, "boat_id": "sr33"}


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


def chart_of(*sails_):
    return {"version": 9, "locked": dict(LOCK),
            "sails": [{"name": n, "color": "#336699", "polygon": p} for n, p in sails_]}


# J1 and A3 overlap 90-130°; S1 deep. sr33 at 12 kn / 100°: the guide says J1, the A3's own
# curve is faster (8.1 vs 7.8 kn, inside the 6 % hold tolerance); at 120° the J1 is 11 % slower.
OVERLAP = chart_of(("J1", sq(30, 130, 0, 40)), ("A3", sq(90, 150, 0, 40)),
                   ("S1", sq(150, 180, 0, 40)))
# nothing drawn 95-105°: the polar's fastest there (A3 at 100°, where the guide says J1)
GAP = chart_of(("J1", sq(30, 95, 0, 40)), ("A3", sq(105, 150, 0, 40)),
               ("S1", sq(150, 180, 0, 40)))


def _speeds():
    block = BP.resolve(BOAT)
    fn = CR.sail_speeds(block["sail_polars"])
    fn.sails = [k for k, v in block["sail_polars"].items() if v]
    return fn


SPD = _speeds()


@pytest.fixture()
def aboard(monkeypatch):
    state = {"oos": set()}
    monkeypatch.setattr(sails, "_chart_speeds", lambda src=None: SPD)
    monkeypatch.setattr(sails, "_out_of_service", lambda: state["oos"])
    monkeypatch.setattr(sails, "_hold_tol", lambda: 0.06)

    def put(c):
        monkeypatch.setattr(sails, "_aboard_chart", lambda: c)
    state["put"] = put
    return state


def route_pick(chart, tws, twa, gone=()):
    """The router's call (optimizer.polar_sail + chart_choice), from shared/chart_route alone."""
    gone = {g.upper() for g in gone}
    curves = [s for s in SPD.sails if s.upper() not in gone]
    polar = CR.fastest(curves, lambda s: SPD(s, tws, twa))[0]
    here = tuple(n for n in SC.sails_at(chart, tws, twa) if n.upper() not in gone)
    sail, _v, kind = CR.choose(here, polar, lambda s: SPD(s, tws, twa), prefer_polar=False)
    return polar if kind in ("uncovered", "unsailable") else sail


def test_overlap_names_the_faster_sail_the_route_flies(aboard):
    aboard["put"](None)
    assert sails.get_sail_advice(12, 100, None, BOAT)["optimal_sail"] == "J1"   # the guide's
    aboard["put"](OVERLAP)
    r = sails.get_sail_advice(12, 100, None, BOAT)
    assert r["optimal_sail"] == "A3" == route_pick(OVERLAP, 12, 100)
    assert r["source"] == "chart" and r["chart"]["polar_sail"] == "A3"
    # J1 is within the hold tolerance at 100°: a toss-up, said that way
    assert r["tossup_with"] == ["J1"] and r["recommendation"] == "A3 or J1: either is fine."
    # at 120° the J1 is well off: not a toss-up
    r = sails.get_sail_advice(12, 120, None, BOAT)
    assert r["optimal_sail"] == "A3" and r["tossup_with"] == []
    assert r["recommendation"] == "Chart says A3."


def test_advice_matches_the_route_everywhere(aboard):
    for chart in (OVERLAP, GAP):
        aboard["put"](chart)
        for tws in (6, 9, 12, 16, 20):
            for twa in range(35, 181, 5):
                want = route_pick(chart, tws, twa)
                if want is None:        # no curve sails here (too tight): the router keeps
                    continue            # the sail up, the advice the guide's; nothing to compare
                got = sails.get_sail_advice(tws, twa, None, BOAT)["optimal_sail"]
                assert got == want, (chart["sails"][0], tws, twa)


def test_a_gap_flies_the_polars_fastest(aboard):
    aboard["put"](GAP)
    r = sails.get_sail_advice(12, 100, None, BOAT)
    assert r["chart"]["allowed"] == [] and r["chart"]["note"] == sails.CHART_NONE_HERE
    assert r["optimal_sail"] == "A3"          # by the curves; the guide said J1
    assert r["recommendation"].endswith(sails.CHART_NONE_HERE)


def test_the_crew_sail_is_held_like_the_route_holds_it(aboard):
    aboard["put"](OVERLAP)
    r = sails.get_sail_advice(12, 100, "J1", BOAT)          # 4 % off the A3: held
    assert r["fit"] == "in_range" and r["wrong_sail"] is False and r["change_to"] is None
    assert r["recommendation"] == "J1 or A3: either is fine."
    r = sails.get_sail_advice(12, 120, "J1", BOAT)          # 11 % off: change, like the route
    assert r["fit"] == "wrong_angle" and r["wrong_sail"] is True and r["change_to"] == "A3"
    assert r["recommendation"] == "Change to A3. A3 is faster here."
    r = sails.get_sail_advice(12, 120, "A3", BOAT)          # the best, J1 far off: no toss-up
    assert r["fit"] == "in_range" and r["recommendation"] == "In A3."


def test_sails_out_of_service_are_dropped(aboard):
    aboard["put"](OVERLAP)
    aboard["oos"] = {"A3"}
    r = sails.get_sail_advice(12, 120, None, BOAT)
    assert r["optimal_sail"] == "J1" == route_pick(OVERLAP, 12, 120, gone={"A3"})
    assert "A3" not in r["chart"]["allowed"]
    assert all(z["sail"] != "A3" for z in r["zones"])


def test_zones_and_next_crossover_come_from_the_chart(aboard):
    aboard["put"](None)
    guide = sails.get_sail_advice(12, 60, None, BOAT)
    aboard["put"](OVERLAP)
    r = sails.get_sail_advice(12, 60, None, BOAT)
    assert r["zones"] != guide["zones"] and r["overlaps"] == []
    zs = r["zones"]
    assert zs[0]["twa_min"] == 0.0 and zs[-1]["twa_max"] == 180.0
    assert all(a["twa_max"] == b["twa_min"] for a, b in zip(zs, zs[1:]))
    at = lambda a: next(z for z in zs if z["twa_min"] <= a <= z["twa_max"])  # noqa: E731
    # the A3 takes over inside the overlap where its own curve passes the J1's; the J1 still
    # fits there (within the hold tolerance) until ~105°, then only the A3 does
    assert at(60)["sail"] == "J1" and "ok" not in at(60)
    assert at(100)["sail"] == "A3" and at(100)["ok"] == ["J1", "A3"]
    assert at(120)["sail"] == "A3" and "ok" not in at(120)
    assert at(170)["sail"] == "S1"
    # the J1's next change is where it stops fitting (~105°), not where the A3 starts to lead
    nx = r["next_crossover"]
    assert nx["to_sail"] == "A3" and nx["ok"] == ["A3"]
    assert nx["at_twa"] == at(120)["twa_min"] and 100 < nx["at_twa"] <= 110
    assert nx["direction"] == "bear away" and nx["deg_away"] == round(nx["at_twa"] - 60, 1)
    # the same for the J1 up at 100° (inside the overlap); the A3 up: its next is the S1
    assert sails.get_sail_advice(12, 100, "J1", BOAT)["next_crossover"]["at_twa"] == nx["at_twa"]
    assert sails.get_sail_advice(12, 100, "A3", BOAT)["next_crossover"]["to_sail"] == "S1"


def test_old_payload_without_curves_keeps_working(aboard, monkeypatch):
    """A Deploy push from before the per-sail curves (no sail_polars): the chart still calls the
    sail, by chart order inside an overlap (the router's rule with no curves), and a gap flies the
    speed guide's sail."""
    monkeypatch.setattr(sails, "_chart_speeds", lambda src=None: None)
    aboard["put"](OVERLAP)
    r = sails.get_sail_advice(12, 120, None, BOAT)
    assert r["optimal_sail"] == "J1" and r["source"] == "chart"      # chart order, no curves
    assert r["tossup_with"] == ["A3"]                                # nothing to price: either
    aboard["put"](GAP)
    r = sails.get_sail_advice(12, 100, None, BOAT)
    assert r["optimal_sail"] == "J1" and r["chart"]["allowed"] == []  # the guide's sail
    assert [z["sail"] for z in r["zones"]][0] == "J1" and r["zones"][-1]["sail"] == "S1"


def test_no_chart_is_the_old_advice(aboard):
    aboard["put"](None)
    for tws, twa, up in ((12, 100, None), (12, 120, "J1"), (18, 328, "J1"), (8, 160, "S1")):
        r = sails.get_sail_advice(tws, twa, up, BOAT)
        assert "chart" not in r and r.get("source") is None
        assert all("ok" not in z for z in r["zones"])

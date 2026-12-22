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


# ---- Codex on #550: the call, the change and the words never contradict each other -----------
def test_a_gap_judges_the_sail_up_against_the_polars_pick(aboard):
    """6 kn / 100° in the gap: the polar flies the A3. With the A3 up, no 'change to J1'."""
    aboard["put"](GAP)
    r = sails.get_sail_advice(6, 100, "A3", BOAT)
    assert r["optimal_sail"] == "A3"
    assert r["fit"] == "in_range" and r["change_to"] is None and r["wrong_sail"] is False
    assert "Change to" not in r["recommendation"] and "J1" not in r["recommendation"]
    assert r["recommendation"].endswith(sails.CHART_NONE_HERE)
    # the J1 up there, well off the A3's curve: a change to the A3, said so
    r = sails.get_sail_advice(12, 100, "J1", BOAT)
    if not (SPD("J1", 12, 100) >= SPD("A3", 12, 100) * 0.94):
        assert r["change_to"] == "A3" and r["recommendation"].startswith("Change to A3.")


def test_a_sail_out_of_service_up_is_a_change_call(aboard):
    """A3 up and marked out of service at 12 kn / 120°: the chart calls the J1 and says change."""
    aboard["put"](OVERLAP)
    aboard["oos"] = {"A3"}
    r = sails.get_sail_advice(12, 120, "A3", BOAT)
    assert r["optimal_sail"] == "J1" and r["tossup_with"] == []
    assert r["change_to"] == "J1" and r["wrong_sail"] is True and r["fit"] != "in_range"
    assert r["recommendation"] == "Change to J1. A3 is out of service."
    assert "either is fine" not in r["recommendation"]


def _consistent(r, crew, gone, where):
    rec = r.get("recommendation") or ""
    opt, to = r.get("optimal_sail"), r.get("change_to")
    g = {x.upper() for x in gone}
    assert opt is None or opt.upper() not in g, where
    assert not {t.upper() for t in r.get("tossup_with") or ()} & g, where
    if "either is fine" in rec:
        named = [n.strip() for n in rec.split(":")[0].split(" or ")]
        assert not {n.upper() for n in named} & g, where
        assert opt in named, where
        # only the called sail and its toss-ups (within the hold tolerance) are "fine"
        assert set(named) <= {opt} | set(r.get("tossup_with") or ()), where
    if crew and crew.upper() in g and opt:
        assert to, where                                  # a sail out of service up: change
    if to:
        # `fit` carries the change (the tile reads it); `wrong_sail` keeps its old meaning (a
        # wrong sail family), so a jib change-down by the guide's bands may leave it False
        assert r.get("fit") not in (None, "in_range", "no_model"), where
        assert to.upper() != str(crew).upper() and to.upper() not in g, where
        assert to in rec, where
        assert "either is fine" not in rec and " is fine" not in rec, where
        if "Change to " in rec:
            assert rec.split("Change to ", 1)[1].startswith(to) or \
                rec.split("Change to ", 1)[1].startswith(sails.label(to, BOAT)), where
    else:
        assert not r.get("wrong_sail"), where
        assert "Change to" not in rec and "out of range" not in rec, where
    # a sail out of service is only ever named as out of service
    import re
    for x in g:
        left = re.sub(r"(Jib \(|Asym |Kite \()?" + re.escape(x) + r"\)? is out of service", "",
                      rec, flags=re.I)
        assert not sails._names_any(left, {x}), where
    if crew and r.get("fit") == "in_range" and r.get("source") == "chart" and r.get("_spd") \
            and crew in SPD.sails and opt in SPD.sails and crew != opt:
        # kept only where the route would keep it: allowed here (no edge stickiness) and
        # within the hold tolerance on its own curve
        here = [n for n in SC.sails_at(r["_chart"], r["_tws"], r["_twa"]) if n.upper() not in g]
        assert crew in here or not here, where
        v, b = SPD(crew, r["_tws"], r["_twa"]), SPD(opt, r["_tws"], r["_twa"])
        assert v >= b * 0.94 - 1e-9, where


# the J1's shape ends at 106°: at 108-110° it is inside the chart view's edge stickiness, and
# the A3 is >6 % faster there in 16 kn
EDGE = chart_of(("J1", sq(30, 106, 0, 40)), ("A3", sq(90, 180, 0, 40)))
# three sails overlap from 90°: at 12 kn / 120° the S1 is within the tolerance of the A3, the J1
# well off
THREE = chart_of(("J1", sq(30, 180, 0, 40)), ("A3", sq(90, 180, 0, 40)),
                 ("S1", sq(90, 180, 0, 40)))


def test_a_sail_just_outside_its_shape_is_not_kept(aboard):
    """Codex round 3 on #550: the edge stickiness never holds a sail the route would change."""
    aboard["put"](EDGE)
    r = sails.get_sail_advice(16, 110, "J1", BOAT)
    assert r["optimal_sail"] == "A3" and r["change_to"] == "A3" and r["fit"] != "in_range"
    assert r["recommendation"] == "J1 is out of range here. Chart says A3."


def test_either_is_fine_lists_only_the_toss_ups(aboard):
    aboard["put"](THREE)
    r = sails.get_sail_advice(12, 120, "S1", BOAT)
    assert r["optimal_sail"] == "A3" and r["tossup_with"] == ["S1"] and r["fit"] == "in_range"
    assert r["recommendation"] == "S1 or A3: either is fine."
    r = sails.get_sail_advice(12, 120, "J1", BOAT)
    assert r["change_to"] == "A3"


def test_every_charted_sail_out_of_service(aboard):
    aboard["put"](OVERLAP)
    aboard["oos"] = {"J1", "A3", "S1"}
    r = sails.get_sail_advice(12, 120, "A3", BOAT)
    assert r["optimal_sail"] is None and r["change_to"] is None
    assert r["recommendation"].startswith("No sail call here.")


@pytest.mark.parametrize("curves", [True, False], ids=["curves", "no-curves"])
def test_advice_never_contradicts_itself(aboard, monkeypatch, curves):
    """…with the per-sail curves aboard, and without them (an old push: the speed guide's fit and
    words in a gap, never naming a sail out of service; Codex round 2 on #550)."""
    monkeypatch.setattr(sails, "_chart_speeds", lambda src=None: SPD if curves else None)
    for chart in (OVERLAP, GAP, EDGE, THREE):
        aboard["put"](chart)
        for gone in ((), ("A3",), ("J1",), ("J2",), ("J2", "J3"), ("J1", "A3", "S1")):
            aboard["oos"] = set(gone)
            for tws in (6, 12, 16, 22):
                for twa in (list(range(40, 181, 10)) + [108, 110] if curves
                            else (60, 98, 100, 102, 120, 160)):
                    for crew in (None, "J1", "J2", "J3", "A3", "S1", "C0"):
                        r = sails.get_sail_advice(tws, twa, crew, BOAT)
                        if not r.get("available"):
                            continue
                        r.update(_chart=chart, _tws=tws, _twa=twa, _spd=curves)
                        _consistent(r, r.get("crew_sail"), gone,
                                    (chart["sails"][1]["polygon"][0], gone, tws, twa, crew,
                                     r.get("optimal_sail"), r.get("fit"), r.get("change_to"),
                                     r.get("recommendation")))


def test_no_curves_gap_never_calls_a_sail_out_of_service(aboard, monkeypatch):
    """Codex round 2 on #550: no curves aboard, J1 up and overpowered in the gap, J2 out."""
    monkeypatch.setattr(sails, "_chart_speeds", lambda src=None: None)
    aboard["put"](GAP)
    aboard["oos"] = {"J2"}
    r = sails.get_sail_advice(16, 100, "J1", BOAT)
    assert r["change_to"] != "J2" and "Change to J2" not in r["recommendation"]
    assert r["recommendation"].startswith("Keep J1. J2 is out of service.")


# ---- #584: curves aboard, but none has a speed at this angle: the speed guide's sail, said so ----
def test_no_curve_here_names_the_speed_guide_584(aboard):
    """12 kn at 20° (no shape, no curve) and 30° (the J1's shape, no curve): the route flies the
    speed guide's sail there (the optimizer's polar_sail falls back to the crossover table), so
    the advice keeps that call but never calls it the polar's or 'faster'."""
    assert all(not SPD(s, 12, a) for s in SPD.sails for a in (20, 30))
    aboard["put"](None)
    guide = sails.get_sail_advice(12, 20, None, BOAT)["optimal_sail"]
    assert guide
    aboard["put"](GAP)
    r = sails.get_sail_advice(12, 20, None, BOAT)
    assert r["optimal_sail"] == guide and r["chart"]["polar_from"] == "speed guide"
    assert "(speed guide)" in r["recommendation"]
    # never both labels (Codex on #597): an uncovered area says the guide's note, not "Polar advice"
    assert "Polar advice" not in r["recommendation"] and "Polar advice" not in str(r["chart"].get("note"))
    up = next(s for s in ("A3", "S1") if s != guide)
    r = sails.get_sail_advice(12, 20, up, BOAT)
    assert r["change_to"] == guide and r["fit"] not in (None, "in_range", "no_model")
    assert "faster" not in r["recommendation"] and "(speed guide)" in r["recommendation"]
    r = sails.get_sail_advice(12, 30, None, BOAT)                    # charted, no curve
    assert r["chart"]["unsailable"] is True and r["chart"]["polar_from"] == "speed guide"
    assert f"Speed guide says {r['optimal_sail']}." in r["chart"]["note"]
    assert "Polar says" not in r["chart"]["note"]
    # a curve covers the angle: the polar's own call, no label
    r = sails.get_sail_advice(12, 100, None, BOAT)
    assert "polar_from" not in r["chart"] and "speed guide" not in r["recommendation"]


def test_fit_on_chart_finds_a_thin_part_of_the_shape_590():
    """#590 (the same 0.5 kn scan in the advice's out-of-range reason): exact, not sampled."""
    c = chart_of(("C0", [[50, 0], [100, 0.2], [50, 20]]))
    assert sails._fit_on_chart(c, "C0", 5, 99.9) == "overpowered"
    c = chart_of(("C0", [[50, 20], [110, 10.2], [50, 30]]))
    assert sails._fit_on_chart(c, "C0", 5, 109.5) == "underpowered"
    assert sails._fit_on_chart(c, "C0", 5, 111) == "wrong_angle"


def test_every_curved_sail_out_of_service_names_the_speed_guide_584(aboard, monkeypatch):
    """Codex on #597: the curves aboard are all out of service and the guide names a sail still
    in service (no curve of its own): the guide's call, labelled as the guide's."""
    def spd(s, tws, twa):
        return SPD(s, tws, twa) if s.upper() in ("A3", "S1") else None
    spd.sails = ["A3", "S1"]
    monkeypatch.setattr(sails, "_chart_speeds", lambda src=None: spd)
    aboard["oos"] = {"A3", "S1"}
    aboard["put"](GAP)
    r = sails.get_sail_advice(12, 20, None, BOAT)
    assert r["optimal_sail"] == "J1" and r["chart"]["polar_from"] == "speed guide"
    assert "(speed guide)" in r["recommendation"]

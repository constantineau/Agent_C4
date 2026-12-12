"""#501 part 4: sail tests — steady stretches from our own sailing, per-cell evidence, and the
chart shape changes they propose. Pure: synthetic fixes in the boat log's shape ({t, lat, lon,
sog, cog, tws, twa 0-360, stw}) and sail-log taps ({t, flying, reef, out_of_service}).
"""
import math
import random

import pytest

from shared import sail_chart as SC

from app import sailtests as ST

T0 = 1_784_000_000.0


def leg(t0, secs, tws=12.0, twa=45.0, stw=6.5, cog=10.0, jitter=0.0, seed=1):
    """1 Hz fixes. `twa` as the boat log gives it (0-360: >180 is the other tack)."""
    rnd = random.Random(seed)
    j = lambda: rnd.uniform(-jitter, jitter) if jitter else 0.0  # noqa: E731
    return [{"t": t0 + i, "lat": 43.0, "lon": -82.4, "sog": stw, "cog": cog,
             "tws": tws + j(), "twa": twa + j(), "stw": stw + j() * 0.1} for i in range(int(secs))]


def taps(*entries):
    return [{"t": t, "flying": list(fly), "reef": None, "out_of_service": []} for t, fly in entries]


def find(fixes, log, man=()):
    return ST.find_stretches(fixes, log, manoeuvres=list(man), recording=T0)


# ---- 1. steady stretches ------------------------------------------------------------------------
def test_a_steady_leg_is_one_stretch_with_its_sail():
    st, counts = find(leg(T0, 200, jitter=0.5), taps((T0 - 100, ["J1"])))
    assert len(st) == 1
    s = st[0]
    assert s["config"] == "J1" and s["recording"] == T0
    assert 195 <= s["seconds"] <= 200
    assert abs(s["tws"] - 12) < 0.3 and abs(s["twa"] - 45) < 0.5 and abs(s["stw"] - 6.5) < 0.1
    assert counts["used"] == s["fixes"]


def test_a_long_leg_is_cut_into_tests_of_at_most_max_seconds():
    st, _ = find(leg(T0, 700), taps((T0 - 100, ["J1"])))
    assert [s["seconds"] for s in st] == [300.0, 300.0, 100.0]


def test_too_short_is_no_stretch():
    st, _ = find(leg(T0, int(ST.MIN_SECONDS) - 15), taps((T0 - 100, ["J1"])))
    assert st == []


def test_unsteady_wind_is_no_stretch():
    fx = leg(T0, 400)
    for f in fx:                                        # +-4 kn swings every 30 s
        f["tws"] = 12.0 + 4.0 * math.sin((f["t"] - T0) * 2 * math.pi / 60.0)
    assert find(fx, taps((T0 - 100, ["J1"])))[0] == []


def test_unsteady_angle_or_speed_is_no_stretch():
    fx = leg(T0, 400)
    for f in fx:
        f["twa"] = 45.0 + 15.0 * math.sin((f["t"] - T0) * 2 * math.pi / 80.0)
    assert find(fx, taps((T0 - 100, ["J1"])))[0] == []
    fx = leg(T0, 400)
    for f in fx:
        f["stw"] = 6.5 + 1.2 * math.sin((f["t"] - T0) * 2 * math.pi / 80.0)
    assert find(fx, taps((T0 - 100, ["J1"])))[0] == []


def test_a_tack_inside_splits_and_settles():
    # 200 s starboard, a tack, 200 s port (TWA 45 -> 315 in the boat log's 0-360)
    fx = leg(T0, 200, twa=45.0) + leg(T0 + 200, 200, twa=315.0, cog=100.0)
    st, _ = find(fx, taps((T0 - 100, ["J1"])))
    assert len(st) == 2
    assert st[0]["t1"] < T0 + 200
    assert st[1]["t0"] >= T0 + 200 + ST.SETTLE_S           # nothing counts while it settles
    assert all(abs(s["twa"] - 45) < 0.5 for s in st)       # folded


def test_a_listed_manoeuvre_is_cut_out_with_its_settle_time():
    fx = leg(T0, 400)
    man = [{"t_start": T0 + 150, "t_end": T0 + 170}]
    st, counts = find(fx, taps((T0 - 100, ["J1"])), man)
    assert counts["manoeuvres"] == 1
    for s in st:
        assert s["t1"] < T0 + 150 - ST.PRE_TURN_S or s["t0"] > T0 + 170 + ST.SETTLE_S


def test_a_sail_change_inside_splits_and_settles():
    fx = leg(T0, 500)
    st, counts = find(fx, taps((T0 - 100, ["J2"]), (T0 + 200, ["J3"])))
    assert counts["sail_changes"] == 2
    assert [s["config"] for s in st] == ["J2", "J3"]
    assert st[0]["t1"] < T0 + 200 - ST.PRE_TURN_S
    assert st[1]["t0"] > T0 + 200 + ST.SETTLE_S


def test_no_sail_log_and_a_hole_in_the_record():
    st, counts = find(leg(T0, 200), [])
    assert st == [] and counts["no_sails"] == 200
    fx = leg(T0, 50) + leg(T0 + 80, 50)                    # 30 s hole: two 50 s runs, both short
    assert find(fx, taps((T0 - 100, ["J1"])))[0] == []


def test_head_to_wind_and_missing_instruments_are_not_sailing():
    fx = leg(T0, 200, twa=10.0)
    st, counts = find(fx, taps((T0 - 100, ["J1"])))
    assert st == [] and counts["not_sailing"] == 200
    fx = leg(T0, 200)
    for f in fx:
        f["tws"] = None
    assert find(fx, taps((T0 - 100, ["J1"])))[1]["no_instruments"] == 200


def test_the_sail_a_config_tests():
    assert ST.chart_sail("A3+SS", ["J1", "A3"]) == "A3"
    assert ST.chart_sail("J2", ["J2", "J3"]) == "J2"
    assert ST.chart_sail("A3+J1", ["J1", "A3"]) == "A3"     # the kite drives
    assert ST.chart_sail("J1+J3", ["J1", "J3"]) == ST.AMBIGUOUS   # a peel half-tapped
    assert ST.chart_sail("SS", ["J1"]) is None
    assert ST.chart_sail("C0+SS", []) == "C0"               # not on the chart: still the driver
    assert ST.chart_sail(None) is None
    # a peel logged with only one of the two jibs on the chart is still a peel
    assert ST.chart_sail("J1+J2", ["J1"]) == ST.AMBIGUOUS
    assert ST.chart_sail("A3+S1", ["A3"]) == ST.AMBIGUOUS
    assert ST.chart_sail("A3+J1", ["J1"]) == "A3"           # the kite is the test, charted or not
    assert ST.chart_sail("HEAVY", ["HEAVY"]) == "HEAVY"     # a charted sail with no family


def test_a_half_tapped_peel_is_no_evidence_for_the_charted_jib():
    one = {"version": 1, "sails": [{"name": "J1", "color": "#4f6bed", "polygon": sq(30, 100, 0, 30)}]}
    st = [stretch(13.0, 45.0, 7.0, "J1+J2", t0=T0 + 1000 * i) for i in range(5)]
    sc = ST.score(st, flat, ["J1"])
    assert all(s["sail"] is None for s in sc)
    assert ST.cells(sc) == [] and ST.propose(sc, one) == []


# ---- 2. per-cell evidence -----------------------------------------------------------------------
def stretch(tws, twa, stw, cfg, secs=120.0, rec=T0, t0=T0):
    return {"recording": rec, "t0": t0, "t1": t0 + secs, "seconds": secs, "fixes": int(secs),
            "tws": tws, "twa": twa, "stw": stw, "config": cfg}


def flat(tws, twa):
    return 7.0


def test_score_puts_each_stretch_in_a_build_cell_against_the_polar():
    sc = ST.score([stretch(13.0, 47.0, 7.0, "J3"), stretch(13.0, 47.0, 6.3, "J1+J3")],
                  flat, ["J1", "J3"])
    assert sc[0]["cell"] == [6, 3] and sc[0]["pct"] == 100.0 and sc[0]["sail"] == "J3"
    assert sc[1]["sail"] is None                          # two jibs: not a test of either
    box = ST.cell_box(6, 3)
    assert box == [45.0, 50.0, 12.0, 14.0]
    assert ST.cell_of(40.0, 180.0) == (ST.N_T - 1, ST.N_A - 1)
    assert ST.cell_of(45.0, 90.0) is None


def test_cells_aggregate_per_sail_time_weighted():
    sc = ST.score([stretch(13.0, 47.0, 7.0, "J3", secs=100), stretch(13.4, 46.0, 6.3, "J3", secs=300),
                   stretch(13.0, 47.0, 6.6, "J2", secs=60)], flat, ["J2", "J3"])
    cs = {c["sail"]: c for c in ST.cells(sc)}
    assert cs["J3"]["n"] == 2 and cs["J3"]["seconds"] == 400
    assert cs["J3"]["pct"] == pytest.approx((100 * 100 + 90 * 300) / 400, abs=0.1)
    assert cs["J2"]["n"] == 1 and (cs["J2"]["ti"], cs["J2"]["ai"]) == (6, 3)


# ---- 3. proposals -------------------------------------------------------------------------------
def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


CHART = {"version": 1, "sails": [
    {"name": "J2", "color": "#4f6bed", "polygon": sq(30, 100, 0, 14)},
    {"name": "J3", "color": "#3fbf5f", "polygon": sq(30, 100, 14, 30)},
    {"name": "A3", "color": "#e04a5a", "polygon": sq(100, 180, 0, 30)}]}


def contest(n_j2=4, n_j3=5, j2=6.6, j3=7.0, tws=13.0):
    """J2 and J3 both sailed at 12-14 kn, 40-50 deg, where the chart says J2."""
    out = [stretch(tws, 42.0 + i % 6, j2, "J2", t0=T0 + 1000 * i) for i in range(n_j2)]
    out += [stretch(tws, 43.0 + i % 6, j3, "J3", t0=T0 + 50000 + 1000 * i) for i in range(n_j3)]
    return ST.score(out, flat, ["J2", "J3", "A3"])


def test_disagreement_proposes_moving_the_boundary():
    ps = ST.propose(contest(), CHART)
    assert len(ps) == 1
    p = ps[0]
    assert p["kind"] == "boundary" and p["sails"] == ["J3", "J2"] and p["n"] == 9
    assert p["text"].startswith("Move J2/J3 from 14 to 12 kn at 30–50°: 9 stretches, J3 0.4 kn faster")
    assert p["evidence"]["J3"]["n"] == 5 and p["evidence"]["J2"]["n"] == 4
    assert p["evidence"]["kn"] == pytest.approx(0.4, abs=0.01)
    assert all(c[0] == 6 for c in p["edit"]["add"]["J3"])           # the 12-14 kn row
    assert p["edit"]["remove"]["J2"] == p["edit"]["add"]["J3"]
    assert [40.0, 45.0, 12.0, 14.0] in p["cells"]


def test_thin_data_proposes_nothing():
    assert ST.propose(contest(n_j3=2), CHART) == []                   # too few stretches
    short = [dict(s, seconds=30.0) for s in contest()]
    assert ST.propose(short, CHART) == []                             # too little time
    assert ST.propose(contest(j3=6.65), CHART) == []                  # inside the deadband


def test_agreement_proposes_nothing():
    assert ST.propose(contest(j2=7.0, j3=6.5), CHART) == []           # J2 faster where the chart says J2


def test_a_sail_sailed_well_outside_its_shape():
    out = [stretch(10.0, 62.0 + i, 6.9, "A3", t0=T0 + 1000 * i) for i in range(4)]
    ps = ST.propose(ST.score(out, flat, ["J2", "J3", "A3"]), CHART)
    assert len(ps) == 1 and ps[0]["kind"] == "outside" and ps[0]["sails"] == ["A3"]
    assert ps[0]["text"].startswith("Add A3 at 10–12 kn, 50–70°: sailed there, outside its shape, 4 stretches")
    # ...but not where it was slower than our usual sailing (the sail we had up, not the right one)
    slow = out + [stretch(10.0, 140.0 + i, 7.0, "A3", t0=T0 + 9000 * i) for i in range(6)]
    slow = [dict(s, stw=6.0) if s["twa"] < 70 else s for s in slow]
    assert ST.propose(ST.score(slow, flat, ["J2", "J3", "A3"]), CHART) == []
    # next to the shape is not "well outside"
    near = [stretch(10.0, 97.0, 6.9, "A3", t0=T0 + 1000 * i) for i in range(4)]
    assert ST.propose(ST.score(near, flat, ["J2", "J3", "A3"]), CHART) == []


def test_a_rejected_proposal_stays_away_until_the_evidence_grows():
    p = ST.propose(contest(), CHART)[0]
    rej = [{"key": p["key"], "n": p["n"]}]
    assert ST.suppressed(p, rej)
    more = ST.propose(contest(n_j3=5 + ST.GROW), CHART)[0]
    assert more["key"] == p["key"] and not ST.suppressed(more, rej)


# ---- 4. the edit ------------------------------------------------------------------------------
NAMES = ["J2", "J3", "A3"]


def test_apply_edit_moves_the_boundary_and_leaves_other_sails_alone():
    p = ST.propose(contest(), CHART)[0]
    sails, problem, change = ST.apply_edit(CHART, p["edit"])
    assert problem is None
    new = {"version": 2, "sails": sails}
    assert SC.errors(new, NAMES) == []
    assert SC.sails_at(new, 13.0, 45.0) == ["J3"]
    assert SC.sails_at(new, 9.0, 45.0) == ["J2"]
    assert SC.sails_at(new, 20.0, 60.0) == ["J3"]
    assert next(s for s in sails if s["name"] == "A3") == CHART["sails"][2]     # untouched
    assert CHART["sails"][0]["polygon"] == sq(30, 100, 0, 14)                  # input not mutated
    # the change is exactly the proposal: J3 gains its cells, J2 loses the same ones, nothing else
    add = sorted(map(tuple, p["edit"]["add"]["J3"]))
    assert sorted(map(tuple, change["J3"]["added"])) == add and change["J3"]["lost"] == []
    assert sorted(map(tuple, change["J2"]["lost"])) == add and change["J2"]["added"] == []


def joined():
    """A3 (shape from 100 deg) sailed at 90-100 deg, 10-12 kn: next to its shape and beyond."""
    return [stretch(10.0, a, 6.9, "A3", t0=T0 + 1000 * i) for i, a in enumerate((91, 93, 96, 98))]


def test_an_outside_proposal_adds_only_the_cells_it_shows():
    ps = ST.propose(ST.score(joined(), flat, NAMES), CHART)
    assert len(ps) == 1 and ps[0]["kind"] == "outside"
    p = ps[0]
    assert p["text"].startswith("Add A3 at 10–12 kn, 90–110°: sailed there, outside its shape, 4 stretches")
    shown = {tuple(c) for c in p["edit"]["add"]["A3"]}
    pv = ST.preview(CHART, p, NAMES)
    assert pv["problem"] is None
    ch = pv["change"]["A3"]
    assert {tuple(c) for c in ch["added"]} == shown                    # not one cell more
    assert ch["lost"] == [] and len(ch["added_boxes"]) == len(shown)
    sails, _, _ = ST.apply_edit(CHART, p["edit"])
    new = {"version": 2, "sails": sails}
    assert "A3" in SC.sails_at(new, 11.0, 92.5) and "A3" in SC.sails_at(new, 20.0, 150.0)
    assert "A3" not in SC.sails_at(new, 13.0, 92.5) and "A3" not in SC.sails_at(new, 11.0, 87.5)                    # no unproposed wind


def test_a_distant_outside_cell_is_shown_but_cannot_be_accepted():
    out = [stretch(10.0, 62.0 + i, 6.9, "A3", t0=T0 + 1000 * i) for i in range(4)]
    p = ST.propose(ST.score(out, flat, NAMES), CHART)[0]
    assert p["kind"] == "outside"
    pv = ST.preview(CHART, p, NAMES)
    assert pv["change"] is None and "isn't joined" in pv["problem"]
    sails, problem, _ = ST.apply_edit(CHART, p["edit"])
    assert sails is None and problem == pv["problem"]


def test_the_preview_shows_detail_lost_to_the_grid():
    # a hand-drawn J3 with two prongs down to 8 kn: the grid redraw keeps one shape, so the right
    # prong goes. The preview says so (lost), rather than Accept dropping it quietly.
    u = [[30, 8], [30, 30], [100, 30], [100, 8], [90, 8], [90, 14], [40, 14], [40, 8]]
    odd = {"version": 1, "sails": [CHART["sails"][0], dict(CHART["sails"][1], polygon=u),
                                   CHART["sails"][2]]}
    pv = ST.preview(odd, {"edit": {"add": {"J3": [[3, 0]]}}}, NAMES)
    assert pv["problem"] is None
    ch = pv["change"]["J3"]
    assert ch["added"] == [[3, 0]]
    assert {tuple(c) for c in ch["lost"]} == {(t, a) for t in (4, 5, 6) for a in (12, 13)}
    assert [90.0, 95.0, 8.0, 10.0] in ch["lost_boxes"]


def test_apply_edit_refuses_to_empty_a_sail():
    sails, problem, _ = ST.apply_edit(CHART, {"remove": {"J2": [[ti, ai] for ti in range(ST.N_T)
                                                              for ai in range(ST.N_A)]}})
    assert sails is None and "J2" in problem

"""The sail crossover chart (#501, shared/sail_chart.py): validation, geometry, build from the
polar, the derived crossover table, and the Expedition basic sail chart table (import/export).

Run: python3 -m pytest -q shared/test_sail_chart.py (PYTHONPATH = the repo root).
"""
import json
import os

import pytest

from shared import boat_polar as BP
from shared import boat_profile
from shared import sail_chart as SC

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


def chart(*sails, version=1):
    return {"version": version, "sails": [{"name": n, "color": "#112233", "polygon": p}
                                          for n, p in sails]}


@pytest.fixture(scope="module")
def sr33():
    with open(os.path.join(ROOT, "vps", "lab", "boats", "sr33.json")) as f:
        prof = json.load(f)
    block = BP.resolve(prof)
    assert block and block["sail_polars"], "sr33's sail polars not found"
    return prof, block


# ---- validation ---------------------------------------------------------------------------------
def test_none_is_fine_and_a_good_chart_passes():
    assert SC.errors(None) == []
    assert SC.errors(chart(("J1", sq(30, 90, 0, 14)))) == []


@pytest.mark.parametrize("bad, why", [
    ("x", "bad sail_chart"),
    ({"sails": []}, "version"),
    ({"version": 0, "sails": []}, "version"),
    ({"version": True, "sails": []}, "version"),
    ({"version": 1}, "list"),
    ({"version": 1, "sails": ["J1"]}, "not an object"),
    ({"version": 1, "sails": [{"name": "../x", "polygon": sq(30, 90, 0, 9)}]}, "bad name"),
    ({"version": 1, "sails": [{"name": "J1", "polygon": [[30, 0], [40, 1]]}]}, "3 to 40"),
    ({"version": 1, "sails": [{"name": "J1", "polygon": [[30, 0]] * 41}]}, "3 to 40"),
    ({"version": 1, "sails": [{"name": "J1", "polygon": [[30, 0], [190, 1], [40, 5]]}]}, "0-180"),
    ({"version": 1, "sails": [{"name": "J1", "polygon": [[30, 0], [90, -1], [40, 5]]}]}, "0-180"),
    ({"version": 1, "sails": [{"name": "J1", "polygon": [[30, 0], [float("nan"), 1], [40, 5]]}]},
     "0-180"),
    ({"version": 1, "sails": [{"name": "J1", "polygon": [[30, 0], [40, 0], [50, 0]]}]}, "area"),
    ({"version": 1, "sails": [{"name": "J1", "color": "red", "polygon": sq(30, 90, 0, 9)}]},
     "colour"),
    ({"version": 1, "sails": [{"name": "J1", "polygon": sq(30, 90, 0, 9)},
                              {"name": "j1", "polygon": sq(30, 90, 9, 19)}]}, "twice"),
    ({"version": 1, "from": "magic", "sails": []}, "from"),
    ({"version": 1, "locked": {"race_id": 5}, "sails": []}, "locked"),
])
def test_bad_charts_are_refused(bad, why):
    errs = SC.errors(bad)
    assert errs and any(why in e for e in errs), errs


def test_too_many_sails():
    many = {"version": 1, "sails": [{"name": f"S{i}", "polygon": sq(30, 40, i, i + 1)}
                                    for i in range(SC.MAX_SAILS + 1)]}
    assert any("more than" in e for e in SC.errors(many))


def test_names_come_from_the_boats_sail_list():
    c = chart(("J1", sq(30, 90, 0, 14)), ("X9", sq(90, 180, 0, 14)))
    assert SC.errors(c, ["J1", "A3"]) == ["X9 is not in the boat's sail list"]
    assert SC.errors(c, []) == []          # a boat that lists no sails names any


def test_the_profile_checks_it():
    prof = {"boat_id": "b", "name": "B", "draft_m": 2.0, "sail_inventory": ["J1"],
            "sail_chart": chart(("A3", sq(90, 180, 0, 14)))}
    errs, _ = boat_profile.validate(prof)
    assert "A3 is not in the boat's sail list" in errs
    assert boat_profile.shape_errors(dict(prof, sail_chart={"version": 1})) == ["bad sail_chart"]
    prof["sail_chart"] = chart(("J1", sq(30, 90, 0, 14)), version=3)
    assert boat_profile.validate(prof)[0] == []
    assert boat_profile.summary(prof)["sail_chart_version"] == 3
    assert boat_profile.summary({"boat_id": "b"})["sail_chart_version"] is None


def test_clean_rounds_and_fills_colours():
    c = SC.clean({"version": 2, "sails": [{"name": "J1", "polygon": [[30.04, 0.06], [90, 0],
                                                                     [60, 10.123]]}],
                  "junk": 1})
    assert c == {"version": 2, "sails": [{"name": "J1", "color": SC.PALETTE[0],
                                          "polygon": [[30.0, 0.1], [90.0, 0.0], [60.0, 10.1]]}]}


# ---- geometry -----------------------------------------------------------------------------------
def test_inside_and_sails_at():
    c = chart(("J1", sq(30, 90, 0, 14)), ("C0", sq(60, 110, 0, 9)), ("A3", sq(100, 150, 5, 20)))
    assert SC.sails_at(c, 10, 45) == ["J1"]
    assert SC.sails_at(c, 5, 75) == ["J1", "C0"]           # overlap: either is fine
    assert SC.sails_at(c, 10, -45) == ["J1"]                # port tack folds
    assert SC.sails_at(c, 10, 315) == ["J1"]
    assert SC.sails_at(c, 30, 45) == []
    assert SC.sails_at(None, 10, 45) == [] and SC.sails_at(c, None, 45) == []
    assert SC.inside(sq(30, 90, 0, 14), 90, 14)              # on a corner counts
    assert not SC.inside(sq(30, 90, 0, 14), 90, 14, edges=False)
    tri = [[30, 0], [180, 0], [30, 40]]                       # a non-box shape
    assert SC.inside(tri, 60, 10) and not SC.inside(tri, 170, 30)


def test_ranges_and_overlaps():
    c = chart(("J1", sq(30, 90, 0, 14)), ("J2", sq(30, 90, 14, 20)), ("C0", sq(60, 110, 0, 9)))
    assert SC.ranges(c["sails"][0]) == {"tws_min": 0, "tws_max": 14, "twa_min": 30, "twa_max": 90}
    assert SC.overlaps(c, "J1") == ["C0"]
    assert SC.overlaps(c, "J2") == []                        # touching along 14 kn is no overlap
    assert SC.overlaps(c, "nope") == []


# ---- build from the polar ----------------------------------------------------------------------
def test_build_from_polar(sr33):
    prof, block = sr33
    c, note = SC.build_from_polar(block, prof)
    assert note is None
    names = [s["name"] for s in c["sails"]]
    # the polar's sails, the boat's jib change-downs and its Code 0 band, in the sail-list order
    assert names == [n for n in prof["sail_inventory"] if n in names]
    assert {"J1", "A3", "S1"} <= set(names)
    assert c["from"] == "polar"
    c["version"] = 1
    assert SC.errors(c, prof["sail_inventory"]) == []
    for s in c["sails"]:
        assert SC.MIN_POINTS <= len(s["polygon"]) <= SC.BUILD_MAX_POINTS
    # the fastest sail lands where the polar says
    assert "J1" in SC.sails_at(c, 6, 45)
    assert "S1" in SC.sails_at(c, 8, 175)
    assert "A3" in SC.sails_at(c, 12, 120)
    assert SC.sails_at(c, 24, 45) == ["J3"]                  # change-down by TWS


def test_build_without_sail_polars():
    c, note = SC.build_from_polar({"envelope": [[6, 45, 5, None]], "sail_polars": {}}, {})
    assert c is None and "Draw" in note


def test_simplify_keeps_few_points():
    stairs = []
    for i in range(20):
        stairs += [[30 + i * 5, i * 2], [30 + i * 5, i * 2 + 2]]
    ring = stairs + [[180, 40], [180, 0]]
    out = SC.simplify(ring, max_points=8)
    assert 3 <= len(out) <= 8


def test_targets(sr33):
    _prof, block = sr33
    t = SC.targets(block)
    assert t["up"] and t["down"]
    assert all(30 < a < 60 for a, _ in t["up"])
    assert all(120 < a <= 180 for a, _ in t["down"])


# ---- the crossover table, derived ---------------------------------------------------------------
def test_to_crossovers_shape_and_zones():
    c = chart(("J1", sq(30, 100, 0, 30)), ("A3", sq(90, 150, 0, 30)), ("S1", sq(150, 180, 0, 30)),
              version=4)
    xo = SC.to_crossovers(c, [6, 12])
    assert BP.crossovers_ok(xo)
    z = xo["crossovers"]["6"]
    assert [x["sail"] for x in z] == ["J1", "A3", "S1"]
    assert z[0]["twa_min"] == 30 and z[-1]["twa_max"] == 180
    assert z[0]["twa_max"] == pytest.approx(95.5, abs=1)     # the middle of the 90-100 overlap
    assert all(a["twa_max"] == b["twa_min"] for a, b in zip(z, z[1:]))    # contiguous
    assert xo["overlaps"]["6"] == [{"sails": ["J1", "A3"], "twa_min": 91.0, "twa_max": 99.0}]
    assert "12" in xo["overlaps"] and xo["source"] == "sail chart v4"


def test_to_crossovers_on_a_built_chart(sr33):
    prof, block = sr33
    c, _ = SC.build_from_polar(block, prof)
    c["version"] = 1
    xo = SC.to_crossovers(c, block["crossovers"]["tws_buckets"])
    assert BP.crossovers_ok(xo)
    assert xo["tws_buckets"] == block["crossovers"]["tws_buckets"]


def test_polar_with_chart_checks_and_readers_use_it(sr33):
    _prof, block = sr33
    c = chart(("J1", sq(30, 100, 0, 30)), ("A3", sq(90, 180, 0, 30)), version=2)
    out = SC.polar_with_chart(block, c)
    assert BP.check(out, block["boat_id"]) == []
    assert out["version"] != block["version"] and out["sail_chart_version"] == 2
    assert out["crossovers"]["tws_buckets"] == block["crossovers"]["tws_buckets"]
    assert SC.polar_with_chart(block, None) is block        # no chart: nothing changes


# ---- the lock -----------------------------------------------------------------------------------
def test_locked_copy_is_a_copy():
    c = chart(("J1", sq(30, 90, 0, 14)), version=3)
    lk = SC.locked_copy(c, "r1", "Race 1", 100, "b")
    c["sails"][0]["polygon"][0][0] = 45
    assert lk["sails"][0]["polygon"][0][0] == 30
    assert SC.errors(lk) == []
    assert SC.lock_label(lk) == "Locked for Race 1 (v3)"
    assert SC.lock_label(c) is None


# ---- Expedition basic sail chart table ----------------------------------------------------------
SMALL = ("TWS\\TWA\t40\t60\t80\t100\t120\t140\t160\t180\n"
         "4\tJ1\tJ1\tC0\tC0\tA3\tA3\tS1\tS1\n"
         "8\tJ1\tJ1\tJ1\tA3\tA3\tA3\tS1\tS1\n"
         "12\tJ1\tJ1\tJ1\tA3\tA3\tS1\tS1\tS1\n"
         "16\tJ2\tJ2\tJ2\tA3\tA3\tS1\tS1\tS1\n"
         "20\tJ3\tJ3\tJ3\t\tA3\tS1\tS1\tS1\n")
INV = {"sail_inventory": ["J1", "J2", "J3", "C0", "A3", "S1"]}


def _cells(table):
    t, err = SC.parse_table(table)
    assert err is None, err
    return {(t["tws"][ti], t["twa"][ai]): n for (ti, ai), n in t["cells"].items()}


def test_parse_table_basic():
    t, err = SC.parse_table(SMALL)
    assert err is None
    assert t["twa"] == [40, 60, 80, 100, 120, 140, 160, 180] and t["tws"] == [4, 8, 12, 16, 20]
    cells = _cells(SMALL)
    assert cells[(4, 80)] == "C0" and cells[(20, 40)] == "J3"
    assert (20, 100) not in cells                       # a blank cell


@pytest.mark.parametrize("messy", [
    SMALL.replace("\n", "\r\n"),                                   # Windows line ends
    "﻿" + SMALL,                                              # a BOM
    SMALL.replace("TWS\\TWA", ""),                                 # an empty corner cell
    "\n\n" + SMALL + "\n\n",                                       # blank lines
    SMALL.replace("\t", ";"),                                      # Excel CSV, semicolons
    "\n".join(sorted(SMALL.strip().split("\n")[1:], key=lambda r: -float(r.split("\t")[0])))
    .join([SMALL.split("\n")[0] + "\n", "\n"]),                    # rows out of order
])
def test_parse_table_messy_input(messy):
    assert _cells(messy) == _cells(SMALL)


def test_parse_table_no_corner_and_spaces():
    no_corner = "40 60 80\n4 J1 J1 C0\n8 J1 J1 J1\n"
    assert _cells(no_corner) == {(4, 40): "J1", (4, 60): "J1", (4, 80): "C0",
                                 (8, 40): "J1", (8, 60): "J1", (8, 80): "J1"}
    short_row = "x\t40\t60\t80\n4\tJ1\n"                          # missing trailing cells
    assert _cells(short_row) == {(4, 40): "J1"}


@pytest.mark.parametrize("bad", ["", "   \n", "J1\tJ2\n4\tJ1\tJ1\n", "x\t40\t60\n",
                                 "x\t40\t60\nJ1\tJ1\tJ1\n", "x\t40\t40\n4\tJ1\tJ1\n",
                                 "x\t40\t200\n4\tJ1\tJ1\n"])
def test_parse_table_refuses_junk(bad):
    t, err = SC.parse_table(bad)
    assert t is None and err


def test_import_maps_names_and_asks_for_unknown_ones():
    r = SC.import_table(SMALL.replace("A3", "a3-a").replace("S1", "BIGKITE"), INV)
    assert r["chart"] is None and r["unknown"] == ["BIGKITE"]
    r = SC.import_table(SMALL.replace("S1", "BIGKITE"), INV, mapping={"bigkite": "S1"})
    assert r["unknown"] == [] and [s["name"] for s in r["chart"]["sails"]] == \
        ["J1", "J2", "J3", "C0", "A3", "S1"]
    r = SC.import_table(SMALL.replace("S1", "BIGKITE"), INV, mapping={"BIGKITE": ""})
    assert "S1" not in [s["name"] for s in r["chart"]["sails"]]          # left out
    r = SC.import_table(SMALL, {"sail_inventory": []})                    # no list: names kept
    assert r["chart"] and r["chart"]["from"] == "import"


def test_round_trip_import_then_export():
    r = SC.import_table(SMALL, INV)
    c = dict(r["chart"], version=1)
    assert SC.errors(c, INV["sail_inventory"]) == []
    back = _cells(SC.to_table(c, twa=(40, 180, 20), tws=(4, 20, 4)))
    want = _cells(SMALL)
    same = sum(1 for k, v in want.items() if back.get(k) == v)
    # the same sail in each cell, but for the odd cell at a shape's boundary
    assert same >= len(want) - 3, (same, len(want))
    for k in ((8, 40), (12, 160), (4, 180), (20, 40)):
        assert back[k] == want[k]


def test_export_writes_the_first_sail_in_an_overlap():
    c = chart(("J1", sq(30, 100, 0, 30)), ("A3", sq(90, 180, 0, 30)))
    cells = _cells(SC.to_table(c, twa=(30, 180, 5), tws=(0, 40, 2)))
    assert cells[(10, 95)] == "J1" and cells[(10, 105)] == "A3"
    assert (36, 95) not in cells                                          # outside: blank
    text = SC.to_table(c)
    assert text.split("\r\n")[0].startswith("TWS\\TWA\t30\t35")


# ---- live advice (#501 part 2: the iPad line; part 3's agent reuses it) ---------------------
# J1 0-10 kn, J2 8-16 kn (overlap with J1 at 8-10), J3 16-24 kn (touching J2 at 16), all 30-90 deg;
# A2 90-180 deg 0-20 kn
LADDER = chart(("J1", sq(30, 90, 0, 10)), ("J2", sq(30, 90, 8, 16)), ("J3", sq(30, 90, 16, 24)),
               ("A2", sq(90, 180, 0, 20)))


def test_advice_no_chart_is_none():
    assert SC.advice(None, 12, 45, ["J2"]) is None
    assert SC.advice({"version": 1, "sails": []}, 12, 45, ["J2"]) is None


def test_advice_in_range_names_the_next_sail_up():
    a = SC.advice(LADDER, 12, 45, ["J2"])
    assert a["line"] == "In J2. J3 from 16 kn. J1 below 10 kn."
    assert a["level"] == "ok" and a["in_range"] is True and a["set"] == "J2"
    assert a["allowed"] == ["J2"] and a["lit"] == ["J2"]
    assert a["up"] == {"sail": "J3", "tws": 16.0}


def test_advice_top_of_the_chart_has_no_next_sail():
    a = SC.advice(LADDER, 20, 45, ["J3"])
    assert a["line"] == "In J3. J2 below 16 kn." and a["up"] is None
    assert SC.advice(LADDER, 12, 150, ["A2"])["line"] == "In A2."


def test_advice_overlap_either_is_fine():
    a = SC.advice(LADDER, 9, 45, ["J2"])
    assert a["line"] == "J2 or J1: either is fine."
    assert a["overlap"] is True and a["level"] == "ok"
    assert a["lit"] == ["J1", "J2"]


def test_advice_out_of_range_is_amber_and_says_what_the_chart_wants():
    a = SC.advice(LADDER, 20, 45, ["J2"])
    assert a["line"] == "J2 is out of range here. Chart says J3."
    assert a["level"] == "warn" and a["in_range"] is False
    assert a["lit"] == ["J3"]


def test_advice_set_sail_sticks_near_its_edge_no_flicker():
    # J2 ends at 16 kn; 16.8 is past it but within STICK_TWS: still in range, J3 lit too
    a = SC.advice(LADDER, 16 + SC.STICK_TWS * 0.8, 45, ["J2"])
    assert a["in_range"] is True and a["level"] == "ok" and "J2" in a["lit"]
    # well past the edge: out of range
    a = SC.advice(LADDER, 16 + SC.STICK_TWS * 1.5, 45, ["J2"])
    assert a["in_range"] is False and a["level"] == "warn"


def test_advice_boundaries_and_folded_angle():
    # exactly on the J2/J3 edge both count (edges are inside): either is fine
    assert SC.advice(LADDER, 16, 45, ["J3"])["overlap"] is True
    # a port beat (TWA -45, or 315) reads as 45
    assert SC.advice(LADDER, 12, -45, ["J2"])["line"] == SC.advice(LADDER, 12, 315, ["J2"])["line"]
    # a downwind angle with a jib set
    assert SC.advice(LADDER, 12, 140, ["J2"])["line"] == "J2 is out of range here. Chart says A2."


def test_advice_no_live_wind_and_no_set_sail():
    a = SC.advice(LADDER, None, 45, ["J2"])
    assert a["line"] == "No live wind" and a["level"] == "none" and a["lit"] == []
    assert SC.advice(LADDER, 12, 45, [])["line"] == "Chart says J2."
    assert SC.advice(LADDER, 9, 45, [])["line"] == "J1 or J2: either is fine."
    assert SC.advice(LADDER, 30, 45, [])["line"] == "No sail on the chart here."
    # out of range with nothing on the chart here
    assert SC.advice(LADDER, 30, 45, ["J3"])["line"] == \
        "J3 is out of range here. No sail on the chart here."


def test_advice_multi_select_and_names_off_the_chart():
    # a main or staysail on the bar is not on the chart: ignored; case doesn't matter
    a = SC.advice(LADDER, 12, 45, ["MAIN", "j2"])
    assert a["set"] == "J2" and a["in_range"] is True
    # kite + jib flying downwind: the jib is out of range and says so (Codex on #507)
    a = SC.advice(LADDER, 12, 120, ["J2", "A2"])
    assert a["set"] == "A2" and a["level"] == "warn" and a["out"] == ["J2"]
    assert a["line"] == "J2 is out of range here. Chart says A2."
    assert a["lit"] == ["A2"]


def test_advice_every_set_sail_is_judged():
    # J2 + A2 set on a beat: J2 in range, A2 out -> amber, the chart's J2 named
    a = SC.advice(LADDER, 12, 45, ["A2", "J2"])
    assert a["level"] == "warn" and a["in_range"] is False and a["out"] == ["A2"]
    assert a["line"] == "A2 is out of range here. Chart says J2."
    assert a["set"] == "J2" and "J2" in a["lit"]
    # both out: both named
    a = SC.advice(LADDER, 30, 45, ["J2", "A2"])
    assert a["line"] == "J2 is out of range here. A2 is out of range here. No sail on the chart here."
    # a sail not on the chart still never warns
    assert SC.advice(LADDER, 12, 45, ["J2", "MAIN"])["level"] == "ok"


def test_advice_sticky_edge_finds_narrow_shapes():
    # Codex on #507: a 2-deg-wide sail, wind 0.5 kn above its top, was called out of range
    thin = chart(("J4", sq(44, 46, 10, 20)), ("J3", sq(30, 90, 20, 30)))
    a = SC.advice(thin, 20.5, 45, ["J4"])
    assert a["in_range"] is True and "J4" in a["lit"]
    # a narrow diagonal sliver passing through the box, no vertex in it
    sliver = [[30, 0], [31, 0], [91, 30], [90, 30]]
    assert SC._near(sliver, 66.0, 17.0) and not SC._near(sliver, 80.0, 10.0)
    # an edge crossing the box with no vertex inside it and no box corner inside the shape
    bar = [[0, 15.2], [180, 15.2], [180, 15.4], [0, 15.4]]
    assert SC._near(bar, 90, 16.0) and not SC._near(bar, 90, 17.0)
    # far away stays out
    assert SC.advice(thin, 23, 45, ["J4"])["in_range"] is False


# ---- #590: the Code 0 fit check reads the shape's exact wind range at the TWA, not a 0.5 kn scan
def _c0(poly):
    return SC.code0_band(chart(("C0", poly)), {"sail_inventory": ["C0"]})


@pytest.mark.parametrize("poly, twa, tws, want", [
    # Codex's examples: a sliver of the shape lies between two 0.5 kn steps
    ([[50, 0], [100, 0.2], [50, 20]], 99.9, 5, "overpowered"),
    ([[50, 0], [50, 20], [110, 10.2]], 109.5, 15, "overpowered"),
    ([[50, 0], [110, 10.2], [50, 20]], 109.5, 12, "overpowered"),     # the issue's own
    ([[50, 20], [110, 10.2], [50, 30]], 109.5, 5, "underpowered"),    # a sliver above the wind
    ([[50, 0], [110, 10.2], [50, 20]], 110.5, 12, "wrong_angle"),     # past the tip: none
    ([[50, 0], [110, 10.2], [50, 20]], 110, 10.2, "in_range"),        # the tip itself
    ([[50, 0], [110, 10.2], [50, 20]], 110, 12, "overpowered"),       # level with the tip
])
def test_code0_fit_finds_a_thin_part_of_the_shape(poly, twa, tws, want):
    assert SC.code0_fit(_c0(poly), tws, twa) == want
    assert SC.code0_fit(_c0(poly), tws, -twa) == want                 # port or starboard


def test_tws_cover_is_the_shapes_exact_wind_range_at_a_twa():
    tri = [[50, 0], [110, 10.2], [50, 20]]
    (lo, hi), = SC.tws_cover(tri, 109.5)
    assert lo == pytest.approx(10.2 * 59.5 / 60) and hi == pytest.approx(20 - 9.8 * 59.5 / 60)
    assert SC.tws_cover(tri, 110) == [(10.2, 10.2)]                   # touches at one wind
    assert SC.tws_cover(tri, 111) == []
    assert SC.tws_cover(sq(60, 90, 4, 18), 60) == [(4.0, 18.0)]       # along a vertical edge
    # a notch: two separate wind ranges at one TWA
    u = [[40, 0], [100, 0], [100, 30], [40, 30], [40, 20], [90, 20], [90, 10], [40, 10]]
    assert SC.tws_cover(u, 60) == [(0.0, 10.0), (20.0, 30.0)]
    assert SC.tws_cover(u, 95) == [(0.0, 30.0)]
    assert SC.code0_fit(_c0(u), 15, 60) == "overpowered"            # in the notch: as before

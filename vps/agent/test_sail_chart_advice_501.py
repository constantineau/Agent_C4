"""#501 part 3: the agent's sail advice reads the race-locked sail chart aboard.

With a locked chart carried by the Deploy push (part 2's reader, sailchart_aboard.locked_chart),
the chart calls the sail: its sail is the optimal one, a sail inside an overlap is fine (no change
call, like today's toss-ups), and the crew-set sail is judged against its shape. A wind no shape
covers keeps the polar's advice and says so. No chart aboard: exactly today's advice.
"""
import json
import os

import pytest

os.environ["BOAT_ID"] = "sr33"     # the shore agent's sail guide is its own boat's (#304)

from app import sails  # noqa: E402

BOAT = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "..", "lab", "boats", "sr33.json")))


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


LOCKED = {"version": 5, "sails": [
    {"name": "J1", "color": "#336699", "polygon": sq(0, 100, 0, 14)},
    {"name": "J2", "color": "#336699", "polygon": sq(0, 100, 12, 20)},     # J1/J2 overlap 12-14
    {"name": "J3", "color": "#336699", "polygon": sq(0, 100, 20, 40)},
    {"name": "A3", "color": "#336699", "polygon": sq(100, 140, 0, 20)}],
    "locked": {"race_id": "r1", "race_name": "Race 1", "at": 1, "boat_id": "sr33"}}


@pytest.fixture()
def chart(monkeypatch):
    def put(c):
        monkeypatch.setattr(sails, "_aboard_chart", lambda: c)
    return put


def test_no_chart_aboard_is_todays_advice(chart):
    chart(None)
    before = sails.get_sail_advice(18, 328, "J1", BOAT)
    assert before["fit"] == "overpowered" and before["change_to"] == "J2"
    assert "chart" not in before and before.get("source") is None
    chart(None)
    assert sails.get_sail_advice(18, 328, "J1", BOAT) == before


def test_the_chart_names_the_sail(chart):
    chart(LOCKED)
    r = sails.get_sail_advice(16, 40, None, BOAT)
    assert r["optimal_sail"] == "J2" and r["source"] == "chart"
    assert r["recommendation"] == "Chart says J2."
    assert r["chart"]["version"] == 5 and r["chart"]["race"] == "Race 1"
    assert r["chart"]["allowed"] == ["J2"]


def test_a_sail_out_of_its_shape_is_a_change_call(chart):
    chart(LOCKED)
    r = sails.get_sail_advice(16, 40, "J1", BOAT)               # J1's shape stops at 14 kn
    assert r["wrong_sail"] is True and r["in_range"] is False
    assert r["fit"] == "overpowered" and r["change_to"] == "J2"
    assert r["recommendation"] == "J1 is out of range here. Chart says J2."
    r = sails.get_sail_advice(8, 40, "J3", BOAT)                 # J3's starts at 20 kn
    assert r["fit"] == "underpowered" and r["change_to"] == "J1"
    r = sails.get_sail_advice(10, 120, "J1", BOAT)              # no J1 at 120 at any wind
    assert r["fit"] == "wrong_angle" and r["change_to"] == "A3"


def test_an_overlap_means_either_is_fine(chart):
    """J1 and J2 overlap at 13 kn: J2 up is fine, no change call (the toss-up rule)."""
    chart(LOCKED)
    r = sails.get_sail_advice(13, 40, "J2", BOAT)
    assert r["wrong_sail"] is False and r["fit"] == "in_range" and r["change_to"] is None
    assert r["recommendation"] == "J2 or J1: either is fine."
    assert r["chart"]["overlap"] is True and set(r["tossup_with"]) | {r["optimal_sail"]} == {"J1", "J2"}
    assert sails.get_sail_advice(13, 40, "J1", BOAT)["wrong_sail"] is False


def test_in_range_says_the_next_sail(chart):
    chart(LOCKED)
    r = sails.get_sail_advice(10, 40, "J1", BOAT)
    assert r["fit"] == "in_range" and not r["wrong_sail"]
    assert r["recommendation"].startswith("In J1. J2 from 12")


def test_an_uncovered_wind_keeps_the_polar_advice_and_says_so(chart):
    chart(None)
    before = sails.get_sail_advice(12, 170, "S1", BOAT)
    chart(LOCKED)
    r = sails.get_sail_advice(12, 170, "S1", BOAT)
    assert r["optimal_sail"] == before["optimal_sail"] and r["fit"] == before["fit"]
    assert r["chart"]["allowed"] == [] and r["chart"]["note"] == sails.CHART_NONE_HERE
    assert r["recommendation"].endswith(sails.CHART_NONE_HERE)


def test_a_sail_not_on_the_chart_is_not_judged_by_it(chart):
    """A staysail, or a jib the chart doesn't draw, up: the chart names its sail and makes no call
    on the sail up (sail_chart.advice's ignore rule). Fit, change and the text agree."""
    chart(LOCKED)
    for up in ("SS", "C0"):
        r = sails.get_sail_advice(16, 40, up, BOAT)
        assert r["optimal_sail"] == "J2" and r["recommendation"] == "Chart says J2."
        assert r["fit"] == "no_model" and r["wrong_sail"] is False and r["change_to"] is None
        assert r["in_range"] is None


def test_no_wind_no_chart_call(chart):
    chart(LOCKED)
    r = sails.get_sail_advice(None, None, "J1", BOAT)
    assert r["available"] is False and "chart" not in r


def test_the_reader_is_the_locked_chart_aboard(monkeypatch):
    """`_aboard_chart` is part 2's reader (only a locked chart, only this boat's); any failure
    reading it is no chart."""
    from app import sailchart_aboard
    monkeypatch.setattr(sailchart_aboard, "locked_chart", lambda: LOCKED)
    assert sails._aboard_chart() is LOCKED

    def boom():
        raise OSError("gone")
    monkeypatch.setattr(sailchart_aboard, "locked_chart", boom)
    assert sails._aboard_chart() is None


# ---- Codex round 2 on #509: a charted sail the polar can't sail -------------------------------
def _sr33_speeds():
    from shared import boat_polar as BP
    from shared import chart_route as CR
    block = BP.resolve(BOAT)
    assert block and block.get("sail_polars"), "sr33's sail polars not found"
    return CR.sail_speeds(block["sail_polars"])


KITE_ON_BEAT = {"version": 6, "sails": [
    {"name": "A3", "color": "#336699", "polygon": sq(0, 90, 0, 40)},
    {"name": "S1", "color": "#336699", "polygon": sq(90, 180, 0, 40)}],
    "locked": {"race_id": "r1", "race_name": "Race 1", "at": 1, "boat_id": "sr33"}}


def test_a_kite_drawn_on_a_beat_keeps_the_polar_advice_and_warns(chart, monkeypatch):
    """The router's rule: a charted sail with no polar speed here falls back to the polar's sail,
    with the same plain warning."""
    chart(None)
    before = sails.get_sail_advice(12, 40, "J1", BOAT)
    spd = _sr33_speeds()
    monkeypatch.setattr(sails, "_chart_speeds", lambda src=None: spd)
    chart(KITE_ON_BEAT)
    r = sails.get_sail_advice(12, 40, "J1", BOAT)
    assert r["optimal_sail"] == before["optimal_sail"] == "J1"
    assert r["fit"] == before["fit"] and r["wrong_sail"] is False
    line = "Chart's A3 has no polar speed at 12 kn / 40°. Polar says J1."
    assert r["chart"]["note"] == line and r["chart"]["unsailable"] is True
    assert r["recommendation"].endswith(line)


def test_the_fastest_charted_sail_is_the_call(chart, monkeypatch):
    """J1 and A3 both drawn at 160° in 12 kn (S1, the polar's, not): the A3 is faster there."""
    spd = _sr33_speeds()
    monkeypatch.setattr(sails, "_chart_speeds", lambda src=None: spd)
    chart({"version": 7, "sails": [{"name": "J1", "color": "#336699", "polygon": sq(0, 180, 0, 40)},
                                   {"name": "A3", "color": "#336699", "polygon": sq(90, 180, 0, 40)}],
           "locked": {"race_id": "r1", "at": 1, "boat_id": "sr33"}})
    assert sails.get_sail_advice(12, 160, None, BOAT)["optimal_sail"] == "A3"


def test_chart_speeds_read_the_polar_aboard(monkeypatch):
    from app import orinassets
    from shared import boat_polar as BP
    monkeypatch.delenv("DATA_SOURCE", raising=False)
    assert sails._chart_speeds() is None                     # the shore agent: nothing to price
    monkeypatch.setenv("DATA_SOURCE", "onboard")
    monkeypatch.setattr(orinassets, "boat_polar", lambda: BP.resolve(BOAT))
    fn = sails._chart_speeds()
    assert fn("A3", 12, 40) == 0.0 and fn("J1", 12, 40) > 5
    monkeypatch.setattr(orinassets, "boat_polar", lambda: None)
    assert sails._chart_speeds() is None

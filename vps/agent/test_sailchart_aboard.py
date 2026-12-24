"""#501 part 2: GET /sail/chart — the race-locked sail chart aboard, for the iPad.

Pinned:
  * nothing pushed, or a push with no chart, or an unlocked (draft) chart → {available: false};
  * a push carrying the race-locked chart for the boat being sailed → the chart, its label
    ("Chart v3 · locked for Race 1"), the averaged live wind and the chart's advice;
  * a push for another boat shows nothing for this one;
  * the wind is averaged over the last WINDOW_S (TWA as a vector, so a port/starboard run doesn't
    average to a beat, and a tack doesn't average to head to wind), older samples are left out, and a dead wind gives "No live wind";
  * the crew-set sails (multi-select) drive the advice; the endpoint answers through the engine.
"""
import copy
import json
import os
import tempfile
import time

import pytest

_tmp = tempfile.mkdtemp()
os.environ["DATA_SOURCE"] = "onboard"
os.environ["ENGINE_DB"] = os.path.join(_tmp, "engine.db")
os.environ["ARCHIVE_DB"] = os.path.join(_tmp, "archive.db")
os.environ["ONBOARD_LIVE_WS"] = "false"
os.environ.pop("LAB_URL", None)
os.environ["BOAT_ID"] = "sr33"
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))

from shared import boat_profile  # noqa: E402
from shared import sail_chart as SC  # noqa: E402
from app import boatlib, orinassets, sailchart_aboard as SA  # noqa: E402


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


CHART = {"version": 3, "sails": [
    {"name": "J1", "color": "#4f6bed", "polygon": sq(30, 90, 0, 10)},
    {"name": "J2", "color": "#3fbf5f", "polygon": sq(30, 90, 8, 16)},
    {"name": "J3", "color": "#36b9d6", "polygon": sq(30, 90, 16, 24)},
    {"name": "A3", "color": "#e04a5a", "polygon": sq(90, 180, 0, 20)}]}


def profile(bid="sr33"):
    with open(os.path.join(REPO, "vps", "lab", "boats", "sr33.json")) as f:
        p = json.load(f)
    p["boat_id"] = bid
    return p


def push(boat, polar=None):
    body = {"schema": orinassets.SCHEMA, "race_id": "r", "course_id": "c", "chart": None,
            "boat_id": boat["boat_id"], "boat": boat, "boat_version": boat_profile.version(boat),
            "polar": polar}
    ok, why = orinassets.validate(body)
    assert ok, why
    orinassets._write(json.dumps({"received_at": time.time(), "assets": body}))
    boatlib.bump()


def locked(chart=CHART):
    return SC.locked_copy(chart, "race-1", "Race 1", at=1, boat_id="sr33")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    try:
        os.remove(orinassets._path())
    except OSError:
        pass
    boatlib.bump()
    state = {"tws": 12.0, "twa": 45.0, "series": {}, "flying": ["J2"], "src": "wind-a"}
    monkeypatch.setattr(SA.onboard_conditions, "get_strip",
                        lambda: {"tws": state["tws"], "twa": state["twa"],
                                 "raw": {"tws": {"source": state["src"]},
                                         "twa": {"source": state["src"]}}})

    class Src:
        def series_by_source(self, path, minutes):
            # plain (t, v) rows are the live publisher's; (src, t, v) rows name their own
            return [r if len(r) == 3 else (state["src"], *r)
                    for r in state["series"].get(path, [])]
    monkeypatch.setattr(SA.datasource, "active", lambda: Src())
    monkeypatch.setattr(SA.matcher, "get_sail_state",
                        lambda: {"flying": state["flying"], "hoisted": (state["flying"] or [None])[0]})
    yield state
    try:
        os.remove(orinassets._path())
    except OSError:
        pass


def test_nothing_aboard():
    assert SA.get() == {"available": False, "note": SA.NO_CHART}


def test_a_push_with_no_chart_or_a_draft_shows_nothing():
    push(profile())
    assert SA.get()["available"] is False
    p = profile()
    p["sail_chart"] = copy.deepcopy(CHART)          # the Lab's draft: never shown aboard
    push(p)
    assert SA.get()["available"] is False


def test_the_locked_chart_with_wind_and_advice():
    p = profile()
    p["sail_chart"] = locked()
    push(p)
    out = SA.get()
    assert out["available"] is True
    assert out["label"] == "Chart v3 · locked for Race 1"
    assert [s["name"] for s in out["chart"]["sails"]] == ["J1", "J2", "J3", "A3"]
    assert out["wind"]["live"] is True and out["wind"]["tws"] == 12.0 and out["wind"]["twa"] == 45.0
    assert out["flying"] == ["J2"]
    assert out["advice"]["line"] == "In J2. J3 from 16 kn. J1 below 10 kn."
    assert out["advice"]["lit"] == ["J2"]


def test_out_of_range_and_multi_select(clean):
    p = profile()
    p["sail_chart"] = locked()
    push(p)
    clean["tws"] = 20.0
    a = SA.get()["advice"]
    assert a["line"] == "J2 is out of range here. Chart says J3." and a["level"] == "warn"
    clean["flying"] = ["A3", "J2"]
    clean["twa"] = -140.0                          # a port run
    a = SA.get()["advice"]
    # the kite is in range, the jib set with it isn't: amber, the jib named
    assert a["set"] == "A3" and a["level"] == "warn" and a["out"] == ["J2"]


def test_another_boats_push_shows_nothing():
    p = profile("bravo-x")
    p["sail_chart"] = locked()
    body_boat = p
    push(body_boat)
    # the kit is sr33, nothing else is sailing: current() is the pushed boat → shown
    assert SA.get()["available"] is True
    # a LOG on sr33 now: the push is for another boat
    orig = boatlib.current
    try:
        boatlib.current = lambda: {"boat_id": "sr33", "name": "SR33", "from": "session"}
        assert SA.get()["available"] is False
    finally:
        boatlib.current = orig


def test_wind_is_averaged_and_old_samples_dropped(clean):
    now = 1_800_000_000.0
    kn = 1 / SA.MS_TO_KN
    clean["series"] = {
        SA.TWS_PATH: [(now - 100, 30 * kn), (now - 20, 10 * kn), (now - 10, 14 * kn)],
        # a dead run wobbling port/starboard (radians, +/-178 deg): the vector mean stays a run
        SA.TWA_PATH: [(now - 20, 3.1066), (now - 10, -3.1066)],
    }
    tws, twa, note = SA.smooth_wind(now)
    assert note is None and abs(tws - 12.0) < 0.01
    assert abs(twa - 178.0) < 0.1
    # a tack inside the window: half at +45, half at -45 averages to 45, never 0 (Codex on #507)
    clean["series"][SA.TWA_PATH] = [(now - 20, 0.7854), (now - 15, -0.7854),
                                    (now - 10, 0.7854), (now - 5, -0.7854)]
    _tws, twa, _n = SA.smooth_wind(now)
    assert abs(twa - 45.0) < 0.1


def test_a_failover_averages_the_backup_not_the_dropped_sensor(clean):
    # Codex on #507: the preferred sensor stopped 25 s ago; the live value is the backup's
    p = profile()
    p["sail_chart"] = locked()
    push(p)
    now = time.time()
    kn = 1 / SA.MS_TO_KN
    clean["src"] = "wind-b"
    clean["tws"], clean["twa"] = 20.0, 45.0
    clean["series"] = {
        SA.TWS_PATH: [("wind-a", now - 28, 12 * kn), ("wind-a", now - 26, 12 * kn),
                      ("wind-b", now - 4, 20 * kn), ("wind-b", now - 2, 20 * kn)],
        SA.TWA_PATH: [("wind-a", now - 28, 0.7854), ("wind-b", now - 2, 0.7854)],
    }
    out = SA.get(now)
    assert out["wind"]["tws"] == 20.0
    assert out["advice"]["line"] == "J2 is out of range here. Chart says J3."
    # the backup has no archived samples yet: the live value, never "No live wind"
    clean["series"] = {SA.TWS_PATH: [("wind-a", now - 28, 12 * kn)],
                       SA.TWA_PATH: [("wind-a", now - 28, 0.7854)]}
    out = SA.get(now)
    assert out["wind"]["live"] is True and out["wind"]["tws"] == 20.0 and out["wind"]["twa"] == 45.0
    # an older strip with no publisher named: the live value too
    clean["src"] = None
    assert SA.smooth_wind(now)[:2] == (20.0, 45.0)


def test_dead_wind_says_no_live_wind(clean):
    p = profile()
    p["sail_chart"] = locked()
    push(p)
    clean["tws"] = None
    out = SA.get()
    assert out["wind"]["live"] is False and out["wind"]["note"] == "No live wind"
    assert out["advice"]["line"] == "No live wind" and out["advice"]["lit"] == []


def test_the_engine_serves_it():
    import sys
    sys.path.insert(0, os.path.join(REPO, "pi", "engine"))
    try:
        import engine_app
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"engine app not importable here ({type(exc).__name__})")
    p = profile()
    p["sail_chart"] = locked()
    push(p)
    assert engine_app.sail_chart_ep()["label"] == "Chart v3 · locked for Race 1"


# ---- #544: /sail on the same averaged wind as /sail/chart ---------------------------------------
def _engine():
    import sys
    sys.path.insert(0, os.path.join(REPO, "pi", "engine"))
    try:
        import engine_app
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"engine app not importable here ({type(exc).__name__})")
    return engine_app


def _gusty(clean, now):
    """Live 20 kn on port, the last 30 s averaging 12 kn (a gust right now)."""
    kn = 1 / SA.MS_TO_KN
    clean["tws"], clean["twa"] = 20.0, -45.0
    clean["series"] = {SA.TWS_PATH: [(now - 20, 10 * kn), (now - 10, 10 * kn), (now - 1, 16 * kn)],
                       SA.TWA_PATH: [(now - 20, -0.7854), (now - 1, -0.7854)]}


def _polar(p):
    from shared import boat_polar as BP
    return BP.resolve(p)


def test_sail_uses_the_charts_averaged_wind(clean):
    E = _engine()
    p = profile()
    p["sail_chart"] = locked()
    push(p, _polar(p))
    _gusty(clean, time.time())
    assert SA.advice_wind(-45.0)[0] == pytest.approx(12.0, abs=0.01)
    assert SA.advice_wind(-45.0)[1] == pytest.approx(-45.0, abs=0.1)     # the live tack kept
    out = E.sail()
    assert out["wind_window_s"] == SA.WINDOW_S
    assert out["tack"] == "port" and out["twa"] == pytest.approx(-45.0, abs=0.1)
    # at 12 kn the J2 is in range; on the live 20 kn it would be out (the chart view agrees)
    assert out["fit"] == "in_range" and out["chart"]["advice"] == SA.get()["advice"]["line"]
    assert out["chart"]["advice"].startswith("In J2.")
    # a wind the caller passes is used as given
    assert "wind_window_s" not in E.sail(tws=20.0, twa=-45.0)


def test_sail_with_no_chart_aboard_is_the_live_wind_as_before(clean):
    """An old Deploy push (a profile with no chart): /sail reads the live wind, nothing new."""
    from app import sails
    E = _engine()
    push(profile(), _polar(profile()))
    _gusty(clean, time.time())
    assert SA.advice_wind(-45.0) is None
    out = E.sail()
    assert "wind_window_s" not in out and "chart" not in out and out.get("source") is None
    assert out == sails.get_sail_advice(20.0, -45.0, "J2", None)


def test_sail_on_dead_wind_does_not_average(clean):
    E = _engine()
    p = profile()
    p["sail_chart"] = locked()
    push(p, _polar(p))
    clean["tws"] = None
    assert SA.advice_wind(None) is None
    assert "wind_window_s" not in E.sail()



def test_sail_and_the_chart_view_never_disagree(clean, monkeypatch):
    """Codex round 2 on #550: /sail/chart's line, level and call are /sail's (speed + hold rule,
    sails out of service left out), across a grid of winds, sails up and exclusions."""
    from app import sails
    E = _engine()
    chart = {"version": 4, "sails": [
        {"name": "J1", "color": "#4f6bed", "polygon": sq(30, 130, 0, 40)},
        {"name": "A3", "color": "#e04a5a", "polygon": sq(90, 150, 0, 40)},
        {"name": "S1", "color": "#f2c230", "polygon": sq(150, 180, 0, 40)}]}
    p = profile()
    p["sail_chart"] = locked(chart)
    push(p, _polar(p))
    state = {"oos": []}
    monkeypatch.setattr(SA.matcher, "get_sail_state", lambda: {
        "flying": clean["flying"], "hoisted": (clean["flying"] or [None])[0],
        "out_of_service": state["oos"]})
    monkeypatch.setattr(sails, "_hold_tol", lambda: 0.06)
    seen = set()
    for oos in ([], ["A3"], ["J1"], ["J1", "A3", "S1"]):
        state["oos"] = oos
        for crew in (None, "J1", "A3", "S1"):
            clean["flying"] = [crew] if crew else []
            for tws in (6, 12, 16, 22):
                for twa in list(range(40, 181, 10)) + [132, 134]:   # 132/134: the J1's edge
                    clean["tws"], clean["twa"] = float(tws), float(twa)
                    s, v = E.sail(), SA.get()
                    if not s.get("available"):
                        continue
                    a = v["advice"]
                    where = (oos, crew, tws, twa, s.get("recommendation"), a["line"])
                    assert a["line"] == s["recommendation"], where
                    assert (a["level"] == "warn") == bool(s.get("change_to")), where
                    assert a.get("call") == s["optimal_sail"], where
                    assert "either is fine" not in a["line"] or not s.get("change_to"), where
                    seen.add(bool(s.get("change_to")))
    assert seen == {True, False}            # the grid has both calls in it
    # the exact case: J1 up at 12 kn / 120°, A3 much faster → both say change
    state["oos"], clean["flying"], clean["tws"], clean["twa"] = [], ["J1"], 12.0, 120.0
    assert E.sail()["change_to"] == "A3"
    assert SA.get()["advice"]["line"] == "Change to A3. A3 is faster here."



def test_every_charted_sail_out_of_service_still_answers(clean, monkeypatch):
    """Codex round 3 on #550: the chart with all its sails out of service → no call, never a
    crash, through the real endpoint."""
    E = _engine()
    p = profile()
    p["sail_chart"] = locked()
    push(p, _polar(p))
    monkeypatch.setattr(SA.matcher, "get_sail_state", lambda: {
        "flying": ["J2"], "hoisted": "J2", "out_of_service": ["J1", "J2", "J3", "A3"]})
    v = E.sail_chart_ep()
    assert v["available"] is True and v["advice"]["level"] in ("none", "ok")
    assert v["advice"]["line"] == E.sail()["recommendation"]


def test_mid_peel_the_chart_view_agrees_with_the_tile(clean, monkeypatch):
    """Codex round 2 on #607 (#557): J1 -> J3 peel at 20 kn with the J1 outside the chart. /sail
    judges the J3 (peel_from J1); the chart view must not call the J1 coming down 'another sail
    out of range' and put the change warning back."""
    from app import sails
    clean["flying"], clean["tws"], clean["twa"] = ["J1", "J3"], 20.0, 45.0

    def fake(tws, twa, sail, boat_model, src):
        if sail == "J1":
            return {"available": True, "source": "chart", "crew_sail": "J1", "fit": "overpowered",
                    "change_to": "J3", "optimal_sail": "J3", "recommendation": "Change to J3."}
        return {"available": True, "source": "chart", "crew_sail": sail, "fit": "in_range",
                "change_to": None, "optimal_sail": "J3", "recommendation": "J3 is right here."}
    monkeypatch.setattr(sails, "_advice", fake)
    monkeypatch.setattr(sails, "_with_chart", lambda out, tws, twa, src: out)
    monkeypatch.setattr(sails, "_out_of_service", lambda: set())
    adv = SA._advice(CHART, 20.0, 45.0, ["J1", "J3"])
    assert "J1" in [n.upper() for n in SC.advice(CHART, 20.0, 45.0, ["J1", "J3"])["out"]]
    assert adv["line"] == "J3 is right here." and adv["level"] == "ok", adv
    assert not adv.get("change_to")
    # a third sail out of range that is not the one coming down still keeps the chart's line
    adv2 = SA._advice(CHART, 20.0, 45.0, ["J1", "J2", "J3"])
    assert adv2["line"] != "J3 is right here.", adv2

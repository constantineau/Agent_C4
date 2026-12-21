"""#544 shore steps: the sail chart is the only sail chart.

  * step 5: the jib change-downs and Code 0 band are read off the chart (read-only); the playbook
    freezes them from the chart in the same keys and shape the boat reads, and Deploy carries
    them filled from the chart that goes aboard
  * step 8: /api/crossovers and /api/boats/jib-crossovers answer 410; /api/boats/sail-config
    refuses a Code 0 band; the Boat page's card reads /api/boat-model (the chart, read only)
  * step 9: the Polar tab takes sail colours and order from the chart (text checks here; the
    helpers' behaviour in test_chartsails.js)
  * the leg's headline sail is the one the route flies at the leg's middle (hold rule and all)

No network: a temp boat library and race store.
"""
import json
import os
import re
import shutil
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
HERE = os.path.dirname(os.path.abspath(__file__))

from app import boats, labstate, sailchart, synthesis  # noqa: E402
from app import optimizer as OPT  # noqa: E402
from shared import boat_profile  # noqa: E402
from shared import sail_chart as SC  # noqa: E402

import polar_fixture  # noqa: E402

polar_fixture.install()
labstate._PATH = os.path.join(_tmp, "_labstate.json")


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


def sail(name, poly, color="#4f6bed"):
    return {"name": name, "color": color, "polygon": poly}


# J2 drawn before J1 on purpose: the bands come out lightest first, not in chart order
CHART = {"version": 4, "sails": [sail("J2", sq(30, 90, 12, 20), "#3fbf5f"),
                                 sail("J1", sq(30, 90, 0, 14)),
                                 sail("J3", sq(30, 90, 18, 30), "#36b9d6"),
                                 sail("C0", sq(60, 115, 0, 10), "#b36ad9"),
                                 sail("A3", sq(90, 180, 0, 30), "#e04a5a")]}
PROFILE = {"boat_id": "sr33", "sail_inventory": ["J1", "J2", "J3", "C0", "A3"],
           "jib_crossovers": [{"sail": "J1", "tws_max": 99}], "main_reefs": {"r1_tws_kn": 20},
           "code0": {"enabled": True, "tws_max": 5, "twa_min": 1, "twa_max": 2}}


# ---- step 5: read off the chart ----------------------------------------------------------------
def test_jib_bands_and_code0_band_from_the_chart():
    assert SC.jib_bands(CHART, PROFILE) == [
        {"sail": "J1", "tws_min": None, "tws_max": 14.0},
        {"sail": "J2", "tws_min": 12.0, "tws_max": 20.0},
        {"sail": "J3", "tws_min": 18.0, "tws_max": 30.0}]
    assert SC.code0_band(CHART, PROFILE) == {"enabled": True, "tws_max": 10.0, "twa_min": 60.0,
                                             "twa_max": 115.0,
                                             "polygon": [[60.0, 0.0], [60.0, 10.0],
                                                         [115.0, 10.0], [115.0, 0.0]]}
    # a boat whose own words call its reacher something else (#305): its family map decides
    fam = {"sail_families": {"REACHER": "code0"}}
    reach = {"version": 1, "sails": [sail("REACHER", sq(50, 100, 0, 8))]}
    assert SC.code0_band(reach, fam)["tws_max"] == 8.0
    assert SC.jib_bands(reach, fam) == []
    no_c0 = {"version": 1, "sails": [sail("J1", sq(30, 90, 0, 30))]}
    assert SC.code0_band(no_c0, PROFILE) == {} and SC.code0_band(None) == {}
    assert SC.jib_bands(None) == []


def test_boat_settings_come_from_its_chart_else_its_profile():
    b = dict(PROFILE, sail_chart=CHART)
    ss = boats.chart_sail_settings(b)
    assert ss["jib_crossovers"] == SC.jib_bands(CHART, b) and ss["code0"]["tws_max"] == 10.0
    assert ss["from"] == "Unlocked chart v4"
    assert boats.jib_crossovers(b) == ss["jib_crossovers"]
    assert boats.sail_config(b)["code0"] == ss["code0"]              # the router's sail config
    # a race lock (or a playbook's frozen chart) for this boat wins over the boat's current chart
    lock = SC.locked_copy({"version": 2, "sails": [sail("J1", sq(30, 90, 0, 30))]}, "r1", "R1",
                          1, "sr33")
    assert boats.jib_crossovers(b, lock) == [{"sail": "J1", "tws_min": None, "tws_max": 30.0}]
    assert boats.sail_config(b, lock).get("code0") is None            # no Code 0 on that chart
    other = SC.locked_copy(lock, "r1", "R1", 1, "someone-else")
    assert boats.jib_crossovers(b, other) == ss["jib_crossovers"]    # another boat's: ours
    # no chart at all: the profile's own values (the old model)
    assert boats.jib_crossovers(PROFILE) == PROFILE["jib_crossovers"]
    assert boats.sail_config(PROFILE)["code0"] == PROFILE["code0"]
    assert boats.chart_sail_settings(PROFILE)["from"] is None


def test_playbook_freezes_the_charts_bands_in_the_keys_the_boat_reads():
    pol = polar_fixture.sr33()
    lock = SC.locked_copy(CHART, "r1", "Race 1", 1, "sr33")
    bm = synthesis._boat_model(PROFILE, pol, lock)
    assert bm["jib_crossovers"] == SC.jib_bands(CHART, PROFILE)
    assert bm["code0"] == SC.code0_band(CHART, PROFILE)
    assert bm["main_reefs"] == PROFILE["main_reefs"]                 # no chart equivalent: kept
    assert bm["sail_settings_from"] == "Locked for Race 1 (v4)"
    # same shape as before: the profile's own checks pass on them
    assert boat_profile.validate(dict(PROFILE, draft_m=2.0, jib_crossovers=bm["jib_crossovers"],
                                      code0=bm["code0"]))[0] == []
    # the boat's fit check reads these keys: every band has sail + tws_min/tws_max, Code 0 its 4
    assert all(set(j) == {"sail", "tws_min", "tws_max"} for j in bm["jib_crossovers"])
    assert {"enabled", "tws_max", "twa_min", "twa_max"} <= set(bm["code0"])   # + its polygon
    old = synthesis._boat_model(PROFILE, pol)                       # no chart: the profile's
    assert old["jib_crossovers"] == PROFILE["jib_crossovers"] and old["code0"] == PROFILE["code0"]
    assert "sail_settings_from" not in old


def test_playbook_routes_with_the_charts_bands(monkeypatch):
    """The routes' jib change-downs and Code 0 band are the frozen chart's, whatever the caller
    read off the boat."""
    seen = {}

    def fake(definition, course_id, start, models, ens, budget, jibs, cfg, *a):
        seen.update(jibs=jibs, cfg=cfg)
        return {}
    monkeypatch.setattr(synthesis, "_synthesize", fake)
    lock = SC.locked_copy(CHART, "r1", "Race 1", 1, "sr33")
    synthesis.synthesize({"courses": [], "sail_chart": lock}, "c", 0, [], boat=PROFILE,
                         boat_polar=polar_fixture.sr33(),
                         jib_crossovers=PROFILE["jib_crossovers"],
                         sail_config={"code0": PROFILE["code0"], "main_reefs": {"r1_tws_kn": 20}})
    assert seen["jibs"] == SC.jib_bands(CHART, PROFILE)
    assert seen["cfg"]["code0"] == SC.code0_band(CHART, PROFILE)
    assert seen["cfg"]["main_reefs"] == {"r1_tws_kn": 20}


# ---- the Code 0 is judged on its shape, not its bounding box (Codex round 2 on #562) ----
TRI = [[50, 0], [110, 0], [50, 20]]          # Code 0 to 20 kn at 50°, but only to ~0 kn at 110°


def test_code0_fit_judges_the_shape_not_its_box():
    band = SC.code0_band({"version": 1, "sails": [sail("C0", TRI)]}, PROFILE)
    assert band["tws_max"] == 20.0 and band["twa_max"] == 110.0      # the box: 50-110°, to 20 kn
    assert band["polygon"] == [[50.0, 0.0], [110.0, 0.0], [50.0, 20.0]]
    assert SC.code0_fit(band, 20, 110) != "in_range"               # in the box, not the shape
    assert SC.code0_fit(band, 20, 110) == "overpowered"            # the shape is lighter there
    assert SC.code0_fit(band, 5, 60) == "in_range"
    assert SC.code0_fit(band, 5, -60) == "in_range"                 # port or starboard
    assert SC.code0_fit(band, 5, 150) == "wrong_angle"
    # an older band with no shape: None, the caller judges the box as before
    assert SC.code0_fit({"enabled": True, "tws_max": 9, "twa_min": 55, "twa_max": 110}, 5, 80) \
        is None
    assert SC.code0_fit(band, None, 80) is None
    # and the profile still takes it
    assert boat_profile.validate(dict(PROFILE, draft_m=2.0, code0=band))[0] == []


# ---- Lab endpoints ------------------------------------------------------------------------------
@pytest.fixture()
def lab(monkeypatch):
    from fastapi.testclient import TestClient
    from app import auth, main
    root = tempfile.mkdtemp(dir=_tmp)
    monkeypatch.setattr(boats, "EDITED_DIR", os.path.join(root, "edited"))
    monkeypatch.setattr(boats, "BUNDLED_DIR", os.path.join(root, "bundled"))
    os.makedirs(boats.BUNDLED_DIR)
    shutil.copy(os.path.join(HERE, "boats", "sr33.json"), boats.BUNDLED_DIR)
    monkeypatch.setattr(boats, "active_id", lambda: "sr33")
    main._write_race({"race_id": "r1", "name": "Race 1", "courses": []})
    c = TestClient(main.app)
    c.headers.update({"Authorization": "Bearer " + auth.issue_token()})
    return c


def save_chart(c, sails, base=None):
    r = c.post("/api/boats/sr33/sail-chart", json={"chart": {"sails": sails}, "base_version": base})
    assert r.status_code == 200, r.text
    return r.json()


def test_retired_endpoints_answer_410(lab):
    r = lab.get("/api/crossovers")
    assert r.status_code == 410 and "/api/boat-model" in r.json()["detail"]
    r = lab.post("/api/boats/jib-crossovers", json={"jib_crossovers": []})
    assert r.status_code == 410 and "Sail chart" in r.json()["detail"]
    r = lab.post("/api/boats/sail-config", json={"code0": {"enabled": False}})
    assert r.status_code == 410
    assert not os.path.exists(os.path.join(boats.EDITED_DIR, "sr33.json"))   # nothing saved


def test_boat_model_shows_the_chart_read_only(lab):
    save_chart(lab, CHART["sails"])
    m = lab.get("/api/boat-model").json()
    assert m["boat_id"] == "sr33" and m["chart"]["label"] == "Unlocked chart v1"
    assert [s["name"] for s in m["chart"]["sails"]] == ["J2", "J1", "J3", "C0", "A3"]   # chart order
    assert m["chart"]["sails"][0]["color"] == "#3fbf5f"
    assert m["chart"]["sails"][1]["tws_max"] == 14 and m["chart"]["sails"][3]["family"] == "code0"
    assert m["jib_crossovers"][0] == {"sail": "J1", "tws_min": None, "tws_max": 14.0}
    assert m["code0"]["twa_max"] == 115.0
    assert "main_reefs" in m and m["inventory"][:3] == ["J1", "J2", "J3"]


def test_boat_model_seeds_a_chart_for_a_boat_with_none(lab):
    m = lab.get("/api/boat-model").json()
    assert m["chart"] and m["chart"]["sails"] and m["note"] is None
    with open(os.path.join(boats.EDITED_DIR, "sr33.json")) as f:
        assert json.load(f)["sail_chart"]["version"] == 1


def test_deploy_carries_bands_read_off_the_chart_aboard(lab, monkeypatch):
    from app import orinassets as OA
    save_chart(lab, [sail("J1", sq(30, 90, 0, 30)), sail("A3", sq(90, 180, 0, 30))])  # current
    monkeypatch.setattr(OA, "build_chart", lambda *a, **k: ({"x": 1}, None))
    monkeypatch.setenv("DEPLOY_BOAT_ID", "sr33")
    lock = SC.locked_copy(dict(CHART, version=1), "r1", "Race 1", 1, "sr33")
    p, _problems = OA.build({"race_id": "r1", "sail_chart": lock}, "c", now=1)
    assert p["boat"]["jib_crossovers"] == SC.jib_bands(CHART, p["boat"])       # the lock's
    assert p["boat"]["code0"] == SC.code0_band(CHART, p["boat"])
    assert p["boat_version"] == boat_profile.version(p["boat"])
    assert boat_profile.validate(p["boat"])[0] == []
    # nothing aboard: the boat's own chart's bands (one jib, no Code 0), never the stale profile's
    p, _ = OA.build({"race_id": "r1"}, "c", now=1)
    assert p["boat"]["jib_crossovers"] == [{"sail": "J1", "tws_min": None, "tws_max": 30.0}]
    assert "code0" not in p["boat"]


def test_deploy_of_a_playbook_frozen_without_a_chart_carries_its_frozen_bands(lab, monkeypatch):
    """A playbook frozen with no sail chart, Deployed after the boat got one: no chart goes
    aboard, so the bands aboard are the playbook's own (what its routes used), not today's
    chart's; the boat re-routes as the plan was built."""
    from app import orinassets as OA
    save_chart(lab, CHART["sails"])                                    # the boat has one now
    monkeypatch.setattr(OA, "build_chart", lambda *a, **k: ({"x": 1}, None))
    monkeypatch.setenv("DEPLOY_BOAT_ID", "sr33")
    frozen = {"jib_crossovers": [{"sail": "J1", "tws_max": 11}, {"sail": "J2", "tws_min": 11}],
              "code0": {"enabled": True, "tws_max": 8, "twa_min": 50, "twa_max": 100}}
    for pb in ({"boat_model": dict(frozen, boat_id="sr33"), "sail_chart": None},   # froze none
               {"boat_model": dict(frozen, boat_id="sr33")}):                     # before charts
        p, _ = OA.build({"race_id": "r1"}, "c", now=1, bundle=pb)
        assert "sail_chart" not in p["boat"]
        assert p["boat"]["jib_crossovers"] == frozen["jib_crossovers"]
        assert p["boat"]["code0"] == frozen["code0"]
        assert p["boat_version"] == boat_profile.version(p["boat"])
    # a playbook that froze a chart: the bands are that chart's
    fz = SC.frozen_copy(dict(CHART, version=1), "r1", "Race 1", 1, "sr33")
    p, _ = OA.build({"race_id": "r1"}, "c", now=1,
                    bundle={"boat_model": dict(frozen, boat_id="sr33"), "sail_chart": fz})
    assert p["boat"]["jib_crossovers"] == SC.jib_bands(CHART, p["boat"])


# ---- leg headline sail from the routed sail track ------------------------------------------------
SLAT, SLON = 44.0, -82.0
UP = (SLAT + 10.0 / 60.0, SLON)              # 10 nm dead upwind in a northerly
SWITCH = 1800.0                              # 16 kn for the first half hour, then 12 kn


class Easing:
    """A northerly that eases from 16 to 12 kn after SWITCH seconds."""
    loaded = True

    def _tws(self, t):
        return 16.0 if t < SWITCH else 12.0

    def wind_at(self, lat, lon, t):
        return (self._tws(t), 0.0)

    def detail_at(self, lat, lon, t):
        return {"tws": self._tws(t), "twd": 0.0, "confidence": 0.8}

    def status(self):
        return {"models": [], "loaded": True}


def test_track_sail_at():
    # as the router records it: path times 0, 10, 20, 30, 40; sails[k] is the sail flown INTO
    # path[k]; a run is recorded at the end of its first segment (t) and set at its start
    tr = [{"sail": "J2", "t": 0, "t_start": 0}, {"sail": "J1", "t": 20, "t_start": 10},
          {"sail": "A3", "t": 40, "t_start": 30}]
    # a change on the segment INTO the point (10 -> 20): the point at 20 is reached on the J1
    assert OPT._track_sail_at(tr, 20) == "J1"
    # a change on the segment LEAVING the point (30 -> 40): the point at 30 is reached on the J1
    assert OPT._track_sail_at(tr, 30) == "J1"
    assert OPT._track_sail_at(tr, 10) == "J2" and OPT._track_sail_at(tr, 40) == "A3"
    assert OPT._track_sail_at(tr, -5) == "J2"                       # before the track starts
    assert OPT._track_sail_at([], 5) is None and OPT._track_sail_at(tr, None) is None
    # an older track with no t_start: each run counts from its t
    old = [{"sail": "J2", "t": 0}, {"sail": "J1", "t": 100}]
    assert OPT._track_sail_at(old, 50) == "J2" and OPT._track_sail_at(old, 100) == "J1"


def test_leg_sail_is_the_sail_the_route_holds():
    """J1 to 14 kn, J2 from 10 kn: one curve (a jib change-down). The route sets the J2 in 16 kn
    and holds it when the wind eases to 12 kn (J1 and J2 tie there, nothing to gain by changing).
    The leg's middle is in the 12 kn: the chart's own call there is J1 (chart order breaks the
    tie), but the leg says J2, the sail the route flies, and so do the guidance and reef calls
    built from it."""
    chart = {"version": 3, "sails": [sail("J1", sq(0, 90, 0, 14)), sail("J2", sq(0, 90, 10, 40)),
                                     sail("S1", sq(90, 180, 0, 40))]}
    course = {"courses": [{"id": "x", "start": {"lat": SLAT, "lon": SLON}, "marks": [],
                           "finish": {"points": [{"lat": UP[0], "lon": UP[1]}]}}]}
    r = OPT.optimize_course(course, "x", 0, Easing(), avoid=False, emit_exploration=False,
                            resolution="fast", sail_chart=chart)
    assert r["complete"]
    assert [s["sail"] for s in r["sail_plan"]] == ["J2"], r["sail_plan"]    # held all the way
    lg = r["legs"][0]
    assert lg["wind"]["tws"] == 12.0                     # the leg's middle is in the 12 kn
    assert lg["sail"] == "J2"


def test_a_held_sail_invents_no_crossover_and_stays_the_hoisted_sail():
    """Codex on #562 (rounds 3 and 4): the leg flies a held J2 where the chart calls J1 at the
    forecast 12 kn (and at 11 and 13 kn: J1 and J2 overlap 10-14 kn, chart order J1 first).
    No boundary near the forecast, so no play 1 kn either side. The plays are found from the
    chart's call, but they arm on the sail actually flown: hoisted J2. The J1 -> J2 boundary is
    no change for a boat already on the J2; the next one, J2 -> J3 at 19 kn, is the play."""
    pol = polar_fixture.sr33()
    chart = {"version": 3, "sails": [sail("J1", sq(0, 90, 0, 14)), sail("J2", sq(0, 90, 10, 18)),
                                     sail("J3", sq(0, 90, 18, 40)), sail("S1", sq(90, 180, 0, 40))]}
    from app import polars as POL, synthesis as S
    SPol = POL.sail_polars(pol)
    for w in (11.0, 12.0, 13.0):
        assert S._chart_call(chart, SPol, w, 45.0) == "J1"          # the chart's call: J1
    cons = {"legs": [{"sail": "J2", "wind": {"tws": 12.0}, "point_of_sail": "beat", "twa": 45.0}]}
    plays = S._sail_guidance_plays(cons, None, None, pol, sail_chart=chart)
    assert not [p for p in plays if p["params"]["tws_threshold"] in (11.0, 13.0)], plays
    assert [(p["params"]["hoisted"], p["params"]["change_to"], p["params"]["tws_threshold"])
            for p in plays] == [("J2", "J3", 19.0)]
    assert plays[0]["name"].startswith("J2 ")                       # the words name the flown sail


# ---- step 9 + step 8 in the Lab page --------------------------------------------------------------
WEB = os.path.join(HERE, "web")
JS = open(os.path.join(WEB, "app.js")).read()


def fn(name):
    m = re.search(r"^(?:async )?function " + re.escape(name) + r"\(", JS, re.M)
    assert m, name
    nxt = re.search(r"^(?:async )?function \w+\(|^const \w+ = |^let \w+ = ", JS[m.end():], re.M)
    return JS[m.start(): m.end() + (nxt.start() if nxt else len(JS))]


def test_polar_tab_takes_colours_and_order_from_the_chart():
    hexf = fn("polSailHex")
    assert "ChartSails.colorOf(t, Pol.sails)" in hexf
    assert hexf.index("ChartSails.colorOf") < hexf.index("SAIL_COLORS[t]")   # the chart first
    assert "ChartSails.configRank(cfg, Pol.sails" in fn("polRank")
    rp = fn("renderPolar")
    assert "ChartSails.load(apiGet)" in rp and "Pol.sails = sails" in rp
    html = open(os.path.join(WEB, "index.html")).read()
    assert 'src="/chartsails.js"' in html


def test_lab_page_reads_the_boat_model_not_the_retired_endpoints():
    assert "/api/crossovers" not in JS and "/api/boats/jib-crossovers" not in JS
    assert JS.count('apiGet("/api/boat-model")') >= 4
    card = fn("boatModelCard")
    assert "ChartSails.cardHtml(m, esc)" in card
    # the card sends only the reef points
    assert "code0" not in fn("bmBodies")


def test_deploy_without_a_playbook_or_lock_carries_the_current_chart(lab, monkeypatch):
    """Held for Cole (#562 round 2): no playbook and no race lock: Deploy carries the boat's current
    chart, frozen now and labelled unlocked, so the bands aboard and the chart aboard agree."""
    from app import orinassets as OA
    from shared import chart_route as CR
    save_chart(lab, CHART["sails"])
    monkeypatch.setattr(OA, "build_chart", lambda *a, **k: ({"x": 1}, None))
    monkeypatch.setenv("DEPLOY_BOAT_ID", "sr33")
    p, problems = OA.build({"race_id": "r1", "name": "Race 1"}, "c", now=5)
    ch = p["boat"]["sail_chart"]
    assert ch["version"] == 1 and ch["locked"]["unlocked"] is True and CR.locked(ch, "sr33") is ch
    assert SC.chart_label(ch) == "Unlocked chart v1"
    assert p["boat"]["jib_crossovers"] == SC.jib_bands(ch, p["boat"])
    assert not [x for x in problems if "Sail chart" in x]
    assert boat_profile.validate(p["boat"])[0] == []

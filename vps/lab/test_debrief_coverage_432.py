"""#432 — follow-ups to the debrief's weather basis (#416 / #430). No network.

  1) a forecast is checked across the whole window (start, gaps, end), like the analyses;
  2) a plan whose route, re-timed on the best route's wind, finishes past the wind data widens
     the window once, or drops the split with a plain note;
  3) the wind must reach the routed finish: no hour of held wind at the end;
  4) whole-globe GFS frames (0..360) are reordered so a race across 0° samples right;
  5) the "already posted" wait is per analysis source (HRRR about 2 h, GFS about 5 h);
  6) logged wind is brought down to 10 m when the boat profile knows its masthead height;
  7) the Opus critique sees the vs-log numbers.
"""
import json
import os
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
os.environ["PLAYBOOK_DIR"] = os.path.join(_tmp, "playbooks")
os.environ.pop("ANTHROPIC_API_KEY", None)

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from app import judge as JD, windcheck as WC, boats as BO                # noqa: E402
from app import current as CURMOD, wave as WAVEMOD                      # noqa: E402
from app.wind import archive as AR, grib as GRIB                        # noqa: E402
import polar_fixture                                                    # noqa: E402

polar_fixture.install()
JD.API_KEY = None
T0 = 1_752_840_000.0          # on a 6-h boundary (12Z)
H = 3600.0


class Frame:
    def __init__(self, t):
        self.valid_time = t


class WF:
    loaded = True

    def __init__(self, hours=None, times=None, model="gfs", analysis=False, tws=12.0, twd=270.0):
        self.tws, self.twd = tws, twd
        if hours is not None:
            times = [T0 + h * H for h in range(int(hours) + 1)]
        if times is not None:
            self.series = {(model, "det"): [Frame(t) for t in times]}
            self.meta = [{"model": model, "frames": len(times),
                          "cycle": AR.ANALYSIS_CYCLE if analysis else "2025-07-18 06Z"}]

    def wind_at(self, lat, lon, t):
        return (self.tws, self.twd)

    def detail_at(self, lat, lon, t):
        return {"tws": self.tws, "twd": self.twd, "confidence": 1.0}

    def status(self):
        return {"models": []}


# ---- 1) + 3) coverage of the whole window ------------------------------------------------------
def test_a_forecast_with_a_hole_does_not_cover():
    times = [T0 + h * H for h in (0, 3, 6, 15, 18)]           # 9 h hole: frames failed mid-race
    assert not JD._covers(WF(times=times), "archive", T0, T0 + 18 * H)
    assert JD._coverage_gap(WF(times=times), T0, T0 + 18 * H, JD.FORECAST_MAX_GAP_S) == "gap"


def test_a_three_hourly_forecast_covers():
    times = [T0 + h * H for h in range(0, 19, 3)]             # GFS: a frame every 3 h
    assert JD._covers(WF(times=times), "live", T0, T0 + 18 * H)


def test_one_models_hole_counts_even_when_another_fills_the_timeline():
    # Codex on #433: each series is interpolated on its own before the blend
    wf = WF(times=[T0, T0 + 12 * H], model="a")
    wf.series[("b", "det")] = [Frame(T0 + h * H) for h in (3, 6, 9)]
    assert JD._coverage_gap(wf, T0, T0 + 12 * H, JD.FORECAST_MAX_GAP_S) == "gap"


def test_two_models_that_dont_overlap_leave_a_hole():
    # Codex round 2 on #433: A covers 0-3 h, B 6-9 h; pooled spacing is 3 h but 3-6 h is held
    wf = WF(times=[T0, T0 + 3 * H], model="a")
    wf.series[("b", "det")] = [Frame(T0 + 6 * H), Frame(T0 + 9 * H)]
    assert JD._coverage_gap(wf, T0, T0 + 9 * H, JD.FORECAST_MAX_GAP_S) == "gap"


def test_a_model_that_ends_early_is_no_hole():
    wf = WF(times=[T0 + h * H for h in range(0, 7)], model="hrrr")      # stops at hour 6
    wf.series[("gfs", "det")] = [Frame(T0 + h * H) for h in range(0, 13, 3)]
    assert JD._coverage_gap(wf, T0, T0 + 12 * H, JD.FORECAST_MAX_GAP_S) is None


def test_a_gap_after_the_finish_is_no_hole_in_the_race():
    times = [T0 + h * H for h in (0, 3, 6, 12)]                # race 0-5 h
    assert JD._coverage_gap(WF(times=times), T0, T0 + 5 * H, JD.FORECAST_MAX_GAP_S) is None


def test_a_forecast_that_starts_after_the_gun_does_not_cover():
    times = [T0 + h * H for h in range(2, 20)]
    assert JD._coverage_gap(WF(times=times), T0, T0 + 18 * H, JD.FORECAST_MAX_GAP_S) == "start"
    assert not JD._covers(WF(times=times), "live", T0, T0 + 18 * H)


@pytest.mark.parametrize("basis", ["analyses", "archive"])
def test_the_wind_must_reach_the_finish_not_an_hour_short(basis):
    wf = WF(hours=10, analysis=basis == "analyses")
    assert JD._covers(wf, basis, T0, T0 + 10 * H)
    assert not JD._covers(wf, basis, T0, T0 + 10.5 * H)      # was accepted (1-h tolerance)


def test_a_forecast_that_lists_no_frames_is_taken_as_covering():
    assert JD._covers(WF(), "live", T0, T0 + 10 * H)


# ---- the rig: _tactics with the wind, the router, the re-timer and the sea under control -------
NS = {"courses": [{"id": "x", "start": {"lat": 44.0, "lon": -82.0},
                   "finish": {"points": [{"lat": 44.1333, "lon": -82.0}]}}]}
PATH = [{"lat": 44.0, "lon": -82.0, "t": T0}, {"lat": 44.1333, "lon": -82.0, "t": T0 + H}]
ORACLE = {"available": True, "complete": True, "total_hours": 1.0, "path": PATH, "legs": []}
PB = {"course_id": "x", "start_epoch": T0, "recommended": "middle",
      "variants": [{"id": "middle", "total_hours": 1.25, "route": {"path": PATH}}],
      "routing": {"helm_factor": 1.0, "polar_adjustments": [], "wave_coeffs": None,
                  "jib_crossovers": [], "sail_config": None, "use_waves": True}}


@pytest.fixture
def rig(monkeypatch):
    st = {"asked": [], "sea": []}

    def oracle_wind(bbox, start, t_end, *a, analyses=True, **k):
        st["asked"].append(((t_end - start) / H, analyses))
        if analyses:
            return WF(hours=(t_end - start) / H, model="hrrr", analysis=True), "analyses"
        return WF(hours=(t_end - start) / H), "archive"

    def cur(bbox, s, e, **k):
        st["sea"].append(("cur", (e - s) / H))
        return CURMOD.ConstantCurrent(0, 0)

    def wave(bbox, s, e, **k):
        st["sea"].append(("wave", (e - s) / H))
        return WAVEMOD.ConstantWave(0.0)
    monkeypatch.setattr(JD, "_oracle_windfield", oracle_wind)
    monkeypatch.setattr(JD.optimizer, "estimate_hours", lambda *a, **k: 4.0)
    monkeypatch.setattr(CURMOD, "build_currentfield", cur)
    monkeypatch.setattr(WAVEMOD, "build_wavefield", wave)

    def run(routes, plan_hours, wind=None):
        routes, plan_hours = iter(routes), iter(plan_hours)
        monkeypatch.setattr(JD.optimizer, "optimize_course",
                            lambda *a, **k: {**ORACLE, "total_hours": next(routes)})
        monkeypatch.setattr(JD.retime, "calibrated_hours",
                            lambda *a, **k: (next(plan_hours), None))
        if wind:
            monkeypatch.setattr(JD, "_oracle_windfield", wind)
        st["tac"] = JD._tactics(NS, "r", PB, None, lambda *_: None, boat={"boat_id": "c4"})
        return st
    return run


# ---- 2) plan re-timed past the window -----------------------------------------------------------
def test_a_plan_that_finishes_past_the_wind_widens_and_retimes(rig):
    # best route 3 h fits the 4-h window; the plan's route on that wind takes 6 h: widen to 7 h
    st = rig([3.0, 3.0], [6.0, 6.0])
    assert [a for a, _ in st["asked"]] == pytest.approx([4.0, 7.0])
    reg = st["tac"]["regret"]
    assert reg["kind"] == "same_wind" and reg["plan_on_actual_hours"] == 6.0
    assert reg["minutes"] == 180
    assert ("cur", 7.0) in st["sea"]                     # the sea follows the wider window
    assert st["tac"]["weather"]["hours_uncovered"] == 0


def test_a_plan_still_past_the_wind_drops_the_split(rig):
    st = rig([3.0, 3.0], [6.0, 9.0])                     # slower again on the wider field
    reg = st["tac"]["regret"]
    assert reg["kind"] == "vs_forecast" and reg["plan_on_actual_hours"] is None
    assert "runs past the wind data" in reg["split_note"]
    assert st["tac"]["available"]                        # the best route itself is still scored


def test_a_plan_past_the_wind_with_no_wider_wind_drops_the_split(rig):
    calls = []

    def wind(bbox, start, t_end, *a, analyses=True, **k):
        calls.append(analyses)
        if len(calls) == 1:
            return WF(hours=(t_end - start) / H, model="hrrr", analysis=True), "analyses"
        return WF(hours=1, model="hrrr", analysis=True), "analyses"     # wider fetch came up short
    st = rig([3.0], [6.0], wind=wind)
    assert st["tac"]["regret"]["kind"] == "vs_forecast"
    assert st["tac"]["windfield"]["basis"] == "analyses"


def test_a_plan_inside_the_wind_is_not_widened(rig):
    st = rig([3.0], [3.5])
    assert len(st["asked"]) == 1 and st["tac"]["regret"]["kind"] == "same_wind"


# ---- 1) a forecast with a hole refuses tactics -------------------------------------------------
def test_a_forecast_with_a_hole_means_no_tactics(rig):
    def wind(bbox, start, t_end, *a, analyses=True, **k):
        n = int((t_end - start) / H)
        return WF(times=[T0 + h * H for h in range(n + 1) if not 1 <= h <= n - 1]), "archive"
    st = rig([3.0, 3.0, 3.0], [3.0], wind=wind)
    assert not st["tac"]["available"] and "gap" in st["tac"]["note"]


def test_live_forecast_that_misses_the_gun_falls_back_to_the_archive(monkeypatch):
    import app.wind as W
    monkeypatch.setattr(JD, "ORACLE_ANALYSES", False)
    monkeypatch.setattr(JD, "wind_basis_for", lambda *a, **k: "live")
    late = WF(times=[T0 + h * H for h in range(5, 40)])      # today's cycle: starts after the gun
    full = WF(times=[T0 + h * H for h in range(0, 40)])
    got = iter([late, full])
    monkeypatch.setattr(W, "build_windfield", lambda *a, **k: next(got))
    monkeypatch.setattr(AR, "gun_sources", lambda *a, **k: [])
    wf, basis = JD._oracle_windfield((45.0, 43.5, -83.0, -81.0), T0, T0 + 30 * H, None, "r",
                                     lambda *_: None)
    assert basis == "archive" and wf is full


# ---- 4) whole-globe GFS across 0° --------------------------------------------------------------
def test_whole_globe_longitudes_are_reordered_for_a_race_across_zero():
    lat = np.array([50.0, 49.75])
    lon = np.arange(0.0, 360.0, 0.25)                         # GFS 0.25°, 0..359.75
    lon_n = GRIB._norm_lon(lon)
    u = np.tile(lon_n, (2, 1))                                # u = the longitude itself
    v = np.zeros_like(u)
    lat2, lon2, u2, v2 = GRIB._ascending_lon(lat, lon_n, u, v)
    assert np.all(np.diff(lon2) > 0)
    f = GRIB.GribFrame("gfs", "det", T0, lat2, lon2, u2, v2, True).crop((51.0, 49.5, -3.0, 1.0))
    assert f.lon.min() < -3.0 and f.lon.max() > 1.0           # the crop spans 0°
    assert f.sample_uv(49.8, -0.1)[0] == pytest.approx(-0.1)
    assert f.sample_uv(49.8, 0.6)[0] == pytest.approx(0.6)


def test_from_file_reorders_whole_globe_frames():
    class Parser:
        def parse(self, path):
            lon = GRIB._norm_lon(np.arange(0.0, 360.0, 1.0))
            return np.array([1.0, 0.0]), lon, np.tile(lon, (2, 1)), np.zeros((2, 360)), True
    f = GRIB.GribFrame.from_file("/x", "gfs", "det", T0, parser=Parser())
    assert np.all(np.diff(f.lon) > 0)
    assert f.sample_uv(0.5, -0.5)[0] == pytest.approx(-0.5)


# ---- 5) per-source posting wait ----------------------------------------------------------------
def test_each_analysis_source_has_its_own_posting_wait():
    hrrr = AR.analysis_source((45.0, 43.5, -83.0, -81.0))
    gfs = AR.analysis_source((51.0, 49.5, -3.0, 1.0))
    end = T0 + 4 * H                                          # 16Z
    # HRRR: the 16Z analysis lands about 2 h after 16Z
    assert AR.analysis_ready_at(hrrr, end) == pytest.approx(end + 2 * H)
    # GFS: the frame at/after 16Z is the 18Z analysis; it lands about 5 h after 18Z
    assert AR.analysis_ready_at(gfs, end) == pytest.approx(T0 + 6 * H + 5 * H)
    # 15Z is the 12Z run's 3-h forecast: posted with the 12Z run
    assert AR.analysis_ready_at(gfs, T0 + 3 * H) == pytest.approx(T0 + 5 * H)


def test_gfs_analyses_arent_asked_for_before_they_are_posted(monkeypatch):
    import app.wind as W
    channel = (51.0, 49.5, -3.0, 1.0)
    end = T0 + 4 * H
    monkeypatch.setattr(JD.time, "time", lambda: end + 3 * H)   # HRRR would be ready, GFS not
    monkeypatch.setattr(AR, "analysis_field", lambda *a, **k: pytest.fail("not posted yet"))
    monkeypatch.setattr(W, "build_windfield", lambda *a, **k: WF())
    assert JD._oracle_windfield(channel, T0, end, None, "r", lambda *_: None)[1] == "live"


# ---- 6) masthead height ------------------------------------------------------------------------
def test_masthead_height_comes_from_the_profile():
    assert BO.masthead_height_m({"air_draft_m": 16.0}) == 16.0
    assert BO.masthead_height_m({"air_draft_m": None}) is None
    assert BO.masthead_height_m({}) is None
    assert BO.masthead_height_m({"air_draft_m": "x"}) is None


def _fixes(n=30, tws=14.0):
    return [{"t": T0 + i * 60, "lat": 44.0, "lon": -82.0, "tws": tws, "twa": 90.0, "cog": 180.0}
            for i in range(n)]


def test_logged_wind_is_brought_down_to_10_m():
    # 14 kn at 16 m → 14 * (10/16)^0.11 ≈ 13.3 kn at 10 m; the model's 13.3 kn then matches
    v = WC.vs_log({"fixes": _fixes()}, WF(tws=13.3), T0, T0 + H, height_m=16.0)
    assert v["available"] and v["height_m"] == 16.0
    assert abs(v["tws_bias_kn"]) <= 0.1
    raw = WC.vs_log({"fixes": _fixes()}, WF(tws=13.3), T0, T0 + H)
    assert raw["tws_bias_kn"] == -0.7 and raw.get("height_m") is None


def test_the_report_uses_the_boats_masthead_height(monkeypatch):
    seen = {}
    monkeypatch.setattr(WC, "vs_log", lambda *a, height_m=None, **k: seen.update(h=height_m))
    JD._with_vs_log({"hours": 3}, {"fixes": []}, WF(), T0, boat={"air_draft_m": 15.0})
    assert seen["h"] == 15.0


# ---- 7) the critique sees the vs-log numbers ----------------------------------------------------
def test_the_critique_prompt_gets_vs_log(monkeypatch):
    from app import llm
    seen = {}

    def complete(system, user, **k):
        seen["system"], seen["facts"] = system, json.loads(user)
        return '{"assessment": "a"}', "opus"
    monkeypatch.setattr(JD, "API_KEY", "k")
    monkeypatch.setattr(llm, "complete", complete)
    vs = {"available": True, "tws_diff_kn": 2.1, "tws_bias_kn": -1.2, "twd_diff_deg": 14,
          "summary": "Typically 2.1 kn and 14° off our log, 1.2 kn lighter."}
    rep = {"tactics_available": True, "race_name": "T", "actual_track": {},
           "playbook": {}, "oracle": {"favored_side": "left", "total_hours": 3.0},
           "regret": {}, "caveat": "", "oracle_weather": {"kind": "analyses", "vs_log": vs}}
    assert JD._critique(rep)["assessment"] == "a"
    assert seen["facts"]["oracle_weather"]["vs_log"]["tws_diff_kn"] == 2.1
    assert "vs_log" in seen["system"]

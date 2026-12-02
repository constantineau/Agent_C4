"""#416 — follow-ups to the debrief's weather basis (#404 / #412). No network.

  1) a best route that outruns its analyses is rechecked after EVERY routing: the window widens
     again, and if the route still outruns them it routes on the forecasts and says so;
  2) the card's wording for a forecast basis is neutral (lab-web test) and so is the critique;
  3) current and waves are rebuilt for the widened window, not held at their last values;
  4) outside HRRR the analyses come from GFS (00/06/12/18 analyses + their 3-h forecasts);
  5) the report says how far the best route's wind was from our own logged wind.
"""
import os
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
os.environ["PLAYBOOK_DIR"] = os.path.join(_tmp, "playbooks")
os.environ.pop("ANTHROPIC_API_KEY", None)

import pytest  # noqa: E402

from app import judge as JD, oraclewind as OW, windcheck as WC          # noqa: E402
from app import current as CURMOD, wave as WAVEMOD                      # noqa: E402
from app.wind import archive as AR, grib as GRIB                        # noqa: E402
import polar_fixture                                                    # noqa: E402

polar_fixture.install()
JD.API_KEY = None
T0 = 1_752_840_000.0          # on a 6-h boundary (12Z)


class Frame:
    def __init__(self, t):
        self.valid_time = t


class WF:
    loaded = True

    def __init__(self, tws=12.0, twd=270.0, hours=None, model="hrrr", analysis=True):
        self.tws, self.twd = tws, twd
        if hours is not None:
            self.series = {(model, "det"): [Frame(T0 + h * 3600) for h in range(int(hours) + 1)]}
            self.meta = [{"model": model, "frames": int(hours) + 1,
                          "cycle": AR.ANALYSIS_CYCLE if analysis else "2025-07-18 06Z"}]

    def wind_at(self, lat, lon, t):
        return (self.tws, self.twd)

    def detail_at(self, lat, lon, t):
        return {"tws": self.tws, "twd": self.twd, "confidence": 1.0}

    def status(self):
        return {"models": []}


NS = {"courses": [{"id": "x", "start": {"lat": 44.0, "lon": -82.0},
                   "finish": {"points": [{"lat": 44.1333, "lon": -82.0}]}}]}
PATH = [{"lat": 44.0, "lon": -82.0, "t": T0}, {"lat": 44.1333, "lon": -82.0, "t": T0 + 3600}]
ORACLE = {"available": True, "complete": True, "total_hours": 1.0, "path": PATH, "legs": []}
PB = {"course_id": "x", "start_epoch": T0, "recommended": "middle",
      "variants": [{"id": "middle", "total_hours": 1.25, "route": {"path": PATH}}],
      "routing": {"helm_factor": 1.0, "polar_adjustments": [], "wave_coeffs": None,
                  "jib_crossovers": [], "sail_config": None, "use_waves": True}}


@pytest.fixture
def rig(monkeypatch):
    """`_tactics` with the wind, the router and the sea fields under the test's control."""
    st = {"asked": [], "sea": [], "routes": iter([])}

    def oracle_wind(bbox, start, t_end, *a, analyses=True, **k):
        st["asked"].append(((t_end - start) / 3600, analyses))
        if analyses:
            return WF(hours=(t_end - start) / 3600), "analyses"
        return WF(hours=(t_end - start) / 3600, model="gfs", analysis=False), "archive"

    def cur(bbox, s, e, **k):
        st["sea"].append(("cur", (e - s) / 3600))
        c = CURMOD.ConstantCurrent(0, 0)
        c.window_h = (e - s) / 3600
        return c

    def wave(bbox, s, e, **k):
        st["sea"].append(("wave", (e - s) / 3600))
        w = WAVEMOD.ConstantWave(0.0)
        w.window_h = (e - s) / 3600
        return w
    monkeypatch.setattr(JD, "_oracle_windfield", oracle_wind)
    monkeypatch.setattr(JD.optimizer, "estimate_hours", lambda *a, **k: 4.0)
    monkeypatch.setattr(JD.optimizer, "optimize_course",
                        lambda *a, **k: {**ORACLE, "total_hours": next(st["routes"])})
    monkeypatch.setattr(CURMOD, "build_currentfield", cur)
    monkeypatch.setattr(WAVEMOD, "build_wavefield", wave)

    def run(routes):
        st["routes"] = iter(routes)
        st["tac"] = JD._tactics(NS, "r", PB, None, lambda *_: None, boat={"boat_id": "c4"})
        return st
    return run


# ---- 1) recheck after every routing -----------------------------------------------------------
def test_a_slower_route_on_the_wider_field_widens_again(rig):
    st = rig([9.0, 14.0, 14.0])        # 9 h outruns 4 h; on 10 h it takes 14 h; on 15 h it fits
    assert [a for a, _ in st["asked"]] == pytest.approx([4.0, 10.0, 15.0])
    tac = st["tac"]
    assert tac["windfield"]["basis"] == "analyses"
    assert tac["weather"]["kind"] == "analyses" and tac["weather"]["hours_uncovered"] == 0


def test_a_route_that_keeps_outrunning_the_analyses_uses_the_forecasts(rig):
    st = rig([9.0, 14.0, 20.0, 20.0])        # the forecast reroute fits the forecast window
    assert st["asked"][-1][1] is False                     # the last ask skipped the analyses
    tac = st["tac"]
    assert tac["windfield"]["basis"] == "archive"           # the label matches the wind used
    assert tac["weather"]["kind"] == "archive"
    assert tac["regret"]["forecast_check"] == "two_forecasts"
    assert "forecast" in tac["caveat"] and "analyses" not in tac["caveat"]


def test_a_route_inside_the_window_routes_once(rig):
    st = rig([1.0])
    assert len(st["asked"]) == 1 and st["tac"]["windfield"]["basis"] == "analyses"


# ---- 3) current and waves follow the window ----------------------------------------------------
def test_current_and_waves_are_rebuilt_for_the_wider_window(rig):
    st = rig([9.0, 9.0])
    assert ("cur", 4.0) in st["sea"] and ("cur", 10.0) in st["sea"]
    assert ("wave", 10.0) in st["sea"]
    tac = st["tac"]
    assert tac["cur"].window_h == 10.0 and tac["wave"].window_h == 10.0


def test_a_failed_rebuild_keeps_the_old_fields(rig, monkeypatch):
    calls = {"n": 0}

    def flaky(bbox, s, e, **k):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("down")
        return CURMOD.ConstantCurrent(0, 0)
    monkeypatch.setattr(CURMOD, "build_currentfield", flaky)
    tac = rig([9.0, 9.0])["tac"]
    assert tac["cur"] is not None and tac["available"]
    # ...but says so: the old field stops before the best route ends (Codex on #430)
    assert "Current stops before the best route ends." in tac["regret"]["basis"]["note"]


class Unloaded(WF):
    loaded = False


def test_wider_analyses_that_dont_load_fall_back_to_the_forecasts(rig, monkeypatch):
    asked = []

    def wind(bbox, start, t_end, *a, analyses=True, **k):
        asked.append(analyses)
        if analyses and len(asked) > 1:
            return Unloaded(), "analyses"
        if analyses:
            return WF(hours=(t_end - start) / 3600), "analyses"
        return WF(hours=(t_end - start) / 3600, model="gfs", analysis=False), "archive"
    monkeypatch.setattr(JD, "_oracle_windfield", wind)
    tac = rig([9.0, 9.0])["tac"]
    assert asked == [True, True, False]
    assert tac["available"] and tac["windfield"]["basis"] == "archive"


def test_no_wind_past_the_analyses_means_no_tactics(rig, monkeypatch):
    calls = []

    def wind(bbox, start, t_end, *a, analyses=True, **k):
        calls.append(analyses)
        if len(calls) == 1:
            return WF(hours=(t_end - start) / 3600), "analyses"
        return Unloaded(), ("analyses" if analyses else "archive")
    monkeypatch.setattr(JD, "_oracle_windfield", wind)
    tac = rig([9.0])["tac"]
    assert not tac["available"] and "stops before the best route" in tac["note"]


# ---- 2) neutral wording on a forecast -----------------------------------------------------------
def test_the_critique_doesnt_call_the_best_routes_forecast_later():
    rep = {"tactics_available": True, "race_name": "Test", "actual_track": {},
           "regret": {"kind": "same_wind", "minutes": 5, "forecast_error_minutes": 20,
                      "forecast_check": "two_forecasts", "side_matched": True,
                      "recommended_side": "left", "side_paid": "left"}}
    a = JD._deterministic_critique(rep)["assessment"]
    assert "later forecast" not in a and "the forecast the best route used" in a


# ---- 4) GFS analyses outside HRRR ---------------------------------------------------------------
CHANNEL = (51.0, 49.5, -3.0, 1.0)


class Parsed:
    def __init__(self, t):
        self.valid_time = t

    def crop(self, bbox):
        return self


def test_outside_hrrr_the_analyses_come_from_gfs(monkeypatch):
    asked = []
    monkeypatch.setattr(GRIB, "ISOLATE", False, raising=False)
    monkeypatch.setattr(AR.ArchiveHRRR, "fetch", lambda *a, **k: pytest.fail("no HRRR"))
    monkeypatch.setattr(AR.ArchiveGFS, "fetch",
                        lambda self, cycle, fhr, member, bbox, **k: asked.append(
                            (cycle.timestamp(), fhr)) or "/x.grib2")
    monkeypatch.setattr(GRIB.GribFrame, "from_file",
                        classmethod(lambda cls, path, model, member, t, parser=None: Parsed(t)))
    wf = AR.analysis_field(CHANNEL, T0 + 3600, T0 + 10 * 3600)
    assert wf.loaded and wf.meta[0]["model"] == "gfs" and wf.meta[0]["cycle"] == AR.ANALYSIS_CYCLE
    assert {f for _, f in asked} == {0, 3}                          # analyses + 3-h fill
    assert all(c % (6 * 3600) == 0 for c, _ in asked)               # only 00/06/12/18 runs
    times = [f.valid_time for f in wf.series[("gfs", "det")]]
    assert times[0] <= T0 + 3600 and times[-1] >= T0 + 10 * 3600
    assert all(b - a == 3 * 3600 for a, b in zip(times, times[1:]))
    # the judge's coverage check accepts a 3-hourly chain over the whole race
    assert JD._enough_analyses(wf, T0 + 3600, T0 + 10 * 3600)


def test_us_waters_still_use_hourly_hrrr():
    assert AR.analysis_source((45.0, 43.5, -83.0, -81.0))["cls"] is AR.ArchiveHRRR
    assert AR.analysis_source(CHANNEL)["cls"] is AR.ArchiveGFS


def test_gfs_analyses_are_labelled_as_such():
    wf = WF()
    wf.meta = [{"model": "gfs", "cycle": AR.ANALYSIS_CYCLE, "frames": 4, "step_h": 6,
                "fill_fhrs": [3]}]
    wf.series = {("gfs", "det"): [Frame(T0 + h * 3600) for h in (0, 3, 6, 9)]}
    d = OW.describe(wf, "analyses", T0, T0 + 9 * 3600)
    assert d["label"] == "Analyses"                                 # not "Hourly analyses"
    assert d["summary"].startswith("Analyses: GFS analyses every 6 h (3 h forecasts between)")
    assert d["hours_uncovered"] == 0


# ---- 5) the best route's wind vs our logged wind ------------------------------------------------
def _fixes(n=30, tws=14.0, twa=300.0, cog=0.0):
    return [{"t": T0 + i * 60, "lat": 44.0, "lon": -82.0, "tws": tws, "twa": twa, "cog": cog}
            for i in range(n)]


def test_vs_log_says_how_far_off_the_model_was():
    # log: 14 kn, port-tack TWA 300 (= -60) on COG 0 → TWD 300. Model: 12 kn from 310.
    v = WC.vs_log({"fixes": _fixes()}, WF(12.0, 310.0), T0, T0 + 3600)
    assert v["available"] and v["n"] == 30
    assert v["tws_diff_kn"] == 2.0 and v["tws_bias_kn"] == -2.0 and v["twd_diff_deg"] == 10
    assert v["summary"] == "Typically 2.0 kn and 10° off our log, 2.0 kn lighter."


def test_vs_log_samples_a_minute_and_stays_in_the_window():
    fixes = [{"t": T0 + i, "lat": 44.0, "lon": -82.0, "tws": 12.0, "twa": 90.0, "cog": 180.0}
             for i in range(0, 1800)]
    v = WC.vs_log({"fixes": fixes}, WF(12.0, 270.0), T0, T0 + 900)
    assert v["n"] == 16 and v["tws_diff_kn"] == 0 and v["twd_diff_deg"] == 0
    assert v["summary"] == "Typically 0.0 kn and 0° off our log."


def test_vs_log_needs_logged_wind():
    gpx = [{"t": T0 + i * 60, "lat": 44.0, "lon": -82.0} for i in range(30)]
    assert not WC.vs_log({"fixes": gpx}, WF(), T0, T0 + 3600)["available"]
    assert not WC.vs_log({"fixes": _fixes()}, None, T0, T0 + 3600)["available"]


def test_the_report_carries_vs_log():
    w = JD._with_vs_log({"summary": "x", "hours": 2}, {"fixes": _fixes()}, WF(12.0, 300.0), T0)
    assert w["vs_log"]["available"] and w["summary"] == "x"
    assert JD._with_vs_log({}, {"fixes": _fixes()}, WF(), T0) == {}


def test_a_forecast_reroute_that_runs_past_the_forecast_means_no_tactics(rig):
    # analyses keep being outrun; the forecast reroute then takes longer than the forecast window
    st = rig([9.0, 14.0, 20.0, 40.0])
    tac = st["tac"]
    assert not tac["available"] and "stops before the best route" in tac["note"]


def test_vs_log_covers_the_routed_race_not_an_extra_hour(monkeypatch):
    seen = {}
    monkeypatch.setattr(WC, "vs_log", lambda t, wf, t0, t1, **k: seen.update(span=(t1 - t0) / 3600))
    JD._with_vs_log({"hours": 3}, {"fixes": []}, WF(), T0)            # 3 samples = 2 h
    assert seen["span"] == 2
    JD._with_vs_log({"hours": 3}, {"fixes": []}, WF(), T0, 1.5)       # the best route's own time
    assert seen["span"] == 1.5


def test_a_forecast_route_that_outruns_its_window_widens_it(rig, monkeypatch):
    # Codex on #430: a forecast-based route never widened; the guard then refused tactics
    asked = []

    def wind(bbox, start, t_end, *a, analyses=True, **k):
        asked.append(((t_end - start) / 3600, analyses))
        return WF(hours=(t_end - start) / 3600, model="gfs", analysis=False), "archive"
    monkeypatch.setattr(JD, "_oracle_windfield", wind)
    tac = rig([9.0, 9.0])["tac"]
    assert [a for a, _ in asked] == pytest.approx([4.0, 10.0])
    assert not any(an for _, an in asked[1:])                # widened as a forecast
    assert tac["available"] and tac["windfield"]["basis"] == "archive"


def test_gfs_analyses_with_forecasts_between_are_rough_not_real(rig, monkeypatch):
    def wind(bbox, start, t_end, *a, analyses=True, **k):
        wf = WF(hours=(t_end - start) / 3600, model="gfs")
        wf.meta[0]["fill_fhrs"] = [3]
        return wf, "analyses"
    monkeypatch.setattr(JD, "_oracle_windfield", wind)
    tac = rig([1.0])["tac"]
    assert tac["regret"]["forecast_check"] == "rough"
    assert "short forecasts between" in tac["caveat"]

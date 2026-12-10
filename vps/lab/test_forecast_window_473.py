"""#473: the weather window follows the boat and the models, not a fixed 72 h.

- `estimate_hours` sizes the window from the boat's polar (5 kn only with no polar) and caps it at
  the longest forecast among the models asked for.
- A window longer than the frame budget is thinned, not cut: 1 h for the first 48 h, 3 h to 120 h,
  6 h beyond (then 3/6/12 h). Both ends stay bracketed. The sea layers thin the same way.

No network.
"""
import datetime as dt
import os
import tempfile

import pytest

os.environ.setdefault("INGESTED_DIR", tempfile.mkdtemp())

from app import optimizer as OPT  # noqa: E402
from app.wind import windfield as WF  # noqa: E402

H = 3600.0
T0 = 1_800_000_000.0


def _polar(stw):
    """A flat polar block: `stw` kn at every angle from 40° on (none below), 4–20 kn wind."""
    rows = [[tws, twa, stw if twa >= 40 else 0.0] for tws in (4, 6, 8, 10, 12, 16, 20)
            for twa in range(30, 181, 10)]
    return {"boat_id": "test", "envelope": rows}


def _course(nm):
    """A start and a finish `nm` apart, due north (1° of latitude = 60 nm)."""
    return {"race_id": "w", "name": "W", "zones": [], "courses": [{
        "id": "c", "start": {"lat": 10.0, "lon": -150.0}, "marks": [],
        "finish": {"points": [{"lat": 10.0 + nm / 60.0, "lon": -150.0}]}}]}


# ---- estimate_hours -------------------------------------------------------------------------------
def test_pace_comes_from_the_polar():
    assert OPT.estimate_speed_kn(_polar(6.0)) == pytest.approx(6.0 * 0.8)
    assert OPT.estimate_speed_kn(None) == 5.0
    assert OPT.estimate_speed_kn({"envelope": []}) == 5.0


def test_a_600_nm_course_gets_more_than_72_hours():
    h = OPT.estimate_hours(_course(600), "c", polar=_polar(6.0), models=["gfs"])
    assert h > 72
    assert h == pytest.approx(600 / (6.0 * 0.8) * 1.6, rel=0.01)


def test_a_faster_boat_gets_a_shorter_window():
    slow = OPT.estimate_hours(_course(300), "c", polar=_polar(5.0), models=["gfs"])
    fast = OPT.estimate_hours(_course(300), "c", polar=_polar(10.0), models=["gfs"])
    assert fast < slow


def test_the_cap_is_the_longest_model_forecast():
    huge = _course(3000)
    assert OPT.estimate_hours(huge, "c", polar=_polar(6.0), models=["gfs"]) == 384
    # HRRR's synoptic runs reach 48 h (its hourly ones 18): a long window picks those (Codex #487)
    assert OPT.estimate_hours(huge, "c", polar=_polar(6.0), models=["hrrr"]) == 48
    assert OPT.estimate_hours(huge, "c", polar=_polar(6.0), models=["rrfs"]) == 84
    assert OPT.estimate_hours(huge, "c", polar=_polar(6.0), models=["hrrr", "ecmwf"]) == 240


def test_a_short_course_is_unchanged_in_kind():
    assert OPT.estimate_hours(_course(10), "c", polar=_polar(6.0)) == pytest.approx(10 / 4.8 * 1.6, rel=0.01)
    assert OPT.estimate_hours(_course(0.1), "c") == 2.0               # the floor


# ---- thinning -------------------------------------------------------------------------------------
def test_thin_keeps_everything_that_fits():
    xs = list(range(10))
    assert WF.thin(xs, float, 10) == xs


def test_thin_tiers_and_brackets():
    xs = list(range(0, 201))                       # hourly, 200 h
    got = WF.thin(xs, float, 100)
    assert got[0] == 0 and got[-1] == 200
    near = [x for x in got if x <= 48]
    assert near == list(range(0, 49))              # hourly to 48 h
    mid = [x for x in got if 48 < x <= 120]
    assert all(b - a == 3 for a, b in zip([48] + mid, mid))
    far = [x for x in got if 120 < x < 200]
    assert all(b - a == 6 for a, b in zip(far, far[1:]))
    assert len(got) <= 100


def test_thin_falls_back_to_the_coarser_tier_then_gives_up():
    xs = list(range(0, 385))
    got = WF.thin(xs, float, 60)
    assert got is not None and len(got) <= 60 and got[0] == 0 and got[-1] == 384
    assert WF.thin(xs, float, 5) is None


class _Src:
    """A 3-hourly global model, posted from one cycle, to 384 h."""
    name, kind, priority, fhr_step, horizon_h = "gfs", "deterministic", 1.0, 3, 384

    def __init__(self, cycle, step=3):
        self.cycle, self.fhr_step = cycle, step

    def fhrs(self, horizon_h):
        return list(range(0, min(horizon_h, self.horizon_h) + 1, self.fhr_step))

    def horizon_for(self, cycle):
        return self.horizon_h

    def valid_time(self, cycle, f):
        return cycle.timestamp() + f * H


def _cycle(hours_before):
    return dt.datetime.fromtimestamp(T0 - hours_before * H, dt.timezone.utc)


@pytest.mark.parametrize("step,days", [(3, 10), (3, 15), (1, 4), (1, 6)])
def test_a_long_window_is_thinned_not_cut(step, days):
    src = _Src(_cycle(6), step)
    t1 = T0 + days * 24 * H
    fhrs, capped = WF._pick_fhrs(src, src.cycle, T0, t1)
    assert capped is None
    assert len(fhrs) <= WF.MAX_FRAMES_PER_MEMBER
    times = [src.valid_time(src.cycle, f) for f in fhrs]
    assert times[0] <= T0 and times[-1] >= t1             # both ends bracketed
    assert times == sorted(times)
    first = [t for t in times if T0 <= t <= T0 + 48 * H]
    assert all(b - a <= 3 * H for a, b in zip(first, first[1:]))      # dense near the start
    far = [t for t in times if t > T0 + 120 * H]
    assert all(b - a <= 12 * H for a, b in zip(far, far[1:]))


def test_a_short_window_keeps_every_frame():
    src = _Src(_cycle(6))
    fhrs, capped = WF._pick_fhrs(src, src.cycle, T0, T0 + 30 * H)
    assert capped is None and fhrs == list(range(3, 6 + 30 + 3 + 1, 3))


# ---- the sea layers -------------------------------------------------------------------------------
def test_lmhofs_short_window_every_step():
    from app import current as CUR
    cyc = dt.datetime.fromtimestamp(T0 - 6 * H, dt.timezone.utc).replace(tzinfo=None)
    times, ends = CUR._slice_times(T0, T0 + 42 * H, cyc)
    assert ends is None
    assert [round((t - T0) / H) for t in times] == list(range(0, 43, 6))


def test_lmhofs_long_window_thinned_within_its_reach():
    from app import current as CUR
    cyc = dt.datetime.fromtimestamp(T0 - 6 * H, dt.timezone.utc).replace(tzinfo=None)
    times, ends = CUR._slice_times(T0, T0 + 200 * H, cyc)
    reach = T0 - 6 * H + CUR.LMHOFS_HORIZON_H * H
    assert ends == reach and times[0] == T0 and times[-1] == reach
    assert len(times) <= CUR.MAX_SLICES


def test_gfswave_long_window_covers_the_race():
    from app import wave as WAV
    hrs = WAV._gfswave_hours(0, 0, 250 * H)
    assert len(hrs) <= WAV.GFSWAVE_MAX_FILES
    assert hrs[0] == 0 and hrs[-1] >= 250
    assert all(h <= 120 or h % 3 == 0 for h in hrs)


# ---- the second pass (routerun) --------------------------------------------------------------------
class _WF:
    """A loaded wind field stand-in: GFS from `cycle`, frames to `t_end`."""
    loaded = True
    corrections = None

    def __init__(self, t_end, cycle="2027-01-15 00Z", model="gfs"):
        self.t_end = t_end
        self.meta = [{"model": model, "cycle": cycle}]

    def status(self):
        return {"loaded": True, "t_end": self.t_end}


def _cyc_epoch(s="2027-01-15 00Z"):
    return dt.datetime.strptime(s, "%Y-%m-%d %HZ").replace(tzinfo=dt.timezone.utc).timestamp()


def test_longer_window_only_when_a_model_reaches_further():
    from app import routerun as RR
    c0 = _cyc_epoch()
    start, t_end = c0 + 6 * H, c0 + 6 * H + 72 * H
    outran = {"forecast_end": {"epoch": t_end, "hours_short": 40}, "finish_epoch": t_end + 40 * H}
    new = RR.longer_window(_WF(t_end), outran, start, t_end)
    assert new == pytest.approx(start + (112 * H) * 1.2)            # ETA x 1.2
    # HRRR stops at 48 h from its cycle: nothing further to load
    assert RR.longer_window(_WF(t_end, model="hrrr"), outran, start, t_end) is None
    # inside the forecast: no second pass
    assert RR.longer_window(_WF(t_end), {"finish_epoch": t_end - H}, start, t_end) is None
    # a route far past even GFS's 384 h: reload only to the model's reach
    far = {"forecast_end": {"epoch": t_end, "hours_short": 900}, "finish_epoch": t_end + 900 * H}
    assert RR.longer_window(_WF(t_end), far, start, t_end) == c0 + 384 * H


def test_run_course_routes_again_on_a_longer_window(monkeypatch):
    from app import routerun as RR, wind as W, current as CUR, wave as WAV
    c0 = _cyc_epoch()
    start = c0 + 6 * H
    calls = []

    def fake_build(bbox, t0, t1, **k):
        calls.append(t1)
        return _WF(t1)

    def fake_opt(definition, cid, start_epoch, wf, **k):
        finish = start_epoch + 120 * H                      # the route takes 120 h
        short = finish > wf.t_end
        return {"available": True, "finish_epoch": finish, "path": [], "legs": [],
                "warnings": [OPT.forecast_ends_text(wf.t_end, finish)] if short else [],
                "forecast_end": {"epoch": wf.t_end, "hours_short": 1} if short else None}

    monkeypatch.setattr(W, "build_windfield", fake_build)
    monkeypatch.setattr(RR.optimizer, "optimize_course", fake_opt)
    monkeypatch.setattr(RR, "sea_fields", lambda *a, **k: (CUR.ZeroCurrent(), WAV.ZeroWave()))
    monkeypatch.setattr(RR.optimizer, "estimate_hours", lambda *a, **k: 72.0)
    r = RR.run_course(_course(600), "c", start, ["gfs"], boat_polar=_polar(6.0), boat=None,
                      model_skill=False, briefing=False, grids=False)
    assert len(calls) == 2
    assert calls[0] == start + 72 * H
    assert calls[1] == pytest.approx(start + 120 * H * 1.2)
    assert r["forecast_end"] is None and not r["warnings"]
    assert any("routing again" in m for m in r["log"])


def test_no_second_pass_when_the_caller_set_the_window(monkeypatch):
    from app import routerun as RR, wind as W, current as CUR, wave as WAV
    c0 = _cyc_epoch()
    start = c0 + 6 * H
    calls = []
    monkeypatch.setattr(W, "build_windfield", lambda b, t0, t1, **k: calls.append(t1) or _WF(t1))
    monkeypatch.setattr(RR.optimizer, "optimize_course", lambda d, c, s, wf, **k: {
        "available": True, "finish_epoch": s + 120 * H, "path": [], "legs": [], "warnings": [],
        "forecast_end": {"epoch": wf.t_end, "hours_short": 48}})
    monkeypatch.setattr(RR, "sea_fields", lambda *a, **k: (CUR.ZeroCurrent(), WAV.ZeroWave()))
    RR.run_course(_course(600), "c", start, ["gfs"], boat_polar=_polar(6.0), t_end=start + 72 * H,
                  model_skill=False, briefing=False, grids=False)
    assert len(calls) == 1                                    # the Orin's own window stands


# ---- Codex on #487 ---------------------------------------------------------------------------------
def test_an_open_meteo_cycle_never_breaks_the_reach():
    from app import routerun as RR
    wf = _WF(T0, cycle="open-meteo ncep_rrfs_conus (latest run)", model="rrfs")
    assert RR.model_reach(wf) is None
    wf.meta.append({"model": "gfs", "cycle": "2027-01-15 00Z"})
    assert RR.model_reach(wf) == _cyc_epoch() + 384 * H


def test_a_failed_second_pass_keeps_the_first_route(monkeypatch):
    from app import routerun as RR, wind as W, current as CUR, wave as WAV
    start = _cyc_epoch() + 6 * H
    calls = []

    def fake_build(bbox, t0, t1, **k):
        calls.append(t1)
        if len(calls) > 1:
            raise RuntimeError("download blew up")
        return _WF(t1)

    monkeypatch.setattr(W, "build_windfield", fake_build)
    monkeypatch.setattr(RR.optimizer, "optimize_course", lambda d, c, s, wf, **k: {
        "available": True, "finish_epoch": s + 120 * H, "path": [], "legs": [], "warnings": ["x"],
        "forecast_end": {"epoch": wf.t_end, "hours_short": 48}})
    monkeypatch.setattr(RR, "sea_fields", lambda *a, **k: (CUR.ZeroCurrent(), WAV.ZeroWave()))
    monkeypatch.setattr(RR.optimizer, "estimate_hours", lambda *a, **k: 72.0)
    r = RR.run_course(_course(600), "c", start, ["gfs"], boat_polar=_polar(6.0),
                      model_skill=False, briefing=False, grids=False)
    assert len(calls) == 2 and r["available"] and r["forecast_end"]["hours_short"] == 48
    assert any("kept the first route" in m for m in r["log"])


def test_lmhofs_fallback_cycle_uses_its_own_reach(monkeypatch):
    from app import current as CUR, seasource
    newest = dt.datetime(2027, 1, 15, 12)
    older = newest - dt.timedelta(hours=6)
    t0 = newest.replace(tzinfo=dt.timezone.utc).timestamp()
    t1 = t0 + 118 * H                       # inside the newest cycle's 120 h, past the older one's
    grid = [[0.5, 0.5], [0.5, 0.5]]

    def fake_fetch(url, bbox, want_axes):
        if f"t{newest.hour:02d}z" in url:
            raise OSError("not posted")
        return ([-86.0, -85.0], [43.0, 44.0], grid, grid) if want_axes else (grid, grid)

    monkeypatch.setattr(CUR, "_fetch", fake_fetch)
    monkeypatch.setattr(CUR, "_cycle_for", lambda epoch, now=None: newest)
    monkeypatch.setattr(CUR, "_cache", {})
    f = CUR._build_lmhofs((44.0, 43.0, -86.0, -85.0), t0, t1, lambda *_: None)
    reach = older.replace(tzinfo=dt.timezone.utc).timestamp() + 120 * H
    assert f is not None and f.meta["cycle"].endswith("06Z")
    assert f.meta.get("ends") == reach == f.epochs[-1]
    assert f.current_at(43.5, -85.5, reach + 2 * H) == (0.0, 0.0)       # not held to the finish
    notes = seasource.data_block(f, None)["notes"]
    assert any(n.startswith("Current ends ") and "No current after that." in n for n in notes)


def test_forecast_end_comes_from_the_model_at_the_boat():
    # GFS covers the boat and ends +12 h; HRRR ends +20 h but its grid misses the boat. A route
    # first held at +21 h sailed on frozen wind from +12 h, not +20 h (Codex on #487)
    import numpy as np
    from app.wind import grib
    from app.wind.windfield import WindField
    lat = np.arange(43.0, 45.01, 0.25)
    lon = np.arange(-83.5, -80.49, 0.25)
    narrow = np.arange(-81.5, -80.49, 0.25)                    # HRRR misses -82.0

    def frames(model, lons, hours):
        return [grib.GribFrame(model, "det", T0 + k * H, lat, lons,
                               np.full((lat.size, lons.size), 6.0),
                               np.full((lat.size, lons.size), 0.0), True) for k in range(hours + 1)]
    wf = WindField({("gfs", "det"): frames("gfs", lon, 12), ("hrrr", "det"): frames("hrrr", narrow, 20)},
                   [{"model": "gfs"}, {"model": "hrrr"}], (45, 43, -83.5, -80.5), T0, T0 + 30 * H)
    path = [{"lat": 44.0, "lon": -82.0, "t": T0 + k * H} for k in (10, 21, 25)]
    assert wf.detail_at(44.0, -82.0, T0 + 21 * H).get("held")
    assert OPT.forecast_end_epoch(wf, path) == T0 + 12 * H


def test_a_partial_reload_keeps_the_first_route(monkeypatch):
    # the longer reload came back short (a partial download): its forecast ends SOONER than the
    # first window's, so the first route stands (Codex on #487)
    from app import routerun as RR, wind as W, current as CUR, wave as WAV
    start = _cyc_epoch() + 6 * H
    calls = []

    def fake_build(bbox, t0, t1, **k):
        calls.append(t1)
        return _WF(t1 if len(calls) == 1 else start + 40 * H)      # the reload: frames to +40 h

    def fake_opt(definition, cid, start_epoch, wf, **k):
        finish = start_epoch + 120 * H
        return {"available": True, "complete": True, "finish_epoch": finish, "path": [], "legs": [],
                "warnings": [OPT.forecast_ends_text(wf.t_end, finish)],
                "forecast_end": {"epoch": wf.t_end, "hours_short": round((finish - wf.t_end) / H)}}

    monkeypatch.setattr(W, "build_windfield", fake_build)
    monkeypatch.setattr(RR.optimizer, "optimize_course", fake_opt)
    monkeypatch.setattr(RR, "sea_fields", lambda *a, **k: (CUR.ZeroCurrent(), WAV.ZeroWave()))
    monkeypatch.setattr(RR.optimizer, "estimate_hours", lambda *a, **k: 72.0)
    r = RR.run_course(_course(600), "c", start, ["gfs"], boat_polar=_polar(6.0),
                      model_skill=False, briefing=False, grids=False)
    assert len(calls) == 2
    assert r["forecast_end"]["epoch"] == start + 72 * H                 # the first route
    assert any("kept the first route" in m for m in r["log"])
    # and a reload that does reach further replaces it
    assert RR.reaches_further({"forecast_end": {"epoch": 10}}, {"available": True,
                                                                 "forecast_end": {"epoch": 20}})
    assert not RR.reaches_further({"complete": True, "forecast_end": {"epoch": 10}},
                                  {"available": True, "complete": False})

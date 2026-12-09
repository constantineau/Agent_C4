"""#401: shifted-window follow-ups to the model corrections (#384).

  * a large + time shift near now: the newest run has no frames that early, so an older run that
    covers the shifted start is used; when none can, it is said plainly;
  * the frame-cap note gives route time, not forecast time (allowing for the fade).

No network: the sources find no files; only the cycle pick and the notes are checked.
"""
import datetime as dt

import pytest

from app.wind import corrections as C
from app.wind import windfield as WF

T0 = 1_800_000_000.0          # 08:00Z
H = 3600.0
BBOX = (45.0, 43.0, -83.5, -80.5)


def _at(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc)


class _Src:
    """A GRIB-like 6-hourly-cycle, hourly-frame source. fetch finds nothing (no downloads)."""
    kind, priority, fhr_step, cycles = "deterministic", 1.0, 1, (0, 6, 12, 18)

    def __init__(self, newest, horizon=384, name="gfs"):
        self.newest, self.horizon, self.name = newest, horizon, name

    def fhrs(self, horizon):
        return list(range(0, horizon + 1))

    def horizon_for(self, cycle):
        return self.horizon

    def valid_time(self, cycle, f):
        return cycle.timestamp() + f * H

    def pick_cycle(self, now=None, min_horizon_h=0):
        return self.newest

    def prev_cycle(self, cycle):
        return cycle

    def fetch(self, *a, **k):
        return None


class _Frame:
    """A loaded frame stand-in (only its valid time is read here)."""

    def __init__(self, vt):
        self.valid_time = vt

    def crop(self, bbox):
        return self


NEWEST = _at(T0 - 2 * H)       # the 06Z run, two hours before the route starts


def _meta(src, corr, t1=T0 + 24 * H, tries=1):
    wf = WF.build_windfield(BBOX, T0, t1, models=[src], corrections=corr, fallback_tries=tries)
    return wf.meta[0]


def _frames_load(monkeypatch):
    monkeypatch.setattr(WF.grib.GribFrame, "from_file",
                        staticmethod(lambda path, name, member, vt, parser=None: _Frame(vt)))


class _AllFiles(_Src):
    def fetch(self, *a, **k):
        return "frame.grib2"


def test_a_big_shift_near_now_uses_an_older_run_that_covers_it(monkeypatch):
    _frames_load(monkeypatch)
    m = _meta(_AllFiles(NEWEST), {"gfs": {"shift_h": 24}})
    # +24 h reads the model from 08Z yesterday: the newest run starts at 06Z today, so it has
    # nothing there. Yesterday's 06Z run does, and reaches past the route's end.
    assert m["cycle"] == f"{_at(T0 - 26 * H):%Y-%m-%d %HZ}"
    assert "shift_note" not in m and WF.coverage_notes([m]) == []


def test_no_shift_or_a_small_one_keeps_the_newest_run():
    assert _meta(_Src(NEWEST), None)["cycle"] == f"{NEWEST:%Y-%m-%d %HZ}"
    assert _meta(_Src(NEWEST), {"gfs": {"shift_h": 1}})["cycle"] == f"{NEWEST:%Y-%m-%d %HZ}"


def test_a_shift_no_run_can_cover_is_said_in_route_time():
    # a 30 h model: a run old enough for the shift no longer reaches the route's end
    m = _meta(_Src(NEWEST, horizon=30), {"gfs": {"shift_h": 24}})
    assert m["cycle"] == f"{NEWEST:%Y-%m-%d %HZ}"
    starts = NEWEST.timestamp() + 24 * H                  # the newest run's first frame, shifted
    want = f"GFS: no forecast run covers the 24 h shift, so it starts at {_at(starts):%d %b %H:%MZ}"
    assert m["shift_note"] == want and WF.coverage_notes([m]) == [want + "."]


def test_a_faded_shift_starts_sooner():
    corr = {"gfs": {"shift_h": 24, "fade_min": 600}}       # back to raw over 10 h from the start
    m = _meta(_Src(NEWEST, horizon=30), corr)
    c = C.normalize(corr)["gfs"]
    starts = C.route_epoch(c, NEWEST.timestamp(), T0)
    assert starts < NEWEST.timestamp() + 24 * H
    assert abs(C.sample_epoch(c, starts, T0) - NEWEST.timestamp()) < 1.0
    assert m["shift_note"].endswith(f"{_at(starts):%d %b %H:%MZ}")


def test_the_offline_orin_keeps_its_cached_run():
    # fallback_tries=0: the Orin already picked the run it has on disk; say the gap, don't move
    m = _meta(_Src(NEWEST), {"gfs": {"shift_h": 24}}, tries=0)
    assert m["cycle"] == f"{NEWEST:%Y-%m-%d %HZ}" and "shift_note" in m


def test_the_cap_note_gives_route_time():
    src = _Src(_at(T0 - 12 * H))
    t1 = T0 + 70 * H                                      # 70 h route + 6 h shift: over 64 frames
    _f, capped = WF._pick_fhrs(src, src.newest, T0 - 6 * H, t1)
    m = _meta(src, {"gfs": {"shift_h": 6}}, t1=t1, tries=0)
    assert m["capped_until"] == capped + 6 * H            # forecast 12:00Z is read at 18:00Z
    assert m["cap_note"].endswith(f"stops at {_at(capped + 6 * H):%d %b %H:%MZ}")


def test_no_cap_note_when_the_shifted_model_reaches_the_end():
    # 60 h route, +6 h: the last loaded frame is 56 h on, read at route hour 62. It covers the
    # route; the old note said it stopped at hour 56.
    src = _Src(_at(T0 - 12 * H))
    m = _meta(src, {"gfs": {"shift_h": 6}}, t1=T0 + 60 * H, tries=0)
    assert "cap_note" not in m and WF.coverage_notes([m]) == []


def test_the_cap_note_allows_for_the_fade():
    src = _Src(_at(T0 - 12 * H))
    t1 = T0 + 70 * H
    _f, capped = WF._pick_fhrs(src, src.newest, T0 - 6 * H, t1)
    # back to raw within an hour of the start: by the cap the model is read at route time
    m = _meta(src, {"gfs": {"shift_h": 6, "fade_min": 60}}, t1=t1, tries=0)
    assert m["capped_until"] == capped


@pytest.mark.parametrize("corr", [
    {"shift_h": 6}, {"shift_h": -6}, {"shift_h": 6, "fade_min": 120},
    {"shift_h": -3, "fade_min": 600}, {"shift_h": 12, "fade_min": 60, "fade_from": T0 + 5 * H},
])
def test_route_epoch_undoes_sample_epoch(corr):
    c = C.normalize({"gfs": corr})["gfs"]
    for k in range(-10, 40):
        m = T0 + k * H + 600
        t = C.route_epoch(c, m, T0)
        assert abs(C.sample_epoch(c, t, T0) - m) < 1.0
        assert C.sample_epoch(c, t - 60, T0) < m              # the first time, not a later one


def test_route_epoch_is_the_last_crossing_when_a_fast_fade_runs_model_time_backward():
    # −6 h fading over 1 h: model time jumps back 5 h during the fade. Forecast start+3 h is read
    # at start−3 h, then not again until route start+3 h: that is when it stays read for good.
    c = C.normalize({"gfs": {"shift_h": -6, "fade_min": 60}})["gfs"]
    m = T0 + 3 * H
    t = C.route_epoch(c, m, T0)
    assert abs(t - (T0 + 3 * H)) < 1.0
    assert all(C.sample_epoch(c, t + k * 300, T0) >= m - 1.0 for k in range(0, 200))


def test_the_cap_note_uses_the_last_crossing(monkeypatch):
    monkeypatch.setattr(WF, "MAX_FRAMES_PER_MEMBER", 5)
    src = _Src(_at(T0 - 12 * H))
    corr = {"gfs": {"shift_h": -6, "fade_min": 60}}
    m = _meta(src, corr, t1=T0 + 30 * H, tries=0)
    _f, capped = WF._pick_fhrs(src, src.newest, T0, T0 + 36 * H)
    assert capped == T0 + 3 * H                         # the 5 frames run out at forecast +3 h
    assert m["capped_until"] == T0 + 3 * H              # not start−3 h, its first crossing
    assert m["cap_note"].endswith(f"stops at {_at(T0 + 3 * H):%d %b %H:%MZ}")


def test_an_older_run_with_no_files_falls_back_to_the_newest(monkeypatch):
    # the older run covers the shift on paper, but its files aren't there: the newest run's
    # forecast must not vanish from the route; it is used, and the gap is said
    _frames_load(monkeypatch)

    class _OnlyNewest(_Src):
        def fetch(self, cycle, *a, **k):
            return "frame.grib2" if cycle == self.newest else None

    m = _meta(_OnlyNewest(NEWEST), {"gfs": {"shift_h": 24}})
    assert m["cycle"] == f"{NEWEST:%Y-%m-%d %HZ}" and m["frames"] > 0
    assert m["shift_note"].startswith("GFS: no forecast run covers the 24 h shift")


def test_a_shift_that_leaves_no_wind_on_the_whole_route_says_so():
    m = _meta(_Src(NEWEST, horizon=30), {"gfs": {"shift_h": 24}}, t1=T0 + 6 * H)
    assert m["shift_note"] == "GFS: no forecast run covers the 24 h shift, so no wind on this route"


def test_a_partly_loaded_older_run_beats_a_newest_run_with_nothing(monkeypatch):
    # an online Orin run: the older run spends the download budget on a few frames (under half),
    # then the newest has nothing cached. The few frames are kept, not thrown away.
    _frames_load(monkeypatch)
    older = _at(T0 - 26 * H)

    class _FewOlder(_Src):
        def fetch(self, cycle, fhr, *a, **k):
            return "frame.grib2" if cycle == older and fhr < 10 else None

    m = _meta(_FewOlder(NEWEST), {"gfs": {"shift_h": 24}})
    assert m["cycle"] == f"{older:%Y-%m-%d %HZ}" and m["frames"] == 10

"""#453: follow-ups to the shifted-window work (#401/#451).

  * a − shift that fades faster than its size, with the frame cap inside the fade: model time
    passes the cap at the route start, drops back under it, then passes it again. The cap note
    says the first loss and the return, not only the final stop;
  * the loader fetches over the model times the route reads (fade applied), not the full shift:
    a +24 h shift that has faded out no longer spends the frame cap on the day before the route.
    The Orin's re-route runs this same loader, so it gets the same window.

No network: the sources find no files; only the frames asked for and the notes are checked.
"""
import datetime as dt

import pytest

from app.wind import corrections as C
from app.wind import windfield as WF

T0 = 1_800_000_000.0
H = 3600.0
BBOX = (45.0, 43.0, -83.5, -80.5)


def _at(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc)


class _Src:
    """Hourly frames from one run; records the frames asked for; fetch finds nothing."""
    kind, priority, fhr_step, name = "deterministic", 1.0, 1, "gfs"

    def __init__(self, newest, horizon=384):
        self.newest, self.horizon, self.asked = newest, horizon, []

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

    def fetch(self, cycle, fhr, member, bbox):
        self.asked.append(self.valid_time(cycle, fhr))
        return None


def _meta(src, corr, t1):
    return WF.build_windfield(BBOX, T0, t1, models=[src], corrections=corr,
                              fallback_tries=0).meta[0]


def test_gaps_past_finds_both_stretches_of_a_fast_negative_fade():
    # −6 h over 1 h: model time is start+6 h at the start, start+1 h an hour in, then route time.
    # Past forecast start+3 h: from the start to 0.6 h in, and again from 3 h in for good.
    c = C.normalize({"gfs": {"shift_h": -6, "fade_min": 60}})["gfs"]
    g = C.gaps_past(c, T0 + 3 * H, T0, T0 + 30 * H)
    assert len(g) == 2
    assert g[0][0] == T0 and abs(g[0][1] - (T0 + 0.6 * H)) < 1.0
    assert abs(g[1][0] - (T0 + 3 * H)) < 1.0 and g[1][1] is None
    assert C.gaps_past(None, T0 + 3 * H, T0, T0 + 30 * H) == [(T0 + 3 * H, None)]
    assert C.gaps_past(c, T0 + 40 * H, T0, T0 + 30 * H) == []


def test_the_cap_note_says_the_early_gap_and_the_return(monkeypatch):
    monkeypatch.setattr(WF, "MAX_FRAMES_PER_MEMBER", 5)
    src = _Src(_at(T0 - 12 * H))
    corr = {"gfs": {"shift_h": -6, "fade_min": 60}}
    m = _meta(src, corr, T0 + 30 * H)
    cap = max(src.asked)                                 # the last frame the cap left
    c = C.normalize(corr)["gfs"]
    (a0, b0), (a1, b1) = C.gaps_past(c, cap, T0, T0 + 30 * H)
    assert a0 == T0 and b1 is None
    assert m["capped_until"] == T0                       # the first loss, not the final stop
    assert m["cap_note"] == (f"GFS: only 5 forecast hours loaded, so no wind "
                             f"{_at(a0):%d %b %H:%MZ} to {_at(b0):%d %b %H:%MZ}, "
                             f"then it stops at {_at(a1):%d %b %H:%MZ}")


def test_a_shift_faded_out_spends_the_frame_cap_on_the_route():
    # +24 h faded out an hour before the start, 70 h route: the route reads only its own times.
    # The old window loaded from 24 h before the start and the cap cut the route's end off.
    src = _Src(_at(T0 - 30 * H))
    corr = {"gfs": {"shift_h": 24, "fade_min": 60, "fade_from": T0 - 2 * H}}
    m = _meta(src, corr, T0 + 62 * H)
    assert min(src.asked) >= T0 - H                      # nothing from the day before
    assert max(src.asked) >= T0 + 62 * H                 # the route's end is loaded
    assert "cap_note" not in m


@pytest.mark.parametrize("corr", [None, {"shift_h": 6}, {"shift_h": -6},
                                  {"shift_h": 6, "fade_min": 120}])
def test_the_loaded_frames_bracket_what_the_route_reads(corr):
    src = _Src(_at(T0 - 12 * H))
    _meta(src, {"gfs": corr} if corr else None, T0 + 24 * H)
    c = C.normalize({"gfs": corr})["gfs"] if corr else None
    lo, hi = C.sampled_window(c, T0, T0 + 24 * H)
    assert min(src.asked) <= lo and max(src.asked) >= hi

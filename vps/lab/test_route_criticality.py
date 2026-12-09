"""#379: reverse isochrones and route criticality (the time-loss band on the Gameplan map).

Made-up wind (no network, no shoreline data), sr33's polar via polar_fixture:
  1) uniform wind, beat and run: the band mirrors exactly about the rhumb line, the rhumb is in
     it, and water well outside the laylines is not;
  2) land across one side of the beat: no band on the land, the open side keeps its band;
  2b) a building, rotating, uneven wind: the reverse run (from the forward ETA) gets back to the
     start when the forward run left it, i.e. both price a step on the wind where it leaves;
  2c) tacks cost time: inside the laylines the band is one tack worse than on them;
  3) optimize_course: off by default (no key, nothing computed); on, every routed leg gets a grid;
  4) #399: waiting for wind that fills in, the latest reverse departure, a narrow window far
     back, and a becalmed boat drifting with the current (both runs).
"""
import math
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ.setdefault("INGESTED_DIR", _tmp)
os.environ.pop("ANTHROPIC_API_KEY", None)

from app import criticality as CRIT  # noqa: E402
from app import optimizer as OPT  # noqa: E402
from app import polars as POL  # noqa: E402
from app.geo import obstacles as OB  # noqa: E402
import polar_fixture  # noqa: E402

polar_fixture.install()
P = POL.polars_stw(polar_fixture.sr33())
T0 = 1_780_000_000.0
S = (44.0, -82.0)
M = (44.25, -82.0)          # 15 nm due north


class WF:
    loaded = True

    def __init__(self, tws=12.0, twd=0.0):
        self.tws, self.twd = tws, twd

    def wind_at(self, lat, lon, t):
        return (self.tws, self.twd)

    def detail_at(self, lat, lon, t):
        return {"tws": self.tws, "twd": self.twd, "confidence": 1.0}

    def status(self):
        return {"models": []}


def at(b, i, j):
    return b["loss_min"][j * b["nx"] + i]


def band(twd, obstacles=None):
    b = CRIT.leg_band(WF(12.0, twd), P, *S, T0, *M, T0 + 4 * 3600, obstacles=obstacles)
    assert b is not None
    return b


@pytest.mark.parametrize("twd,what", [(0.0, "beat"), (180.0, "run")])
def test_uniform_band_mirrors_about_the_rhumb(twd, what):
    b = band(twd)
    nx, ny = b["nx"], b["ny"]
    mid = nx // 2
    assert abs(b["lon0"] + mid * b["dlon"] - S[1]) < 1e-6, "the rhumb is the middle column"
    for j in range(ny):
        for i in range(nx):
            a, c = at(b, i, j), at(b, nx - 1 - i, j)
            assert (a is None) == (c is None), (what, i, j, a, c)
            if a is not None:
                assert abs(a - c) < 0.05, (what, i, j, a, c)
    # the rhumb (start to mark) is inside the 5-min band
    j_s = round((S[0] - b["lat0"]) / b["dlat"])
    j_m = round((M[0] - b["lat0"]) / b["dlat"])
    rhumb = [at(b, mid, j) for j in range(j_s, j_m + 1)]
    assert all(v is not None and v <= 5 for v in rhumb), rhumb
    assert min(v for v in b["loss_min"] if v is not None) == 0.0
    # the 5-min band is the layline box: at the leg's midpoint it reaches about half the leg's
    # length off to each side (beat/run angles of ~40-50 deg off the wind), not to the grid's edge
    j_mid = (j_s + j_m) // 2
    inside = [i for i in range(nx) if at(b, i, j_mid) is not None and at(b, i, j_mid) <= 5]
    half_nm = (max(inside) - mid) * b["cell_nm"]
    assert 0.4 * 7.5 <= half_nm <= 1.3 * 7.5, half_nm
    assert at(b, 0, j_mid) is None or at(b, 0, j_mid) > 5
    assert 0 < b["width_nm"]["5"] <= b["width_nm"]["10"] <= b["width_nm"]["20"]


def _land_field(n, s, w, e):
    """An obstacle field over a wide box, open water except one blocked rectangle."""
    f = OB.ObstacleField((44.8, 43.5, -82.8, -81.2))
    f.active = True
    f.land = "ok"
    for iy in range(f.ny):
        for ix in range(f.nx):
            lat = f.s + (iy + 0.5) * f.res
            lon = f.w + (ix + 0.5) * f.res
            if s <= lat <= n and w <= lon <= e:
                f.mask[iy * f.nx + ix] = 1
    return f


def test_land_on_one_side_shows_no_band_there():
    land = (44.20, 44.05, -82.12, -82.03)             # west of the rhumb, inside the laylines
    obs = _land_field(*land)
    b = band(0.0, obstacles=obs)
    open_b = band(0.0)
    nx = b["nx"]
    on_land = mirrored_open = 0
    for j in range(b["ny"]):
        for i in range(nx):
            lat, lon = b["lat0"] + j * b["dlat"], b["lon0"] + i * b["dlon"]
            if obs.blocked(lat, lon):
                assert at(b, i, j) is None, ("band on land", lat, lon, at(b, i, j))
                if at(open_b, i, j) is not None:
                    on_land += 1
                    # the same water on the open (east) side still has its band
                    if at(b, nx - 1 - i, j) is not None:
                        mirrored_open += 1
    assert on_land > 10, "the land really covers part of the open-water band"
    assert mirrored_open == on_land
    # a corridor blocked by land: the band is no longer symmetric
    assert any((at(b, i, j) is None) != (at(b, nx - 1 - i, j) is None)
               for j in range(b["ny"]) for i in range(nx))


class Shifty:
    """6 kn building 3 kn an hour, veering 20 deg an hour, and 30 deg more per degree east."""
    loaded = True

    def wind_at(self, lat, lon, t):
        h = (t - T0) / 3600.0
        return (6.0 + 3.0 * h, (20.0 * h + 30.0 * (lon - S[1])) % 360)


def test_reverse_run_sails_the_forward_physics_on_a_changing_wind():
    first = CRIT.leg_band(Shifty(), P, *S, T0, *M, T0 + 3 * 3600, tack_s=30)
    fwd = first["grid_minutes"]
    b = CRIT.leg_band(Shifty(), P, *S, T0, *M, T0 + fwd * 60, tack_s=30)
    # pricing each reverse step on the wind at its END (the old way) came back ~9 min short here
    assert abs(b["reverse_minutes"] - fwd) <= 0.5, (b["reverse_minutes"], fwd)
    assert min(v for v in b["loss_min"] if v is not None) == 0.0


class Step:
    """18 kn from the north, dying at T0+1 h to 5 kn from the north-west. A step that straddles
    the drop flip-flops a plain fixed-point solve (leave late: light air, so leave early: fresh
    breeze, so leave late...) and four passes stopped on a departure that arrives too late."""
    loaded = True

    def wind_at(self, lat, lon, t):
        return (18.0, 0.0) if t < T0 + 3600 else (5.0, 315.0)


def test_reverse_departures_are_checked_on_a_step_change():
    """Every latest departure the reverse run keeps must be sailable: leaving that node then,
    priced like the forward run, some step reaches a kept state of the next node in time."""
    g = CRIT._Grid(*S, *M)
    at_, speed = CRIT._physics(Step(), P, None, None, 1.0, None, None)
    env = CRIT._cached(g, at_)
    edges = CRIT._edges(g, None)
    dst = g.snap(*M)
    eta = T0 + 2.0 * 3600
    bw = CRIT._reverse(edges, env, speed, dst, eta, eta - 6 * 3600, 30.0)
    assert len(bw) > 500
    for (v, side), tv in bw.items():
        if v == dst:
            continue
        e = env(v, tv)
        ok_ = False
        for u, nm, brg in edges[v]:
            got = speed(e, brg) if e else None
            if got is None:
                continue
            sp, hdg = got
            sd = CRIT._side(e, hdg)
            if (sd or side) != side:
                continue
            arr = tv + nm / sp * 3600.0
            for s2 in (-1, 0, 1):
                tu = bw.get((u, s2))
                if tu is not None and arr + (30.0 if s2 and sd and sd != s2 else 0.0) <= tu + 1.0:
                    ok_ = True
                    break
            if ok_:
                break
        assert ok_, (v, side, tv)


def test_back_search_tries_the_window_end():
    """The only departure that makes it is right at the start of the search window (`floor`),
    past where the doubling steps land: it must still be found, not dropped."""
    F, t = T0, T0 + 2000.0

    def env(v, x):            # wind only for the first 100 s of the window
        return (6.0, 0.0, 0.0, 0.0, 0.0) if F <= x <= F + 100 else None

    got = CRIT._latest_departure(env, lambda e, trk: (6.0, trk), (0, 0), 90.0, 1.0, t, 0, 30.0, F)
    assert got is not None, "the window's end was never tried"
    assert F <= got[0] <= F + 100


def test_back_search_finds_a_narrow_window():
    """Only a departure 800-900 s before `t` makes it: doubling probes (t-180, t-540, t-1260)
    stepped right over it. Probing a minute at a time finds it, then bisects to its latest end."""
    t = T0 + 5000.0

    def env(v, x):
        return (6.0, 0.0, 0.0, 0.0, 0.0) if t - 900 <= x <= t - 800 else None

    got = CRIT._latest_departure(env, lambda e, trk: (6.0, trk), (0, 0), 90.0, 1.0, t, 0, 30.0,
                                 T0)
    assert got is not None, "the narrow window was skipped"
    assert t - 860 <= got[0] <= t - 800, got[0] - t


class Calm:
    """A flat calm (0.1 kn) for the first 2 h, then 10 kn from the north."""
    loaded = True

    def wind_at(self, lat, lon, t):
        return (0.1, 0.0) if t < T0 + 7200 else (10.0, 0.0)


def test_forward_run_waits_out_a_calm():
    """As the router (#326): a becalmed boat waits for the breeze instead of the grid giving up."""
    b = CRIT.leg_band(Calm(), P, *S, T0, *M, T0 + 6 * 3600, tack_s=30)
    assert b is not None, "the grid gave up in the calm"
    assert b["grid_minutes"] > 120, "the wait is on the clock"
    assert min(v for v in b["loss_min"] if v is not None) == 0.0


class Cross:
    """A 2 kn current setting west, everywhere."""
    loaded = True

    def current_at(self, lat, lon, t):
        return 270.0, 2.0


def test_cross_current_reads_the_polar_at_the_crab_heading():
    """As the router's closing board: the heading through the water that holds the track
    (`optimizer._crab_onto`), the polar read at that heading, the ground speed along the track."""
    import math
    _at, speed = CRIT._physics(WF(12.0, 90.0), P, Cross(), None, 1.0, None, None)
    e = _at(*S, T0)
    gs, hdg = speed(e, 0.0)                   # due north, wind from the east, current to the west
    crab = OPT._wrap180(hdg - 0.0)
    assert 5.0 < crab < 30.0, "crabs up-current (to the east)"
    tws, twd = e[0], e[1]                     # the wind over the water
    sp = OPT._polar_speed(P, tws, abs(OPT._wrap180(hdg - twd)))
    assert abs(math.sin(math.radians(crab)) * sp - 2.0) < 0.05, "the crab cancels the set"
    assert abs(gs - sp * math.cos(math.radians(crab))) < 1e-6
    # the old shortcut (polar at the track) would have given a different speed here
    sp_track = OPT._polar_speed(P, tws, abs(OPT._wrap180(0.0 - twd)))
    assert abs(math.sqrt(sp_track ** 2 - 4.0) - gs) > 0.01


def test_fast_changing_wind_is_flagged_rough():
    steady = CRIT.leg_band(WF(12.0, 0.0), P, *S, T0, *M, T0 + 3 * 3600)
    assert steady["rough"] is False and steady["wind_change"] == {"dir_deg": 0, "kn": 0.0}
    b = CRIT.leg_band(Shifty(), P, *S, T0, *M, T0 + 3 * 3600)
    assert b["rough"] is True and b["wind_change"]["dir_deg"] >= 25


def test_tacks_cost_time_inside_the_laylines():
    free = CRIT.leg_band(WF(12.0, 0.0), P, *S, T0, *M, T0 + 4 * 3600, tack_s=0)
    tk = CRIT.leg_band(WF(12.0, 0.0), P, *S, T0, *M, T0 + 4 * 3600, tack_s=120)
    mid = tk["nx"] // 2
    j_mid = round(((S[0] + M[0]) / 2 - tk["lat0"]) / tk["dlat"])
    assert at(free, mid, j_mid) == 0.0, "no tack cost: the whole layline box is as good"
    # mid-rhumb needs a tack to get there and another to leave: one more than the best route
    assert 1.5 <= at(tk, mid, j_mid) <= 2.5, at(tk, mid, j_mid)
    # on the layline (where the one-tack route sails) nothing is lost
    row = [at(tk, i, j_mid) for i in range(tk["nx"])]
    assert min(v for v in row[:mid] if v is not None) == 0.0
    assert tk["tack_s"] == 120


def test_tack_cost_defaults_to_the_boats():
    with OPT.boat_tack_cost(75):
        b = CRIT.leg_band(WF(12.0, 0.0), P, *S, T0, *M, T0 + 4 * 3600)
    assert b["tack_s"] == 75


COURSE = {"race_id": "crit", "name": "Crit", "zones": [], "courses": [{
    "id": "c", "start": {"lat": S[0], "lon": S[1]},
    "marks": [{"name": "Top", "type": "buoy", "lat": M[0], "lon": M[1], "rounding": "none"}],
    "finish": {"points": [{"lat": 44.25, "lon": -81.8}]}}]}


def test_optimize_course_opt_in():
    off = OPT.optimize_course(COURSE, "c", T0, WF(12.0, 0.0), avoid=False, emit_exploration=False)
    assert off["available"] and off["complete"]
    assert "criticality" not in off
    on = OPT.optimize_course(COURSE, "c", T0, WF(12.0, 0.0), avoid=False, emit_exploration=False,
                             criticality=True)
    assert on["finish_epoch"] == off["finish_epoch"], "the route itself doesn't change"
    crit = on["criticality"]
    assert crit["bands_min"] == [5, 10, 20]
    assert [lg["to"] for lg in crit["legs"]] == [lg["to"] for lg in on["legs"]]
    for lg in crit["legs"]:
        assert len(lg["loss_min"]) == lg["nx"] * lg["ny"]
        # the grid route is close to the router's: no tack cost makes it quicker, headings only
        # every ~18 deg (a beat sails 45 deg, not its best ~40) make it slower
        router = next(x for x in on["legs"] if x["to"] == lg["to"])["leg_minutes"]
        assert 0.8 * router <= lg["grid_minutes"] <= 1.2 * router, (lg["grid_minutes"], router)


ROUNDED = {"race_id": "crit-r", "name": "Crit rounded", "zones": [], "courses": [{
    "id": "c", "start": {"lat": S[0], "lon": S[1]},
    "marks": [{"name": "Top", "type": "buoy", "lat": M[0], "lon": M[1], "rounding": "port"}],
    "finish": {"points": [{"lat": 44.1, "lon": -82.25}]}}]}


def test_rounded_mark_band_ends_at_the_inbound_standoff():
    """The band covers the leg up to the mark approach: it ends at the standoff the router aims
    for on the way in, not at the exit standoff after the rounding (a straight grid step there
    could leave the mark on the wrong side)."""
    r = OPT.optimize_course(ROUNDED, "c", T0, WF(12.0, 0.0), avoid=False, emit_exploration=False,
                            criticality=True)
    assert r["available"] and r["complete"]
    lg = r["criticality"]["legs"][0]
    assert lg["to"] == "Top"
    rlat, rlon = OPT._rounding_offset(*S, *M, "port")
    assert (rlat, rlon) != M, "the standoff is off the mark itself"
    end = r["path"][r["leg_end_idx"][0]]               # the routed leg ends after the rounding
    assert OPT._hav_nm(end["lat"], end["lon"], rlat, rlon) > 0.02, "this course really rounds"
    # the band's grid is centred on the midpoint of the leg it covers
    clat = lg["lat0"] + (lg["ny"] // 2) * lg["dlat"]
    clon = lg["lon0"] + (lg["nx"] // 2) * lg["dlon"]
    assert abs(clat - (S[0] + rlat) / 2) < 1e-5 and abs(clon - (S[1] + rlon) / 2) < 1e-5, \
        (clat, clon, (S[0] + rlat) / 2, (S[1] + rlon) / 2)


# --- #399: time-dependent search gaps -------------------------------------------------------
# A made-up boat on a two-node graph: env = (boat speed, wind from, set, drift, hs); `speed`
# sails the track at env[0]. The wind is abeam (from the east) so every step is on one tack.

def _boat(e, trk):
    return (e[0], trk) if e[0] >= 0.3 else None


def test_forward_waits_when_the_wind_fills_in():
    """1 kn until T0+10 min, then 10 kn: leaving the node at the start crawls 2 nm in 2 h, but
    waiting for the breeze gets there in about 22 min. The old run kept only the first departure."""
    def env(v, x):
        return ((1.0 if x < T0 + 600 else 10.0), 90.0, 0.0, 0.0, 0.0)

    edges = {(0, 0): [((0, 1), 2.0, 0.0)], (0, 1): []}
    fw = CRIT._forward(edges, env, _boat, (0, 0), T0, T0 + 6 * 3600, 0.0)
    got = min(t for (n, _s), t in fw.items() if n == (0, 1))
    assert got <= T0 + 600 + 60 + 720 + 1, (got - T0) / 60


def test_reverse_takes_the_latest_departure_that_works():
    """Fast (10 kn) only for departures in [t-800, t-500], 1 kn otherwise, 1 nm to go. Leaving at
    t-3600 makes it (slowly), and so does leaving at t-500 (fast). The latest is t-500; the old
    fixed-point search settled on t-3600."""
    t = T0 + 20000.0

    def env(v, x):
        return ((10.0 if t - 800 <= x <= t - 500 else 1.0), 90.0, 0.0, 0.0, 0.0)

    got = CRIT._latest_departure(env, _boat, (0, 0), 0.0, 1.0, t, 0, 30.0, T0)
    assert got is not None
    assert t - 560 <= got[0] <= t - 500, (got[0] - t)


def test_back_search_finds_a_narrow_window_far_back():
    """Only a departure 2600-2700 s before `t` makes it. Past 20 min the old probes doubled
    (t-1320, t-1560, t-2040, t-3000...) and stepped over it."""
    t = T0 + 10000.0

    def env(v, x):
        return (6.0, 0.0, 0.0, 0.0, 0.0) if t - 2700 <= x <= t - 2600 else None

    got = CRIT._latest_departure(env, lambda e, trk: (6.0, trk), (0, 0), 90.0, 1.0, t, 0, 30.0,
                                 T0)
    assert got is not None, "the narrow window was skipped"
    assert t - 2660 <= got[0] <= t - 2600, got[0] - t


class SlackTide:
    """A flat calm for 2 h (the wind moves with the water, so none over it), then 10 kn from the
    north; the current sets east at 0.5 kn throughout."""
    loaded = True

    def wind_at(self, lat, lon, t):
        return (0.5, 270.0) if t < T0 + 7200 else (10.0, 0.0)

    def current_at(self, lat, lon, t):
        return 90.0, 0.5


def _drift_setup():
    g = CRIT._Grid(*S, *M)
    tide = SlackTide()
    at_, speed = CRIT._physics(tide, P, tide, None, 1.0, None, None)
    env = CRIT._cached(g, at_)
    edges = CRIT._edges(g, None)
    wait_s = 1350.0                                   # the router's step on this 15 nm leg
    return g, env, speed, edges, wait_s, CRIT._Drift(g, None, env, speed, edges, wait_s)


def test_becalmed_boat_drifts_with_the_current():
    """As the router's `hold`: waiting out the calm, the boat drifts east with the stream (6 steps
    of 1350 s at 0.5 kn = 1.1 nm, about 2 cells) and sails from there when the breeze comes.
    The old grid stayed on its node."""
    g, env, speed, edges, wait_s, drift = _drift_setup()
    src = g.snap(*S)
    there = (src[0] + 2, src[1])
    fw = CRIT._forward(edges, env, speed, src, T0, T0 + 12 * 3600, 30.0, wait_s, drift=drift)
    got = min(t for (n, _s), t in fw.items() if n == there)
    assert got <= T0 + 6 * wait_s + 1, (got - T0) / 60
    still = CRIT._forward(edges, env, speed, src, T0, T0 + 12 * 3600, 30.0, wait_s)
    assert min(t for (n, _s), t in still.items() if n == there) > got + 60
    # the reverse run traces the same drift back: with the mark due inside the calm, only a boat
    # drifting down onto it from upstream (west) gets there
    eta = T0 + 5400.0
    bw = CRIT._reverse(edges, env, speed, there, eta, eta - 6 * 3600, 30.0, drift=drift)
    up = [(n, t) for (n, _s), t in bw.items() if n[1] == there[1] and n[0] < there[0]]
    assert up and all(t < eta for _n, t in up), up
    assert set(CRIT._reverse(edges, env, speed, there, eta, eta - 6 * 3600, 30.0)) == {(there, 0)}


def test_drift_over_the_mark_counts_even_if_it_then_hits_land():
    """Drifting east in the calm, the boat passes over the next node (the mark here) and then
    runs onto land. Its pass over the mark is a real arrival: queued, and the band keeps it."""
    g, env, speed, _edges0, wait_s, _d = _drift_setup()
    src = g.snap(*S)
    mark = (src[0] + 1, src[1])
    lon0 = g.ll(*src)[1]
    land = _land_field(S[0] + 0.05, S[0] - 0.05, lon0 + 1.4 * g.dlon_deg, lon0 + 3.0 * g.dlon_deg)
    edges = CRIT._edges(g, land)
    assert mark in edges, "the mark is on open water"
    drift = CRIT._Drift(g, land, env, speed, edges, wait_s)
    end, passed = drift.forward(src, T0, T0 + 12 * 3600)
    assert end is None, "the drift ends on the land"
    assert [n for n, _t in passed] == [mark]
    fw = CRIT._forward(edges, env, speed, src, T0, T0 + 12 * 3600, 30.0, wait_s, drift=drift)
    assert fw.get((mark, 0)) == T0 + 2 * wait_s, fw.get((mark, 0))


class _Surge:
    """No current until T0+60 s, then 26 kn setting north (a made-up surge, to test the bound).
    It can't say how strong it gets (no `max_drift_kn`)."""
    loaded = True

    def current_at(self, lat, lon, t):
        return (0.0, 26.0) if t >= T0 + 60 else (0.0, 0.0)


class _SurgeKnown(_Surge):
    def max_drift_kn(self):
        return 26.0


def test_speed_bound_is_proven_over_the_whole_field():
    """13 kn now, 39 kn from T0+60 s (the surge): waiting a few seconds for it wins a 2 nm step.
    A bound from the currents seen so far (none yet, so the boat's top speed) stopped retrying
    before the surge came; the field's own maximum, or no pruning, finds it."""
    def env(v, x):
        return ((39.0 if x >= T0 + 60 else 13.0), 90.0, 0.0, 0.0, 0.0)

    edges = {(0, 0): [((0, 1), 2.0, 0.0)], (0, 1): []}

    def arrive(vmax):
        fw = CRIT._forward(edges, env, _boat, (0, 0), T0, T0 + 3600, 0.0, vmax=vmax)
        return min(t for (n, _s), t in fw.items() if n == (0, 1))

    top = CRIT._polar_top(P)
    slow = arrive(lambda: top)                        # the old bound: nothing seen yet
    assert slow > T0 + 9 * 60, "the old bound gives up before the surge"
    for cur in (_Surge(), _SurgeKnown()):
        vb = CRIT._speed_bound(P, 1.0, cur)
        assert vb is None or vb >= top + 26.0
        assert arrive((lambda: vb) if vb else None) <= T0 + 120 + 185, cur
    assert CRIT._speed_bound(P, 1.0, _Surge()) is None, "no bound known: no pruning"
    assert CRIT._speed_bound(P, 1.0, None) == top


def test_current_fields_bound_their_strongest_drift():
    from app import current as CUR
    assert CUR.ZeroCurrent().max_drift_kn() == 0.0
    assert CUR.ConstantCurrent(90, 1.5).max_drift_kn() == 1.5
    u = [[0.3, CUR.FILL - 1], [0.0, -0.4]]
    v = [[0.4, 0.0], [0.0, 0.3]]
    f = CUR.GLOFSCurrent([0.0, 1.0], [0.0, 1.0], [(0, u, v), (3600, v, u)], {})
    assert abs(f.max_drift_kn() - 0.5 * 1.94384) < 1e-9          # land cells left out
    assert all(f.current_at(la / 10, lo / 10, t)[1] <= f.max_drift_kn() + 1e-9
               for la in range(11) for lo in range(11) for t in (0, 1800, 3600))


def test_retry_prices_the_departure_after_a_tack():
    """A -> B on one tack, arriving at B at a bucket start b; B -> C is on the other tack, so it
    leaves after a 120 s tack. B's wind is the same at b and b+60 but much better from b+180:
    the retry at b+60 leaves (after the tack) at b+180. A retry that compared only the wind at
    B's own time skipped it and left at b+300."""
    b = math.floor(T0 / 60) * 60 + 600

    def env(v, x):
        if v == (0, 0):
            return (60.0, 90.0, 0.0, 0.0, 0.0)            # the step north on tack -1
        return ((40.0 if x >= b + 180 else 4.0), 270.0, 0.0, 0.0, 0.0)   # tack +1 from B

    edges = {(0, 0): [((0, 1), 1.0, 0.0)], (0, 1): [((0, 2), 2.0, 0.0)], (0, 2): []}
    fw = CRIT._forward(edges, env, _boat, (0, 0), b - 60, b + 4 * 3600, 120.0)
    assert fw[((0, 1), -1)] == b
    got = min(t for (n, _s), t in fw.items() if n == (0, 2))
    assert got <= b + 60 + 120 + 180 + 1, (got - b)


def test_reverse_keeps_an_earlier_departure_on_the_other_tack():
    """v -> u -> mark, the boat leaving u on tack -1. Late, the wind at v puts the step on +1
    (a tack at u, 300 s); earlier it is on -1 (no tack). The latest departure is on +1, but the
    earlier one on -1 is still worth keeping: it saves the tack."""
    eta = T0 + 20000.0

    def env(v, x):
        if v == (0, 0):
            return (6.0, (270.0 if x >= eta - 600 - 960 else 90.0), 0.0, 0.0, 0.0)
        return (6.0, 90.0, 0.0, 0.0, 0.0)

    edges = {(0, 0): [((0, 1), 1.0, 0.0)], (0, 1): [((0, 0), 1.0, 180.0), ((0, 2), 1.0, 0.0)],
             (0, 2): [((0, 1), 1.0, 180.0)]}
    bw = CRIT._reverse(edges, env, lambda e, trk: (6.0, trk), (0, 2), eta, eta - 6 * 3600, 300.0)
    tu = bw[((0, 1), -1)]
    assert abs(tu - (eta - 600)) < 1.0
    assert abs(bw[((0, 0), 1)] - (tu - 900)) < 1.0        # the latest, with a tack at u
    assert ((0, 0), -1) in bw, "the earlier departure that saves the tack was dropped"
    assert bw[((0, 0), -1)] > tu - 900 - 300


class StrongTide(SlackTide):
    """As SlackTide, but the water and the calm air both move east at 3 kn: one drift step
    (1350 s) carries the boat about 1.6 cells, across the next cell."""

    def wind_at(self, lat, lon, t):
        return (3.0, 270.0) if t < T0 + 7200 else (10.0, 0.0)

    def current_at(self, lat, lon, t):
        return 90.0, 3.0


def test_strong_drift_passes_every_cell_it_crosses():
    g = CRIT._Grid(*S, *M)
    tide = StrongTide()
    at_, speed = CRIT._physics(tide, P, tide, None, 1.0, None, None)
    env = CRIT._cached(g, at_)
    edges = CRIT._edges(g, None)
    drift = CRIT._Drift(g, None, env, speed, edges, 1350.0)
    src = g.snap(*S)
    mark = (src[0] + 1, src[1])
    fw = CRIT._forward(edges, env, speed, src, T0, T0 + 12 * 3600, 30.0, 1350.0, drift=drift)
    got = fw.get((mark, 0))
    assert got is not None and got < T0 + 1350, "drifted across the mark's cell without reaching it"


# --- #455: calm-drift edge cases --------------------------------------------------------------

class _BriefSet:
    """Calm (no wind over the water) for 2 h, then 10 kn from the east. For the first minute only
    the water (and the air with it) sets south, away from the mark, at 3 kn; then it stops."""
    loaded = True

    def wind_at(self, lat, lon, t):
        if t < T0 + 60:
            return (3.0, 0.0)
        return (0.0, 0.0) if t < T0 + 7200 else (10.0, 90.0)

    def current_at(self, lat, lon, t):
        return (180.0, 3.0) if t < T0 + 60 else (0.0, 0.0)


def test_becalmed_boat_can_wait_for_a_better_current():
    """The set stops a minute after the start. Drifting at once carries the boat 1.6 cells south
    (a 1350 s step); waiting a minute keeps it at the start, and it sails north when the breeze
    comes. The old run only drifted."""
    g = CRIT._Grid(*S, *M)
    tide = _BriefSet()
    at_, speed = CRIT._physics(tide, P, tide, None, 1.0, None, None)
    env = CRIT._cached(g, at_)
    edges = CRIT._edges(g, None)
    drift = CRIT._Drift(g, None, env, speed, edges, 1350.0)
    src = g.snap(*S)
    north = (src[0], src[1] + 1)
    fw = CRIT._forward(edges, env, speed, src, T0, T0 + 12 * 3600, 30.0, 1350.0, drift=drift)
    got = min(t for (n, _s), t in fw.items() if n == north)
    one_cell = g.cell / 5.0 * 3600.0                   # well under a reach at 10 kn
    assert got <= T0 + 7200 + one_cell, (got - T0 - 7200) / 60


def test_drift_step_past_the_mark_then_onto_land_keeps_the_mark():
    """One 1350 s step at 3 kn carries the boat 1.6 cells east: over the mark's cell, then onto
    land at 1.4 cells. The old drift dropped the whole step before recording the mark."""
    g = CRIT._Grid(*S, *M)
    tide = StrongTide()
    at_, speed = CRIT._physics(tide, P, tide, None, 1.0, None, None)
    env = CRIT._cached(g, at_)
    src = g.snap(*S)
    mark = (src[0] + 1, src[1])
    lon0 = g.ll(*src)[1]
    land = _land_field(S[0] + 0.05, S[0] - 0.05, lon0 + 1.4 * g.dlon_deg, lon0 + 3.0 * g.dlon_deg)
    edges = CRIT._edges(g, land)
    assert mark in edges, "the mark is on open water"
    drift = CRIT._Drift(g, land, env, speed, edges, 1350.0)
    end, passed = drift.forward(src, T0, T0 + 12 * 3600)
    assert end is None, "the drift ends on the land"
    assert [n for n, _t in passed] == [mark]
    fw = CRIT._forward(edges, env, speed, src, T0, T0 + 12 * 3600, 30.0, 1350.0, drift=drift)
    assert fw.get((mark, 0)) is not None and fw[(mark, 0)] < T0 + 1350


class _Stream:
    """Calm for 2 h. West of `edge` (a longitude) the water and the air with it set east at
    3 kn; from `edge` on there is no current."""
    loaded = True

    def __init__(self, edge):
        self.edge = edge

    def wind_at(self, lat, lon, t):
        if t >= T0 + 7200:
            return (10.0, 0.0)
        return (3.0, 270.0) if lon < self.edge else (0.0, 0.0)

    def current_at(self, lat, lon, t):
        return (90.0, 3.0) if lon < self.edge else (0.0, 0.0)


def test_reverse_drift_finds_an_upstream_cell_into_still_water():
    """The mark's cell has no current; two cells west the stream sets east 1.6 cells a step, so a
    boat becalmed there drifts onto the mark. Inverting from the mark (no current there) found
    nothing; searching upstream cells and drifting each forward finds it."""
    g = CRIT._Grid(*S, *M)
    src = g.snap(*S)
    dst = (src[0] + 3, src[1])
    edge = g.ll(*dst)[1] - 0.5 * g.dlon_deg
    tide = _Stream(edge)
    at_, speed = CRIT._physics(tide, P, tide, None, 1.0, None, None)
    env = CRIT._cached(g, at_)
    edges = CRIT._edges(g, None)
    drift = CRIT._Drift(g, None, env, speed, edges, 1350.0)
    up = (dst[0] - 2, dst[1])
    # forward: a boat becalmed two cells west drifts over the mark
    _end, passed = drift.forward(up, T0, T0 + 12 * 3600)
    assert dst in [n for n, _t in passed] or (_end and _end[0] == dst)
    eta = T0 + 5400.0
    back = dict(drift.backward(dst, eta, eta - 6 * 3600))
    assert back.get(up) == eta - 1350.0, back
    bw = CRIT._reverse(edges, env, speed, dst, eta, eta - 6 * 3600, 30.0, drift=drift)
    assert bw.get((up, 0)) == eta - 1350.0

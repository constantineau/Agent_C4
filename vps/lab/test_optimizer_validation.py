"""#407: optimizer validation, the CI-fast part. Does the router pick the right route, not just a
plausible ETA?

Every case grades the router (`route_leg` / `optimize_course`) against an answer worked out a
second, simpler way in optval_fixtures.py: plain geometry on the polar, or a small brute-force
simulator. Synthetic wind, made-up boats, open water, no network.

  known answers   steady wind: beat, run, reaches (time and tack count against the polar);
                  a persistent shift (the side it shifts to wins, by the textbook amount);
                  an oscillating shift (tack on the headers); a tidal gate (go, or wait);
                  an island, passed on the short side, both ways round; a steady current
                  (time against the one-tack answer over the ground, tack count in it)
  convergence     finer heading/time steps move the ETA by less than CONVERGE_TOL
  other boats     a keelboat, a heavy displacement cruiser, a multihull and a planing sportboat,
                  through the same cases (testdata/polars/)

A case that shows a real optimizer bug runs every other check as usual (the route completes, the
tack count, the router never beats the polar); only the one assertion the bug breaks becomes an
expected failure, via `_known_bug`. Once the bug is fixed that assertion passes and the test FAILS,
so the entry gets removed with the fix. Run with -s to see the numbers.
"""
import math

import pytest

from app import optimizer as O
from app.geo import obstacles as OB
import optval_fixtures as F

FINE = {k: O.RESOLUTIONS["fine"][k] for k in ("hstep", "dt_cap")}
AUTO = {k: O.RESOLUTIONS["auto"][k] for k in ("hstep", "dt_cap")}
FINER = {"hstep": 4, "dt_cap": 0.15}          # finer than any Lab setting: the convergence target

ETA_TOL = 0.04          # the router may be up to 4% slower than the textbook time...
ETA_FAST = 0.01         # ...and never more than 1% faster (it can't beat the polar)
CONVERGE_TOL = 0.025    # auto / fine / finer ETAs agree within 2.5%
LEG_NM = 6.0

# --- bugs this suite found, now fixed: #410 (hot downwind angles, oscillating shifts) and #411
# (fast reach between resolutions). A new one goes in as (reason, cap) through `_known_bug`.


def _known_bug(bug, value, tol, detail):
    """The one assertion a known bug breaks: `value <= tol`. `bug` is None (a plain assert) or
    (reason, cap): the bug lets `value` exceed `tol` up to `cap`, a little above what it measures
    today, and that is an expected failure (reached only after every other check passed). Past the
    cap it got worse: a hard fail. Within `tol`: the bug no longer shows, so the test fails until
    its entry is removed (a strict xfail)."""
    ok = value <= tol
    if bug is None:
        assert ok, detail
        return
    why, cap = bug
    if ok:
        pytest.fail(f"known bug no longer shows, remove its entry: {why} ({detail})")
    assert value <= cap, f"worse than the known bug allows ({value:.3f} > {cap}): {why} ({detail})"
    pytest.xfail(f"{why} ({detail})")


def _xy_path(leg):
    return [F.to_xy(p["lat"], p["lon"]) for p in leg["path"]]


def _err(eta_h, ref_h):
    return eta_h / ref_h - 1.0


def _leg(wf, P, brg, dist=LEG_NM, res=FINE, **kw):
    mlat, mlon = F.advance(F.LAT0, F.LON0, brg, dist)
    leg = O.route_leg(wf, P, F.LAT0, F.LON0, 0, mlat, mlon, **res, **kw)
    assert leg["reached"], f"short {leg.get('short_nm')} nm ({leg.get('stop')})"
    return leg


# --- known answers: steady wind -----------------------------------------------------------------
# the wind is from 000; the mark sits at `brg` from the start
LEGS = {"beat": 0.0, "tight": 60.0, "reach": 90.0, "broad": 135.0, "run": 180.0}
# known bugs as {(boat, tws, kind): (reason, cap)}; none today (#410 and #411 fixed)
STEADY_XFAIL = {}


def _steady_cases():
    for boat in F.BOATS:
        for tws in (6, 10, 14, 20):
            for kind in LEGS:
                yield pytest.param(boat, tws, kind, id=f"{boat}-{tws}kn-{kind}")


@pytest.mark.parametrize("boat,tws,kind", list(_steady_cases()))
def test_steady_wind_time_and_tacks_match_the_polar(boat, tws, kind):
    P = F.polar(boat)
    brg = LEGS[kind]
    ref_h, ref_tacks, ha, hb = F.two_board_time_h(P, tws, 0.0, LEG_NM, brg, O.tack_cost_s())
    leg = _leg(F.steady(tws, 0.0), P, brg)
    eta = leg["eta"] / 3600.0
    print(f"{boat} {tws} kn {kind}: {eta:.3f} h vs {ref_h:.3f} h ({100 * _err(eta, ref_h):+.1f}%),"
          f" tacks {leg['tacks']} vs {ref_tacks}")
    assert _err(eta, ref_h) >= -ETA_FAST, (eta, ref_h, ha, hb)
    if kind in ("beat", "run"):
        # dead up/downwind: one tack/gybe is the answer; a second one only to tidy the layline
        assert 1 <= leg["tacks"] <= 2, leg["tacks"]
    else:
        assert leg["tacks"] <= 1, leg["tacks"]
    _known_bug(STEADY_XFAIL.get((boat, tws, kind)), _err(eta, ref_h), ETA_TOL,
               f"{eta:.3f} h vs {ref_h:.3f} h")


def _seg_dist(p, a, b):
    """Distance (nm) from point p to the segment a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    u = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(a[0] + u * dx - p[0], a[1] + u * dy - p[1])


def _run_twa(leg, twd=0.0):
    """Mean true wind angle of the path's boards (by distance), ignoring the closing board."""
    xy = _xy_path(leg)
    tot = acc = 0.0
    for (x0, y0), (x1, y1) in zip(xy[:-2], xy[1:-1]):
        d = math.hypot(x1 - x0, y1 - y0)
        h = math.degrees(math.atan2(x1 - x0, y1 - y0))
        acc += abs(F.wrap180(h - twd)) * d
        tot += d
    return acc / tot


def test_planing_sportboat_heats_up_when_it_planes():
    # off the plane (10 kn) the best run is deep (~158 TWA); on it (14 kn) it jumps up to ~140.
    # The route has to follow the polar, not a fixed downwind angle: it sails hotter at 14 kn, and
    # at both speeds the angle it sails makes within 2% of the polar's best VMG.
    P = F.polar("planing_sportboat")
    got = {}
    for tws in (10, 14):
        want, best = F.vmg(P, tws, "run")
        got[tws] = twa = _run_twa(_leg(F.steady(tws, 0.0), P, 180.0, dist=12.0))
        made = -F.speed(P, tws, twa) * math.cos(math.radians(twa))
        print(f"sportboat {tws} kn run: sails {twa:.0f} TWA ({100 * made / best:.1f}% of best VMG),"
              f" polar VMG angle {want:.1f}")
        assert made >= 0.98 * best, (twa, want)
    assert F.vmg(P, 10, "run")[0] - F.vmg(P, 14, "run")[0] > 10      # the polar really jumps
    assert got[14] < got[10] - 10, got


# --- known answers: shifts ----------------------------------------------------------------------
@pytest.mark.parametrize("boat", F.BOATS)
@pytest.mark.parametrize("rate", [12.0, -12.0])
def test_persistent_shift_goes_to_the_side_it_shifts_to(boat, rate):
    # the wind swings steadily right (+) or left (-): sail toward the new wind first (right on
    # port tack when it shifts right), and gain what one well-timed tack gains
    P = F.polar(boat)
    tws = 10.0
    mark = F.advance(F.LAT0, F.LON0, 0.0, LEG_NM)
    fn = lambda t: (rate * t / 3600.0) % 360            # noqa: E731
    good = "port" if rate > 0 else "stbd"
    bad = "stbd" if rate > 0 else "port"
    ref_good = F.one_tack_shift_time_h(P, tws, fn, F.to_xy(*mark), O.tack_cost_s(), good)
    ref_bad = F.one_tack_shift_time_h(P, tws, fn, F.to_xy(*mark), O.tack_cost_s(), bad)
    leg = _leg(F.persistent(tws, 0.0, rate), P, 0.0)
    eta = leg["eta"] / 3600.0
    first = F.wrap180(leg["first_heading"])
    print(f"{boat} shift {rate:+.0f}/h: {eta:.3f} h, right side first {ref_good:.3f} h,"
          f" wrong side first {ref_bad:.3f} h, first heading {first:+.0f}")
    assert (first > 0) == (rate > 0), first
    assert -ETA_FAST <= _err(eta, ref_good) <= ETA_TOL
    # the textbook gain is real here (> 4%), and the router keeps most of it
    assert ref_bad - ref_good > 0.04 * ref_good
    assert eta < ref_bad - 0.5 * (ref_bad - ref_good)


OSC = [(10.0, 30.0), (15.0, 40.0)]          # (+- deg, period min)


@pytest.mark.parametrize("amp,period", OSC)
def test_oscillating_shift_tacks_more_than_a_persistent_one(amp, period):
    P = F.polar("keelboat")
    osc = _leg(F.oscillating(10.0, 0.0, amp, period), P, 0.0, dist=12.0)
    per = _leg(F.persistent(10.0, 0.0, 12.0), P, 0.0, dist=12.0)
    uni = _leg(F.steady(10.0, 0.0), P, 0.0, dist=12.0)
    print(f"osc +-{amp:.0f}/{period:.0f} min: {osc['eta'] / 3600:.3f} h, {osc['tacks']} tacks;"
          f" persistent {per['tacks']} tacks; steady {uni['eta'] / 3600:.3f} h")
    assert osc["tacks"] > per["tacks"]
    # playing the shifts beats sailing the same beat in steady wind
    assert osc["eta"] < uni["eta"]


@pytest.mark.parametrize("amp,period", OSC)
def test_oscillating_shift_as_fast_as_tacking_on_headers(amp, period):
    P = F.polar("keelboat")
    mark = F.advance(F.LAT0, F.LON0, 0.0, 12.0)
    fn = lambda t: (amp * math.sin(2 * math.pi * t / (period * 60.0))) % 360     # noqa: E731
    ref_h, ref_tacks = F.header_tacker_time_h(P, 10.0, fn, 0.0, F.to_xy(*mark), O.tack_cost_s())
    leg = _leg(F.oscillating(10.0, 0.0, amp, period), P, 0.0, dist=12.0)
    eta = leg["eta"] / 3600.0
    print(f"osc +-{amp:.0f}/{period:.0f} min: router {eta:.3f} h ({leg['tacks']} tacks),"
          f" tack-on-headers {ref_h:.3f} h ({ref_tacks} tacks)")
    assert ref_h is not None and eta >= ref_h * 0.9      # sanity: nowhere near beating it
    assert leg["tacks"] >= 2, leg["tacks"]               # it does play some shifts
    _known_bug(None, _err(eta, ref_h), 0.01, f"{eta:.3f} h vs {ref_h:.3f} h")


# --- the arrival stop rule -----------------------------------------------------------------------
class _StillWater:
    """A current that never runs: the same water as none, but the router can't bound speed with it."""
    loaded = True

    def current_at(self, lat, lon, t):
        return (0.0, 0.0)


# band (nm) -> the most the route may take (h). A prune on each node's own light-air speed took
# 7.220 and 7.275 h; kept, the boat in the new breeze gets there in 7.172 and 7.257 h.
FILL_MAX_H = {2.0: 7.19, 3.0: 7.265}


@pytest.mark.parametrize("band", sorted(FILL_MAX_H))
def test_arrival_prune_keeps_a_boat_the_wind_fills_in_for(band):
    # 6 kn on a 40 nm reach; at 6.3 h it fills to 20 kn, but only `band` nm or more off the line.
    # A boat first lays the mark in the light air near the line. A boat farther off, in the new
    # breeze one step later, gets there sooner and must not be dropped as "can't beat it" on the
    # light-air speed it has now (#419 review). With a current the router can't bound speed and
    # drops nobody, so the same water with a still current is the unpruned answer.
    P = F.polar("keelboat")
    wf = lambda: F.Field(lambda t, x, y: (20.0 if t >= 6.3 * 3600 and abs(y) >= band else 6.0, 0.0))  # noqa: E731
    plain = _leg(wf(), P, 90.0, dist=40.0, res=AUTO)
    full = _leg(wf(), P, 90.0, dist=40.0, res=AUTO, cur=_StillWater())
    print(f"wind fills {band:.0f} nm off: {plain['eta'] / 3600:.3f} h, unpruned {full['eta'] / 3600:.3f} h")
    assert plain["eta"] <= full["eta"] + 1.0
    assert plain["eta"] / 3600 <= FILL_MAX_H[band]


@pytest.mark.parametrize("boat,tws,brg", [("planing_sportboat", 20, 180.0),
                                           ("planing_sportboat", 14, 170.0),
                                           ("multihull", 14, 180.0), ("multihull", 20, 180.0)])
def test_short_run_stops_for_the_layline_gybe(boat, tws, brg):
    # a 0.8 nm run, shorter than one step: the first lay found (straight down) arrives late, but
    # the gybe on the layline, ending at the mark part way through the step, gets there sooner.
    # The search must not stop on the first lay as if every next move took a whole step
    # (#419 review: 20-43% slow).
    P = F.polar(boat)
    ref_h = F.two_board_time_h(P, tws, 0.0, 0.8, brg, O.tack_cost_s())[0]
    leg = _leg(F.steady(tws, 0.0), P, brg, dist=0.8, res=AUTO)
    eta = leg["eta"] / 3600.0
    print(f"{boat} {tws} kn short run: {eta * 3600:.0f} s vs {ref_h * 3600:.0f} s")
    assert -ETA_FAST <= _err(eta, ref_h) <= ETA_TOL, (eta, ref_h)


# a node within 0.05 nm of the mark has arrived. It used to end the search at once, timed as if it
# were on the mark: the close-out was free (a step stopping 0.045 nm short, or one needing a tack
# to close, came out up to 3.8% faster than the polar allows, the path ending short), and a faster
# branch still on its way was dropped (a dead run landing on the mark beat the gybe on the layline,
# 20-30% slow). #420
NEAR_MARK = [("planing_sportboat", 14, 180.0, 0.8),     # dead run lands on the mark; gybing is faster
             ("planing_sportboat", 20, 165.0, 1.2),
             ("multihull", 14, 180.0, 1.2),
             ("displacement_cruiser", 20, 135.0, 1.2),  # stops 0.045 nm short on a broad reach
             ("keelboat", 6, 120.0, 0.8),
             ("keelboat", 20, 0.0, 6.0)]                # stops 0.044 nm under the mark: a tack to close


@pytest.mark.parametrize("boat,tws,brg,dist", NEAR_MARK)
def test_arriving_near_the_mark_is_timed_and_keeps_a_faster_branch(boat, tws, brg, dist):
    P = F.polar(boat)
    mlat, mlon = F.advance(F.LAT0, F.LON0, brg, dist)
    ref_h = F.two_board_time_h(P, tws, 0.0, dist, brg, O.tack_cost_s())[0]
    leg = _leg(F.steady(tws, 0.0), P, brg, dist=dist, res=AUTO)
    eta = leg["eta"] / 3600.0
    end = leg["path"][-1]
    print(f"{boat} {tws} kn {brg:.0f} deg {dist} nm: {eta * 3600:.0f} s vs {ref_h * 3600:.0f} s"
          f" ({100 * _err(eta, ref_h):+.1f}%)")
    assert O._hav_nm(end["lat"], end["lon"], mlat, mlon) < 0.005, "the path stops short of the mark"
    assert -ETA_FAST <= _err(eta, ref_h) <= ETA_TOL, (eta, ref_h)


# The two-board close-out (#425). One fan step on the VMG board from the start lands within 0.05 nm
# of the mark, which it can't lay from there: it closes out on two boards with one tack. The mark is
# put there on purpose: `dmk` nm from the step's end, `m` deg off the wind (inside the no-go zone over
# the ground). A current that never turns runs `cset` at `cdrift` kn.
def _closeout_leg(boat, tws, cset, cdrift, side, m, dmk, zone=False):
    P = F.polar(boat)
    w, d = F.water_wind(tws, 0.0, cset, cdrift)
    a = F.vmg(P, w, "beat")[0]
    sp = F.speed(P, w, a)
    dt = O.ENDGAME_DT_MIN                    # the first step on a short leg
    h1 = (d + side * a) % 360                # the board the step sails
    p1 = F.advance(*F.advance(F.LAT0, F.LON0, h1, sp * dt), cset, cdrift * dt)
    mk = F.advance(*p1, m, dmk)
    fld = None
    if zone:                                 # one tiny cell halfway along the straight line in
        mid = ((p1[0] + mk[0]) / 2, (p1[1] + mk[1]) / 2)
        fld = OB.ObstacleField((F.LAT0 + 0.05, F.LAT0 - 0.05, F.LON0 - 0.05, F.LON0 + 0.05),
                               res_deg=0.0001)
        fld.mask[fld._iy(mid[0]) * fld.nx + fld._ix(mid[1])] = 1
        fld.active = True
        assert fld.crosses(p1[0], p1[1], mk[0], mk[1])
    cur = F.TidalStream(cset, cdrift, 1e12) if cdrift else None
    leg = O.route_leg(F.steady(tws, 0.0), P, F.LAT0, F.LON0, 0, mk[0], mk[1], cur=cur,
                      obstacles=fld, **AUTO)
    assert leg["reached"], leg.get("stop")
    mx, my = F.to_xy(*mk)
    ref_h = F.two_board_current_time_h(P, tws, 0.0, cset, cdrift, math.hypot(mx, my),
                                       math.degrees(math.atan2(mx, my)) % 360, O.tack_cost_s())
    # the two boards' tracks over the ground (heading through the water + the current)
    cx, cy = cdrift * math.sin(math.radians(cset)), cdrift * math.cos(math.radians(cset))
    tracks = [math.degrees(math.atan2(sp * math.sin(math.radians(h)) + cx,
                                      sp * math.cos(math.radians(h)) + cy)) % 360
              for h in (h1, (d - side * a) % 360)]
    return leg, ref_h, F.to_xy(*p1), tracks


# (boat, tws, current set, drift, first board, mark off the wind from the step's end, nm away)
CLOSEOUT_CURRENT = [("keelboat", 10, 180.0, 2.0, +1, -50.0, 0.04),     # foul stream, mark off-axis
                    ("displacement_cruiser", 14, 200.0, 1.5, -1, 45.0, 0.045),
                    ("planing_sportboat", 14, 160.0, 1.0, -1, 40.0, 0.04)]


@pytest.mark.parametrize("case", CLOSEOUT_CURRENT, ids=lambda c: f"{c[0]}-{c[1]}kn-{c[3]}kn")
def test_two_board_close_out_is_timed_over_the_ground_in_a_current(case):
    # the close-out used to add only the current along the line to the mark to its made-good speed:
    # in a foul stream with the mark off the wind axis that came out 6-9% faster than the boards can
    # sail. Both boards are now solved over the ground: the textbook one-tack time.
    leg, ref_h, _p1, _tr = _closeout_leg(*case)
    eta = leg["eta"] / 3600.0
    print(f"{case}: {eta * 3600:.1f} s vs {ref_h * 3600:.1f} s ({100 * _err(eta, ref_h):+.2f}%)")
    assert -0.002 <= _err(eta, ref_h) <= 0.01, (eta, ref_h)


def test_two_board_close_out_path_shows_the_tack():
    # the close-out recorded only the mark, on the incoming heading: the path ran straight into the
    # wind for the last bit and showed no tack, though the ETA charged one. Now the tack point is a
    # path node: step's end -> tack point along board 1 -> mark along board 2.
    leg, _ref, p1, (tr1, tr2) = _closeout_leg(*CLOSEOUT_CURRENT[0])
    xy = _xy_path(leg)
    print(f"path {[(round(x, 3), round(y, 3)) for x, y in xy]}, tracks {tr1:.1f} {tr2:.1f}")
    assert leg["tacks"] == 1, leg["tacks"]
    assert len(xy) == 4 and math.hypot(xy[1][0] - p1[0], xy[1][1] - p1[1]) < 0.001, xy

    def brg(p, q):
        return math.degrees(math.atan2(q[0] - p[0], q[1] - p[1])) % 360
    assert abs(F.wrap180(brg(xy[1], xy[2]) - tr1)) < 1.0, (brg(xy[1], xy[2]), tr1)
    assert abs(F.wrap180(brg(xy[2], xy[3]) - tr2)) < 1.0, (brg(xy[2], xy[3]), tr2)


def test_two_board_close_out_past_a_zone_on_the_straight_line():
    # a tiny zone on the straight line from the step's end to the mark, clear of both boards. It
    # used to block the close-out before the boards were looked at, and the node sailed on (slower).
    # A light foul stream keeps the layline tack out of the race.
    leg, ref_h, p1, _tr = _closeout_leg("displacement_cruiser", 14, 180.0, 0.3, +1, -30.0, 0.045,
                                        zone=True)
    eta = leg["eta"] / 3600.0
    xy = _xy_path(leg)
    print(f"zone: {eta * 3600:.1f} s vs {ref_h * 3600:.1f} s, path {len(xy)} points")
    assert len(xy) == 4 and math.hypot(xy[1][0] - p1[0], xy[1][1] - p1[1]) < 0.001, xy
    assert -0.002 <= _err(eta, ref_h) <= 0.01, (eta, ref_h)


@pytest.mark.parametrize("dist", [1.2, 3.0, 6.0])
def test_mark_on_the_no_go_edge_two_boards_beat_sailing_straight(dist):
    # multihull, 6 kn, mark 45 deg off the wind: its slowest angle (5.0 kn, the no-go edge). Two
    # boards at the 53.5 deg VMG angle get there sooner. The router found that; the reference only
    # tried boards up to 89 deg off the mark, missed it, and the router looked 1.7-4.6% faster than
    # the polar allows (#425).
    P = F.polar("multihull")
    ref_h, ref_tacks, _ha, _hb = F.two_board_time_h(P, 6, 0.0, dist, 45.0, O.tack_cost_s())
    leg = _leg(F.steady(6, 0.0), P, 45.0, dist=dist, res=AUTO)
    eta = leg["eta"] / 3600.0
    print(f"multihull 6 kn 45 deg {dist} nm: {eta * 3600:.0f} s vs {ref_h * 3600:.0f} s")
    assert ref_tacks == 1 and ref_h < dist / F.speed(P, 6, 45.0)
    assert -ETA_FAST <= _err(eta, ref_h) <= ETA_TOL, (eta, ref_h)


# --- known answers: a steady current, the whole leg (#427) ---------------------------------------
# A current that never turns, the same everywhere: the best route has at most one tack, over the
# ground (`two_board_current_time_h`). The router used to rank its nodes by distance over the
# ground, which keeps a node the stream has set below the mark (it then beats back up, or can't get
# there at all) ahead of one holding the line; it didn't look for a crabbed lay from the VMG boards
# in the main search; and it had no tack part way through a step in a current, so a short beat sailed
# a whole step past the mark and back. (boat, tws, current set, drift, mark bearing, nm, what broke)
CURRENT_LEGS = [
    ("keelboat", 6, 90.0, 1.5, 60.0, 0.8, "bearing in the no-go zone, a crabbed heading lays it"),
    ("keelboat", 6, 90.0, 1.5, 75.0, 1.2, "set below the line, beat back up"),
    ("displacement_cruiser", 6, 180.0, 1.5, 90.0, 0.8, "light air, foul stream, reaching"),
    ("multihull", 20, 90.0, 1.5, 30.0, 0.3, "short beat: a whole step past the mark"),
    ("multihull", 20, 180.0, 1.5, 45.0, 0.5, "the only board that sails overstands: stranded"),
]


@pytest.mark.parametrize("res", ["auto", "fine"])
@pytest.mark.parametrize("case", CURRENT_LEGS, ids=lambda c: f"{c[0]}-{c[1]}kn-{c[2]:.0f}-{c[4]:.0f}deg-{c[5]}nm")
def test_steady_current_leg_matches_the_one_tack_reference(case, res):
    boat, tws, cset, cdrift, brg, dist, why = case
    P = F.polar(boat)
    leg = _leg(F.steady(tws, 0.0), P, brg, dist=dist, res=AUTO if res == "auto" else FINE,
               cur=F.TidalStream(cset, cdrift, 1e12))
    mx, my = F.to_xy(*F.advance(F.LAT0, F.LON0, brg, dist))
    ref_h = F.two_board_current_time_h(P, tws, 0.0, cset, cdrift, math.hypot(mx, my),
                                       math.degrees(math.atan2(mx, my)) % 360, O.tack_cost_s())
    eta = leg["eta"] / 3600.0
    print(f"{why}: {eta * 3600:.0f} s vs {ref_h * 3600:.0f} s ({100 * _err(eta, ref_h):+.1f}%)")
    assert -ETA_FAST <= _err(eta, ref_h) <= ETA_TOL, (eta, ref_h)


# A strong stream across the leg (#429). The layline commit and the overstand gate judged the
# ground bearing to the mark against headings through the water. With the stream setting the boat
# off the line, the heading that lays the mark is well above (or below) that bearing, and the
# commit's "don't foot below the mark" filter threw it away: the route sailed a whole step on the
# kept board and reached back. Both are now judged in the water's frame. (as CURRENT_LEGS)
CROSS_STREAM_LEGS = [
    ("keelboat", 12, 270.0, 3.0, 30.0, 0.8, "beat over the ground, the crab lays it: was +49%"),
    ("planing_sportboat", 6, 270.0, 2.0, 30.0, 0.8, "light air, the crab lays it: was +26%"),
    ("planing_sportboat", 6, 300.0, 0.8, 45.0, 0.8, "a weak stream does it too: was +12%"),
    ("displacement_cruiser", 12, 90.0, 3.0, 180.0, 0.8, "run over the ground: was +41%"),
    # the rest of #429's slow legs. The crab sits a hair inside the no-go zone, so no crab lays the
    # mark, but the board on the no-go edge passes within the close-out's on-the-mark distance;
    # the full step sailed past the mark and back, or tacked for it
    ("displacement_cruiser", 10, 300.0, 0.8, 30.0, 1.2, "mark on the VMG board's track: was +18%"),
    ("displacement_cruiser", 10, 90.0, 1.5, 60.0, 0.3, "the no-go edge board passes the mark: was +19%"),
    # the water-frame to-go started its estimate where the mark sat in the no-go zone, gave up,
    # and ranked a node crawling up-tide ahead of the layline tack. The old commit hid it here by
    # dropping the board that leads there; judged in the water both boards are open (+6% without)
    ("planing_sportboat", 6, 135.0, 2.0, 60.0, 0.8, "a slow crab ranked ahead of the layline"),
]


@pytest.mark.parametrize("res", ["auto", "fine"])
@pytest.mark.parametrize("case", CROSS_STREAM_LEGS, ids=lambda c: f"{c[0]}-{c[1]}kn-{c[2]:.0f}-{c[3]}kn-{c[4]:.0f}deg")
def test_cross_stream_layline_filters_keep_the_board_that_lays_the_mark(case, res):
    test_steady_current_leg_matches_the_one_tack_reference(case, res)


def test_a_step_past_the_mark_onto_land_still_stops_at_the_mark():
    # Codex on #431: the land check threw out the whole step before its stop at the mark was
    # placed. A strip of land just past the mark, across the leg, on the "mark on the VMG board's
    # track" leg: the step that passes the mark and runs onto it must still end at the mark.
    boat, tws, cset, cdrift, brg, dist, _why = CROSS_STREAM_LEGS[4]
    P = F.polar(boat)
    mk = F.advance(F.LAT0, F.LON0, brg, dist)
    fld = OB.ObstacleField((F.LAT0 + 0.05, F.LAT0 - 0.05, F.LON0 - 0.05, F.LON0 + 0.05),
                           res_deg=0.0001)
    for i in range(-100, 101):                 # 1 nm wide, 0.03-0.5 nm past the mark
        side = F.advance(*mk, (brg + 90.0) % 360, i * 0.005)
        for j in range(6, 101):
            la, lo = F.advance(*side, brg, j * 0.005)
            fld.mask[fld._iy(la) * fld.nx + fld._ix(lo)] = 1
    fld.active = True
    ref = _leg(F.steady(tws, 0.0), P, brg, dist=dist, res=AUTO, cur=F.TidalStream(cset, cdrift, 1e12))
    leg = _leg(F.steady(tws, 0.0), P, brg, dist=dist, res=AUTO, cur=F.TidalStream(cset, cdrift, 1e12),
               obstacles=fld)
    print(f"with land past the mark {leg['eta']:.0f} s, open water {ref['eta']:.0f} s")
    assert leg["eta"] <= ref["eta"] * 1.01, (leg["eta"], ref["eta"])


def test_tack_count_in_a_current_uses_the_wind_over_the_water():
    # 6 kn from 000 and 3 kn setting 090: over the water the wind is 6.7 kn from 027. The keelboat
    # runs at 155 deg either side of it, headings 182 and 231: a gybe between them, though both are
    # on the same side of the wind over the ground (dev counted 0). The count is redone here from
    # the path: each board's heading through the water is its track less the stream's drift.
    P = F.polar("keelboat")
    cset, cdrift = 90.0, 3.0
    leg = _leg(F.steady(6.0, 0.0), P, 165.0, dist=2.0, res=AUTO, cur=F.TidalStream(cset, cdrift, 1e12))
    mx, my = F.to_xy(*F.advance(F.LAT0, F.LON0, 165.0, 2.0))
    ref_h = F.two_board_current_time_h(P, 6.0, 0.0, cset, cdrift, math.hypot(mx, my),
                                       math.degrees(math.atan2(mx, my)) % 360, O.tack_cost_s())
    _w, twd_w = F.water_wind(6.0, 0.0, cset, cdrift)
    cx, cy = cdrift * math.sin(math.radians(cset)), cdrift * math.cos(math.radians(cset))
    sides = []
    for p, q in zip(leg["path"], leg["path"][1:]):
        (x0, y0), (x1, y1) = F.to_xy(p["lat"], p["lon"]), F.to_xy(q["lat"], q["lon"])
        dt = (q["t"] - p["t"]) / 3600.0
        if math.hypot(x1 - x0, y1 - y0) < 0.01 or dt <= 0:
            continue                          # the last few metres to the mark
        h = math.degrees(math.atan2(x1 - x0 - cx * dt, y1 - y0 - cy * dt))
        sides.append(F.wrap180(h - twd_w) > 0)
    gybes = sum(1 for a, b in zip(sides, sides[1:]) if a != b)
    print(f"eta {leg['eta']:.0f} s vs {ref_h * 3600:.0f} s, tacks {leg['tacks']}, recount {gybes}")
    assert -ETA_FAST <= _err(leg["eta"] / 3600.0, ref_h) <= ETA_TOL
    assert gybes == 1 and leg["tacks"] == gybes, (leg["tacks"], gybes)


class _Logged:
    """Wraps a wind field or a current and records every (lat, lon, t) asked of it."""

    def __init__(self, inner, method):
        self.inner, self.method, self.asked = inner, method, []
        self.loaded = getattr(inner, "loaded", True)

    def __getattr__(self, name):
        if name == self.method:
            def call(lat, lon, t):
                self.asked.append((lat, lon, t))
                return getattr(self.inner, name)(lat, lon, t)
            return call
        return getattr(self.inner, name)


def _tack_points(path):
    """The path nodes where the board changes (the segment heading turns by more than 20 deg)."""
    xy = [F.to_xy(p["lat"], p["lon"]) for p in path]
    hd = [math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) if math.hypot(b[0] - a[0], b[1] - a[1]) > 0.005
          else None for a, b in zip(xy, xy[1:])]
    return [path[k] for k in range(1, len(hd)) if hd[k] is not None and hd[k - 1] is not None
            and abs(F.wrap180(hd[k] - hd[k - 1])) > 20.0]


def _asked_after_tack(asked, p):
    return any(abs(lat - p["lat"]) < 2e-5 and abs(lon - p["lon"]) < 2e-5
               and abs(t - (p["t"] + O.tack_cost_s())) < 1e-6 for lat, lon, t in asked)


@pytest.mark.parametrize("current", [False, True], ids=["no-current", "current"])
def test_layline_tack_samples_the_second_board_after_the_tack(current):
    # The tack part way through a step (#66, #427) priced and steered the second board on the wind
    # (and current) at the moment the boat reached the tack point, before the tack's own time. The
    # boat sails that board only once the tack is done: sample there (#429). Both cases end in a
    # layline tack; the path's tack point must have been asked about at its time + the tack cost.
    if current:
        P, tws, brg, dist = F.polar("multihull"), 20.0, 30.0, 0.3
        cur = _Logged(F.TidalStream(90.0, 1.5, 1e12), "current_at")
    else:
        P, tws, brg, dist, cur = F.polar("planing_sportboat"), 20.0, 180.0, 0.8, None
    wf = _Logged(F.steady(tws, 0.0), "wind_at")
    leg = _leg(wf, P, brg, dist=dist, res=AUTO, cur=cur)
    tacks = _tack_points(leg["path"])
    assert tacks, leg["path"]
    assert any(_asked_after_tack(wf.asked, p) for p in tacks), "second board's wind sampled before the tack"
    if current:
        assert any(_asked_after_tack(cur.asked, p) for p in tacks), "…and its current"


# --- known answers: tidal gate ------------------------------------------------------------------
def test_tidal_gate_go_when_the_stream_is_beatable():
    # 2 kn foul for an hour, then fair: going now beats waiting, and the router goes
    P = F.polar("keelboat")
    stream = F.TidalStream(270.0, 2.0, 3600.0)
    go = F.stream_go_time_h(P, 8.0, 0.0, stream, 4.0, 90.0)
    wait = F.stream_wait_time_h(P, 8.0, 0.0, stream, 4.0, 90.0)
    leg = _leg(F.steady(8.0, 0.0), P, 90.0, dist=4.0, cur=stream)
    eta = leg["eta"] / 3600.0
    print(f"tide go: router {eta:.3f} h, go {go:.3f} h, wait {wait:.3f} h")
    assert go < wait
    assert -ETA_FAST <= _err(eta, go) <= ETA_TOL


def test_tidal_gate_wait_when_the_stream_is_too_strong():
    # 6 kn foul (faster than the boat) for 90 min, then fair: the right answer is to wait. The
    # router has no anchor, so the best it can do is tread water on its best heading and still
    # lose ground to the stream until it turns (#418). That drift is in the reference: the 1-D
    # "always make the best progress" sailor (`stream_go_time_h`) loses that ground, then gets it
    # back. Anchoring (`wait`) is a floor the router must NOT reach: a stationary wait is impossible.
    P = F.polar("displacement_cruiser")
    stream = F.TidalStream(270.0, 6.0, 5400.0)
    drift = F.stream_go_time_h(P, 6.0, 0.0, stream, 4.0, 90.0)
    wait = F.stream_wait_time_h(P, 6.0, 0.0, stream, 4.0, 90.0)
    lost_nm = -F.best_progress_kn(P, 6.0, 0.0, 270.0, 6.0, 90.0) * stream.turn_s / 3600.0
    leg = _leg(F.steady(6.0, 0.0), P, 90.0, dist=4.0, cur=stream)
    eta = leg["eta"] / 3600.0
    print(f"tide wait: router {eta:.3f} h, drift ref {drift:.3f} h, anchor {wait:.3f} h, "
          f"ground lost before the turn {lost_nm:.2f} nm")
    assert lost_nm > 0.1                      # the stream really does set the best heading back
    assert wait < drift                       # so treading water costs time over anchoring
    assert -ETA_FAST <= _err(eta, drift) <= ETA_TOL
    assert eta > wait * (1 + ETA_FAST)        # never the impossible stationary wait


# --- known answers: an island -------------------------------------------------------------------
@pytest.mark.parametrize("brg", [90.0, 270.0])
@pytest.mark.parametrize("off", [0.3, -0.3])
def test_island_passed_on_the_short_side(brg, off):
    # a 1 nm island 0.3 nm off the line, halfway down an 8 nm reach: pass it on the far side of
    # the line from its centre (the short way), clear of it, in the textbook time; both directions
    P = F.polar("keelboat")
    r = 1.0
    end = F.advance(F.LAT0, F.LON0, brg, 8.0)
    c = F.advance(*F.advance(F.LAT0, F.LON0, brg, 4.0), 0.0, off)
    fld = OB.ObstacleField((44.3, 43.7, -82.4, -81.6))
    fld._fill_disk(c[0], c[1], r, "islands")
    leg = O.route_leg(F.steady(10.0, 0.0), P, F.LAT0, F.LON0, 0, end[0], end[1],
                      obstacles=fld, **FINE)
    assert leg["reached"]
    xy = _xy_path(leg)
    cxy = F.to_xy(*c)
    s, e = (0.0, 0.0), F.to_xy(*end)
    times = {side: F.around_disk_time_h(P, 10.0, 0.0, s, e, cxy, r, side) for side in (1, -1)}
    short = min(times, key=times.get)
    # which side did the route take: the centre is left (+) or right (-) of the boat's track
    k = min(range(len(xy)), key=lambda i: math.hypot(xy[i][0] - cxy[0], xy[i][1] - cxy[1]))
    i, j = (k, k + 1) if k + 1 < len(xy) else (k - 1, k)
    tx, ty = xy[j][0] - xy[i][0], xy[j][1] - xy[i][1]
    left = tx * (cxy[1] - xy[k][1]) - ty * (cxy[0] - xy[k][0]) > 0
    took = 1 if left else -1                        # island on the left = counterclockwise round it
    eta = leg["eta"] / 3600.0
    print(f"island brg {brg:.0f} off {off:+.1f}: router {eta:.3f} h side {took:+d},"
          f" short side {short:+d} {times[short]:.3f} h, long {times[-short]:.3f} h")
    assert took == short
    clear = min(_seg_dist(cxy, a, b) for a, b in zip(xy, xy[1:]))
    assert clear >= r - 0.1, clear
    assert -ETA_FAST <= _err(eta, times[short]) <= ETA_TOL


# --- other boats end to end ---------------------------------------------------------------------
@pytest.mark.parametrize("boat", F.BOATS)
def test_windward_leeward_course_finishes_on_every_boat(boat):
    # a whole course through optimize_course: up 3 nm, down 3 nm, 12 kn. Total within the tolerance
    # of the two legs' textbook times (each leg's own errors are tested above).
    P = F.polar(boat)
    w = F.advance(F.LAT0, F.LON0, 0.0, 3.0)
    d = F.course([w, (F.LAT0, F.LON0)])
    r = O.optimize_course(d, "c", 0, F.steady(12.0, 0.0), polar=P, avoid=False,
                          emit_exploration=False, resolution="fine", time_budget_s=120)
    assert all(leg["reached"] for leg in r["legs"]), [leg.get("short_nm") for leg in r["legs"]]
    up = F.two_board_time_h(P, 12.0, 0.0, 3.0, 0.0, O.tack_cost_s())[0]
    down = F.two_board_time_h(P, 12.0, 0.0, 3.0, 180.0, O.tack_cost_s())[0]
    total = (r["finish_epoch"] - r["start_epoch"]) / 3600.0
    print(f"{boat} W/L: {total:.3f} h vs {up + down:.3f} h")
    assert -ETA_FAST <= _err(total, up + down) <= ETA_TOL


# --- convergence --------------------------------------------------------------------------------
def _conv_cases():
    kb, mh, sb = "keelboat", "multihull", "planing_sportboat"
    # last field: a known bug as (reason, cap on the spread), else None
    cases = [
        ("keelboat beat 10", kb, lambda: F.steady(10, 0.0), 0.0, 6.0, None),
        ("keelboat run 10", kb, lambda: F.steady(10, 0.0), 180.0, 6.0, None),
        ("keelboat reach 10", kb, lambda: F.steady(10, 0.0), 90.0, 6.0, None),
        ("cruiser beat 14", "displacement_cruiser", lambda: F.steady(14, 0.0), 0.0, 6.0, None),
        ("keelboat persistent shift", kb, lambda: F.persistent(10, 0.0, 12.0), 0.0, 6.0, None),
        ("keelboat oscillating shift", kb, lambda: F.oscillating(10, 0.0, 10.0, 30.0), 0.0, 12.0, None),
        ("multihull reach 10", mh, lambda: F.steady(10, 0.0), 90.0, 6.0, None),
        ("multihull reach 20", mh, lambda: F.steady(20, 0.0), 90.0, 6.0, None),
        ("multihull run 10", mh, lambda: F.steady(10, 0.0), 180.0, 6.0, None),
        ("sportboat run 14", sb, lambda: F.steady(14, 0.0), 180.0, 6.0, None),
    ]
    for name, boat, wf, brg, dist, why in cases:
        yield pytest.param(boat, wf, brg, dist, why, id=name)


@pytest.mark.parametrize("boat,wf,brg,dist,why", list(_conv_cases()))
def test_finer_steps_barely_move_the_eta(boat, wf, brg, dist, why):
    P = F.polar(boat)
    etas = {name: _leg(wf(), P, brg, dist=dist, res=res)["eta"] / 3600.0
            for name, res in (("auto", AUTO), ("fine", FINE), ("finer", FINER))}
    spread = max(etas.values()) / min(etas.values()) - 1.0
    print(f"{boat} brg {brg:.0f}: " + ", ".join(f"{k} {v:.3f} h" for k, v in etas.items())
          + f"; spread {100 * spread:.1f}%")
    _known_bug(why, spread, CONVERGE_TOL, f"spread {100 * spread:.1f}%")

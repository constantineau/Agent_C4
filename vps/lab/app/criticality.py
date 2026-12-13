"""Route criticality (#379): reverse isochrones + "time lost if you're here", per leg.

Expedition's "how critical is the route" picture. For each routed leg, two runs on the SAME
time-varying wind field the optimizer used:
  * forward: earliest time the boat can be at each point of a grid, leaving the leg start at the
    route's start time;
  * reverse: latest time the boat can leave each point and still reach the mark at the forward
    route's ETA (time runs backward from that ETA).
At a point, (earliest arrival) - (latest departure) is how much later than the best route the boat
finishes if it sails through that point. Shifted so the best point is 0, that is the time-loss grid.
A narrow band of low loss = the route is critical; a wide one = the side hardly matters.

Both runs are a time-dependent shortest path over a regular grid (32 headings per node), not the
isochrone fan: we need a time at EVERY point, not just the winning path. The physics is the
router's: its polar lookup, wind-over-water and current drift, helm x sea state, and borrowed
nearby wind where the forecast has a hole (none past FILL_NM: no route there). Every step, in
both runs, is priced on the wind where and when it LEAVES (the reverse run solves for that
departure time), so a reverse time is a passage the forward run could sail. A tack or gybe costs
the router's tack time (`optimizer.tack_cost_s()`, the boat's own on an optimize run): each grid
state carries the tack the boat is on. Obstacles exactly as the router: every step is checked with
`ObstacleField.crosses` (the exact supercover, and a step leaving the chart box counts as
blocked). Sail-change costs are left out.

Time-dependent (#399). The wind at a node is one value per minute (the cache's bucket), and both
searches are exact at that step: the forward run lets a boat wait at a node and leave in a later
minute (if the wind fills in, sailing late can arrive sooner), and the reverse run searches every
minute back for each step's LATEST departure that works. A becalmed boat drifts with the current,
as the router's does, in both runs; it may also wait a minute at a time for a better current
(#455). (A boat that waits is taken to hold its place.) The reverse run finds where a drift came
from by checking every upstream cell a step's drift could reach from, so a current that varies in
space is inverted exactly. The speed bound that keeps this quick is the polar's top speed plus the strongest current
anywhere in the field (`max_drift_kn()`); a field that can't say gets no speed pruning.

A known limit (reviewed on #395, accepted; Expedition's bands are the same): when the wind changes
fast, the slack is only approximately the time lost. The reverse run prices the rest of the leg at
the times that meet the ORIGINAL ETA, while a boat that detoured reaches that point later and
meets different wind. The exact answer is a full onward route from every grid point, far too slow.
So each leg says how much its wind changes (`wind_change`) and is flagged `rough` past
ROUGH_DIR_DEG / ROUGH_KN; the map says "approximate when the wind changes fast".

Each leg's band covers the leg up to the mark approach: it ends at the inbound standoff the router
aims for, before the rounding. The rounding itself (and its required side) isn't in the band: a
straight grid step to the exit standoff could leave the mark on the wrong side.

Opt-in (`optimize_course(..., criticality=True)`): it costs a few seconds per leg.

Reverse isochrone lines (#479, also opt-in: `criticality="lines"`, or `"both"` with the band).
The reverse run already knows, at each grid point, the latest the boat can leave and still make
the mark at the route's ETA; from there the rest of the course takes the route's own time. So
(route finish) - (latest departure) is the time to finish from that point, and lines of equal
time to finish are Expedition's reverse isochrones. They are contoured on each leg's grid every
15/30/60/120 min (picked from the route's length, `line_step_min`). Shore only: the Orin's
re-route never asks for them. The reverse run searches further back for them (`LINES_SPAN_MIN`,
or a quarter of the leg if longer), so lines reach points well off the best route; points it
didn't reach get no line.
"""
from __future__ import annotations

import heapq
import itertools
import math
import os

CELLS = int(os.environ.get("ROUTE_CRIT_CELLS", "48"))         # grid nodes across the leg's long side
MAX_NODES = int(os.environ.get("ROUTE_CRIT_MAX_NODES", "4000"))
CAP_MIN = float(os.environ.get("ROUTE_CRIT_CAP_MIN", "20"))    # loss past this isn't sent (null)
BANDS_MIN = (5, 10, 20)                                       # the map's shades
MIN_SOG = 0.3
BUCKET_S = 60.0              # the wind cache's step: a node's conditions are one value within it
_EPS = 1e-3
# reverse departure search: buckets tried at once; the rest is queued (and usually dropped)
INLINE_PROBES = int(os.environ.get("ROUTE_CRIT_INLINE_PROBES", "30"))
# a leg whose wind changes more than this over its window is flagged "rough" (see wind_change)
ROUGH_DIR_DEG = float(os.environ.get("ROUTE_CRIT_ROUGH_DEG", "25"))
ROUGH_KN = float(os.environ.get("ROUTE_CRIT_ROUGH_KN", "4"))
# reverse lines (#479): how far behind the best route the reverse run looks (min, at least)
LINES_SPAN_MIN = float(os.environ.get("ROUTE_REVLINES_SPAN_MIN", "60"))
# the lines' spacing (min) by the route's length: (up to this many hours, every this many minutes)
LINE_STEPS = ((4.0, 15), (12.0, 30), (36.0, 60), (math.inf, 120))
MODES = ("band", "lines", "both")
# 32 moves: every (a, b) step with |a|, |b| <= 3 and no common factor — headings every ~18 deg
# at worst, so a reach isn't forced far off its course.
MOVES = sorted({(a, b) for a in range(-3, 4) for b in range(-3, 4)
                if (a or b) and math.gcd(abs(a), abs(b)) == 1})


class _Grid:
    """A lat/lon grid of square-ish cells (in nm), symmetric about the leg's midpoint."""

    def __init__(self, slat, slon, dlat, dlon, cells=CELLS, max_nodes=MAX_NODES):
        self.clat, self.clon = (slat + dlat) / 2.0, (slon + dlon) / 2.0
        self.kx = 60.0 * max(0.15, math.cos(math.radians(self.clat)))     # nm per deg lon
        direct = math.hypot((dlat - slat) * 60.0, (dlon - slon) * self.kx)
        pad = 0.6 * direct + 0.5
        half_x = abs(dlon - slon) * self.kx / 2.0 + pad
        half_y = abs(dlat - slat) * 60.0 / 2.0 + pad
        cell = 2.0 * max(half_x, half_y) / max(4, cells)
        # odd node counts so the midpoint is a node and the grid mirrors about it
        nx = 2 * int(math.ceil(half_x / cell)) + 1
        ny = 2 * int(math.ceil(half_y / cell)) + 1
        while nx * ny > max_nodes:
            cell *= 1.15
            nx = 2 * int(math.ceil(half_x / cell)) + 1
            ny = 2 * int(math.ceil(half_y / cell)) + 1
        self.cell, self.nx, self.ny = cell, nx, ny
        self.lat0 = self.clat - (ny // 2) * cell / 60.0           # south-west node
        self.lon0 = self.clon - (nx // 2) * cell / self.kx
        self.dlat_deg, self.dlon_deg = cell / 60.0, cell / self.kx

    def ll(self, i, j):
        return self.lat0 + j * self.dlat_deg, self.lon0 + i * self.dlon_deg

    def snap(self, lat, lon):
        i = int(round((lon - self.lon0) / self.dlon_deg))
        j = int(round((lat - self.lat0) / self.dlat_deg))
        return min(max(i, 0), self.nx - 1), min(max(j, 0), self.ny - 1)


def _physics(wf, P, cur, waves, helm_factor, wave_coeffs, wave_uniform_hs):
    """(at, speed): at(lat, lon, t) -> the node's conditions or None; speed(env, track) ->
    (knots over the ground along the track, heading through the water) or None. The router's
    model: polar at the wind over the water and the crab heading, x helm x sea state, + current."""
    from . import optimizer as OPT
    realized_on = (abs(helm_factor - 1.0) > 1e-3) or (waves is not None and getattr(waves, "loaded", False))

    def wind(lat, lon, t):
        return wf.wind_at(lat, lon, t) or OPT._nearby_wind(wf, lat, lon, t)

    def at(lat, lon, t):
        """Everything that depends on the node only: (tws, twd, set, drift, hs) or None."""
        w = wind(lat, lon, t)
        if not w:
            return None
        tws, twd = w
        cs = cd = 0.0
        if cur is not None:
            cs, cd = cur.current_at(lat, lon, t)
            tws, twd = OPT._wind_over_water(tws, twd, cs, cd)
            cd = cd or 0.0
        hs = 0.0
        if realized_on:
            hs = (wave_uniform_hs if wave_uniform_hs is not None
                  else (waves.wave_at(lat, lon, t) if waves is not None else 0.0))
        return tws, twd, cs, cd, hs

    def speed(env, track):
        """(knots over the ground along `track`, heading through the water) or None. In a cross
        current the boat crabs: the heading that holds the track is solved with the router's own
        `_crab_onto` (as its closing board does), and the polar is read at that HEADING."""
        tws, twd, cs, cd, hs = env

        def speed_at(hdg):
            twa = abs(OPT._wrap180(hdg - twd))
            sp = OPT._polar_speed(P, tws, twa)
            if sp < MIN_SOG:
                return None
            if realized_on:
                sp *= OPT._realized_factor(hs, twa, helm_factor, wave_coeffs)
            return sp, None

        if cd <= 0.01:
            got = speed_at(track)
            return (got[0], track) if got and got[0] >= MIN_SOG else None
        rel = math.radians(cs - track)
        c_par, c_perp = cd * math.cos(rel), cd * math.sin(rel)   # along / across (+ = to the right)
        lay = OPT._crab_onto(track, c_perp, speed_at)
        if lay is None:
            return None
        hdg, sp, crab, _x = lay
        gs = sp * math.cos(math.radians(crab)) + c_par
        return (gs, hdg) if gs > MIN_SOG else None

    memo = {}

    def speed_memo(env, track):
        """`speed`, remembered: the back search asks the same wind and track many times."""
        k = (env, track)
        if k not in memo:
            memo[k] = speed(env, track)
        return memo[k]

    return at, speed_memo


def _edges(g, obstacles):
    """Per node, its usable moves: [(neighbour, nm, bearing)], every step checked like the router's."""
    blk = getattr(obstacles, "blocked", None) if obstacles else None
    free = [[not (blk and blk(*g.ll(i, j))) for i in range(g.nx)] for j in range(g.ny)]
    out = {}
    for j in range(g.ny):
        for i in range(g.nx):
            if not free[j][i]:
                continue
            la, lo = g.ll(i, j)
            lst = []
            for di, dj in MOVES:
                ii, jj = i + di, j + dj
                if not (0 <= ii < g.nx and 0 <= jj < g.ny) or not free[jj][ii]:
                    continue
                lb, lob = g.ll(ii, jj)
                if obstacles and obstacles.crosses(la, lo, lb, lob):
                    continue
                # flat over the grid (its cells are square in nm): the step v->u is exactly the
                # reverse of u->v, so the forward and reverse runs price the same track
                lst.append(((ii, jj), g.cell * math.hypot(di, dj),
                            math.degrees(math.atan2(di, dj)) % 360.0))
            out[(i, j)] = lst
    return out


def _side(env, hdg):
    """Which tack/gybe a step is on: +1 wind on one side of the track, -1 the other (a change
    of sign is a tack or a gybe, the router's rule); 0 dead up/down wind, which keeps the tack
    the boat is on (else a dead run would count as one gybe side and break the mirror)."""
    from . import optimizer as OPT
    a = OPT._wrap180(hdg - env[1])
    if abs(a) < 0.5 or abs(a) > 179.5:
        return 0
    return 1 if a > 0 else -1


def _cached(g, at, bucket_s=BUCKET_S):
    """`at` per node, the time rounded down to `bucket_s`: the conditions at a node are constant
    within a bucket, so a departure search only has to try each bucket once. Both runs use it, so
    they agree."""
    memo = {}

    def env(node, t):
        k = (node, int(t // bucket_s))
        if k not in memo:
            memo[k] = at(*g.ll(*node), k[1] * bucket_s)
        return memo[k]
    env.bucket_s = bucket_s
    return env


def _current_bound(cur):
    """The strongest current anywhere in the field at any time (kn): 0 for none, the field's own
    `max_drift_kn()`, or None when it can't say."""
    if cur is None:
        return 0.0
    cap = getattr(cur, "max_drift_kn", None)
    if cap is None:
        return None
    try:
        c = float(cap())
    except Exception:  # noqa: BLE001 — no bound is safe: just no pruning
        return None
    return c if math.isfinite(c) and c >= 0 else None


def _speed_bound(P, helm_factor, cur):
    """A proven top speed over the ground (kn) for the leg: the polar's top plus the strongest
    current anywhere in the field at any time (`_current_bound`). None when there is no such
    bound: the searches then don't prune on speed (slower, still right)."""
    top = _polar_top(P, helm_factor)
    if top <= 0:
        return None
    c = _current_bound(cur)
    return top + c if c is not None else None


def _polar_top(P, helm_factor=1.0):
    """The fastest the polar ever goes (kn), x the helm when it's over 1: a bound on boat speed."""
    from shared import polar as SPOL
    top = max((max(r[2]) for r in SPOL.rows_for(P) if r[2]), default=0.0)
    return top * max(1.0, helm_factor)


def _fwd_bound(best, v, side, tack_s):
    """The time an arrival at v on `side` (None = not known yet) must beat to be any use: v was
    reached on the same tack no later, or on the other tack at least a tack earlier (it can tack
    there and be no worse). Side 0 (only the start) never needs a tack."""
    b = best.get((v, 0), math.inf)
    for sd in (1, -1):
        x = best.get((v, sd), math.inf)
        b = min(b, x if sd == side else x + tack_s)
    return b


def _bwd_bound(best, v, side, tack_s):
    """The reverse of `_fwd_bound`: the time a departure from v on `side` must be later than."""
    b = best.get((v, 0), -math.inf)
    for sd in (1, -1):
        x = best.get((v, sd), -math.inf)
        b = max(b, x if sd == side else x - tack_s)
    return b


def _forward(edges, env, speed, src, t0, horizon, tack_s, wait_s=None, vmax=None, drift=None,
             bucket_s=BUCKET_S):
    """Earliest arrival at every (node, side), leaving `src` at t0 (time-dependent Dijkstra).
    `side` = the tack the boat arrived on (0 at the start). A step on the other tack first pays
    `tack_s`, the router's tack cost. Each step is priced on the wind where and when it leaves.

    A boat may wait at a node and leave later (#399): if the wind fills in, sailing late can
    arrive sooner. Each node tries again at every wind bucket while a later departure could still
    beat what its neighbours have (`vmax()`, the top speed, bounds that), so the first arrival at
    a node is truly its best. BECALMED, as the router (#326): a node where no heading makes way
    waits `wait_s` (the router's step) and tries again, drifting with the current while it waits
    (`drift`, see `_Drift`)."""
    best = {(src, 0): t0}
    retry = {}                     # (node, side) -> {queued retry time: wind seen (None: re-price)}
    chained = {}                   # (node, side) -> time a drift passed over it (not the end)
    pq = [(t0, src, 0)]
    while pq:
        t, u, s = heapq.heappop(pq)
        if t > horizon:
            break
        rts = retry.get((u, s))
        seen = rts.pop(t, False) if rts else False       # False: not a queued retry
        if t != best.get((u, s)) and seen is False:
            continue
        e = env(u, t)
        out = edges.get(u, ())
        if e is None or not out:
            continue
        nxt = (math.floor(t / bucket_s) + 1) * bucket_s
        ek = (e, env(u, t + tack_s)) if s and tack_s else (e, None)
        if seen is not False and ek == seen:
            # the same wind as the last try, now and after a tack: leaving later just arrives
            # later. Try again next bucket while some step could still pay (the wind may change)
            vm = vmax() if vmax else 0.0
            until = max(_fwd_bound(best, v, None, tack_s) - (nm / vm * 3600.0 if vm > 0 else 0.0)
                        for v, nm, _b in out)
            if nxt < until:
                retry.setdefault((u, s), {})[nxt] = ek
                heapq.heappush(pq, (nxt, u, s))
            continue
        vm = vmax() if vmax else 0.0
        moved = False
        until = -math.inf                                 # the last departure that might still pay
        for v, nm, brg in out:
            lb = nm / vm * 3600.0 if vm > 0 else 0.0      # the quickest this step could ever be
            bnd = _fwd_bound(best, v, None, tack_s)
            if t + lb >= bnd:
                continue                                  # nothing from now on can improve v
            got = speed(e, brg)
            if got is not None:
                moved = True
                side = _side(e, got[1])                   # the tack is the heading's, as the router's
                dep = t
                if s and side and side != s:              # tack first; the step leaves after it
                    dep = t + tack_s
                    ed = env(u, dep)
                    got = speed(ed, brg) if ed is not None else None
                if got is not None:
                    tv = dep + nm / got[0] * 3600.0
                    side = side or s
                    if tv < _fwd_bound(best, v, side, tack_s):
                        best[(v, side)] = tv
                        chained.pop((v, side), None)
                        heapq.heappush(pq, (tv, v, side))
                        bnd = min(bnd, tv + tack_s)
            until = max(until, bnd - lb)
        if wait_s and not moved and not any(speed(e, b) for _v, _nm, b in out):
            # becalmed (not boxed in): drift (or wait) it out, then sail from where it ends up.
            # A drift passing over carries on from its true spot: it doesn't start a new one here.
            end, passed = ((None, ()) if chained.get((u, s)) == t else
                           drift.forward(u, t, horizon) if drift else ((u, t + wait_s), ()))
            for p, tp in passed:         # drifted over on the way (the mark too): real arrivals
                if tp < _fwd_bound(best, p, s, tack_s):
                    best[(p, s)] = chained[(p, s)] = tp
                    heapq.heappush(pq, (tp, p, s))
            if end is not None:          # (None: onto land, off the grid, or a pass-over)
                w, tw = end
                if w == u:
                    retry.setdefault((u, s), {})[tw] = None   # `best` keeps the arrival
                    heapq.heappush(pq, (tw, u, s))
                elif tw < _fwd_bound(best, w, s, tack_s):
                    best[(w, s)] = tw
                    chained.pop((w, s), None)
                    heapq.heappush(pq, (tw, w, s))
            # #455: it may also wait here for a better current (or wind) and try again next
            # bucket, alongside the drift: the current may stop or turn a minute later
            if nxt < until:
                retry.setdefault((u, s), {})[nxt] = ek
                heapq.heappush(pq, (nxt, u, s))
            continue
        if nxt < until:                                   # leaving a bucket later might still pay
            retry.setdefault((u, s), {})[nxt] = ek
            heapq.heappush(pq, (nxt, u, s))
    return best


def _probe_bucket(env, speed, v, track, nm, t, s, tack_s, k, hi, floor, bucket_s=BUCKET_S):
    """The latest departure from v on `track` within wind bucket k (no later than `hi`) that is
    ready to leave u at `t` on tack `s` (a tack at u costs `tack_s` first). Priced like
    `_forward`: on the wind at v when it leaves. Returns (departure, side) or None. The bucket's
    wind is one value, so the answer is exact; it is still CHECKED by sailing it (a caller's wind
    that isn't bucketed is tried at both ends of the bucket)."""
    lo = max(k * bucket_s, floor)
    seen = None
    for p in ((hi,) if getattr(env, "bucket_s", None) == bucket_s else (hi, lo)):
        e = env(v, p)
        if e is None or e == seen:
            continue
        seen = e
        got = speed(e, track)
        if got is None:
            continue
        side = _side(e, got[1])
        x = min(p, t - nm / got[0] * 3600.0 - (tack_s if s and side and side != s else 0.0))
        if x < lo:
            continue
        if x != p:                                  # check it, sailed on the wind at x itself
            ex = env(v, x)
            gx = speed(ex, track) if ex is not None else None
            if gx is None:
                continue
            sx = _side(ex, gx[1])
            if x + nm / gx[0] * 3600.0 + (tack_s if s and sx and sx != s else 0.0) > t + 1e-6:
                continue
            side = sx
        return x, side
    return None


def _latest_departure(env, speed, v, track, nm, t, s, tack_s, floor, bucket_s=BUCKET_S):
    """Latest time the boat can leave node v on `track` and be ready to leave u at `t` on tack
    `s`, searching every wind bucket back from `t` to `floor` (#399: the latest one that works,
    not just one that does; and no bucket skipped, so a narrow window far back is found).
    Returns (departure, side) or None. (`_reverse` runs the same search lazily.)"""
    k = int(t // bucket_s)
    while True:
        hi = min((k + 1) * bucket_s - _EPS, t)
        if hi < floor:
            return None
        got = _probe_bucket(env, speed, v, track, nm, t, s, tack_s, k, hi, floor, bucket_s)
        if got:
            return got
        k -= 1


def _reverse(edges, env, speed, dst, eta, horizon, tack_s, vmax=None, drift=None,
             floor_at=None, bucket_s=BUCKET_S, inline=INLINE_PROBES):
    """Latest departure from every (node, side) that still reaches `dst` at `eta` (time runs
    back). `side` = the tack the boat leaves on (0 at the mark). Priced exactly like `_forward`:
    a step v->u is sailed on the wind at v when it LEAVES v; a tack at u costs `tack_s` before the
    boat can leave it.

    Each step's departure is searched bucket by bucket from the latest possible one back (#399),
    so the latest departure that works is found, not an earlier one, and no window is skipped. The
    first `inline` buckets are tried at once; the rest of the search is queued at its own time and
    dropped once v already has a later departure (most no-go steps end there). `floor_at(v)`: the
    earliest departure from v worth finding (see `leg_band`; None = `horizon` for all). A boat
    that drifts in a calm (`drift`) gets there too: the drift is traced back upstream."""
    best = {(dst, 0): eta}
    chained = {}                       # states a drift trace made: their own trace is the same one
    seq = itertools.count()
    pq = [(-eta, next(seq), dst, 0, None)]

    def floor_of(v):
        return max(horizon, floor_at(v)) if floor_at else horizon

    def relax(v, side, x, chain=False):
        if x > _bwd_bound(best, v, side, tack_s) and x >= floor_of(v):
            best[(v, side)] = x
            if chain:
                chained[(v, side)] = x
            heapq.heappush(pq, (-x, next(seq), v, side, None))

    def search(v, nm, track, t, s, k, lb, budget):
        floor = floor_of(v)
        stop = max(floor, _bwd_bound(best, v, None, tack_s))
        for _ in range(budget):
            hi = min((k + 1) * bucket_s - _EPS, t - lb)
            if hi < floor or hi <= stop:
                return                                    # nothing left that could help v
            got = _probe_bucket(env, speed, v, track, nm, t, s, tack_s, k, hi, floor, bucket_s)
            if got:
                # the latest on this tack; an earlier one on the other tack can still pay (it may
                # save a tack at u), so go on until neither tack can improve
                relax(v, got[1] or s, got[0])
                stop = max(floor, _bwd_bound(best, v, None, tack_s))
            k -= 1
        hi = min((k + 1) * bucket_s - _EPS, t - lb)
        if hi > stop:
            heapq.heappush(pq, (-hi, next(seq), v, s, (nm, track, t, k, lb)))

    while pq:
        nt, _q, u, s, cont = heapq.heappop(pq)
        t = -nt
        if cont is not None:                              # a queued departure search, resumed
            nm, track, tu, k, lb = cont
            search(u, nm, track, tu, s, k, lb, inline)
            continue
        if t != best.get((u, s)) or t < horizon:
            continue
        vm = vmax() if vmax else 0.0
        for v, nm, brg in edges.get(u, ()):               # moves are symmetric: v is a predecessor too
            lb = nm / vm * 3600.0 if vm > 0 else 0.0
            search(v, nm, (brg + 180.0) % 360.0, t, s, int((t - lb) // bucket_s), lb, inline)
        if drift and chained.get((u, s)) != t:
            for p, tp in drift.backward(u, t, horizon):
                relax(p, s, tp, chain=True)               # drifting: no tack, it keeps its tack
    return best


class _Drift:
    """A becalmed boat drifting with the current, as the router's `hold` (#326, #399): each
    router step (`wait_s`) it moves with the current where it is, and a drift across an obstacle,
    off the grid or onto land ends it (the router doesn't invent an anchor). The position is
    followed exactly and only snapped to the grid where it's used, so small drifts add up."""

    def __init__(self, g, obstacles, env, speed, edges, wait_s, cmax_kn=None):
        self.g, self.obstacles, self.env, self.speed = g, obstacles, env, speed
        self.edges, self.wait_s = edges, wait_s
        self.cmax_kn = cmax_kn          # the field's strongest current (None: not known)

    def _calm(self, node, t):
        """True when no heading makes way at node (None: no wind there)."""
        e = self.env(node, t)
        if e is None:
            return None
        return not any(self.speed(e, b) for _v, _nm, b in self.edges.get(node, ()))

    def _node(self, lat, lon):
        g = self.g
        fi, fj = (lon - g.lon0) / g.dlon_deg, (lat - g.lat0) / g.dlat_deg
        if not (-0.5 <= fi < g.nx - 0.5 and -0.5 <= fj < g.ny - 0.5):
            return None
        n = (int(round(fi)), int(round(fj)))
        return n if n in self.edges else None              # land nodes have no entry

    def _moved(self, lat, lon, e, sign):
        d = sign * e[3] * self.wait_s / 3600.0 if e[3] > 0.01 else 0.0
        a = math.radians(e[2])
        return lat + d * math.cos(a) / 60.0, lon + d * math.sin(a) / self.g.kx

    def _trace(self, la, lo, lb, lob, ta, tb, water=False):
        """Every grid node the drift from (la, lo) at ta to (lb, lob) at tb passes over, in order,
        with when it gets there: [(node, t)] (the start's own node left out; a strong current can
        cross several cells in one step). Second value False if it leaves the grid or water.
        `water`: the step is known to meet an obstacle; stop at the first piece that crosses one
        (#455: a mark passed before the land in the same step still counts)."""
        g = self.g
        dist = math.hypot((lb - la) * 60.0, (lob - lo) * g.kx)
        n = max(1, int(math.ceil(dist / (g.cell / 4.0))))
        first = self._node(la, lo)
        last, out = first, []
        pla, plo = la, lo
        for k in range(1, n + 1):
            f = k / n
            qla, qlo = la + (lb - la) * f, lo + (lob - lo) * f
            node = self._node(qla, qlo)
            if node is None or (water and self._crosses(pla, plo, qla, qlo)):
                return out, False
            if node != last:
                out.append((node, ta + (tb - ta) * f))
                last = node
            pla, plo = qla, qlo
        return out, True

    def _crosses(self, la, lo, lb, lob):
        return bool(self.obstacles) and self.obstacles.crosses(la, lo, lb, lob)

    def forward(self, u, t, horizon):
        """Becalmed at u at t: ((node, time) where it can sail again or None, passed). `passed` =
        the nodes it drifts over on the way, with when, kept even when the drift then ends on
        land, off the grid or past the horizon."""
        lat, lon = self.g.ll(*u)
        node, passed = u, []
        while True:
            e = self.env(node, t)
            if e is None:
                return None, passed
            nlat, nlon = self._moved(lat, lon, e, 1.0)
            hits = self._crosses(lat, lon, nlat, nlon)
            cells, ok = self._trace(lat, lon, nlat, nlon, t, t + self.wait_s, water=hits)
            if hits or not ok or t + self.wait_s > horizon:
                # it ends here (land, off the grid, or past the horizon): the cells it passed
                # over before that are still real arrivals (#455: the mark before the land)
                passed.extend(c for c in cells if c[1] <= horizon)
                return None, passed
            passed.extend(cells[:-1])                     # crossed on the way
            lat, lon, t = nlat, nlon, t + self.wait_s
            w = cells[-1][0] if cells else node
            calm = self._calm(w, t)
            if calm is None:
                return None, passed
            if not calm:
                return (w, t), passed
            if w != node:
                passed.append((w, t))
            node = w

    def _upstream(self, lat, lon, tp):
        """#455: every (cell, lat, lon) a one-step drift from tp ends at (lat, lon) from. The
        current is one value per cell, so a cell c holds such a start only at (lat, lon) minus
        c's own drift, and only if that point lies in c: each candidate is checked that way, so
        an upstream cell drifting into a cell with no current is found too. Candidates are the
        cells as far off as the strongest drift could carry a boat in one step (the field's own
        bound when it has one; else grown until no nearer cell drifts further)."""
        g = self.g
        n0 = self._node(lat, lon)
        if n0 is None:
            return []
        if self.cmax_kn is not None:
            r = self.cmax_kn * self.wait_s / 3600.0
        else:
            r = 0.0
            while True:
                k = int(math.ceil(r / g.cell)) + 1
                m = max((e[3] for c in self._box(n0, k) for e in (self.env(c, tp),) if e),
                        default=0.0) * self.wait_s / 3600.0
                if m <= r or k > max(g.nx, g.ny):
                    break
                r = m
        out = []
        for c in self._box(n0, int(math.ceil(r / g.cell)) + 1):
            e = self.env(c, tp)
            if e is None or e[3] <= 0.01:
                continue            # no drift: the reverse run already lets a boat wait
            plat, plon = self._moved(lat, lon, e, -1.0)
            if self._node(plat, plon) == c:
                out.append((c, plat, plon))
        return out

    def _box(self, n0, k):
        g = self.g
        return [(i, j) for j in range(max(0, n0[1] - k), min(g.ny, n0[1] + k + 1))
                for i in range(max(0, n0[0] - k), min(g.nx, n0[0] + k + 1)) if (i, j) in self.edges]

    def backward(self, u, t, floor):
        """The reverse: the nodes and times a becalmed boat drifts from to reach u at t. Each step
        back searches the cells upstream (`_upstream`) and checks each by drifting it forward, so
        a current that varies in space is inverted exactly (#455); a drift that branches (two
        cells drifting into one) follows every branch."""
        out, seen = [], set()
        front = [(*self.g.ll(*u), t)]
        while front:
            lat, lon, t = front.pop()
            tp = t - self.wait_s
            if tp < floor:
                continue
            for p, plat, plon in self._upstream(lat, lon, tp):
                if (p, tp) in seen:
                    continue
                seen.add((p, tp))
                if self._crosses(plat, plon, lat, lon) or not self._calm(p, tp):
                    continue        # a boat there sails; it doesn't drift
                cells, _ok = self._trace(plat, plon, lat, lon, tp, t)
                out.extend(cells[:-1])    # crossed on the way down to here
                out.append((p, tp))
                front.append((plat, plon, tp))
        return out


def _slack(fw, bw, tack_s):
    """Per node: (earliest arrival) - (latest departure), over the tacks it arrives and leaves
    on (a change there costs a tack). Nodes only one run reaches are left out."""
    fin, bout = {}, {}
    for (n, s), t in fw.items():
        fin.setdefault(n, []).append((s, t))
    for (n, s), t in bw.items():
        bout.setdefault(n, []).append((s, t))
    out = {}
    for n, arr in fin.items():
        if n not in bout:
            continue
        out[n] = min(ta - tb + (tack_s if a and b and a != b else 0.0)
                     for a, ta in arr for b, tb in bout[n])
    return out


def wind_change(at, slat, slon, dlat, dlon, t0, eta):
    """How much the wind changes over the leg's window: the largest shift (deg) and change in
    speed (kn) at the start, the midpoint and the mark between the leg's start, middle and end
    times. The band is approximate when this is large (see the module notes)."""
    from . import optimizer as OPT
    pts = [(slat, slon), ((slat + dlat) / 2.0, (slon + dlon) / 2.0), (dlat, dlon)]
    times = [t0, (t0 + eta) / 2.0, eta]
    ddir = dkn = 0.0
    for la, lo in pts:
        ws = [w for w in (at(la, lo, t) for t in times) if w]
        for i in range(len(ws)):
            for k in range(i + 1, len(ws)):
                ddir = max(ddir, abs(OPT._wrap180(ws[i][1] - ws[k][1])))
                dkn = max(dkn, abs(ws[i][0] - ws[k][0]))
    return round(ddir), round(dkn, 1)


def leg_band(wf, P, slat, slon, t0, dlat, dlon, eta, obstacles=None, cur=None, waves=None,
             helm_factor=1.0, wave_coeffs=None, wave_uniform_hs=None, cells=CELLS,
             cap_min=CAP_MIN, tack_s=None, lines=False):
    """The time-loss grid for one leg. `eta` = the forward route's arrival at the mark (the
    reverse run's clock starts there). `tack_s` = seconds a tack/gybe costs (None = the router's,
    `optimizer.tack_cost_s()`: the boat's own on an optimize run). Returns a dict for the map, or
    None when the grid finds no way from start to mark (blocked, or no wind). `lines` (#479): the
    reverse run looks further back, and the dict adds `to_mark_min`, minutes to the mark from
    each node (null where the reverse run didn't reach)."""
    from . import optimizer as OPT
    tack_s = OPT.tack_cost_s() if tack_s is None else float(tack_s)
    g = _Grid(slat, slon, dlat, dlon, cells=cells)
    at, speed = _physics(wf, P, cur, waves, helm_factor, wave_coeffs, wave_uniform_hs)
    env = _cached(g, at)
    edges = _edges(g, obstacles)
    vtop = _speed_bound(P, helm_factor, cur)
    vmax = (lambda: vtop) if vtop else None       # boat top speed + the field's strongest current
    ctop = _current_bound(cur)
    src, dst = g.snap(slat, slon), g.snap(dlat, dlon)
    leg_s = max(600.0, float(eta) - float(t0))
    # the router's per-leg step (route_leg's dt_h): how long a becalmed boat waits before retrying
    direct = math.hypot((dlat - slat) * 60.0, (dlon - slon) * g.kx)
    wait_s = min(1.0, max(0.15, direct / 40.0)) * 3600.0
    drift = _Drift(g, obstacles, env, speed, edges, wait_s, cmax_kn=ctop)
    fw = _forward(edges, env, speed, src, float(t0), float(t0) + 3.0 * leg_s, tack_s, wait_s,
                  vmax=vmax, drift=drift)
    # A departure from v long before the forward run can even get there is no use: v's loss would
    # be past the cap (its slack is at least fw - bw, and the best point's slack is at most the
    # mark's). Chains through such a departure would start before the boat could; dropping them
    # bounds the departure search (a long calm would otherwise search it all).
    fmin = {}
    for (n, _s), t in fw.items():
        if t < fmin.get(n, math.inf):
            fmin[n] = t
    fw_dst = fmin.get(dst)
    span_min = max(cap_min, LINES_SPAN_MIN, 0.25 * leg_s / 60.0) if lines else cap_min
    margin = span_min * 60.0 + max(0.0, (fw_dst or float(eta)) - float(eta)) + tack_s + BUCKET_S
    bw = _reverse(edges, env, speed, dst, float(eta), float(eta) - 3.0 * leg_s, tack_s,
                  vmax=vmax, drift=drift,
                  floor_at=lambda v: fmin[v] - margin if v in fmin else math.inf)
    slack = _slack(fw, bw, tack_s)
    bw_src = max((t for (n, _s), t in bw.items() if n == src), default=None)
    if fw_dst is None or bw_src is None or not slack:
        return None
    base = min(slack.values())
    ddir, dkn = wind_change(at, slat, slon, dlat, dlon, float(t0), float(eta))
    loss = [None] * (g.nx * g.ny)
    for (i, j), s in slack.items():
        # "here" = within one cell: the best of this node and the neighbours it can sail straight
        # to. On a grid a beat's close-hauled diagonals reach only every other node; the rest
        # paid a parity detour twice (there and back), a checkerboard of ~7 min that isn't real.
        near = [slack[v] for v, _nm, _b in edges.get((i, j), ())
                if abs(v[0] - i) + abs(v[1] - j) == 1 and v in slack]
        m = (min([s] + near) - base) / 60.0
        if m <= cap_min:
            loss[j * g.nx + i] = round(m, 1)
    widths = {}
    for b in BANDS_MIN:            # mean width of each band: its area over the leg's length
        n = sum(1 for v in loss if v is not None and v <= b)
        direct = max(g.cell, math.hypot((dlat - slat) * 60.0, (dlon - slon) * g.kx))
        widths[str(b)] = round(n * g.cell * g.cell / direct, 2)
    extra = {"to_mark_min": _to_mark(g, bw, edges, float(eta))} if lines else {}
    return {
        **extra,
        "lat0": round(g.lat0, 6), "lon0": round(g.lon0, 6),
        "dlat": round(g.dlat_deg, 7), "dlon": round(g.dlon_deg, 7),
        "nx": g.nx, "ny": g.ny, "cell_nm": round(g.cell, 3),
        "loss_min": loss,                         # row-major from the south-west node; null = > cap
        "grid_minutes": round((fw_dst - float(t0)) / 60.0, 1),
        "reverse_minutes": round((float(eta) - bw_src) / 60.0, 1),   # the reverse run's leg time
        "tack_s": tack_s,
        # how much the wind changes over the leg: past ROUGH_* the band is only a rough guide
        "wind_change": {"dir_deg": ddir, "kn": dkn},
        "rough": ddir > ROUGH_DIR_DEG or dkn > ROUGH_KN,
        "width_nm": widths,                       # mean width of the 5/10/20-min band
    }


def _to_mark(g, bw, edges, eta):
    """Minutes to the mark from each node (row-major from the south-west, None = not reached):
    eta - the latest departure on either tack. "Here" is within one cell, as for the band: the
    best of the node and the neighbours it sails straight to (else a beat's grid parity makes a
    checkerboard and the lines zig-zag)."""
    late = {}
    for (n, _s), t in bw.items():
        if t > late.get(n, -math.inf):
            late[n] = t
    out = [None] * (g.nx * g.ny)
    for (i, j), t in late.items():
        near = [late[v] for v, _nm, _b in edges.get((i, j), ())
                if abs(v[0] - i) + abs(v[1] - j) == 1 and v in late]
        out[j * g.nx + i] = round((eta - max([t] + near)) / 60.0, 1)
    return out


def line_step_min(route_min):
    """The reverse lines' spacing (min) for a route this long: 15 min up to 4 h, 30 up to 12 h,
    60 up to 36 h, else 120. Enough lines to read, not a smear."""
    h = max(0.0, float(route_min or 0.0)) / 60.0
    return next(step for top, step in LINE_STEPS if h <= top)


def contours(vals, nx, ny, levels):
    """Marching squares over a row-major grid (None = a hole: cells touching one are skipped).
    Returns {level: [polyline, ...]}, each polyline [(x, y), ...] in grid units (x = column,
    y = row), joined end to end across cells. A saddle cell is split by its centre value."""
    out = {}
    for lev in levels:
        segs = []
        for j in range(ny - 1):
            for i in range(nx - 1):
                a, b = vals[j * nx + i], vals[j * nx + i + 1]
                d, c = vals[(j + 1) * nx + i], vals[(j + 1) * nx + i + 1]
                if a is None or b is None or c is None or d is None:
                    continue
                # the cell's edges: key, its two corners (value, point)
                sides = (("h", i, j, a, b, (i, j), (i + 1, j)),            # bottom
                         ("v", i + 1, j, b, c, (i + 1, j), (i + 1, j + 1)),  # right
                         ("h", i, j + 1, d, c, (i, j + 1), (i + 1, j + 1)),  # top
                         ("v", i, j, a, d, (i, j), (i, j + 1)))            # left
                cut = {}
                for k, (kind, ei, ej, v0, v1, p0, p1) in enumerate(sides):
                    if (v0 >= lev) != (v1 >= lev):
                        f = (lev - v0) / (v1 - v0)
                        cut[k] = ((kind, ei, ej),
                                  (p0[0] + f * (p1[0] - p0[0]), p0[1] + f * (p1[1] - p0[1])))
                if len(cut) == 2:
                    segs.append(tuple(cut.values()))
                elif len(cut) == 4:
                    # a and c are on one side, b and d on the other: the centre decides which
                    # pair is joined through the middle
                    if ((a + b + c + d) / 4.0 >= lev) == (a >= lev):
                        segs += [(cut[0], cut[1]), (cut[2], cut[3])]     # cut off b, cut off d
                    else:
                        segs += [(cut[0], cut[3]), (cut[1], cut[2])]     # cut off a, cut off c
        out[lev] = _join(segs)
    return out


def _join(segs):
    """Segments [((key, pt), (key, pt))] sharing edge keys -> polylines [[pt, ...]]."""
    at = {}
    for n, (p, q) in enumerate(segs):
        at.setdefault(p[0], []).append(n)
        at.setdefault(q[0], []).append(n)
    used = [False] * len(segs)
    lines = []

    def walk(n, frm):
        """Follow segment n leaving through endpoint `frm`: the points past it, in order."""
        pts = []
        while True:
            used[n] = True
            p, q = segs[n]
            nxt = q if p[0] == frm else p
            pts.append(nxt[1])
            more = [m for m in at[nxt[0]] if not used[m]]
            if not more:
                return pts
            n, frm = more[0], nxt[0]

    for n in range(len(segs)):
        if used[n]:
            continue
        p, q = segs[n]
        fwd = walk(n, p[0])                    # from p through q onwards
        back = []
        more = [m for m in at[p[0]] if not used[m]]
        if more:
            back = walk(more[0], p[0])         # from p the other way
        lines.append(list(reversed(back)) + [p[1]] + fwd)
    return lines


def leg_lines(leg, offset_min, step_min):
    """One leg's reverse lines: [{min, path: [[lat, lon], ...]}] where the time to finish
    (`to_mark_min` + `offset_min`, the rest of the course after this mark) is a whole number
    of `step_min`. Lines of one point are dropped."""
    vals = [None if v is None else v + offset_min for v in leg["to_mark_min"]]
    have = [v for v in vals if v is not None]
    if not have:
        return []
    lo = math.ceil(min(have) / step_min) * step_min
    levels = []
    lev = lo
    while lev <= max(have):
        levels.append(lev)
        lev += step_min
    out = []
    for lev, polys in contours(vals, leg["nx"], leg["ny"], levels).items():
        for pl in polys:
            if len(pl) < 2:
                continue
            out.append({"min": round(lev), "path": [
                [round(leg["lat0"] + y * leg["dlat"], 5), round(leg["lon0"] + x * leg["dlon"], 5)]
                for x, y in pl]})
    return out


LINES_INCOMPLETE = "Reverse lines need a complete route."


def course_result(mode, wf, P, legs, start_epoch, finish_epoch, complete=True, **kw):
    """The route result's keys for an opt-in `mode` (#379, #479): True or "band" -> `criticality`
    (the time-loss band); "lines" -> `reverse_lines`; "both" -> both. `legs` None (no land check)
    -> the asked keys with None. Lines: per leg, the time to finish at each node and its contour
    lines every `step_min`. Never on the boat: the Orin's re-route doesn't ask (RRS 41).
    `complete` False (the route stopped short of a mark): no lines, just a note. `finish_epoch`
    is then where the route stalled, and time to that is not time to finish."""
    mode = "band" if mode is True else mode
    if mode not in MODES:
        return {}
    band, lines = mode in ("band", "both"), mode in ("lines", "both")
    out = {}
    if lines and not complete:
        out["reverse_lines"] = {"note": LINES_INCOMPLETE, "legs": []}
        lines = False
        if not band:
            return out
    res = course_bands(wf, P, legs, lines=lines, **kw) if legs is not None else None
    if band:
        out["criticality"] = None if res is None else dict(
            res, legs=[{k: v for k, v in lg.items() if k != "to_mark_min"} for lg in res["legs"]])
    if lines:
        if res is None:
            out["reverse_lines"] = None
            return out
        step = line_step_min((float(finish_epoch) - float(start_epoch)) / 60.0)
        rl = []
        for lg, src in zip(res["legs"], [legs[lg["leg"]] for lg in res["legs"]]):
            off = (float(finish_epoch) - float(src["eta"])) / 60.0      # the rest of the course
            ttf = [None if v is None else round(v + off, 1) for v in lg["to_mark_min"]]
            rl.append({"leg": lg["leg"], "to": lg.get("to"),
                       "lat0": lg["lat0"], "lon0": lg["lon0"], "dlat": lg["dlat"],
                       "dlon": lg["dlon"], "nx": lg["nx"], "ny": lg["ny"],
                       "to_finish_min": ttf,       # row-major from the south-west; null = not reached
                       "lines": leg_lines(lg, off, step)})
        out["reverse_lines"] = {"step_min": step, "finish_epoch": round(float(finish_epoch)),
                                "legs": rl}
    return out


def course_bands(wf, P, legs, cur=None, waves=None, helm_factor=1.0, wave_coeffs=None,
                 wave_uniform_hs=None, cells=CELLS, lines=False):
    """Bands for every routed leg. `legs` = [{to, slat, slon, t0, dlat, dlon, eta, obstacles}],
    as the optimizer routed them. A leg that fails is left out (logged), never the route."""
    out = []
    for k, lg in enumerate(legs):
        try:
            b = leg_band(wf, P, lg["slat"], lg["slon"], lg["t0"], lg["dlat"], lg["dlon"], lg["eta"],
                         obstacles=lg.get("obstacles"), cur=cur, waves=waves,
                         helm_factor=helm_factor, wave_coeffs=wave_coeffs,
                         wave_uniform_hs=wave_uniform_hs, cells=cells, lines=lines)
        except Exception as exc:  # noqa: BLE001 — a band is a bonus; the route stands without it
            print(f"[criticality] leg {k}: {type(exc).__name__}: {exc}", flush=True)
            b = None
        if b:
            b.update({"leg": k, "to": lg.get("to")})
            out.append(b)
    return {"bands_min": list(BANDS_MIN), "cap_min": CAP_MIN, "legs": out}

"""Lab-1 optimizer core — isochrone routing over a RaceDefinition course through a WindField.

Self-contained (no agent package): given a course's ordered marks, the boat polars and a multi-model
`WindField`, it routes leg-by-leg with the classic isochrone method — fan every heading over a short
time step, advance each by the polar boatspeed at the local TWA, prune to the outer envelope, repeat
until the envelope lays the mark, then backtrack the optimal path (which naturally tacks upwind /
gybes downwind). It samples the wind field's per-point confidence along the route so the briefing can
honestly flag where the models disagree.

Output = ONE optimal route + per-leg summary + a route-wide confidence + an Opus-written briefing.
Lab-2 will fan this across ensemble members/scenarios into a branching playbook; Lab-1 is the core.
RRS 41: this is pre-race cloud homework, frozen at the gun.
"""
from __future__ import annotations

import contextlib
import contextvars
import math
import os
import time

from shared import race_def
from shared.windphrase import agree_word
from shared import route_limits as RL
from shared import laylines as LL
from shared import polar as SPOL
from shared.boat_polar import NO_POLAR
from . import polars as POL
from . import sailplan
from shared import sail_vocab
from shared import chart_route as CR

HSTEP = 12          # heading fan resolution (deg)
SECTOR = 3.0        # isochrone pruning bucket (deg of bearing from leg start)
API_KEY = os.environ.get("ANTHROPIC_API_KEY")
COVERAGE_MIN = float(os.environ.get("GRIB_COVERAGE_MIN", "0.6"))   # below this → degraded route
# #203 (the Lab side of #156): a point no forecast reaches borrows the nearest covered point's wind
# within this many nm (the boat's limit, same env); past it there is no wind and no route there
FILL_NM = float(os.environ.get("C4_FORECAST_FILL_NM", "10"))
GAPS_FILLED = "Forecast gaps filled from nearby."
ROUTE_CONE_DEG = float(os.environ.get("ROUTE_CONE_DEG", "120"))    # prune headings >this° off the mark
TACK_COST_S = float(os.environ.get("ROUTE_TACK_COST_S", "30"))     # time a tack/gybe costs (anti-over-tack)
# ...unless the boat's profile gives its own (`tack_cost_s`, #305; `peel_cost_s` + `peel_hold_tol`,
# #483): set for one run by `boat_costs` / `boat_tack_cost` (or optimize_course's kwargs), read by
# `tack_cost_s()`, `peel_cost_s()` and `peel_hold_tol()`. None = the env default.
_BOAT_COSTS = contextvars.ContextVar("route_boat_costs", default={})


def tack_cost_s():
    """Seconds a tack/gybe costs on this run: the boat's own, else ROUTE_TACK_COST_S."""
    v = _BOAT_COSTS.get().get("tack")
    return TACK_COST_S if v is None else v


def peel_cost_s():
    """Seconds a sail change costs on this run: the boat's own, else ROUTE_PEEL_COST_S."""
    v = _BOAT_COSTS.get().get("peel")
    return PEEL_COST_S if v is None else v


def peel_hold_tol():
    """How far the sail up may fall off the best sail before a change: the boat's, else env."""
    v = _BOAT_COSTS.get().get("peel_tol")
    return PEEL_HOLD_TOL if v is None else v


def _cost(v, hi=None):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f >= 0 and (hi is None or f <= hi) else None


@contextlib.contextmanager
def boat_costs(tack_s=None, peel_s=None, peel_tol=None):
    """Route everything inside on this boat's tack + sail-change costs (None = keep the current)."""
    new = {k: v for k, v in (("tack", _cost(tack_s)), ("peel", _cost(peel_s)),
                             ("peel_tol", _cost(peel_tol, 1.0))) if v is not None}
    tok = _BOAT_COSTS.set({**_BOAT_COSTS.get(), **new}) if new else None
    try:
        yield
    finally:
        if tok is not None:
            _BOAT_COSTS.reset(tok)


def boat_tack_cost(seconds):
    """Route everything inside on this boat's tack cost (None = keep the current one)."""
    return boat_costs(tack_s=seconds)


# Router wind + wave limits (#474, shared/route_limits.py). The boat's own are set for a run by
# `boat_limits` (or optimize_course's `route_limits`); optimize_course lays the race's override
# (definition["route_limits"]) on top into `_RUN_LIMITS`, which route_leg reads. Empty = no limits:
# the route is exactly what it was. A step that breaks one isn't sailed (like land), unless a node
# has no other way on: then it sails it, with ROUTE_LIMIT_PEN x the step's distance on its prune
# score. A leg with no way inside the limits is routed again breaking them, and says so.
_BOAT_LIMITS = contextvars.ContextVar("route_boat_limits", default={})
_RUN_LIMITS = contextvars.ContextVar("route_run_limits", default={})
LIMIT_PEN = float(os.environ.get("ROUTE_LIMIT_PEN", "1.0"))
# generations with no gain on the mark while the limits turn steps away = no way inside them
LIMIT_STALL_GENS = int(os.environ.get("ROUTE_LIMIT_STALL_GENS", "30"))
LIMIT_SAMPLE_NM = float(os.environ.get("ROUTE_LIMIT_SAMPLE_NM", "0.5"))   # board check spacing


@contextlib.contextmanager
def boat_limits(limits):
    """Route everything inside on this boat's limits (None = keep the current ones, {} = none)."""
    tok = _BOAT_LIMITS.set(RL.clean(limits)) if limits is not None else None
    try:
        yield
    finally:
        if tok is not None:
            _BOAT_LIMITS.reset(tok)


def run_limits():
    """The limits route_leg applies on this run ({} = none)."""
    return _RUN_LIMITS.get()


# The sail chart the run routes on (#501, shared/chart_route.py): the race's lock, else the boat's
# current chart (the caller picks, chart_route.effective). Set for a run by `route_chart` (or
# optimize_course's `sail_chart`); route_leg reads it. None = no chart: the route is exactly what
# it was. With one, a step only flies a sail the chart allows at its wind (the fastest by the
# polar inside an overlap, chart order on a tie); a cell no shape covers flies the polar's
# fastest sail, and the route says so. The old crossover table never picks a sail then.
_RUN_CHART = contextvars.ContextVar("route_sail_chart", default=None)
KEEP = object()        # optimize_course(sail_chart=KEEP): the chart the context already set


@contextlib.contextmanager
def route_chart(chart):
    """Route everything inside on this sail chart (locked or the boat's current one; None: none)."""
    ok = CR.routable(chart)
    tok = _RUN_CHART.set(CR.Rule(ok) if ok else None)
    try:
        yield
    finally:
        _RUN_CHART.reset(tok)


def run_chart():
    """The chart rule route_leg applies on this run (None = none)."""
    return _RUN_CHART.get()


ISO_CURVES = int(os.environ.get("ROUTE_ISO_CURVES", "10"))         # frontier polylines emitted per leg (viz)
ISO_PTS = int(os.environ.get("ROUTE_ISO_PTS", "60"))               # max points kept per frontier curve
ISO_MAX = int(os.environ.get("ROUTE_ISO_MAX", "80"))               # cap on total frontier curves in a result
LAYLINE_NM = float(os.environ.get("ROUTE_LAYLINE_NM", "10"))       # max layline draw length (nm)
# Mark-approach fidelity — stop the route sailing PAST a mark and doubling back (the "north of the
# mark then south then around" zig-zag), and leave port/starboard marks on the legal side:
LAYLINE_GATE = os.environ.get("ROUTE_LAYLINE_GATE", "1").strip().lower() in ("1", "true", "yes", "on")
OVERSTAND_NM = float(os.environ.get("ROUTE_OVERSTAND_NM", "0.5"))   # reject candidates this far PAST the mark on the up/down-wind axis
# ...but only this close to the mark (#256): the gate is for the final approach (no orbiting past
# the mark). Farther off, "past the mark" along the wind axis can be the only way in: Bayview Shore,
# wind 016, the Mackinac finish is reached up the channel from the east, and the gate shut it (no
# route at any wind speed). At 3 nm it still did; at 1 nm every Shore/016 case finishes.
OVERSTAND_RADIUS_NM = float(os.environ.get("ROUTE_OVERSTAND_RADIUS_NM", "1.0"))
ON_MARK_NM = 0.002     # a node this near the mark is on it: the close-out sails nothing more (#429)
ROUND_OFFSET_NM = float(os.environ.get("ROUTE_ROUND_OFFSET_NM", "0.10"))  # standoff to the correct side at a port/stbd rounding mark (nm)
# --- finish/mark over-tack ("scramble") fixes (routing fidelity 2e) — each env-flagged for A/B ---
def _flag(name, default="1"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")
# #1 LAYLINE COMMIT: once a node can lay the mark (bears more than the VMG angle off the wind axis),
# drop the opposite-tack headings so it sails the layline instead of free-tacking up to the mark.
LAYLINE_COMMIT = _flag("ROUTE_LAYLINE_COMMIT")
# WIND-OVER-WATER (2d lever b): index the polar by the wind the boat feels over the WATER (ground wind
# − current), not the ground wind. Default ON; a no-op wherever there's no current, so it's safe.
WIND_OVER_WATER = _flag("ROUTE_WIND_OVER_WATER")
# below this boat speed (kn) a heading counts as unsailable: the layline commit never keeps only those
MIN_SAIL_KN = 0.3
LAYLINE_COMMIT_EPS = float(os.environ.get("ROUTE_LAYLINE_COMMIT_EPS", "2.0"))  # deg slack before committing
# LAYLINE TACK (#66): also offer the step that tacks exactly on the layline (see route_leg); on a run,
# the step that gybes on it (#410).
LAYLINE_TACK = _flag("ROUTE_LAYLINE_TACK")
# BEAT TO-GO (#66): on a beat leg the prune ranks by distance to go along the VMG boards, not the
# straight line to the mark (see _beat_dist_nm). A run does the same along its VMG gybing boards (#410).
BEAT_TOGO = _flag("ROUTE_BEAT_TOGO")
LAYLINE_TACK_MARGIN = float(os.environ.get("ROUTE_LAYLINE_TACK_MARGIN_DEG", "0.5"))  # deg past the layline
LAYLINE_COMMIT_NM = float(os.environ.get("ROUTE_LAYLINE_COMMIT_NM", "10.0"))   # only commit within this of the mark (final approach; play shifts farther out)
# #2 CUMULATIVE TACK COST: the maneuver cost accrues along the whole path (not a one-step haircut), so
# repeated alternation genuinely loses ground in the prune + ETA — not just a ~5% per-step nudge.
TACK_CUMULATIVE = _flag("ROUTE_TACK_CUMULATIVE")
# What a tack costs in the PRUNE ranking (#410): the boat's real tack cost (what the ETA carries) plus a
# small margin. It used to be a fixed 300 s regularizer (10x the real cost) to stop the upwind
# staircase, from before the prune ranked a beat by its distance to go along the VMG boards and priced
# the tack a node still owes (#66). With those (now on runs too) a steady beat or run tacks once
# without it, and the 300 s threw away good branches: a boat that gybes on the layline lost to one
# sailing deep that gybes on the closing board (which never paid it), and a header worth less than
# 300 s wasn't tacked on. The margin: where the steps happen to end moves an arrival by up to about a
# minute (a 30 nm steady beat came out 32 s faster with an extra tack, purely from that), so a tack
# has to win by more than that noise. ROUTE_TACK_PRUNE_S overrides the whole price (seconds).
TACK_PRUNE_MARGIN_S = float(os.environ.get("ROUTE_TACK_PRUNE_MARGIN_S", "60"))
_tp = os.environ.get("ROUTE_TACK_PRUNE_S", "").strip()
TACK_PRUNE_S = float(_tp) if _tp else None
# The low-maneuver variant (`maneuver_prune_mult` != 1, Playbook v2 Phase C) wants to avoid tacks much
# harder than they cost: it multiplies this fixed base (the old regularizer) rather than the real cost,
# so it still trades time for fewer tacks in shifty air (×4 the real 30 s didn't cut a single tack).
LOWMAN_TACK_PRUNE_S = float(os.environ.get("ROUTE_LOWMAN_TACK_PRUNE_S", "300"))
# #3 POSITION PRUNE NEAR MARK: within MARK_PRUNE_NM of the mark, bucket the isochrone prune by POSITION
# (a small lat/lon cell) instead of bearing-from-start, so near-colocated opposite-tack nodes compete
# and the least-penalized one wins (kills the both-boards-survive weave on the final approach).
MARK_POS_PRUNE = _flag("ROUTE_MARK_POS_PRUNE")
MARK_PRUNE_NM = float(os.environ.get("ROUTE_MARK_PRUNE_NM", "6.0"))
MARK_PRUNE_CELL_NM = float(os.environ.get("ROUTE_MARK_PRUNE_CELL_NM", "0.25"))
# ROOT-CAUSE FIX for the mark-approach scramble: the legacy isochrone prunes by distance-FROM-START
# bucketed by bearing-from-start — which rewards sailing sideways (oversail) and lets BOTH tacks survive
# every generation (the weave). DMG_PRUNE instead ranks each candidate by distance MADE GOOD toward the
# mark and buckets by CROSS-TRACK LANE (lateral offset from the start→mark rhumb), so the frontier is one
# leading node per lane and a beat converges to a single tack to the layline. Supersedes MARK_POS_PRUNE.
DMG_PRUNE = _flag("ROUTE_DMG_PRUNE")
LANE_NM = float(os.environ.get("ROUTE_LANE_NM", "0.5"))   # cross-track lane width for the DMG prune (nm)
# --- progress monotonicity (the "circles/zig-zags at marks" fix) -------------------------------
# In near-drifting, ROTATING air the time-optimal isochrone path can genuinely LOOP (sail away to
# meet the new breeze), and with boatspeed ~1-3 kn broad regions of the frontier are near-equal so
# the winning node is arbitrary — the crew gets a self-crossing scribble on a low-confidence
# forecast. MONOTONE forbids giving back progress: a candidate is rejected once it is more than
# BACKTRACK_NM farther from the mark than the CLOSEST its own path has already been. Legitimate
# excursions survive (a beat/run gains ground on every board; layline overshoot ≪ the slack), and a
# node whose whole fan is monotone-blocked is re-expanded WITHOUT the gate (fail-open, mirroring the
# cone-gate reopen) so obstacle detours and being swept backward by a foul current still work.
MONOTONE = _flag("ROUTE_MONOTONE")
BACKTRACK_NM = float(os.environ.get("ROUTE_BACKTRACK_NM", "5.0"))   # max give-back toward the mark (nm)
# --- adaptive ENDGAME step (the other half of the loops fix) -----------------------------------
# The per-leg time step is sized to the LEG (a 120 nm leg steps ~1 h ≈ 4 nm in light air), so once
# the boat is a couple of nm from the mark EVERY step overshoots — the search can only orbit the
# mark in quantized hops until one lands close (the drawn "circles at the mark"). ENDGAME shrinks
# each generation's dt as the frontier nears the mark (step ≈ remaining/4 at light-air speeds), so
# the final approach is solved at fine resolution and the closing board fetches via the direct-lay.
ENDGAME_DT = _flag("ROUTE_ENDGAME_DT")
ENDGAME_DIV = float(os.environ.get("ROUTE_ENDGAME_DIV", "16"))   # gen dt = dist-to-mark / DIV (h)
ENDGAME_DT_MIN = float(os.environ.get("ROUTE_ENDGAME_DT_MIN", "0.15"))   # dt floor (h)
# --- sail-aware routing (routing fidelity 2g) --------------------------------
# The route's SPEED is already sail-optimal (the envelope IS the max-over-sails speed), but the boat
# can't peel for free: a sail change costs crew time + a momentary slow-down, and a smart crew HOLDS a
# sub-optimal sail through a marginal crossover rather than peel for 0.2 kn. SAIL_AWARE carries the
# current sail in the isochrone node state and, per step, weighs HOLDING the current sail (its OWN —
# slower-off-optimal — per-sail polar) vs PEELING to the envelope-optimal sail (full speed, but a peel
# cost). So the route peels (like it tacks) only when it genuinely pays, and the sail plan reflects the
# sails actually flown. Off (or no per-sail polars) → routes on the envelope exactly as before.
# --- realized (achievable) speed: helm skill + sea state (routing fidelity 2d lever d, fuzzy baseline)
# The ORC polar is a FLAT-WATER, perfectly-sailed target; the boat never quite makes it. realized_stw =
# polar_stw × HELM factor (boat-level, the crew's % of polar) × WAVE factor (sea state, by point of sail
# — a head sea hurts most, a following sea least). Route on this ACHIEVABLE speed; the gap to the polar
# is a coaching number. Default no-op (helm 1.0 + flat water), so disabled ⇒ behaviour unchanged. The
# wave MODEL lives here (source-agnostic — Zero/Constant now, a real Great-Lakes provider in phase 2).
# CONSERVATIVE first-cut coefficients — deliberately UNDER-correct (better than distorting the route on
# an uncalibrated guess). They're priors to be CALIBRATED from the boat's realized-polar archive (Lab-4
# loop), not trusted as-is. A low-Hs DEADBAND keeps small chop from perturbing the route at all, and the
# FLOOR caps the extreme. Per-meter slopes apply to Hs ABOVE the deadband.
WAVE_HS_DEADBAND = float(os.environ.get("ROUTE_WAVE_HS_DEADBAND", "0.5"))  # m of sea state with NO penalty
WAVE_K_UP = float(os.environ.get("ROUTE_WAVE_K_UP", "0.04"))        # frac speed lost per m Hs (above deadband), beating
WAVE_K_REACH = float(os.environ.get("ROUTE_WAVE_K_REACH", "0.025"))  # reaching
WAVE_K_DOWN = float(os.environ.get("ROUTE_WAVE_K_DOWN", "0.01"))     # running (a following sea barely hurts)
WAVE_FLOOR = float(os.environ.get("ROUTE_WAVE_FLOOR", "0.6"))       # never degrade below this fraction
# RESHAPE GATE — a spatially-varying sea state can RESHAPE the route (bend toward calmer water), not just
# tax the ETA. On a single-model, uncalibrated wave field that reshaping can be spurious, so we gate it:
# `auto` (default) reshapes ONLY when the sea is materially non-uniform over the course (a near-uniform
# field can't be routed around anyway → apply a UNIFORM mean-Hs penalty: honest ETA, geometry unchanged);
# `on` always reshapes (local Hs per node); `off` never does (uniform mean Hs → ETA-only). Conservative:
# under-correcting the geometry beats bending the route on a field we don't trust.
WAVE_RESHAPE_MODE = os.environ.get("ROUTE_WAVE_RESHAPE", "auto").strip().lower()
WAVE_RESHAPE_MIN_SPREAD = float(os.environ.get("ROUTE_WAVE_RESHAPE_MIN_SPREAD", "0.5"))  # m of P10–P90 Hs spread
SAIL_AWARE = _flag("ROUTE_SAIL_AWARE")
PEEL_COST_S = float(os.environ.get("ROUTE_PEEL_COST_S", "90"))      # clock a sail peel costs (honest ETA)
# Prune regularizer: a one-off per-peel penalty into the path score so the isochrone
# disfavors a course that needs an extra peel for ~equal gain — decoupled from the ETA cost above.
PEEL_PRUNE_S = float(os.environ.get("ROUTE_PEEL_PRUNE_S", "180"))
# Hysteresis: hold a sub-optimal sail until it's THIS fraction off the optimal sail's speed, then peel.
# A dead-band across the crossover so the route doesn't thrash on noise / a wind clocking past a boundary
# (you peel A3→S1 only when the S1 is materially faster, not for the first 0.1 kn). > this → peel.
PEEL_HOLD_TOL = float(os.environ.get("ROUTE_PEEL_HOLD_TOL", "0.06"))
SAIL_DOMAIN_MARGIN = float(os.environ.get("ROUTE_SAIL_DOMAIN_MARGIN", "5"))  # deg slack on a sail's rated TWA domain


# --- geometry ----------------------------------------------------------------
def _wrap180(d):
    return ((d + 180) % 360) - 180


def _hav_nm(lat1, lon1, lat2, lon2):
    R = 3440.065
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1, math.sqrt(a)))


def _bearing(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _advance(lat, lon, brg, dist_nm):
    b = math.radians(brg)
    return (lat + dist_nm * math.cos(b) / 60.0,
            lon + dist_nm * math.sin(b) / (60.0 * max(0.1, math.cos(math.radians(lat)))))


def _wind_over_water(tws, twd, cset, cdrift):
    """Wind-over-water 2nd-order correction (routing-fidelity 2d lever b). The boat sails relative to
    the WATER it floats on, not the ground; the forecast wind is ground-referenced. In a current the
    water (and boat) drift at (set, drift), so the wind the sails actually feel is the ground wind MINUS
    the current vector — `W_water = W_ground − C`. Returns the over-water (tws, twd) so the polar is
    indexed by the TWA/TWS the boat truly sails. (The displacement still adds the current's drift over
    the ground separately — that's the 1st-order crab already in route_leg.) No current → unchanged."""
    if not WIND_OVER_WATER:
        return tws, twd
    return LL.wind_over_water(tws, twd, cset, cdrift)   # one formula, shared with the engine (#390)


_R_NM = 3440.065


def _xtrack_nm(slat, slon, dlat, dlon, plat, plon):
    """Signed cross-track distance (nm) of point p from the start→dest great circle (sign = side)."""
    R = _R_NM
    d13 = _hav_nm(slat, slon, plat, plon) / R
    if d13 <= 0:
        return 0.0
    dth = math.radians(_bearing(slat, slon, plat, plon) - _bearing(slat, slon, dlat, dlon))
    return math.asin(max(-1.0, min(1.0, math.sin(d13) * math.sin(dth)))) * R


# --- polars ------------------------------------------------------------------
def _polar_speed(P, tws, twa):
    """Polar boatspeed at (tws, twa), interpolated on the grid (`shared.polar`): linear in TWA within
    a row and in TWS between rows, 0 below the beat angle, scaled toward 0 under the lowest row."""
    return SPOL.lookup(P, tws, twa)


def _crab_onto(bmark, c_perp, speed_at, iters=20, tol_deg=0.05, hdg0=None):
    """Heading through the water that holds a ground track of `bmark` against a cross current
    `c_perp` (+ = sets to the right). `speed_at(hdg)` returns (speed, extra) for that heading, or
    None when it can't sail it. Speed depends on the crab angle and vice versa, so iterate; returns
    (hdg, speed, crab, extra) once the heading settles AND its own speed was priced, else None — an
    unsettled last step can land inside the no-go zone with a speed nobody looked up. `hdg0` is the
    first guess (default: the bearing itself, which in a cross current can sit in the no-go zone
    though the crabbed heading doesn't). A strong stream near the no-go edge settles slowly (each
    step closes only part of the gap), hence the 20 steps (#427: 6 gave up on a lay that exists)."""
    hdg = bmark if hdg0 is None else hdg0
    for _ in range(iters):
        got = speed_at(hdg)
        if got is None or got[0] < 0.3 or abs(c_perp) >= got[0]:
            return None
        crab = math.degrees(math.asin(-c_perp / got[0]))
        new = (bmark + crab) % 360
        if abs(_wrap180(new - hdg)) < tol_deg:
            fin = speed_at(new)
            if fin is None or fin[0] < 0.3 or abs(c_perp) >= fin[0]:
                return None
            crab = math.degrees(math.asin(-c_perp / fin[0]))
            return new, fin[0], crab, fin[1]
        hdg = new
    return None


def _two_boards(dx, dy, h1, h2, sp, cx=0.0, cy=0.0, min_gs=0.3):
    """Two boards over the ground to a point (dx, dy) nm (east, north) away: heading `h1` then
    `h2` through the water at `sp` kn each, in a current (cx, cy) kn. Each board's ground velocity
    is the boat's plus the current's; the tack point is where the first board's track meets the
    second's back from the mark (flat earth: this is for the last ~0.05 nm). Returns (hours on
    board 1, hours on board 2), or None when a board would have to be sailed backwards (the mark is
    outside the two tracks) or makes under `min_gs` kn over the ground. Swapping the boards swaps
    the hours: the order changes the tack point, not the time."""
    g = [(sp * math.sin(math.radians(h)) + cx, sp * math.cos(math.radians(h)) + cy) for h in (h1, h2)]
    det = g[0][0] * g[1][1] - g[0][1] * g[1][0]
    if abs(det) < 1e-9:
        return None
    t1 = (dx * g[1][1] - dy * g[1][0]) / det
    t2 = (g[0][0] * dy - g[0][1] * dx) / det
    if t1 < -1e-9 or t2 < -1e-9:
        return None
    if any(t > 1e-9 and math.hypot(gx, gy) < min_gs for t, (gx, gy) in ((t1, g[0]), (t2, g[1]))):
        return None
    return max(0.0, t1), max(0.0, t2)


_VMG_CACHE = {}


def _vmg_twa_cached(P, tws, pos):
    """`shared.polar.vmg_twa` on table `P`, memoized per (table, TWS to 0.1 kn, beat/run) — the
    router asks for it at every node of every generation."""
    rows = SPOL.rows_for(P)
    if not rows or tws is None:
        return None
    k = (id(rows), round(float(tws), 1), pos)
    hit = _VMG_CACHE.get(k)
    if hit is None or hit[0] is not rows:          # the rows ref guards against a recycled id
        if len(_VMG_CACHE) > 20000:
            _VMG_CACHE.clear()
        hit = _VMG_CACHE[k] = (rows, SPOL.vmg_twa(rows, k[1], pos))
    a = hit[1]
    if a is not None and pos == "beat":
        # the cache is keyed to 0.1 kn; never hand back an angle inside THIS wind's no-go edge
        a = max(a, SPOL.min_twa(rows, float(tws)))
    return a


def _wave_factor(hs, twa, coeffs=None):
    """Speed-retention fraction (≤1) for a sea state `hs` (m) at this TWA. CONSERVATIVE by design: a
    DEADBAND (small chop costs nothing), then a gentle linear slope on the excess Hs, scaled by point of
    sail (a head sea slows you most, a following sea least), with a FLOOR so it can never run away.
    hs at/below the deadband → 1.0 (no route distortion from ripples). `coeffs` (the active boat's
    Lab-4-calibrated overlay {hs_deadband,k_up,k_reach,k_down,floor}) overrides the ROUTE_WAVE_* env
    priors per-key; None → all priors (unchanged behaviour)."""
    c = coeffs or {}
    db = c.get("hs_deadband", WAVE_HS_DEADBAND)
    eff = hs - db
    if eff <= 0:
        return 1.0
    a = abs(((twa + 180) % 360) - 180)
    if a < 70:
        k = c.get("k_up", WAVE_K_UP)
    elif a < 120:
        k = c.get("k_reach", WAVE_K_REACH)
    else:
        k = c.get("k_down", WAVE_K_DOWN)
    return max(c.get("floor", WAVE_FLOOR), 1.0 - k * eff)


def _realized_factor(hs, twa, helm, coeffs=None):
    """The fraction of the FLAT-WATER polar the boat actually achieves here = helm skill × sea state."""
    return helm * _wave_factor(hs, twa, coeffs)


def _wave_field_stats(waves, marks):
    """Sample the sea state along the course (mark polyline × a few of the field's own times) → mean /
    P10–P90 spread / peak Hs. The spread is the RESHAPE signal: near-uniform → nothing to route around;
    materially variable → bending toward calmer water is meaningful. None when no real field."""
    if waves is None or not getattr(waves, "loaded", False):
        return None
    pts = [(m[2], m[3]) for m in marks if m[2] is not None and m[3] is not None]
    if len(pts) < 2:
        return None
    times = list(getattr(waves, "epochs", []) or [])
    if times:
        times = times[:: max(1, len(times) // 3)][:3]          # up to 3 representative frames
    else:
        times = [0]
    xs = []
    for i in range(len(pts) - 1):
        for f in range(6):
            g = f / 6.0
            lat = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * g
            lon = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * g
            for t in times:
                try:
                    hs = waves.wave_at(lat, lon, t)
                except Exception:
                    hs = None
                if hs is not None:
                    xs.append(hs)
    if not xs:
        return None
    xs.sort()
    n = len(xs)
    p = lambda q: xs[min(n - 1, max(0, int(q * (n - 1))))]
    return {"mean": round(sum(xs) / n, 3), "spread": round(p(0.9) - p(0.1), 3),
            "peak": round(xs[-1], 3), "n": n}


def _wave_reshape_decision(waves, stats):
    """Whether the sea state may RESHAPE the route (local Hs per node) or only tax the ETA (a uniform
    mean-Hs penalty, geometry unchanged). Returns (uniform_hs_or_None, reshape_bool, note). Gated by
    ROUTE_WAVE_RESHAPE (auto|on|off) + the course's Hs spread."""
    if stats is None:
        return (None, False, "no sea-state field")
    if WAVE_RESHAPE_MODE == "on":
        return (None, True, "reshape forced on (local Hs)")
    if WAVE_RESHAPE_MODE == "off":
        return (stats["mean"], False, f"ETA-only (forced) — uniform {stats['mean']:.1f} m Hs")
    if stats["spread"] >= WAVE_RESHAPE_MIN_SPREAD:            # auto
        return (None, True, f"Waves vary {stats['spread']:.1f} m across the course, so they shape the route.")
    return (stats["mean"], False,
            f"Waves are even across the course ({stats['spread']:.1f} m range), so they only slow the boat.")


def _sail_polar_key(sail, rated=(), src=None):
    """The per-sail polar-curve key for a DISPLAY sail; `rated` = the boat's rated sails (its
    curves / crossover inventory). The ORC cert rates ONE headsail; the other jibs (or genoas) are
    the crew's change-downs sharing the upwind slot, so they map to the rated headsail's curve for
    SPEED (the polar can't distinguish them — a jib change is a wind/depower call, not a speed one).
    The Code 0 is the same kind of overlay in the jib slot's light reaching band (the cert doesn't
    rate it) — it reads the headsail curve too, so a jib↔Code 0 relabel is free, not a routing
    peel. Families come from the boat's sail names (shared/sail_vocab.py, #305)."""
    if not sail or sail in rated:
        return sail
    if sail_vocab.family(sail, src) in sail_vocab.HEADSAILS + ("code0",):
        return next((r for r in rated if sail_vocab.family(r, src) in sail_vocab.HEADSAILS), sail)
    return sail


def _sail_domains(SP):
    """{key: (twa_min, twa_max)} rated TWA domain per sail — precomputed once so the hot lookup is O(1)
    instead of scanning the curve. Outside this (± a margin) a sail can't be flown (a kite hard on the
    wind), so its speed is 0 → the router is forced to peel."""
    out = {}
    for k, pts in SP.items():
        twas = [p[1] for p in pts]
        if twas:
            out[k] = (min(twas), max(twas))
    return out


def _sail_speed(SP, dom, sail, tws, twa, src=None):
    """A specific sail's polar boatspeed at (tws, twa) — interpolated on its own curve like the
    envelope (`shared.polar`), 0 outside its rated TWA domain (± SAIL_DOMAIN_MARGIN, held at the edge
    speed inside the margin). This is the speed of HOLDING `sail` here."""
    key = _sail_polar_key(sail, list(SP), src)        # src: the boat's sail_families (#305)
    pts = SP.get(key)
    if not pts:
        return 0.0
    lo, hi = dom.get(key, (0.0, 180.0))
    if twa < lo - SAIL_DOMAIN_MARGIN or twa > hi + SAIL_DOMAIN_MARGIN:
        return 0.0
    return SPOL.lookup(pts, tws, twa, lo_margin=SAIL_DOMAIN_MARGIN)


def _point_of_sail(twa):
    return "beat" if twa < 70 else ("reach" if twa < 130 else "run")


def _vmg_headings(P, tws, twd):
    """The VMG-optimal upwind (beat) and downwind (run) headings at this TWS, as compass headings
    relative to TWD. Injected into the heading fan so the router can sail the TRUE best-VMG tacking/
    gybing angle instead of being limited to the nearest coarse-grid heading — the routing-fidelity-2c
    'VMG gate'. Returns up to 4 headings (port+stbd × upwind+downwind)."""
    out = []
    beat = _vmg_twa_cached(P, tws, "beat")
    run = _vmg_twa_cached(P, tws, "run")
    if beat is not None:
        out += [(twd + beat) % 360, (twd - beat) % 360]
    if run is not None:
        out += [(twd + run) % 360, (twd - run) % 360]
    return out


def _vmg_twa(P, tws, pos):
    """The VMG-optimal TWA (deg off the wind) for a beat or run at this TWS — the half-angle of the
    layline cone. `pos` is 'beat' (upwind) or 'run' (downwind); None for reaches or no polar band."""
    if pos not in ("beat", "run"):
        return None
    return _vmg_twa_cached(P, tws, pos)


def _layline_pair(P, tws, twd, pos, mlat, mlon, length_nm, cset=None, cdrift=None):
    """The two laylines into a mark = the VMG-optimal approach corridor (the lines along which the
    boat, sailing its best beat/run angle on each board, just lays the mark). `pos` is 'beat' or
    'run'; returns up to 2 {tack, twa, pts:[[mlat,mlon],[endlat,endlon]]} extending the reciprocal of
    each VMG sailing heading back from the mark. Reaches have no meaningful laylines → [].
    In a current at the mark (#390) it adds the laylines over the ground (`frame: "ground"`): each
    board's heading through the water (VMG angle off the wind over the water) plus the current,
    the track the boat really makes good. Starboard tack heads TWD - TWA (#41)."""
    if pos not in ("beat", "run"):
        return []
    vmg_twa = _vmg_twa_cached(P, tws, pos)
    if vmg_twa is None:
        return []
    length_nm = max(0.5, min(length_nm, LAYLINE_NM))

    def line(tack, h, twa, frame):
        elat, elon = _advance(mlat, mlon, LL.from_mark(h), length_nm)
        return {"tack": tack, "twa": round(twa), "pos": pos, "frame": frame,
                "pts": [[round(mlat, 5), round(mlon, 5)], [round(elat, 5), round(elon, 5)]]}

    names = {"starboard": "stbd", "port": "port"}
    out = [line(names[t], h, vmg_twa, "water") for t, h in LL.tack_headings(twd, vmg_twa).items()]
    if cdrift and cdrift > 0.05 and cset is not None:
        tws_w, twd_w = _wind_over_water(tws, twd, cset, cdrift)
        twa_w = _vmg_twa_cached(P, tws_w, pos)
        sp = _polar_speed(P, tws_w, twa_w) if twa_w is not None else 0.0
        if sp and sp > 0.3:
            for t, cog in LL.ground_laylines(twd_w, twa_w, sp, cset, cdrift).items():
                if cog is not None:
                    out.append(line(names[t], cog, twa_w, "ground"))
    return out


def _layline_fan(P, tws, twd, pos, bmark, fan):
    """The layline commit (#1) for one node: when the mark (bearing `bmark`) is on or past the
    layline (more than the VMG angle off the wind axis: dead upwind on a beat, dead downwind on a
    run), keep only the headings of the board that lays it. Otherwise `fan` unchanged. Never
    returns only headings the boat can't sail (#257)."""
    half = _vmg_twa(P, tws, pos)
    if half is None:
        return fan

    def sails(h):                  # a heading the boat makes way on (not in the no-go zone)
        return _polar_speed(P, tws, abs(_wrap180(h - twd))) >= MIN_SAIL_KN

    axis = twd if pos == "beat" else (twd + 180.0)
    if pos == "run":
        # the run VMG angle is a TWA (off the wind, ~150°); `off` below is measured from dead
        # DOWNWIND, so the run layline sits 180 - TWA off the axis. Compared as a TWA it never
        # fired (#65).
        half = 180.0 - half
    off = _wrap180(bmark - axis)
    if abs(off) < half - LAYLINE_COMMIT_EPS:
        return fan
    side = 1.0 if off > 0 else -1.0
    committed = [h for h in fan if (1.0 if _wrap180(h - axis) >= 0 else -1.0) == side]
    if pos == "beat" and committed:
        # …and don't FOOT below the mark: a heading lower than the bearing to the mark drops the
        # boat under the layline and costs a tack back (#30 — the honest no-go zone stopped the old
        # lookup "fetching" the mark at 30°). Only headings the boat can sail (#257): a mark just
        # inside the beat angle left only no-go headings, all at speed 0, and the leg stranded.
        above = [h for h in committed if abs(_wrap180(h - axis)) <= abs(off) + 1.0
                 and sails(h)]
        committed = above + [bmark] if above else committed
    if any(sails(h) for h in committed):
        return committed
    # never strand the node (#257): if nothing kept can be sailed, fall back to the heading of the
    # whole fan that closes on the mark fastest (best speed toward it); the fetch heading only when
    # the boat can sail none of them
    live = [h for h in fan if sails(h)]
    if not live:
        return committed or [bmark]
    return [max(live, key=lambda h: _polar_speed(P, tws, abs(_wrap180(h - twd)))
                * math.cos(math.radians(_wrap180(h - bmark))))]


def _vmg_axis(P, tws, twd, pos):
    """(axis, half) for a beat or run: the wind axis the boat works along (toward the wind on a
    beat, away from it on a run) and the VMG boards' angle off that axis, from the polar. A run's
    VMG angle is a TWA (~140-170), so its half-angle off dead downwind is 180 - TWA. None when the
    polar has no VMG angle here."""
    a = _vmg_twa_cached(P, tws, pos)
    if a is None:
        return None
    return (twd, a) if pos == "beat" else ((twd + 180.0) % 360, 180.0 - a)


def _beat_dist_nm(P, tws, twd, dmark, bmark, pos="beat", ax=False):
    """Distance to go on a beat or run, measured the way the boat must sail it (#66, #410): with
    the mark inside the boat's VMG cone it is the two VMG boards' length, d*cos(off)/cos(half);
    past the layline it is the straight line, scaled by how much faster that angle sails than the
    VMG angle (so it is time to go at VMG-board speed, continuous at the layline). Plain distance
    ranks a boat that foots toward the mark (beat) or sails deep at it (run) ahead of one sailing
    the VMG board, though it ends under the layline and owes the same maneuver. Angles and speeds
    come from the boat's polar. `ax`: `_vmg_axis` already worked out by the caller."""
    if ax is False:
        ax = _vmg_axis(P, tws, twd, pos)
    if ax is None or dmark <= 0:
        return dmark
    axis, half = ax
    off = abs(_wrap180(bmark - axis))
    if off < half:
        return dmark * math.cos(math.radians(off)) / math.cos(math.radians(half))
    twa_half = half if pos == "beat" else 180.0 - half
    twa_off = off if pos == "beat" else 180.0 - off
    v_half, v_off = _polar_speed(P, tws, twa_half), _polar_speed(P, tws, twa_off)
    if v_half < 0.3 or v_off < 0.3:
        return dmark
    return dmark * v_half / v_off


def _beat_tack_owed(P, tws, twd, bmark, hdg, pos="beat", ax=False):
    """Does a boat sailing `hdg` on a beat (or run) still owe a tack (gybe) before it can fetch
    the mark (#66, #410)? Yes when the mark is inside its VMG cone (it isn't on a layline yet),
    or past the layline on the other side of the wind. A board that tacked short of the layline
    and one sailing the layline have made the same ground; this is what tells them apart. On a
    run it also keeps a boat sailing deep (that gybes on the cheap closing board) from beating
    one that already gybed on the layline (#410). `ax` as in `_beat_dist_nm`."""
    if ax is False:
        ax = _vmg_axis(P, tws, twd, pos)
    if ax is None or hdg is None:
        return False
    axis, half = ax
    off = _wrap180(bmark - axis)
    if abs(off) < half:
        return True          # even a hair inside the VMG angle can't be fetched on this board
    return (off > 0) != (_wrap180(hdg - axis) > 0)


# --- one leg -----------------------------------------------------------------
def _nearby_wind(wf, lat, lon, epoch, max_nm=None):
    """The wind of the nearest point the forecast covers, within `max_nm` (default FILL_NM), or
    None. Searched on rings (a quarter of the limit apart, every 45°), nearest ring first."""
    p = _nearby_point(wf, lat, lon, epoch, max_nm)
    return wf.wind_at(*p, epoch) if p else None


def _nearby_point(wf, lat, lon, epoch, max_nm=None):
    """The (lat, lon) whose wind `_nearby_wind` borrows, or None: the nearest candidate with wind
    within `max_nm`. Candidates are rings (a quarter of the limit apart, every 45°) plus the
    nearest point on each forecast grid's edge, which the rays can pass either side of (Codex on
    #220: a corner 9.4 nm off sat between them)."""
    max_nm = FILL_NM if max_nm is None else max_nm
    if max_nm <= 0:
        return None
    cands = [_advance(lat, lon, brg, max_nm * k / 4.0)
             for k in range(1, 5) for brg in range(0, 360, 45)]
    cands += _grid_edge_points(wf, lat, lon)
    best = None
    for d, p in sorted((_hav_nm(lat, lon, *p), p) for p in cands):
        if d > max_nm:
            break
        if wf.wind_at(*p, epoch):
            best = p
            break
    return best


def _grid_edge_points(wf, lat, lon):
    """The point of each forecast series' grid box nearest (lat, lon), nudged just inside it."""
    out = []
    for frames in (getattr(wf, "series", None) or {}).values():
        if not frames:
            continue
        f = frames[0]
        try:
            la0, la1 = float(f.lat.min()), float(f.lat.max())
            lo0, lo1 = float(f.lon.min()), float(f.lon.max())
        except (AttributeError, TypeError, ValueError):
            continue
        eps = 1e-6
        out.append((min(max(lat, la0 + eps), la1 - eps), min(max(lon, lo0 + eps), lo1 - eps)))
    return out


def route_leg(wf, P, slat, slon, t0, dlat, dlon, deadline=None,
              obstacles=None, capture=False, hstep=HSTEP, dt_cap=1.0, cur=None,
              sail_polars=None, jib_crossovers=None, start_sail=None,
              waves=None, helm_factor=1.0, wave_coeffs=None, wave_uniform_hs=None,
              maneuver_prune_mult=1.0, sail_config=None, xo=None, limits_relaxed=False,
              exclude_sails=None):
    """Isochrone-optimal path from (slat,slon)@t0 to (dlat,dlon). Returns dict with path/eta.

    `obstacles` (an ObstacleField) makes the fan reject any heading whose step would cut across land,
    an island, or a race exclusion zone — so the route sails AROUND obstacles instead of through them.
    `cur` (a CurrentField) carries the boat over the GROUND: each step advances by the boat's
    water-velocity (polar speed on its heading) PLUS the current's drift, so the route crabs into a
    cross stream and ETAs reflect a fair/foul current. None / ZeroCurrent = no current (unchanged).
    `capture` records each generation's frontier (the equal-time isochrone) and emits down-sampled
    `isochrones` polylines — the exploration the single route summarizes, drawn on the Gameplan map.
    `hstep` (heading-fan degrees) + `dt_cap` (per-leg step ceiling, h) come from the resolution
    selector — Fine = smaller both (sharper, slower); Fast = larger (quicker, coarser).
    `sail_polars` (+ `jib_crossovers`, `start_sail`) enable SAIL-AWARE routing (2g): the node carries
    the current sail, each step holds it (at its own per-sail speed) or PEELS to the envelope-optimal
    sail (full speed + a peel cost), so the route peels only when it pays and the sail plan is real.
    `start_sail` = the sail the boat is already carrying into this leg (continuity across marks).
    No invented wind (#203): where the forecast has nothing, the nearest covered point's wind within
    FILL_NM stands in (`wind_filled` counts the path nodes sailed from on it); past that the route doesn't sail from that node,
    so a leg that needs it comes back `reached: False`.
    The run's wind + wave limits (`run_limits`, #474) keep steps out of wind/sea the boat shouldn't
    sail; `limits_relaxed` = only a prune penalty (the retry when no route keeps inside them)."""
    _args = dict(locals())             # #474: the same leg again, limits relaxed
    TACK_COST_S = tack_cost_s()        # this boat's (the nested steps below read it)
    PEEL_COST_S, PEEL_HOLD_TOL = peel_cost_s(), peel_hold_tol()    # and its sail changes (#483)
    # a tack's price in the prune ranking (#410): the real cost plus the noise margin unless
    # overridden; the low-maneuver variant multiplies the fixed LOWMAN base instead
    if maneuver_prune_mult != 1.0:
        tack_prune_s = max(TACK_COST_S, LOWMAN_TACK_PRUNE_S) * maneuver_prune_mult
    else:
        tack_prune_s = TACK_COST_S + TACK_PRUNE_MARGIN_S if TACK_PRUNE_S is None else TACK_PRUNE_S
    direct = _hav_nm(slat, slon, dlat, dlon)
    SP = sail_polars or {}
    sail_aware = SAIL_AWARE and bool(SP)
    dom = _sail_domains(SP) if sail_aware else {}
    # the boat's rated sails: the crossover table's (whole inventory, even under a gear loss) + curves
    rated = list(sailplan.model(xo).get("inventory") or []) + [k for k in SP]
    # realized (achievable) speed = helm × sea state; only do the work when it actually bites. Helm may
    # be >1.0 (boat rated soft / sails above the cert), so trigger on any departure from 1.0, not just <1.
    realized_on = (abs(helm_factor - 1.0) > 1e-3) or (waves is not None and getattr(waves, "loaded", False))
    rule = run_chart()                 # #501: the locked sail chart, None = none (as before)
    # a gear-loss play's sails out of service (#540): the chart's call never names one
    gone = {str(x).upper() for x in (exclude_sails or ())}
    lim = run_limits()                 # #474: {} = none, and nothing below changes the route
    lim_hits, lim_blocked = {}, [0]    # steps each limit turned away; this node's blocked steps
    lim_waves = "max_hs_m" in lim and waves is not None and getattr(waves, "loaded", False)

    def lim_hs(node):
        """The LOCAL sea for the wave limit (not the ETA-only uniform one), None without waves."""
        return waves.wave_at(node["lat"], node["lon"], node["t"]) if lim_waves else None

    def lim_tack_ok(node, h1, mlat, mlon, t_mid, h2, t_go, nlat, nlon, t_end):
        """#474: a layline tack's boards inside the limits at the tack point (arriving on `h1`,
        leaving on `h2`) and along both boards, on the wind and sea there. Relaxed: always (the
        fan's penalty judges). A broken one counts as a step the limits turned away."""
        if not lim or limits_relaxed:
            return True
        return lim_ok(lim_board(node["lat"], node["lon"], node["t"], mlat, mlon, t_mid, h1)
                      or lim_at(mlat, mlon, t_go, h2)
                      or lim_board(mlat, mlon, t_go, nlat, nlon, t_end, h2))

    def lim_ok(lk):
        """True when `lk` (a broken limit, or None) lets the board be sailed: none broken, or the
        leg is relaxed. A broken one counts as a step the limits turned away."""
        if lk is None or not lim or limits_relaxed:
            return True
        lim_hits[lk] = lim_hits.get(lk, 0) + 1
        return False

    def lim_keys(lat, lon, t, hdg):
        """Every limit sailing `hdg` at (lat, lon) at `t` breaks: the forecast wind there, over the
        water in a current (as the steps are steered on), and the local sea."""
        w = wind(lat, lon, t)
        if not w:
            return []
        tws, twd = w
        if cur is not None:
            tws, twd = _wind_over_water(tws, twd, *cur.current_at(lat, lon, t))
        return RL.broken(lim, tws, abs(_wrap180(hdg - twd)), lim_hs({"lat": lat, "lon": lon, "t": t}))

    def lim_at(lat, lon, t, hdg):
        """The first limit sailing `hdg` at (lat, lon) at `t` breaks, or None."""
        ks = lim_keys(lat, lon, t, hdg)
        return ks[0] if ks else None

    def lim_samples(lat0, lon0, t0, lat1, lon1, t1):
        """Points along a board, every LIMIT_SAMPLE_NM and its end (not its start)."""
        n = max(1, int(math.ceil(_hav_nm(lat0, lon0, lat1, lon1) / LIMIT_SAMPLE_NM)))
        return [(lat0 + (lat1 - lat0) * k / n, lon0 + (lon1 - lon0) * k / n,
                 t0 + (t1 - t0) * k / n) for k in range(1, n + 1)]

    def lim_board(lat0, lon0, t0, lat1, lon1, t1, hdg):
        """The first limit a board on `hdg` breaks past its start (sampled to its end), or None."""
        for la, lo, t in lim_samples(lat0, lon0, t0, lat1, lon1, t1):
            lk = lim_at(la, lo, t, hdg)
            if lk is not None:
                return lk
        return None

    def _hs(lat, lon, t):
        """Sea state to degrade speed with. When `wave_uniform_hs` is set (the reshape gate chose
        ETA-only), every node sees the SAME mean Hs → the wave penalty taxes the ETA without bending
        the geometry; otherwise the LOCAL Hs (route may reshape toward calmer water)."""
        if wave_uniform_hs is not None:
            return wave_uniform_hs
        return waves.wave_at(lat, lon, t) if waves is not None else 0.0

    def sail_step(cur_sail, tws, twa, sp_env):
        """Decide the sail + speed for one step from a node currently flying `cur_sail`. Returns
        (sail, speed, is_peel). HOLD the current sail (its own, slower-off-optimal speed) until it's
        PEEL_HOLD_TOL off the optimal sail, then PEEL to the optimal sail at full (envelope) speed +
        a peel cost. A jib change-down (same aero family) is a free relabel, not a routing peel."""
        opt = polar_sail(tws, twa)
        if rule is not None:
            got = chart_choice(tws, twa, opt, sp_env)
            if got[3] in ("polar", "chart"):
                return chart_step(cur_sail, tws, twa, *got[:3])
            if opt is not None:        # no shape here (or none sailable): every sail allowed,
                return chart_step(cur_sail, tws, twa, opt, sp_env, None)    # the same hold rule
        if not sail_aware or opt is None:
            return (opt or cur_sail, sp_env, False)          # sail-aware off → envelope speed, no peel
        if (cur_sail is None or _sail_polar_key(cur_sail, rated, sail_config)
                == _sail_polar_key(opt, rated, sail_config)):
            return (opt, sp_env, False)                      # initial set, or same family → relabel free
        hold = _sail_speed(SP, dom, cur_sail, tws, twa, sail_config)
        if hold > 0.3 and hold >= sp_env * (1.0 - PEEL_HOLD_TOL):
            return (cur_sail, hold, False)                   # current sail still within tolerance → HOLD
        return (opt, sp_env, True)                           # too slow / infeasible here → PEEL

    def polar_sail(tws, twa):
        """The polar's sail here: the crossover table's call, or under a gear loss the fastest
        REMAINING sail (the cert-optimal one has no curve in the filtered inventory; the rebuilt
        envelope already prices it). With a sail chart (#501) the polar's fastest sail by its
        own curves, never the crossover table (which only names one with no per-sail curves)."""
        if rule is not None and sail_aware:
            best = CR.fastest(SP, lambda s: _sail_speed(SP, dom, s, tws, twa, sail_config))[0]
            if best is not None:
                return best
        opt = sailplan.optimal_sail(tws, twa, jib_crossovers, sail_config, xo=xo)
        if sail_aware and opt is not None and _sail_polar_key(opt, rated, sail_config) not in dom:
            opt = max(SP, key=lambda s: _sail_speed(SP, dom, s, tws, twa, sail_config), default=None)
        return opt

    def chart_choice(tws, twa, opt, sp_env):
        """#501: the locked chart's call here (shared/chart_route.choose) → (sail, speed,
        allowed, kind). kind "uncovered" (no shape here) and "unsailable" (none of the charted
        sails has a polar speed here) fly the polar's sail; "polar" / "chart" fly the chart's.
        Every allowed sail is COMPARED on its own curve (a jib change-down on its headsail's), so
        the envelope never decides between them (Codex on #540). The chosen sail then SAILS at the
        envelope speed when it is on the polar's fastest curve (the route the polar alone would
        sail, to the second), else at its own curve's speed. No per-sail curves: every sail at
        the envelope speed (nothing to price them with), so the chart's first sail."""
        here = rule.allowed(tws, twa)
        if gone:
            here = tuple(n for n in here if str(n).upper() not in gone)
        up = {str(n).upper() for n in here}
        if not sail_aware:
            def speed(s):
                return sp_env
        else:
            def speed(s):
                return _sail_speed(SP, dom, s, tws, twa, sail_config)
        sail, v, kind = CR.choose(here, opt, speed, prefer_polar=False)
        if sail_aware and kind in ("polar", "chart") and opt is not None and \
                _sail_polar_key(sail, rated, sail_config) == _sail_polar_key(opt, rated, sail_config):
            v = sp_env
        return (sail, v, up, kind, here)

    def chart_step(cur_sail, tws, twa, best, v_best, up):
        """`sail_step` on the chart: hold the sail up while the chart allows it and its own curve
        is within the hold tolerance of the chart's best's own curve, else change to the chart's
        best (#483's peel cost and hold rule, the chart's sails only). Deliberate hysteresis: a
        sail is never changed for a gain smaller than the tolerance (no flapping across an edge,
        no peel cost for nothing), and never held where the chart doesn't allow it. A sail on the
        best's own curve (a jib change-down) is held at the best's speed; any change of sail the
        chart forces, a change-down on one curve included, pays the peel cost (Codex on #540)."""
        if cur_sail is None or str(cur_sail).upper() == str(best).upper():
            return (best, v_best, False)                     # the first sail set: no change
        allowed = (up is None or str(cur_sail).upper() in up) and \
            str(cur_sail).upper() not in gone                # up None: no shape, all allowed
        if not sail_aware:             # envelope only: every sail sails the same speed
            return (cur_sail, v_best, False) if allowed else (best, v_best, True)
        if allowed:
            same = (_sail_polar_key(cur_sail, rated, sail_config)
                    == _sail_polar_key(best, rated, sail_config))
            if same:
                return (cur_sail, v_best, False)             # one curve: nothing to gain
            hold = _sail_speed(SP, dom, cur_sail, tws, twa, sail_config)
            ref = _sail_speed(SP, dom, best, tws, twa, sail_config)
            if hold > 0.3 and hold >= ref * (1.0 - PEEL_HOLD_TOL):
                return (cur_sail, hold, False)
        return (best, v_best, True)
    dt_h = min(dt_cap, max(0.15, direct / 40.0))       # fixed per-leg step (equal-time isochrone)
    max_steps = 600
    headings = list(range(0, 360, max(1, int(hstep))))
    blocked_hits = 0

    def wind(lat, lon, epoch):
        return wf.wind_at(lat, lon, epoch) or _nearby_wind(wf, lat, lon, epoch)

    def wind_along(lat0, lon0, t_a, lat1, lon1, t_b):
        """Wind (forecast or borrowed) all along a board, its end included, sampled every ~2 nm.
        A board that leaves the fill limit isn't sailed (Codex on #220). A leg arrives only two
        ways: this closing board, or a fan step landing within 0.05 nm of the mark, which needs
        wind at the mark too. Fan steps aren't sampled (that made routing ~9x slower): a node
        with no wind just never sails on."""
        n = max(1, int(math.ceil(_hav_nm(lat0, lon0, lat1, lon1) / 2.0)))
        return all(wind(lat0 + (lat1 - lat0) * k / n, lon0 + (lon1 - lon0) * k / n,
                        t_a + (t_b - t_a) * k / n) for k in range(1, n + 1))

    def board_borrowed(lat0, lon0, t_a, lat1, lon1, t_b):
        """Did any of `wind_along`'s samples on this board borrow nearby wind (no forecast there)?
        The closing board isn't a path node, so `wind_filled` counts it from this (#221)."""
        n = max(1, int(math.ceil(_hav_nm(lat0, lon0, lat1, lon1) / 2.0)))
        return not all(wf.wind_at(lat0 + (lat1 - lat0) * k / n, lon0 + (lon1 - lon0) * k / n,
                                  t_a + (t_b - t_a) * k / n) for k in range(1, n + 1))

    # Overstand axis (#2 layline gate): on a beat the mark is to windward, on a run to leeward — in
    # both cases sailing PAST the mark along the wind axis is overstanding (the "go past then double
    # back" the user sees near a mark). Classify the leg from the wind AT THE MARK (which sets the
    # laylines) and build a unit (north,east) vector pointing the OVERSTAND way; reaches → no gate.
    # A calm at the gun has no real direction (#410): classify on the first wind the boat can sail in
    # (looking ahead up to a day), else a beat after a calm with a stray direction was taken for a run.
    _wm = wind(dlat, dlon, t0)
    for _k in range(1, 49):
        if not _wm or _polar_speed(P, _wm[0], 90.0) >= MIN_SAIL_KN:
            break
        _wm = wind(dlat, dlon, t0 + _k * 1800.0) or _wm
    _twd_m = _wm[1] if _wm else None
    _pos0 = (_point_of_sail(abs(_wrap180(_bearing(slat, slon, dlat, dlon) - _twd_m)))
             if _wm else None)                 # no wind at the mark: no layline gate
    leg_axis = None
    if LAYLINE_GATE and _pos0 in ("beat", "run"):
        wb = _twd_m if _pos0 == "beat" else (_twd_m + 180.0)        # windward (beat) / leeward (run) bearing
        leg_axis = (math.cos(math.radians(wb)), math.sin(math.radians(wb)))
    coslat = math.cos(math.radians(dlat))

    def expand(node, hdgs, tws, twd, dt_h, cand, monotone=True, gate=None, relax=False):
        """Fan `hdgs` from `node`, advancing each by its polar speed; keep the farthest-along candidate
        per bearing sector (the classic isochrone prune — it routes through shifts best and converges
        fast). Candidates that have sailed PAST the mark on the up/down-wind axis are rejected (the
        layline gate, #2) so the route lays the mark instead of overstanding and doubling back; and a
        candidate that gives back more than BACKTRACK_NM of its path's best progress toward the mark
        is rejected (the MONOTONE loop gate) unless `monotone` is off (the per-node fail-open).
        `gate`: None judges the layline gate over the ground on the leg's axis; in a current the
        caller passes the node's own gate in the water's frame, (east, north) unit vector pointing
        the overstand way plus the current there, or () for none (#429).
        `relax`: a step breaking a limit (#474) is sailed with a prune penalty, not turned away.
        Returns (n_placed, n_blocked, n_backtracked) — 0-placed means this node is boxed in."""
        placed = blocked = back = 0
        nhs = lim_hs(node) if lim else None
        if gate is not None:           # the mark from this node, flat nm (the stop-at-the-mark check)
            rx, ry = (dlon - node["lon"]) * 60.0 * coslat, (dlat - node["lat"]) * 60.0
            d_node = math.hypot(rx, ry)
        for hdg in hdgs:
            twa = abs(_wrap180(hdg - twd))
            sp_env = _polar_speed(P, tws, twa)
            if sp_env < 0.3:
                continue
            # sail-aware: hold the current sail (its own per-sail speed) or peel to the optimal sail.
            sail, sp, is_peel = sail_step(node.get("sail"), tws, twa, sp_env)
            # realized: degrade to ACHIEVABLE speed (helm skill × sea state at this node/angle)
            if realized_on:
                hs = _hs(node["lat"], node["lon"], node["t"])
                sp *= _realized_factor(hs, twa, helm_factor, wave_coeffs)
            if sp < 0.3:
                continue
            step_nm = sp * dt_h
            is_tack = (node["hdg"] is not None and
                       (_wrap180(hdg - twd) > 0) != (_wrap180(node["hdg"] - twd) > 0))
            # maneuver cost. Legacy (#2c): a one-step distance haircut that only nudges this step's prune.
            # Cumulative (#2): the cost instead accrues into a per-path penalty `pen` (and the node ETA),
            # so a path that has tacked many times genuinely loses ground in the prune ranking + clock —
            # this is what actually suppresses the high-frequency weave, not a per-step ~5% nudge.
            pen = node.get("pen", 0.0)
            tk = node.get("tk", 0)
            pl = node.get("pl", 0)
            tack_s = 0.0
            # `maneuver_prune_mult` (Playbook v2 Phase C, low-maneuver variant): scales the PRUNE
            # penalty only — the search avoids maneuvers ×N harder, but the clock cost of a tack/peel
            # stays real, so the low-maneuver route's ETA is honestly comparable to the nominal's.
            if is_tack and TACK_COST_S > 0:
                if TACK_CUMULATIVE:
                    pen += sp * (tack_prune_s / 3600.0)   # prune regularizer
                    tack_s = TACK_COST_S                  # realistic ETA cost — don't inflate predicted time
                    tk += 1
                else:
                    step_nm = max(0.0, step_nm - sp * (TACK_COST_S * maneuver_prune_mult / 3600.0))
            # peel cost (2g) — mirrors the cumulative tack cost: a one-off prune penalty + honest ETA per
            # sail change, so the isochrone disfavors a course needing an extra peel and predicted times
            # carry the change-down. The PEEL_HOLD_TOL hysteresis already stops boundary thrash.
            peel_s = 0.0
            if is_peel:
                pl += 1                                   # counted even when free (#483)
                if PEEL_COST_S > 0:
                    pen += sp * (PEEL_PRUNE_S * maneuver_prune_mult / 3600.0)
                    peel_s = PEEL_COST_S
            nlat, nlon = _advance(node["lat"], node["lon"], hdg, step_nm)   # displacement through the water
            if cur is not None:                                              # + drift over the ground (set/drift)
                cset, cdrift = cur.current_at(node["lat"], node["lon"], node["t"])
                if cdrift > 0.01:
                    nlat, nlon = _advance(nlat, nlon, cset, cdrift * dt_h)
            # #474: the whole board, start to end. A board that breaks a limit is turned away AFTER
            # a stop at the mark has had its chance: the part past the mark is never sailed, so a
            # stop there is judged only on the board up to the mark (Codex on #500)
            lim_out = lim_strict = None
            if lim:
                lim_out = RL.check(lim, tws, twa, nhs) or lim_board(
                    node["lat"], node["lon"], node["t"], nlat, nlon, node["t"] + dt_h * 3600, hdg)
                if lim_out is not None:
                    lim_hits[lim_out] = lim_hits.get(lim_out, 0) + 1
                    lim_strict = not (relax or limits_relaxed)
                    if not lim_strict:
                        pen += step_nm * LIMIT_PEN     # sailed only as the last way on
            # the land check on the full step waits until a stop at the mark has had its chance:
            # a step that passes the mark and then crosses land still ends AT the mark (Codex on #431)
            full_blocked = bool(obstacles and obstacles.crosses(node["lat"], node["lon"], nlat, nlon))
            dmark_new = _hav_nm(nlat, nlon, dlat, dlon)
            if gate is not None and dmark_new >= 0.05:
                # in a current, a step whose track passes within 0.05 nm of the mark also stops
                # there (#429): with the mark a hair inside the no-go zone no crab lays it, and the
                # full step sailed on past it and back (cruiser, mark on the VMG board's track: 47%)
                gx, gy = (nlon - node["lon"]) * 60.0 * coslat, (nlat - node["lat"]) * 60.0
                gg = gx * gx + gy * gy
                # passing within 0.05 nm needs |to the mark| + |from it| <= |track| + 0.1
                f = ((rx * gx + ry * gy) / gg
                     if gg > 1e-12 and d_node + dmark_new <= math.sqrt(gg) + 0.1 else 0.0)
                if 0.0 < f < 1.0 and math.hypot(rx - f * gx, ry - f * gy) < 0.05:
                    plat, plon = node["lat"] + f * (nlat - node["lat"]), node["lon"] + f * (nlon - node["lon"])
                    lim_ok = not lim_strict or (RL.check(lim, tws, twa, nhs) or lim_board(
                        node["lat"], node["lon"], node["t"], plat, plon,
                        node["t"] + f * dt_h * 3600, hdg)) is None
                    if lim_ok and not (full_blocked and obstacles.crosses(node["lat"], node["lon"], plat, plon)):
                        dm = _hav_nm(plat, plon, dlat, dlon)
                        place(cand, node, plat, plon, node["t"] + f * dt_h * 3600 + tack_s + peel_s,
                              hdg, pen, tk, sail, pl, min(node.get("dmin", direct), dm), dm, tws, twd,
                              sp)
                        placed += 1
            if lim_strict:
                lim_blocked[0] += 1
                continue
            if full_blocked:
                blocked += 1
                continue
            # layline gate: drop a candidate near the mark that has sailed PAST it along the wind
            # axis. Only near it (#256): farther off that can be the only way round an island.
            if gate is not None:
                # in a current, past the mark in the water's frame (#429): the mark drifts against
                # the stream, so a boat up-tide of it over the ground can still be short of it
                if gate and dmark_new <= OVERSTAND_RADIUS_NM:
                    _th, wx, wy, _cone, _v = water_goal(nlat, nlon, dmark_new, tws, twd, gate[2])
                    if -(wx * gate[0] + wy * gate[1]) > OVERSTAND_NM:
                        blocked += 1
                        continue
            elif leg_axis is not None and dmark_new <= OVERSTAND_RADIUS_NM:
                wp = (nlat - dlat) * 60.0 * leg_axis[0] + (nlon - dlon) * 60.0 * coslat * leg_axis[1]
                if wp > OVERSTAND_NM:
                    blocked += 1
                    continue
            # MONOTONE loop gate: never give back more than BACKTRACK_NM of this path's best
            # progress toward the mark — kills the light-air rotating-wind loops/scribbles.
            dmin = min(node.get("dmin", direct), dmark_new)
            if monotone and MONOTONE and dmark_new > node.get("dmin", direct) + BACKTRACK_NM:
                back += 1
                continue
            place(cand, node, nlat, nlon, node["t"] + dt_h * 3600 + tack_s + peel_s, hdg,
                  pen, tk, sail, pl, dmin, dmark_new, tws, twd, sp)
            placed += 1
        return placed, blocked, back

    brg_sd = _bearing(slat, slon, dlat, dlon)
    axes = {}                      # (tws, twd) -> _vmg_axis for this leg's point of sail
    drifts = {}                    # id(node) -> (node, (east, north) kn of current there, or None)
    reach_v = {}                   # (tws, twa in half degrees) -> polar speed, for current_togo

    def drift_of(node):
        """The current at `node` as an (east, north) kn vector, None when it doesn't run there.
        Looked up once per node, not per candidate it spawns."""
        hit = drifts.get(id(node))
        if hit is None or hit[0] is not node:
            if len(drifts) > 50000:
                drifts.clear()
            cs, cd = cur.current_at(node["lat"], node["lon"], node["t"])
            v = ((cd * math.sin(math.radians(cs)), cd * math.cos(math.radians(cs)))
                 if cd > 0.01 else None)
            hit = drifts[id(node)] = (node, v)
        return hit[1]

    def water_goal(nlat, nlon, dmark, tws, twd, cw):
        """(T hours, W east nm, W north nm, in a VMG cone, v_scale) for a point in a current (#427,
        #429). In the water's frame the mark drifts against the stream, so the boat needs W = D - C*T
        through the water in time T (D over the ground, C the current). With W inside the beat cone
        the VMG boards close on it along the wind axis: T = D.axis / (VMG + C.axis), exact for a
        steady stream; the run cone likewise; otherwise T = |W| / polar speed toward W, iterated.
        W is the mark as the boat must sail to it: its bearing is the one the layline filters judge.
        `v_scale`: the beat VMG-board speed (the to-go's scale)."""
        k = ("cur", tws, twd)
        got = axes.get(k)
        if got is None:                 # per wind: (axis unit x, y, half, VMG) per cone, scale
            cones, v_scale = [], 1.0
            for pos in ("beat", "run"):
                ax = _vmg_axis(P, tws, twd, pos)
                if ax is None:
                    continue
                v = _polar_speed(P, tws, ax[1] if pos == "beat" else 180.0 - ax[1])
                if v < 0.3:
                    continue
                if pos == "beat":
                    v_scale = v
                vmg = v * math.cos(math.radians(ax[1]))
                if vmg >= 0.05:
                    cones.append((math.sin(math.radians(ax[0])), math.cos(math.radians(ax[0])),
                                  ax[0], ax[1], vmg))
            got = axes[k] = (tuple(cones), v_scale)
        cones, v_scale = got
        dx, dy = (dlon - nlon) * 60.0 * coslat, (dlat - nlat) * 60.0   # flat: a ranking, not a clock
        th = t_cone = None
        for ux, uy, axis, half, vmg in cones:
            d_ax = dx * ux + dy * uy
            if d_ax <= 0:
                continue
            t = d_ax / max(0.05, vmg + cw[0] * ux + cw[1] * uy)
            wx, wy = dx - cw[0] * t, dy - cw[1] * t
            if abs(_wrap180(math.degrees(math.atan2(wx, wy)) - axis)) < half:
                th = t
                break
            if t_cone is None:
                t_cone = t
        cone = th is not None
        if th is None:                  # a reach through the water: T = |W| / speed toward W
            # start from the cone's time when W left the cone there: it is the closer guess. From
            # D / speed a stream across the line can put W in the no-go zone, and the to-go came
            # out as the bare distance, ranking a node crawling up-tide ahead of the layline (#429)
            th = t_cone if t_cone is not None else dmark / v_scale
            for _ in range(3):
                wx, wy = dx - cw[0] * th, dy - cw[1] * th
                a = int(abs(_wrap180(math.degrees(math.atan2(wx, wy)) - twd)) * 2.0)
                v = reach_v.get((tws, a))
                if v is None:
                    if len(reach_v) > 50000:
                        reach_v.clear()
                    v = reach_v[(tws, a)] = _polar_speed(P, tws, a / 2.0)
                if v < 0.3:
                    th *= 1.5           # W in the no-go zone: the mark needs longer to drift clear
                    continue
                th = math.hypot(wx, wy) / v
        return th, dx - cw[0] * th, dy - cw[1] * th, cone, v_scale

    def current_togo(nlat, nlon, dmark, tws, twd, hdg, cw):
        """(to go, owes a tack) for a candidate in a current (#427): the TIME the boat still needs
        (`water_goal`), in nm at its beat VMG-board speed (the scale the beat to-go uses). Distance
        over the ground ranks a node the stream has set below the mark (it must beat back up, or
        can't get there at all) ahead of one holding the line."""
        th, wx, wy, cone, v_scale = water_goal(nlat, nlon, dmark, tws, twd, cw)
        bw = math.degrees(math.atan2(wx, wy)) % 360
        # a tack (gybe) is owed when W is inside a VMG cone (no board fetches it), or on the other
        # side of the wind from the heading the node sails
        owed = cone or (hdg is not None and (_wrap180(bw - twd) > 0) != (_wrap180(hdg - twd) > 0))
        return th * v_scale, owed

    def place(cand, parent, nlat, nlon, t, hdg, pen, tk, sail, pl, dmin, dmark_new, tws, twd, sp,
              calm=False):
        """Offer one candidate node to this generation's prune (keeps the best per bucket)."""
        rng = _hav_nm(slat, slon, nlat, nlon)
        # every candidate passes here: the start→mark bearing and the VMG axis per wind are worked
        # out once, not per candidate (keeps the run to-go below from slowing the search, #410)
        # PRUNE KEY + SCORE. DMG_PRUNE (root-cause fix): rank by distance MADE GOOD toward the mark,
        # bucketed by CROSS-TRACK LANE off the start→mark rhumb — one leading node per lane, so a beat
        # lays the layline in one tack instead of ballooning sideways and weaving. Legacy paths:
        # #3 position-cell near the mark, else the classic bearing-from-start sector; both score by
        # distance-from-start. Score is net of the accumulated maneuver penalty (#2).
        if DMG_PRUNE:
            # cross-track off the start→mark line (as `_xtrack_nm`, reusing `rng`)
            xt = 0.0
            if rng > 0:
                dth = math.radians(_bearing(slat, slon, nlat, nlon) - brg_sd)
                xt = math.asin(max(-1.0, min(1.0, math.sin(rng / _R_NM) * math.sin(dth)))) * _R_NM
            sec = ("dmg", round(xt / LANE_NM))
            togo = dmark_new
            cw = drift_of(parent) if cur is not None else None
            if cw is not None and BEAT_TOGO:
                togo, owed = current_togo(nlat, nlon, dmark_new, tws, twd, hdg, cw)
                if owed and TACK_CUMULATIVE and TACK_COST_S > 0:
                    togo += sp * (tack_prune_s / 3600.0)
            elif BEAT_TOGO and _pos0 in ("beat", "run"):
                bm = _bearing(nlat, nlon, dlat, dlon)
                k = (tws, twd)
                ax = axes.get(k, False)
                if ax is False:
                    ax = axes[k] = _vmg_axis(P, tws, twd, _pos0)
                togo = _beat_dist_nm(P, tws, twd, dmark_new, bm, _pos0, ax)
                if (TACK_CUMULATIVE and TACK_COST_S > 0
                        and _beat_tack_owed(P, tws, twd, bm, hdg, _pos0, ax)):
                    # the tack this node still owes, priced like one it made (#66)
                    togo += sp * (tack_prune_s / 3600.0)
            score = (direct - togo) - pen
        elif MARK_POS_PRUNE and dmark_new <= MARK_PRUNE_NM:
            cell = MARK_PRUNE_CELL_NM / 60.0
            sec = ("p", round(nlat / cell), round(nlon / max(1e-6, cell * coslat)))
            score = rng - pen
        else:
            sec = round(_bearing(slat, slon, nlat, nlon) / SECTOR)
            score = rng - pen
        if dmark_new < 0.05:
            # within 0.05 nm the node has arrived (#420): each such candidate is kept and scored on
            # its arrival time after the generation, not pruned against the others by distance
            sec = ("arrive", len(cand))
        if sec not in cand or score > cand[sec]["rng_eff"]:
            cand[sec] = {"lat": nlat, "lon": nlon, "t": t,
                         "parent": parent, "hdg": hdg, "rng": rng, "rng_eff": score,
                         "pen": pen, "tk": tk, "sail": sail, "pl": pl, "dmin": dmin, "calm": calm}

    def price(sail_in, node, tws, twa):
        """(sail, realized speed, is_peel) for sailing `twa` from `node` carrying `sail_in`, priced
        like a step in `expand`; None when the boat can't sail it."""
        sp_env = _polar_speed(P, tws, twa)
        if sp_env < 0.3:
            return None
        sail, sp, is_peel = sail_step(sail_in, tws, twa, sp_env)
        if realized_on:
            sp *= _realized_factor(_hs(node["lat"], node["lon"], node["t"]), twa, helm_factor, wave_coeffs)
        return (sail, sp, is_peel) if sp >= 0.3 else None

    def layline_tack(node, tws, twd, dt_h, cand, pos="beat"):
        """LAYLINE TACK (#66): on a beat, the fan's equal-time steps put the tack where a step ends,
        not on the layline. Tacking a little short leaves the boat under the layline, and the mark
        then drifts toward head-to-wind: two more tacks to fetch it. Overstanding costs distance.
        So when this step's VMG board crosses the other board's layline, also offer the step that
        tacks exactly there and spends the rest of the step on the other board's VMG heading. Same
        clock and prune price as a fan step that tacks (the tack sits inside the step). The angle is
        the boat's own VMG angle from its polar at this wind; nothing here is boat-specific. In a
        current the laylines over the ground move, so the candidate isn't offered there. `pos`
        'run' does the same for the gybe on a run (#410): a boat whose best run angle is well above
        dead downwind gybes once, on the layline, instead of late with a deep or hot board to fix it."""
        ax = _vmg_axis(P, tws, twd, pos)
        if ax is None:
            return
        axis, half = ax
        twa1 = half if pos == "beat" else 180.0 - half
        if lim and not limits_relaxed and RL.check(lim, tws, twa1, lim_hs(node)):
            return                     # #474: its boards break a limit here; the fan's steps judge
        if cur is not None:
            cset, cdrift = cur.current_at(node["lat"], node["lon"], node["t"])
            if cdrift > 0.01:
                layline_tack_current(node, tws, twd, dt_h, cand, pos, axis, half, cset, cdrift)
                return
        dx = (dlon - node["lon"]) * 60.0 * math.cos(math.radians((dlat + node["lat"]) / 2.0))
        dy = (dlat - node["lat"]) * 60.0
        if math.hypot(dx, dy) < 0.05:
            return
        if node["hdg"] is None:
            sides = (1.0, -1.0)
        else:
            sides = (1.0 if _wrap180(node["hdg"] - axis) > 0 else -1.0,)
        for side in sides:
            h1 = (axis + side * half) % 360
            # tack a hair past the layline: a node even 0.1° under it can't fetch at the VMG angle
            h2m = (axis - side * (half + LAYLINE_TACK_MARGIN)) % 360
            u1 = (math.sin(math.radians(h1)), math.cos(math.radians(h1)))
            u2 = (math.sin(math.radians(h2m)), math.cos(math.radians(h2m)))
            det = u1[0] * u2[1] - u1[1] * u2[0]
            if abs(det) < 1e-6:
                continue
            s = (dx * u2[1] - dy * u2[0]) / det          # nm on h1 to the other board's layline
            r = (u1[0] * dy - u1[1] * dx) / det          # nm from there to the mark on h2
            if s <= 1e-3 or r <= 1e-3:
                continue                                 # mark not between the laylines
            a = price(node.get("sail"), node, tws, twa1)
            if a is None:
                continue
            sail1, sp1, peel1 = a
            t1 = s / sp1
            if t1 >= dt_h:
                continue                                 # the layline is beyond this step
            mlat, mlon = _advance(node["lat"], node["lon"], h1, s)
            if obstacles and obstacles.crosses(node["lat"], node["lon"], mlat, mlon):
                continue
            t_mid = node["t"] + t1 * 3600 + (PEEL_COST_S if peel1 and PEEL_COST_S > 0 else 0.0)
            # the second board starts once the tack is done (#429): its wind is sampled then
            t_go = t_mid + (TACK_COST_S if TACK_COST_S > 0 else 0.0)
            if cur is not None and cur.current_at(mlat, mlon, t_go)[1] > 0.01:
                continue                                 # current at the tack point: not offered
            # the tack point is a node the boat sails on from: it needs wind of its own (#203),
            # and the second board is priced on that wind
            w2 = wind(mlat, mlon, t_go)
            if not w2:
                continue
            tws2, twd2 = w2
            ax2 = _vmg_axis(P, tws2, twd2, pos)
            if ax2 is None:
                continue
            axis2, half2 = ax2
            h2 = (axis2 - side * half2) % 360
            twa2 = half2 if pos == "beat" else 180.0 - half2
            mid = {"lat": mlat, "lon": mlon, "t": t_mid, "parent": node, "hdg": h1, "sail": sail1,
                   "pen": node.get("pen", 0.0), "tk": node.get("tk", 0), "pl": node.get("pl", 0)}
            b = price(sail1, mid, tws2, twa2)
            if b is None:
                continue
            sail2, sp2, peel2 = b
            pen = node.get("pen", 0.0)
            tk, pl = node.get("tk", 0), node.get("pl", 0)
            extra_s = 0.0
            for peel, sp in ((peel1, sp1), (peel2, sp2)):
                pl += 1 if peel else 0                   # counted even when free (#483)
                if peel and PEEL_COST_S > 0:
                    pen += sp * (PEEL_PRUNE_S * maneuver_prune_mult / 3600.0)
                    extra_s += PEEL_COST_S
            tack_s = 0.0
            if TACK_COST_S > 0:                          # priced like a tacking fan step in expand
                pen += sp2 * (tack_prune_s / 3600.0)
                tack_s = TACK_COST_S
                tk += 1
            d2 = min(r, (dt_h - t1) * sp2)
            nlat, nlon = _advance(mlat, mlon, h2, d2)
            if obstacles and obstacles.crosses(mlat, mlon, nlat, nlon):
                continue
            dmark_mid = _hav_nm(mlat, mlon, dlat, dlon)
            dmark_new = _hav_nm(nlat, nlon, dlat, dlon)
            dmin = min(node.get("dmin", direct), dmark_mid, dmark_new)
            mid["dmin"] = min(node.get("dmin", direct), dmark_mid)
            t_end = node["t"] + (t1 + d2 / sp2) * 3600 + tack_s + extra_s
            if not lim_tack_ok(node, h1, mlat, mlon, t_mid, h2, t_go, nlat, nlon, t_end):
                continue
            place(cand, mid, nlat, nlon, t_end, h2, pen, tk, sail2, pl, dmin, dmark_new, tws2, twd2, sp2)

    def layline_tack_current(node, tws, twd, dt_h, cand, pos, axis, half, cset, cdrift):
        """`layline_tack` in a current (#427). The laylines over the ground move with the stream, so
        the tack point is solved over the ground: each board's track is its heading through the
        water (the VMG angle off the wind over the water) at its speed, plus the current at the node,
        held for the whole step as a fan step holds it. The second board is priced and steered on
        the tack point's own wind and current. In a steady stream the VMG boards through the water are still the fastest pair
        (the stream moves the mark, not the boat's polar). Without this a short beat in a stream
        sailed a whole step past the mark and back: up to 5x the time."""
        twa1 = half if pos == "beat" else 180.0 - half
        twa2m = half + LAYLINE_TACK_MARGIN if pos == "beat" else 180.0 - half - LAYLINE_TACK_MARGIN
        dx = (dlon - node["lon"]) * 60.0 * math.cos(math.radians((dlat + node["lat"]) / 2.0))
        dy = (dlat - node["lat"]) * 60.0
        if math.hypot(dx, dy) < 0.05:
            return
        if node["hdg"] is None:
            sides = (1.0, -1.0)
        else:
            sides = (1.0 if _wrap180(node["hdg"] - axis) > 0 else -1.0,)
        for side in sides:
            h1 = (axis + side * half) % 360
            h2m = (axis - side * (half + LAYLINE_TACK_MARGIN)) % 360   # a hair past the layline
            h2 = (axis - side * half) % 360
            a = price(node.get("sail"), node, tws, twa1)
            if a is None:
                continue
            sail1, sp1, peel1 = a
            bm = price(sail1, node, tws, twa2m)
            if bm is None:
                continue
            g1 = LL.ground_velocity(h1, sp1, cset, cdrift)
            g2 = LL.ground_velocity(h2m, bm[1], cset, cdrift)
            n1, n2 = math.hypot(*g1), math.hypot(*g2)
            det = g1[0] * g2[1] - g1[1] * g2[0]
            if n1 < 0.3 or n2 < 0.3 or abs(det) < 1e-9:
                continue
            t1 = (dx * g2[1] - dy * g2[0]) / det        # hours on board 1 to the tack point
            t2 = (g1[0] * dy - g1[1] * dx) / det        # …and from there to the mark on board 2
            if t1 * n1 <= 1e-3 or t2 * n2 <= 1e-3 or t1 >= dt_h:
                continue                                 # mark not between the tracks, or too far
            mlat, mlon = _advance(*_advance(node["lat"], node["lon"], h1, sp1 * t1), cset, cdrift * t1)
            if obstacles and obstacles.crosses(node["lat"], node["lon"], mlat, mlon):
                continue
            t_mid = node["t"] + t1 * 3600 + (PEEL_COST_S if peel1 and PEEL_COST_S > 0 else 0.0)
            t_go = t_mid + (TACK_COST_S if TACK_COST_S > 0 else 0.0)   # the tack done (#429)
            w2 = wind(mlat, mlon, t_go)                  # the tack point is a node: wind of its own,
            if not w2:                                   # and the second board is priced and
                continue                                 # steered on it (as the no-current branch)
            mcset, mcdrift = cur.current_at(mlat, mlon, t_go)
            tws2, twd2 = _wind_over_water(w2[0], w2[1], mcset, mcdrift)
            ax2 = _vmg_axis(P, tws2, twd2, pos)
            if ax2 is None:
                continue
            axis2, half2 = ax2
            h2 = (axis2 - side * half2) % 360
            twa2 = half2 if pos == "beat" else 180.0 - half2
            mid = {"lat": mlat, "lon": mlon, "t": t_mid, "parent": node, "hdg": h1, "sail": sail1,
                   "pen": node.get("pen", 0.0), "tk": node.get("tk", 0), "pl": node.get("pl", 0)}
            b = price(sail1, mid, tws2, twa2)
            if b is None:
                continue
            sail2, sp2, peel2 = b
            pen = node.get("pen", 0.0)
            tk, pl = node.get("tk", 0), node.get("pl", 0)
            extra_s = 0.0
            for peel, sp in ((peel1, sp1), (peel2, sp2)):
                pl += 1 if peel else 0                   # counted even when free (#483)
                if peel and PEEL_COST_S > 0:
                    pen += sp * (PEEL_PRUNE_S * maneuver_prune_mult / 3600.0)
                    extra_s += PEEL_COST_S
            tack_s = 0.0
            if TACK_COST_S > 0:
                pen += sp2 * (tack_prune_s / 3600.0)
                tack_s = TACK_COST_S
                tk += 1
            # the second board's length from the tack point's own conditions: the time to the
            # mark's closest point along its ground track there (not the step start's guess)
            gx = sp2 * math.sin(math.radians(h2)) + mcdrift * math.sin(math.radians(mcset))
            gy = sp2 * math.cos(math.radians(h2)) + mcdrift * math.cos(math.radians(mcset))
            rx = (dlon - mlon) * 60.0 * math.cos(math.radians((dlat + mlat) / 2.0))
            ry = (dlat - mlat) * 60.0
            gg = gx * gx + gy * gy
            if gg < 0.09:                                # under 0.3 kn over the ground
                continue
            t2g = (rx * gx + ry * gy) / gg
            if t2g <= 1e-6:
                continue                                 # the board leads away from the mark
            u2 = min(t2g, dt_h - t1)
            nlat, nlon = _advance(*_advance(mlat, mlon, h2, sp2 * u2), mcset, mcdrift * u2)
            if obstacles and obstacles.crosses(mlat, mlon, nlat, nlon):
                continue
            dmark_mid = _hav_nm(mlat, mlon, dlat, dlon)
            dmark_new = _hav_nm(nlat, nlon, dlat, dlon)
            dmin = min(node.get("dmin", direct), dmark_mid, dmark_new)
            mid["dmin"] = min(node.get("dmin", direct), dmark_mid)
            t_end = node["t"] + (t1 + u2) * 3600 + tack_s + extra_s
            if not lim_tack_ok(node, h1, mlat, mlon, t_mid, h2, t_go, nlat, nlon, t_end):
                continue
            place(cand, mid, nlat, nlon, t_end, h2, pen, tk, sail2, pl, dmin, dmark_new, tws2, twd2,
                  sp2)

    def becalmed(node, tws, twd):
        """True when no heading makes way here (every one is under 0.3 kn, priced like a step in
        `expand`: held sail, helm, sea state). Not the same as boxed in by land: nothing was tried."""
        return not any(price(node.get("sail"), node, tws, abs(_wrap180(h - twd))) for h in headings)

    def hold(node, tws, twd, dt_h, cand):
        """#326 BECALMED: the boat can't sail anywhere from `node`, so it waits out this step where
        it is, drifting with the current, instead of the node being dropped. A calm over the whole
        front used to kill the leg ("no clear heading") even when the forecast filled in a new
        breeze a few hours later. The wait is real clock time, so the ETA carries it. No tack, no
        sail change, no maneuver cost. A drift that would carry the boat across an obstacle drops
        the node, as before: the router doesn't invent an anchor."""
        nlat, nlon = node["lat"], node["lon"]
        if cur is not None:
            cset, cdrift = cur.current_at(nlat, nlon, node["t"])
            if cdrift > 0.01:
                dlat_, dlon_ = _advance(nlat, nlon, cset, cdrift * dt_h)
                if obstacles and obstacles.crosses(nlat, nlon, dlat_, dlon_):
                    return
                nlat, nlon = dlat_, dlon_
        dmark_new = _hav_nm(nlat, nlon, dlat, dlon)
        place(cand, node, nlat, nlon, node["t"] + dt_h * 3600, node["hdg"], node.get("pen", 0.0),
              node.get("tk", 0), node.get("sail"), node.get("pl", 0),
              min(node.get("dmin", direct), dmark_new), dmark_new, tws, twd, 0.0, calm=True)

    def direct_lay(node, tws, twd, dmark, bmark, within_h=None):
        """The closing board straight to the mark, priced like any other step in `expand`: the held or
        peeled sail, the realized factor (helm × sea state), and the current — the boat crabs so its
        track over the ground runs straight at the mark. Returns {gs (kn over the ground toward the
        mark), hdg (through the water), sail, peel} or None when the mark can't be fetched. In a
        cross current the bearing can sit in the no-go zone (or past the polar downwind) though a
        crabbed heading lays the mark, so a search from the bearing that fails starts again from
        each VMG board (#427). `within_h`: the caller only takes a lay that gets there within this
        many hours, so the second search is skipped when even the boat's top speed plus the whole
        current can't."""
        cset = cdrift = 0.0
        if cur is not None:
            cset, cdrift = cur.current_at(node["lat"], node["lon"], node["t"])
            if cdrift <= 0.01:
                cdrift = 0.0
        c_par = cdrift * math.cos(math.radians(cset - bmark))     # current along the track to the mark
        c_perp = cdrift * math.sin(math.radians(cset - bmark))    # …and across it (+ = sets to the right)

        def speed_at(hdg):
            twa = abs(_wrap180(hdg - twd))
            sp_env = _polar_speed(P, tws, twa)
            if sp_env < 0.3:
                return None
            sail, sp, is_peel = sail_step(node.get("sail"), tws, twa, sp_env)
            if realized_on:
                sp *= _realized_factor(_hs(node["lat"], node["lon"], node["t"]), twa, helm_factor, wave_coeffs)
            return sp, (sail, is_peel)

        lay = _crab_onto(bmark, c_perp, speed_at)
        if lay is None and cdrift and (within_h is None or v_any is None
                                       or dmark <= (v_any + cdrift) * within_h):
            for pos in ("beat", "run"):
                a = _vmg_twa(P, tws, pos)
                for h0 in (() if a is None else ((twd + a) % 360, (twd - a) % 360)):
                    lay = _crab_onto(bmark, c_perp, speed_at, hdg0=h0)
                    if lay is not None:
                        break
                if lay is not None:
                    break
            if lay is None and dmark >= 0.05:
                # the crab sits a hair inside the no-go zone: the board on its edge can still pass
                # the mark within ON_MARK_NM, which the close-out takes as on it (#429). Without
                # this the reference's same board beat the router by a tack. Not from a node
                # already at the mark, and only a fraction of a degree off the line: else it is a
                # way to skip the tack the close-out charges.
                lo = SPOL.min_twa(SPOL.rows_for(P), tws)
                for h in (() if lo is None else ((twd + lo + 0.01) % 360, (twd - lo - 0.01) % 360)):
                    got = speed_at(h)
                    if got is None or got[0] < 0.3:
                        continue
                    off = math.radians(h - bmark)
                    along = got[0] * math.cos(off) + c_par
                    across = got[0] * math.sin(off) + c_perp
                    if (along > 0.3 and abs(across) / along * dmark <= ON_MARK_NM
                            and abs(across) <= 0.0087 * along):          # 0.5 deg
                        return {"gs": along, "hdg": h, "sail": got[1][0], "peel": got[1][1]}
        if lay is None:
            return None
        hdg, sp, crab, (sail, is_peel) = lay
        gs = sp * math.cos(math.radians(crab)) + c_par
        return {"gs": gs, "hdg": hdg, "sail": sail, "peel": is_peel} if gs > 0.3 else None

    def lay_arrival(node, twd, dmark, lay):
        """(arrival time, is_peel) for sailing `lay` (a `direct_lay`) from `node` to the mark: the
        board at its speed over the ground plus the clock cost of a tack or peel onto it."""
        is_peel = bool(lay["peel"])                  # counted even when free (#483)
        is_tack = (node["hdg"] is not None and
                   (_wrap180(lay["hdg"] - twd) > 0) != (_wrap180(node["hdg"] - twd) > 0))
        return (node["t"] + (dmark / lay["gs"]) * 3600
                + (PEEL_COST_S if is_peel and PEEL_COST_S > 0 else 0.0)
                + (TACK_COST_S if is_tack and TACK_CUMULATIVE else 0.0)), is_peel

    def close_out(node):
        """The arrival from a node within 0.05 nm of the mark (#420): the mark as the path's last
        point, timed with the close-out at the boat's real speed. A mark it fetches is priced like a
        direct lay, and the straight line to it must be clear. One inside the no-go zone (or dead
        downwind, past the polar) is beaten (run) to on both boards at the VMG angle, solved over the
        ground with the full current (#425): the tack point comes back as a path node of its own, so
        the path and its tack count show the tack the time is charged for. Each board is checked
        against obstacles, the node's own board first, else the other order (one more tack). None
        when it can't sail there: then it sails on."""
        w = wind(node["lat"], node["lon"], node["t"])
        if not w:
            return None
        tws, twd = w
        cset = cdrift = 0.0
        if cur is not None:
            cset, cdrift = cur.current_at(node["lat"], node["lon"], node["t"])
            tws, twd = _wind_over_water(tws, twd, cset, cdrift)
            if cdrift <= 0.01:
                cdrift = 0.0
        dmark = _hav_nm(node["lat"], node["lon"], dlat, dlon)
        bmark = _bearing(node["lat"], node["lon"], dlat, dlon)
        base = {"lat": dlat, "lon": dlon, "parent": node, "board_filled": False}

        def straight_blocked():
            return bool(obstacles) and obstacles.crosses(node["lat"], node["lon"], dlat, dlon)

        if dmark < ON_MARK_NM:         # on the mark (a layline tack ends there): nothing to sail
            if straight_blocked():
                return None
            return dict(base, t=node["t"], hdg=node["hdg"], sail=node.get("sail"),
                        pl=node.get("pl", 0))
        lay = direct_lay(node, tws, twd, dmark, bmark)
        twa_m = abs(_wrap180(bmark - twd))
        a = _vmg_twa(P, tws, "beat" if twa_m < 90.0 else "run")
        if lay is not None:
            if straight_blocked():
                return None            # an exclusion zone between it and the mark: it sails on
            t_arr, is_peel = lay_arrival(node, twd, dmark, lay)
            return dict(base, t=t_arr, hdg=lay["hdg"], sail=lay["sail"],
                        pl=node.get("pl", 0) + (1 if is_peel else 0))
        # Not fetchable: two boards at the VMG angle, over the ground. Without a current that is a
        # mark inside the no-go zone (or dead downwind, past the polar). In one, the tracks over the
        # ground are what count: a mark the boat can't lay in a foul stream is beaten to the same way.
        if a is None:
            return None
        p = price(node.get("sail"), node, tws, a)
        if p is None:
            return None
        sail, sp, is_peel = p
        peel_s = PEEL_COST_S if is_peel and PEEL_COST_S > 0 else 0.0   # counted even when free
        pl = node.get("pl", 0) + (1 if is_peel else 0)
        # the order changes the tack point, not the time
        cx = cdrift * math.sin(math.radians(cset))
        cy = cdrift * math.cos(math.radians(cset))
        dx = dmark * math.sin(math.radians(bmark))
        dy = dmark * math.cos(math.radians(bmark))
        hp, hs = (twd + a) % 360, (twd - a) % 360
        hours = _two_boards(dx, dy, hp, hs, sp, cx, cy)
        if hours is None:
            return None                # a board can't make it to the mark over the ground
        legs = {hp: hours[0], hs: hours[1]}
        on_hp = node["hdg"] is not None and _wrap180(node["hdg"] - twd) > 0
        on_hs = node["hdg"] is not None and not on_hp
        coslat_n = max(0.01, math.cos(math.radians(node["lat"])))
        tack_s = TACK_COST_S if TACK_CUMULATIVE else 0.0
        for h1, h2 in ((hs, hp), (hp, hs)) if on_hs else ((hp, hs), (hs, hp)):
            u = legs[h1]
            gx = sp * math.sin(math.radians(h1)) + cx
            gy = sp * math.cos(math.radians(h1)) + cy
            tlat = node["lat"] + u * gy / 60.0
            tlon = node["lon"] + u * gx / (60.0 * coslat_n)
            if obstacles and (obstacles.crosses(node["lat"], node["lon"], tlat, tlon)
                              or obstacles.crosses(tlat, tlon, dlat, dlon)):
                continue
            # a tack onto the first board when the node is on the other one (the second order)
            first_tack = node["hdg"] is not None and (on_hp != (h1 == hp))
            t_tack = node["t"] + u * 3600 + peel_s + (tack_s if first_tack else 0.0)
            tack = {"lat": tlat, "lon": tlon, "t": t_tack, "parent": node, "hdg": h1,
                    "sail": sail, "pl": pl}
            return dict(base, parent=tack, t=t_tack + legs[h2] * 3600 + tack_s, hdg=h2,
                        sail=sail, pl=pl)
        return None                    # both ways round the tack cross a zone: it sails on

    # the fastest this boat sails anywhere on its polars (any wind), with 5% slack; None in a
    # current (no bound on it here). The arrival stop rule below prunes with it.
    v_top = None
    speeds = [p[2] for tbl in [P] + list(SP.values()) for p in (tbl or ())
              if len(p) > 2 and p[2] is not None]
    v_any = max(speeds) * max(1.0, helm_factor) * 1.05 if speeds else None   # through the water
    if cur is None:
        v_top = v_any
    start = {"lat": slat, "lon": slon, "t": t0, "parent": None, "hdg": None, "sail": start_sail}
    frontier = [start]
    reached = None
    snaps = []
    stop = "steps"                 # why a leg that doesn't arrive stopped (#326); see the loop
    calm_end = False               # …and whether the whole front was waiting out a calm then
    lim_stall = [float("inf"), 0, 0]   # #474: best distance to the mark, stalled gens, hits then
    for _ in range(max_steps):
        if deadline and time.time() > deadline:
            stop = "time_budget"
            break
        if lim and not limits_relaxed and frontier:
            d_now = min(_hav_nm(n["lat"], n["lon"], dlat, dlon) for n in frontier)
            n_hits = sum(lim_hits.values())
            if d_now < lim_stall[0] - 0.01:
                lim_stall[:] = [d_now, 0, n_hits]
            else:
                lim_stall[1] += 1
                if lim_stall[1] >= LIMIT_STALL_GENS and n_hits > lim_stall[2]:
                    stop = "limits"            # boxed in by the limits: routed again, relaxed
                    break
        cand = {}
        # ADAPTIVE ENDGAME: shrink this generation's step as the frontier nears the mark, so the
        # final approach is solved at fine resolution instead of orbiting in leg-sized hops. The
        # direct-lay shortcut below keeps the FULL dt_h window (it is exact — one true-speed
        # segment), so a fetchable mark still closes early.
        gen_dt = dt_h
        if ENDGAME_DT and frontier:
            d_best = min(_hav_nm(n["lat"], n["lon"], dlat, dlon) for n in frontier)
            gen_dt = min(dt_h, max(ENDGAME_DT_MIN, d_best / ENDGAME_DIV))
        local = []
        for node in frontier:
            w = wind(node["lat"], node["lon"], node["t"])
            if not w:
                continue               # no forecast in reach: the route doesn't sail from here
            tws, twd = w
            if cur is not None:            # 2d lever b: the sails feel the wind over the WATER
                _cs, _cd = cur.current_at(node["lat"], node["lon"], node["t"])
                tws, twd = _wind_over_water(tws, twd, _cs, _cd)
            local.append((node, tws, twd, _hav_nm(node["lat"], node["lon"], dlat, dlon),
                          _bearing(node["lat"], node["lon"], dlat, dlon)))
        # DIRECT LAY: can any node fetch the mark within one full step? Take the EARLIEST arrival over
        # the whole frontier (not the first node that happens to fetch), priced like a normal step:
        # held/peeled sail, helm × sea state, current, and the clock cost of a tack or peel onto it.
        crabs = {}                     # node id -> the heading that tracks straight at the mark
        for node, tws, twd, dmark, bmark in local:
            lay = direct_lay(node, tws, twd, dmark, bmark, within_h=dt_h)
            if lay is not None and abs(_wrap180(lay["hdg"] - bmark)) > 1e-6:
                crabs[id(node)] = lay["hdg"]
            if lay is None or dmark > lay["gs"] * dt_h or (
                    obstacles and obstacles.crosses(node["lat"], node["lon"], dlat, dlon)):
                continue
            t_arr, is_peel = lay_arrival(node, twd, dmark, lay)
            if lim and not limits_relaxed and (reached is None or t_arr < reached["t"]) and \
                    not lim_ok(RL.check(lim, tws, abs(_wrap180(lay["hdg"] - twd)), lim_hs(node))
                               or lim_board(node["lat"], node["lon"], node["t"], dlat, dlon,
                                            t_arr, lay["hdg"])):
                continue               # #474: the board in breaks a limit; the search sails on
            if (reached is None or t_arr < reached["t"]) and wind_along(
                    node["lat"], node["lon"], node["t"], dlat, dlon, t_arr):
                reached = {"lat": dlat, "lon": dlon, "t": t_arr,
                           "parent": node, "hdg": lay["hdg"], "sail": lay["sail"],
                           "pl": node.get("pl", 0) + (1 if is_peel else 0),
                           "board_filled": board_borrowed(node["lat"], node["lon"], node["t"],
                                                          dlat, dlon, t_arr)}
        # Once a lay is found, only nodes that could still beat it sail on, and the search stops when
        # none can (#410). A node can't get there sooner than straight at the mark at the boat's top
        # speed anywhere on its polars (any wind; helm above 1 included). No step-length floor: the
        # endgame shrinks the step, and a layline tack ends early when its second board reaches the
        # mark (#419 review). In a current there is no speed bound here: every node not yet past
        # the arrival sails on.
        if reached:
            if v_top:
                local = [n for n in local if n[0]["t"] + n[3] / v_top * 3600.0 < reached["t"]]
            else:
                local = [n for n in local if n[0]["t"] < reached["t"]]
            if not local:
                break
        boxed = []                     # #474: nodes whose every way on breaks a limit
        for node, tws, twd, dmark, bmark in local:
            # CONE GATE: only fan headings within a wide cone of the bearing-to-mark (drops the
            # truly-backward third), plus the VMG-optimal angles (always kept). If the whole cone is
            # obstacle-blocked here, reopen the FULL fan so avoidance can still detour around land.
            vmg = _vmg_headings(P, tws, twd)
            coned = [h for h in headings if abs(_wrap180(h - bmark)) <= ROUTE_CONE_DEG]
            # …and the heading straight at the mark (#411): on a reach that is the fastest way there,
            # and off the fan's grid the route zig-zags either side of it and closes slow
            fan = coned + vmg + [bmark]
            if id(node) in crabs:
                # …and in a cross current the heading whose track over the ground runs straight at
                # it (#427): the bearing itself is set off the line, and on a reach the boat that
                # sags below the line ends up beating back up to the mark
                fan.append(crabs[id(node)])
            # LAYLINE COMMIT (#1): if this node can already lay the mark — the mark bears more than the
            # VMG angle off the LOCAL wind axis (dead-upwind on a beat / dead-downwind on a run) — there
            # is no reason to keep offering the opposite tack; drop it so the boat fetches the layline
            # instead of free-tacking up to the mark. Between the laylines both boards stay open (the
            # strategic side choice is preserved). Re-evaluated every generation against the node-local
            # wind, so a genuine shift re-opens the layline rather than locking a stale one.
            gate = None
            cw = drift_of(node) if cur is not None else None
            if cw is not None:
                # in a current the layline commit and the overstand gate are judged in the water's
                # frame (#429): the mark as the boat must sail to it through the water (W = D - C*T)
                # against the wind over the water, the wind it steers on. Over the ground they
                # dropped the crabbed heading, or the board that lays the mark.
                _th, wx, wy, _cone, _v = water_goal(node["lat"], node["lon"], dmark, tws, twd, cw)
                bw = math.degrees(math.atan2(wx, wy)) % 360
                pos_w = _point_of_sail(abs(_wrap180(bw - twd)))
                if LAYLINE_COMMIT and pos_w in ("beat", "run") and dmark <= LAYLINE_COMMIT_NM:
                    fan = _layline_fan(P, tws, twd, pos_w, bw, fan)
                gate = ()
                if LAYLINE_GATE and pos_w in ("beat", "run"):
                    wb = math.radians(twd if pos_w == "beat" else twd + 180.0)
                    gate = (math.sin(wb), math.cos(wb), cw)
            elif LAYLINE_COMMIT and _pos0 in ("beat", "run") and dmark <= LAYLINE_COMMIT_NM:
                fan = _layline_fan(P, tws, twd, _pos0, bmark, fan)
            lim_blocked[0] = 0
            placed, blocked, back = expand(node, fan, tws, twd, gen_dt, cand, gate=gate)
            if LAYLINE_TACK and TACK_CUMULATIVE:
                if cw is not None:
                    # in a current a leg that reaches over the ground can be a beat or a run
                    # through the water: offer both, the solve keeps what lays the mark (#427)
                    layline_tack(node, tws, twd, gen_dt, cand, "beat")
                    layline_tack(node, tws, twd, gen_dt, cand, "run")
                elif _pos0 in ("beat", "run"):
                    layline_tack(node, tws, twd, gen_dt, cand, _pos0)
            if placed == 0 and blocked > 0 and obstacles is not None:
                placed, blocked, back = expand(node, headings + vmg, tws, twd, gen_dt, cand, gate=gate)
            if placed == 0 and back > 0:
                # every heading gave back too much ground (an obstacle detour / a foul stream really
                # does need to retreat) — fail open for THIS node so the boat is never stranded
                _p, blocked, _b = expand(node, headings + vmg, tws, twd, gen_dt, cand, monotone=False,
                                         gate=gate)
                placed = _p
            if placed == 0 and lim_blocked[0]:
                # #474: every way on from here breaks a limit. Held back: it sails on (penalised)
                # only if no node this generation has a way on inside the limits (below)
                boxed.append((node, headings + vmg, tws, twd, gate))
            blocked_hits += blocked
            if placed == 0 and blocked == 0 and back == 0 and becalmed(node, tws, twd):
                hold(node, tws, twd, gen_dt, cand)
        if boxed and not cand:
            # the whole front is boxed in by the limits: sail on breaking them rather than strand
            # the boat; the route reports the time it spends outside them
            for node, hdgs, tws, twd, gate in boxed:
                expand(node, hdgs, tws, twd, gen_dt, cand, monotone=False, gate=gate, relax=True)
        if not cand:
            # why the search died (#326): no forecast wind for any node, else every heading blocked
            # A front that had wind at the leg start but none now: the forecast ended ("forecast_end")
            stop = ("blocked" if local else
                    "forecast_end" if any(wind(n["lat"], n["lon"], t0) for n in frontier) else "no_wind")
            calm_end = bool(frontier) and all(n.get("calm") for n in frontier)
            break
        frontier = list(cand.values())
        if capture:
            snaps.append(frontier)
        # A node that lands within 0.05 nm of the mark has arrived: it is scored with its short
        # close-out, like any other arrival, and sails no further. The search goes on while another
        # node could still beat the best arrival (the stop rule above, #420): a near-mark node that
        # has to tack to close must not cut off a branch that fetches the mark sooner.
        near = [n for n in frontier if _hav_nm(n["lat"], n["lon"], dlat, dlon) < 0.05
                and wind(dlat, dlon, n["t"])]
        arrived_ids = set()
        for n in near:
            arr = close_out(n)         # checks its own board(s) against obstacles (#425)
            if arr is None:
                continue               # can't sail the close-out from here: it sails on instead
            # its boards: straight in, or node -> tack point -> mark
            boards = [(arr["parent"], arr)] + ([(n, arr["parent"])] if arr["parent"] is not n else [])
            if not all(wind_along(p["lat"], p["lon"], p["t"], q["lat"], q["lon"], q["t"])
                       for p, q in boards):
                continue
            if lim and not limits_relaxed and not all(
                    lim_ok(lim_at(p["lat"], p["lon"], p["t"], q["hdg"])
                           or lim_board(p["lat"], p["lon"], p["t"], q["lat"], q["lon"], q["t"],
                                        q["hdg"])) for p, q in boards if q.get("hdg") is not None):
                continue               # #474: a close-out board breaks a limit: it sails on
            # only the board into the mark: the first board's one sample is the tack point, a path
            # node that `wind_filled` already counts
            p, q = boards[0]
            arr["board_filled"] = board_borrowed(p["lat"], p["lon"], p["t"], q["lat"], q["lon"], q["t"])
            arrived_ids.add(id(n))
            if reached is None or arr["t"] < reached["t"]:
                reached = arr
        if arrived_ids:
            frontier = [n for n in frontier if id(n) not in arrived_ids]
            if not frontier:
                break
    # #31: a leg that never closes on its target (time budget out, or every heading blocked) returns
    # its NEAREST node — flagged `reached: False` so the caller stops the course there instead of
    # chaining the next leg from the mark (a free teleport, possibly across land).
    arrived = reached is not None
    if not reached:
        reached = min(frontier, key=lambda n: _hav_nm(n["lat"], n["lon"], dlat, dlon))

    path, node, into, sails, peels = [], reached, [], [], 0
    calm_s = 0.0                   # time the path spends waiting out a calm (#326)
    while node is not None:
        if node.get("calm") and node["parent"] is not None:
            calm_s += node["t"] - node["parent"]["t"]
        h_in = None if node.get("calm") else node["hdg"]       # heading sailed INTO this point
        # `hdg_in` rides the final path only (the step table reads it, #477); never in the result
        path.append({"lat": round(node["lat"], 5), "lon": round(node["lon"], 5), "t": node["t"],
                     "hdg_in": h_in})
        sails.append(node.get("sail"))
        peels = max(peels, node.get("pl", 0))     # modeled peels accrue monotonically along the path
        into.append(h_in)
        node = node["parent"]
    path.reverse(); into.reverse(); sails.reverse()
    # the SAILED segments as (k, heading leaving path[k]); a calm wait (#326) isn't sailed, so it
    # isn't a heading, a tack or a realized-speed sample, and the headings stay on their own points
    segs = [(k, into[k + 1]) for k in range(len(path) - 1) if into[k + 1] is not None]
    hdgs = [h for _k, h in segs]
    # sail track (2g): collapse consecutive same-DISPLAY sails into the runs actually flown, recording
    # where each begins (sails[k] is the sail flown INTO path[k]). `peels` is the count of MODELED
    # aerodynamic peels (the `pl` the search accrued — jib change-downs J1→J2 share a curve and aren't
    # routing peels). The whole-route plan is built from these in optimize_course, so the sail plan
    # reflects the sailed sails, not a post-hoc per-leg guess.
    sail_track = []
    for k, s in enumerate(sails):
        if s is None:
            continue
        if not sail_track or sail_track[-1]["sail"] != s:
            # `t` is where the first segment flown with it ENDS (path[k]); `t_start` where that
            # segment begins, i.e. when the sail was set (#544: the leg's sail at a time)
            sail_track.append({"sail": s, "lat": path[k]["lat"], "lon": path[k]["lon"],
                               "t": path[k]["t"],
                               "t_start": path[k - 1]["t"] if k > 0 else path[k]["t"]})
    sail_end = sail_track[-1]["sail"] if sail_track else start_sail
    sailed = sum(_hav_nm(path[i]["lat"], path[i]["lon"], path[i + 1]["lat"], path[i + 1]["lon"])
                 for i in range(len(path) - 1))
    # tacks/gybes = genuine port↔starboard crossings along the path. Each `segs` heading is the one
    # sailed on the segment LEAVING `path[k]` at `path[k]["t"]`, so classify the board against the wind LOCAL to
    # that point/time — NOT a single frozen leg-start wind. On a leg where the breeze clocks (e.g. a long
    # light beat) the stale-wind version miscounts every shift-following heading swing as a tack and badly
    # over-reports; sampling local wind makes the count the real maneuver tally (tacks upwind / gybes down).
    # In a current the board is classified against the wind over the water, the wind the router
    # steered and charged its tacks on (#427), not the forecast wind over the ground.
    tacks = 0
    prev_side = None
    tally = CR.Tally() if rule is not None else None

    def chart_tally(tws, twa, hours):
        """#501: a segment where the chart forced a slower sail than the polar's, or had none."""
        sp_env = _polar_speed(P, tws, twa)
        if sp_env < 0.3:
            return
        opt = polar_sail(tws, twa)
        got = chart_choice(tws, twa, opt, sp_env)
        if got[3] == "uncovered":
            tally.uncovered(tws, twa, opt, hours)
        elif got[3] == "unsailable":   # charted sails the polar can't sail: flew the polar's
            tally.unsailable(tws, twa, got[4], opt, hours)
        elif opt is not None and got[0] != opt:
            tally.forced(tws, twa, got[0], opt, got[1], sp_env, hours)
    rf_sum = hs_sum = 0.0          # realized-factor + sea-state accumulators (the coaching number)
    broken_s = {}
    for k, h in segs:
        p = path[k]
        w = wind(p["lat"], p["lon"], p["t"])
        if not w:
            continue
        if cur is not None:
            w = _wind_over_water(w[0], w[1], *cur.current_at(p["lat"], p["lon"], p["t"]))
        side = "stbd" if _wrap180(w[1] - h) > 0 else "port"
        if rule is not None:           # #501: what the chart did on this segment
            chart_tally(w[0], abs(_wrap180(h - w[1])), (path[k + 1]["t"] - p["t"]) / 3600.0)
        if prev_side and side != prev_side:
            tacks += 1
        prev_side = side
        if lim:                    # #474: the time this route spends outside the limits
            q = path[k + 1]        # the whole segment, every limit broken anywhere on it
            keys = set(RL.broken(lim, w[0], abs(_wrap180(h - w[1])), lim_hs(p)))
            for la, lo, tt in lim_samples(p["lat"], p["lon"], p["t"], q["lat"], q["lon"], q["t"]):
                keys.update(lim_keys(la, lo, tt, h))
            for lk in keys:
                broken_s[lk] = broken_s.get(lk, 0.0) + (q["t"] - p["t"])
        if realized_on:
            hs = _hs(p["lat"], p["lon"], p["t"])
            rf_sum += _realized_factor(hs, abs(_wrap180(h - w[1])), helm_factor, wave_coeffs)
            hs_sum += hs
    realized_mean = round(rf_sum / len(hdgs), 3) if (realized_on and hdgs) else 1.0
    hs_mean = round(hs_sum / len(hdgs), 2) if (realized_on and hdgs) else 0.0
    # equal-time isochrone curves (down-sampled) — each generation's frontier sorted by bearing from
    # the leg start, so it draws as an arc fanning outward; ~ISO_CURVES per leg, ≤ISO_PTS pts each.
    isochrones = []
    if capture and snaps:
        stride = max(1, len(snaps) // max(1, ISO_CURVES))
        for i in range(0, len(snaps), stride):
            snap = sorted(snaps[i], key=lambda nd: _bearing(slat, slon, nd["lat"], nd["lon"]))
            if len(snap) > ISO_PTS:
                step = len(snap) / float(ISO_PTS)
                snap = [snap[int(k * step)] for k in range(ISO_PTS)]
            poly = [[round(nd["lat"], 4), round(nd["lon"], 4)] for nd in snap]
            if len(poly) >= 2:
                isochrones.append(poly)
    out = {"path": path, "eta": reached["t"], "sailed_nm": round(sailed, 2),
            "reached": arrived,
            # why it stopped short (#326): "blocked" (every heading blocked), "no_wind" (no forecast
            # wind for any node, "forecast_end" when it ran out in time), "time_budget", "steps";
            # None if arrived. `calm_end`: the whole front was becalmed when the wind ran out.
            "stop": None if arrived else stop,
            "calm_end": (not arrived) and calm_end,
            "becalmed_h": round(calm_s / 3600.0, 1),
            "short_nm": 0.0 if arrived else round(_hav_nm(reached["lat"], reached["lon"], dlat, dlon), 2),
            "direct_nm": round(direct, 2), "tacks": tacks,
            "first_heading": round(hdgs[0]) if hdgs else None,
            "blocked_steps": blocked_hits, "isochrones": isochrones,
            "sail_track": sail_track, "peels": peels, "sail_end": sail_end,
            "realized_factor": realized_mean, "hs_mean": hs_mean,
            # path nodes sailed from on borrowed nearby wind (the forecast itself had none there),
            # plus the closing board when it borrowed on the way to the mark (#221)
            "wind_filled": (sum(1 for p in path[:-1] if not wf.wind_at(p["lat"], p["lon"], p["t"]))
                            + (1 if arrived and reached.get("board_filled") else 0))}
    if tally is not None:
        out["chart_tally"] = tally
    if lim:
        out["limits"] = {"hits": lim_hits, "broken_s": broken_s, "relaxed": bool(limits_relaxed)}
        if (not arrived and not limits_relaxed and lim_hits
                and stop in ("steps", "blocked", "limits")
                and not (deadline and time.time() > deadline)):
            # no way to the mark inside the limits: route it breaking them, and say so (#474)
            again = route_leg(**dict(_args, limits_relaxed=True))
            if again.get("reached"):
                return again
    return out


def _rounding_offset(plat, plon, mlat, mlon, side, nm=None):
    """#3 rounding side: a small standoff point to the correct side of a port/starboard mark, so the
    route passes it on the legal side instead of cutting either way. The boat leaving a mark to PORT
    keeps it on its port hand → it passes to the right of the inbound course → offset 90° right of the
    approach bearing (left for starboard). Returns (lat, lon); the real mark is still recorded for
    display. `side` other than port/starboard → no offset (gates pass between; 'none' marks unchanged)."""
    if side not in ("port", "starboard"):
        return mlat, mlon
    nm = ROUND_OFFSET_NM if nm is None else nm
    b_in = _bearing(plat, plon, mlat, mlon)
    off = (b_in + 90.0) if side == "port" else (b_in - 90.0)
    return _advance(mlat, mlon, off, nm)


def _rounding_corner(plat, plon, mlat, mlon, nlat, nlon, side, nm=None):
    """The way round a port/starboard mark after the inbound standoff (#52): points on the same
    small circle, turning the legal way (port = counter-clockwise), ending at the EXIT standoff
    (90° off the outbound bearing to the next point, same side). Each step turns at most 90°, so no
    straight step cuts across the mark. Before, the next leg started from the inbound standoff, and
    on any turn over 90° the route left the mark on the wrong side. [] when there's nothing to turn,
    or when the course bends less than 90° AWAY from the mark side (a port mark on a slight right
    bend is passed, not looped)."""
    if side not in ("port", "starboard"):
        return []
    nm = ROUND_OFFSET_NM if nm is None else nm
    b_in = _bearing(plat, plon, mlat, mlon)
    b_out = _bearing(mlat, mlon, nlat, nlon)
    if side == "port":
        a0, turn = b_in + 90.0, -((b_in - b_out) % 360.0)        # turn left: bearings fall
    else:
        a0, turn = b_in - 90.0, (b_out - b_in) % 360.0           # turn right: bearings rise
    if abs(turn) < 1.0 or abs(turn) > 270.0:
        return []              # straight on, or the course bends away from the mark: just pass it
    n = max(1, int(math.ceil(abs(turn) / 90.0)))
    return [_advance(mlat, mlon, (a0 + turn * k / n) % 360.0, nm) for k in range(1, n + 1)]


def _corner_speed(wf, P, lat, lon, t, hdg, helm=1.0):
    """Speed (kn) for one step round a mark on heading `hdg`: the polar at the wind there, or the
    beat VMG made good along `hdg` when it points inside the no-go zone. None: no wind, no speed."""
    w = wf.wind_at(lat, lon, t) or _nearby_wind(wf, lat, lon, t)
    if not w:
        return None
    tws, twd = w
    twa = abs(_wrap180(hdg - twd))
    sp = _polar_speed(P, tws, twa)
    if sp < 0.3:
        beat = _vmg_twa(P, tws, "beat")
        # both tacks together: the upwind VMG, stretched onto a course `twa` off the wind
        sp = (_polar_speed(P, tws, beat) * math.cos(math.radians(beat)) / math.cos(math.radians(twa))
              if beat is not None and twa < beat else 0.0)
    sp *= helm
    return sp if sp >= 0.3 else None


def _corner_tacks(wf, P, a, b, t):
    """The two ways to tack from `a` to `b` round a mark when the step points inside the no-go
    zone: [(a, c, b)] with c the tack point (one tack first, or the other), or None when the step
    is sailed straight (or there's no wind: `_corner_speed` refuses that step anyway). The route
    sails one of them: its two boards are checked, priced and put in the path, not the chord."""
    w = wf.wind_at(a[0], a[1], t) or _nearby_wind(wf, a[0], a[1], t)
    if not w:
        return None
    tws, twd = w
    if _polar_speed(P, tws, abs(_wrap180(_bearing(*a, *b) - twd))) >= 0.3:
        return None
    beat = _vmg_twa(P, tws, "beat")
    if beat is None:
        return None
    k = math.cos(math.radians(a[0]))
    ve, vn = (b[1] - a[1]) * 60.0 * k, (b[0] - a[0]) * 60.0        # a → b, nm east / north
    u = [(math.sin(math.radians(h)), math.cos(math.radians(h))) for h in (twd + beat, twd - beat)]
    det = u[0][0] * u[1][1] - u[0][1] * u[1][0]
    if abs(det) < 1e-9:
        return None
    s1 = (ve * u[1][1] - vn * u[1][0]) / det                         # v = s1·u0 + s2·u1
    s2 = (u[0][0] * vn - u[0][1] * ve) / det
    out = []
    for d, (ue, un) in ((s1, u[0]), (s2, u[1])):
        out.append((a, (a[0] + d * un / 60.0, a[1] + d * ue / (60.0 * max(0.1, k))), b))
    return out


def _corner_leg(wf, P, leg, pts, dlat, dlon, leg_obs, helm_factor):
    """Sail the rounding `pts` [(lat, lon)] from the end of `leg` round the mark at (dlat, dlon):
    `leg` with the corner's steps added to its path, ETA, distance and tacks, or None when there's
    no clean way round (a board crosses an obstacle, or no wind/speed on a step).

    The straight boards actually sailed: a step that points inside the no-go zone is tacked, and
    its two boards (not the chord) are what's checked, priced and drawn (Codex on #287). Steps are
    a 0.1 nm circle's chords, so the boards stay close. Each tack put in costs TACK_COST_S of
    clock, like a tack anywhere else on the route (#293)."""
    TACK_COST_S = tack_cost_s()
    boards, n_tacks = [], 0                 # (a, b, tack at b?)
    for a, b in zip(pts, pts[1:]):
        if leg_obs is not None and leg_obs.crosses(*a, *b):
            return None
        tk = _corner_tacks(wf, P, a, b, leg["eta"])
        if tk is None:
            boards.append((a, b, False))
            continue
        clear = [o for o in tk if leg_obs is None or not (
            leg_obs.crosses(*o[0], *o[1]) or leg_obs.crosses(*o[1], *o[2]))]
        if not clear:
            return None
        # the tack point farther from the mark: the boards stay outside the circle
        _p, c, _q = max(clear, key=lambda o: _hav_nm(*o[1], dlat, dlon))
        boards += [(a, c, True), (c, b, False)]
        n_tacks += 1
    # priced like any step: the polar at the wind there (forecast, or borrowed within the fill
    # limit), helm included. No wind or no speed: no corner, and the side check judges.
    tt, extra, steps = leg["eta"], 0.0, []
    for a, b, tack in boards:
        d = _hav_nm(*a, *b)
        kn = _corner_speed(wf, P, a[0], a[1], tt, _bearing(*a, *b), helm_factor)
        if kn is None:
            return None
        tt += d / kn * 3600.0
        extra += d
        # hdg_in / corner ride the final path only (the step table, #477): a rounding board is
        # sailed and priced without the current
        steps.append({"lat": round(b[0], 5), "lon": round(b[1], 5), "t": tt,
                      "hdg_in": _bearing(*a, *b), "corner": True})
        if tack:
            tt += TACK_COST_S
    if not steps:
        return None
    return dict(leg, path=list(leg["path"]) + steps, eta=tt,
                sailed_nm=round(leg["sailed_nm"] + extra, 2), tacks=leg["tacks"] + n_tacks)


def _track_sail_at(track, t):
    """The sail flown INTO the path point at time `t` on a leg's sail track. Each run is recorded
    at the END of the first segment flown with it (`t`) and begins where that segment starts
    (`t_start`), so the sail into a point at `t` is the last run set strictly before `t`; a run
    set AT `t` is the segment leaving that point. A run with no `t_start` (an older track) counts
    from its `t`. The first run before the track starts; None with no track or no time."""
    if not track or t is None:
        return None
    s = None
    for e in track:
        ts = e.get("t_start", e.get("t"))
        if ts is None:
            continue
        on_start = e.get("t_start") is None or ts == e.get("t")   # set at a point, not before it
        if ts < t - 1e-6 or (on_start and ts <= t + 1e-6):
            s = e.get("sail") or s
        elif s is None:
            return e.get("sail")
        else:
            break
    return s


def _sweep(pts, mlat, mlon):
    """Signed angle (deg) the bearing from the mark to the boat turns through along `pts`
    [(lat, lon)]: negative = the boat went counter-clockwise round it (mark on its left)."""
    tot, prev = 0.0, None
    for la, lo in pts:
        if _hav_nm(la, lo, mlat, mlon) < 1e-4:
            continue
        b = _bearing(mlat, mlon, la, lo)
        if prev is not None:
            tot += _wrap180(b - prev)
        prev = b
    return tot


def _wrong_side(pts, mlat, mlon, side, touch=True):
    """Did the path `pts` (the leg(s) around a mark) leave the mark on the wrong side? (#52, #242)
    The string test: the taut path from its first point to its last must lie on the `side`
    hand of the mark. A rounding mark (`touch`) must also be touched, so the ideal path bends
    round it; an island only has to be on the right hand. Extra loops the legal way are fine."""
    if side not in ("port", "starboard") or len(pts) < 2:
        return False
    (alat, alon), (blat, blon) = pts[0], pts[-1]
    if _hav_nm(alat, alon, mlat, mlon) < 1e-4 or _hav_nm(blat, blon, mlat, mlon) < 1e-4:
        return False
    sw = _sweep(pts, mlat, mlon)
    sgn = -1.0 if side == "port" else 1.0
    b_in, b_out = _bearing(alat, alon, mlat, mlon), _bearing(mlat, mlon, blat, blon)
    turn = ((b_in - b_out) if side == "port" else (b_out - b_in)) % 360.0
    if touch and turn <= 270.0:
        ideal = sgn * (turn + 180.0)
    else:
        # an island, or a mark the course bends less than 90° away from: on the right hand only
        # (the same rule `_rounding_corner` passes it by)
        st = _sweep([pts[0], pts[-1]], mlat, mlon)
        ideal = st if st * sgn >= 0 else st + sgn * 360.0
    k = round((sw - ideal) / 360.0)
    return k * sgn < 0


# --- sparse-GRIB coverage gate + route-sanity guard --------------------------
def _wind_uncovered(wf, full_path):
    """How many route points had no forecast at all (U3a): `wind_coverage` is rounded, so 99.6%
    reads 1.0; the Lab claims the whole route only when this is 0."""
    return sum(1 for p in full_path or [] if wf.detail_at(p["lat"], p["lon"], p["t"]) is None)


def _wind_coverage(wf, full_path):
    """Fraction of the routed path that had REAL multi-model coverage (vs the optimizer's constant
    fallback wind). A sparse GRIB silently routes on `route_leg`'s fallback; this measures that."""
    if not full_path:
        return 0.0
    covered = sum(1 for p in full_path if wf.detail_at(p["lat"], p["lon"], p["t"]) is not None)
    return round(covered / len(full_path), 2)


def _leg_wind(wf, path):
    """(fewest models, lowest agreement, points with no forecast) over EVERY point of a leg's
    path (U3a). The leg's `confidence` is one midpoint sample: a split elsewhere on the leg, or a
    model running out partway (one model has nothing to disagree with and reads 1.0), shows only
    here. A point with no wind (the router's fallback or borrowed wind) is counted, not skipped:
    the Lab says that leg's agreement is unknown. Models None when the field never says which
    models it used (a fixed test wind). Runs (#602): the fewest forecast runs giving wind (each
    ensemble member one run, `n_samples`), so one ensemble's members still count as many."""
    n_min = c_min = r_min = None
    missing = 0
    for p in path or []:
        if p.get("t") is None:
            continue
        d = wf.detail_at(p["lat"], p["lon"], p["t"])
        if not d:
            missing += 1
            continue
        c = d.get("confidence")
        if c is not None:
            c_min = c if c_min is None or c < c_min else c_min
        ms = d.get("models")
        if ms is not None:
            n = len(set(ms))
            n_min = n if n_min is None or n < n_min else n_min
        ns = d.get("n_samples")
        if ns is not None:
            r_min = ns if r_min is None or ns < r_min else r_min
    return n_min, c_min, missing, r_min


def _held_share(wf, full_path):
    """{"start", "end": share, "start_n", "end_n": points} of the route sailed on a forecast's edge
    frame standing in for a time no model's frames reach: before any forecast starts, or past where
    every model ends, held (`held`) or within one frame step of the edge (`edge_side`) (U3a).
    `wind_coverage` counts those as covered; this says how much of it wasn't. The share is of the
    route's TIME (#586): each point stands for half the time to each neighbour, so a few widely
    spaced held points weigh what they sailed, not their count. A route with no elapsed time falls
    back to the point count. A share never rounds to 0 while a point is there (0.01), and the
    counts are exact."""
    pts = list(full_path or [])
    n = len(pts)
    ts = [float(p["t"]) for p in pts]
    span = (ts[-1] - ts[0]) if n > 1 else 0.0
    cnt = {"start": 0, "end": 0}
    wt = {"start": 0.0, "end": 0.0}
    for i, p in enumerate(pts):
        d = wf.detail_at(p["lat"], p["lon"], p["t"])
        if not d:
            q = _nearby_point(wf, p["lat"], p["lon"], p["t"])
            d = wf.detail_at(*q, p["t"]) if q else None
        side = (d.get("held_side") or "end") if d and d.get("held") else (d or {}).get("edge_side")
        if side:      # held, or an edge frame used within one frame step past its time (U3a)
            k = "start" if side == "start" else "end"
            cnt[k] += 1
            if span > 0:
                lo, hi = ts[max(0, i - 1)], ts[min(n - 1, i + 1)]
                wt[k] += max(0.0, hi - lo) / 2.0
    share = {k: (wt[k] / span if span > 0 else cnt[k] / n if n else 0.0) for k in cnt}
    out = {k: (max(0.01, round(min(1.0, share[k]), 2)) if cnt[k] else 0.0) for k in cnt}
    out.update(start_n=cnt["start"], end_n=cnt["end"])
    return out


def _leg_self_crossings(full_path, legs, start_epoch):
    """Per-leg self-intersection count of the routed path — a self-crossing leg is the light-air
    'loops at the mark' tell. Legs are checked separately: crossing an EARLIER leg at a rounding is
    normal course geometry (a W/L course crosses itself by design); a leg crossing ITSELF is not."""
    def ccw(p, q, r):
        return (r[1] - p[1]) * (q[0] - p[0]) > (q[1] - p[1]) * (r[0] - p[0])

    def cross(a, b, c, d):
        return ccw(a, c, d) != ccw(b, c, d) and ccw(a, b, c) != ccw(a, b, d)

    out = {}
    bounds = [float(start_epoch)] + [l["eta_epoch"] for l in legs]
    for i, leg in enumerate(legs):
        pts = [(p["lat"], p["lon"]) for p in full_path
               if bounds[i] <= p["t"] <= bounds[i + 1]][:400]
        n = 0
        for a in range(len(pts) - 1):
            for b in range(a + 2, len(pts) - 1):
                if cross(pts[a], pts[a + 1], pts[b], pts[b + 1]):
                    n += 1
        if n:
            out[leg["to"]] = n
    return out


def _route_sanity(wf, legs, coverage, P, timed_out):
    """Flag a route that's likely wrong because the wind field was sparse/degraded. Returns
    (warnings, degraded). `degraded` means: do not trust this route — the inputs were too thin."""
    warnings, degraded = [], False
    if not wf.loaded:
        warnings.append("No forecast loaded. No wind to route on. Don't use it. "
                        "Try again when a forecast is out.")
        degraded = True
    elif coverage < COVERAGE_MIN:
        warnings.append(f"The forecast covers only {int(coverage * 100)}% of the route. Don't trust "
                        "the legs it misses.")
        degraded = True
    pmax = max((s for _, _, s in P), default=0.0)
    for l in legs:
        mins = l.get("leg_minutes") or 0.0
        if mins > 0 and pmax > 0 and l.get("sailed_nm"):
            spd = l["sailed_nm"] / (mins / 60.0)
            if spd > pmax * 1.2:
                warnings.append(f"Leg to {l['to']} averages {spd:.1f} kts, faster than the boat can go "
                                f"(~{pmax:.0f} kts). Probably missing wind data.")
                degraded = True
        if l.get("wind") is None:
            warnings.append(f"Leg to {l['to']}: no forecast wind mid-leg. Its sail call is a guess.")
    if timed_out:
        warnings.append("Routing ran out of time. The route may be cut short. Run it again.")
    return warnings, degraded


FINISH_TOL_NM = 3.0     # a route whose path ends farther than this from the finish didn't finish


def incomplete_reason(result, finish_pt=None, tol_nm=FINISH_TOL_NM):
    """Why a course result can't stand for a whole course, or None when it can (#31). Reads the
    router's own `incomplete` flag (a leg that stalled short of its mark) AND — for results built
    elsewhere, or when the flag is missing — the end-of-path distance to `finish_pt` (lat, lon), the
    same 3 nm rule the retro study uses. Callers drop / retry / refuse to score on a reason."""
    if not result or not result.get("available", True) or not result.get("path"):
        return (result or {}).get("note") or "no route"
    inc = result.get("incomplete")
    if inc:
        return f"stopped {inc.get('short_nm')} nm short of {inc.get('to')} ({inc.get('reason')})"
    if finish_pt and finish_pt[0] is not None:
        last = result["path"][-1]
        gap = _hav_nm(last["lat"], last["lon"], finish_pt[0], finish_pt[1])
        if gap > tol_nm:
            return f"ends {gap:.1f} nm short of the finish"
    return None


# --- full course -------------------------------------------------------------
PER_MODEL_BUDGET_S = float(os.environ.get("ROUTE_PER_MODEL_BUDGET_S", "120"))  # total budget for the path fan


# Routing resolution presets (2.5): heading-fan degrees, per-leg step ceiling (h), time budget (s).
# Fine = sharper near shore / tight marks but slower; Fast = quicker, coarser; Auto = balanced default.
RESOLUTIONS = {
    "fast": {"hstep": 18, "dt_cap": 1.5, "budget": 60},
    "auto": {"hstep": 12, "dt_cap": 1.0, "budget": 90},
    "fine": {"hstep": 8, "dt_cap": 0.6, "budget": 200},
}
# #483 (c): the budget grows with the course. A leg's search grows about with the square of its
# length (more steps, each with more lanes), so a course whose legs are no longer than BUDGET_REF_NM
# (measured as the root of the summed squared legs: one 300 nm leg counts more than ten 30 nm ones)
# keeps the preset budget, and a longer one gets it times (that / BUDGET_REF_NM) squared, up to
# BUDGET_MAX_S. The budget only caps a search: a route that finishes sooner still stops at once.
BUDGET_REF_NM = float(os.environ.get("ROUTE_BUDGET_REF_NM", "250"))
BUDGET_MAX_S = float(os.environ.get("ROUTE_BUDGET_MAX_S", "3600"))


def scaled_budget_s(base_s, leg_nms):
    """The time budget (s) for a course with legs `leg_nms` (nm), from a preset `base_s` (#483 c)."""
    eq = math.sqrt(sum(float(x) ** 2 for x in leg_nms if x))
    if BUDGET_REF_NM <= 0 or eq <= BUDGET_REF_NM:
        return float(base_s)
    return min(max(float(base_s), BUDGET_MAX_S), base_s * (eq / BUDGET_REF_NM) ** 2)


def _legs_nm(marks):
    """Mark-to-mark distances (nm) of `course_to_marks` rows; a mark with no position is skipped."""
    pts = [(m[2], m[3]) for m in marks if m[2] is not None and m[3] is not None]
    return [_hav_nm(*a, *b) for a, b in zip(pts, pts[1:])]


def course_budget_s(definition, course_id, base_s, from_mark=0):
    """`scaled_budget_s` for a course as it will be routed (from mark `from_mark` on)."""
    marks = race_def.course_to_marks(definition, course_id)[0][int(from_mark or 0):]
    return scaled_budget_s(base_s, _legs_nm(marks))


def _stop_reason(leg):
    """Plain words for why a leg stopped short of its mark (#326), from route_leg's `stop`."""
    stop = leg.get("stop")
    if stop == "forecast_end":
        return ("becalmed: no wind until the forecast ends" if leg.get("calm_end")
                else "the forecast ends before the boat gets there")
    if stop == "no_wind":
        return "no forecast wind where the boat got to"
    if stop == "steps":
        return "the search ran out of steps (very light wind)"
    if stop == "time_budget":
        return "time budget"
    if stop == "limits":
        return "no way inside your wind and wave limits"
    return "no clear heading reached the mark"


def _resolution(name):
    return RESOLUTIONS.get((name or "auto").strip().lower(), RESOLUTIONS["auto"])


def optimize_course(definition: dict, course_id, start_epoch, wf, time_budget_s=None,
                    obstacles=None, avoid=True, source=None, safety_depth=None,
                    jib_crossovers=None, emit_exploration=True, per_model=False,
                    resolution="auto", cur=None, waves=None, helm_factor=1.0,
                    polar_adjustments=None, wave_coeffs=None, polar=None,
                    from_mark=0, exclude_sails=None, maneuver_prune_mult=1.0, sail_config=None,
                    leg_obstacles=None, boat_polar=None, tack_cost_s=None, criticality=False,
                    peel_cost_s=None, peel_hold_tol=None, route_limits=None, sail_chart=KEEP,
                    steps=False):
    """`_optimize_course` (below) on the boat's own tack + sail-change costs when given (#305, #483),
    and its wind + wave limits (`route_limits`, else the ones set by `boat_limits`) with the race's
    override on top (#474). With limits, the result's `limits` says what they did, in words.
    `sail_chart` (#501): the sail chart to route on, the race's lock or the boat's current one
    (None: none; KEEP: the one `route_chart` set, if any). With one, the result's `sail_chart`
    says what it did and which chart it was (`label`, `version`, `locked`).
    `steps` adds the per-step table (#477, `routesteps`): the Lab asks, the Orin doesn't."""
    # the boat's stay set for the run: nested runs (the per-model routes) keep them too
    btok = _BOAT_LIMITS.set(RL.clean(route_limits)) if route_limits is not None else None
    lim, lim_from = RL.merge(_BOAT_LIMITS.get(), (definition or {}).get("route_limits"))
    tok = _RUN_LIMITS.set(lim)
    if polar is not None:
        sail_chart = None              # another boat's injected polar: our chart isn't its
    if sail_chart is not KEEP:
        ok = CR.routable(sail_chart)
        ctok = _RUN_CHART.set(CR.Rule(ok) if ok else None)
    else:
        ctok = None
    try:
        with boat_costs(tack_cost_s, peel_cost_s, peel_hold_tol):
            res = _optimize_course(
                definition, course_id, start_epoch, wf, time_budget_s=time_budget_s,
                obstacles=obstacles, avoid=avoid, source=source, safety_depth=safety_depth,
                jib_crossovers=jib_crossovers, emit_exploration=emit_exploration,
                per_model=per_model, resolution=resolution, cur=cur, waves=waves,
                helm_factor=helm_factor, polar_adjustments=polar_adjustments,
                wave_coeffs=wave_coeffs, polar=polar, from_mark=from_mark,
                exclude_sails=exclude_sails, maneuver_prune_mult=maneuver_prune_mult,
                sail_config=sail_config, leg_obstacles=leg_obstacles, boat_polar=boat_polar,
                criticality=criticality, steps=steps)
    finally:
        if btok is not None:
            _BOAT_LIMITS.reset(btok)
        _RUN_LIMITS.reset(tok)
        if ctok is not None:
            _RUN_CHART.reset(ctok)
    if lim and isinstance(res, dict) and res.get("available"):
        summ = RL.summary(lim, lim_from, res.get("legs"),
                          waves is not None and getattr(waves, "loaded", False))
        res["limits"] = summ
        res.setdefault("warnings", []).extend(
            n for n in summ["notes"] if n.startswith(("No route inside", "Breaks")))
    return res


def _optimize_course(definition: dict, course_id, start_epoch, wf, time_budget_s=None,
                    obstacles=None, avoid=True, source=None, safety_depth=None,
                    jib_crossovers=None, emit_exploration=True, per_model=False,
                    resolution="auto", cur=None, waves=None, helm_factor=1.0,
                    polar_adjustments=None, wave_coeffs=None, polar=None,
                    from_mark=0, exclude_sails=None, maneuver_prune_mult=1.0, sail_config=None,
                    leg_obstacles=None, boat_polar=None, criticality=False, steps=False):
    """Route the whole course from its start through every mark to the finish via `wf`.

    The polar is the BOAT's (#303): `boat_polar` is its polar block (`boats.polar_for(boat)`:
    envelope, per-sail curves, crossover table), or `polar` an injected envelope table (the fleet
    retro's ORC cert path). With neither the run refuses ("No polar for this boat.") — there is
    no default polar.

    Returns one optimal route with per-leg ETAs, total time/distance/tacks and a route confidence
    (mean of the wind field's per-point model agreement sampled along the path).

    `obstacles` (an ObstacleField) keeps the route off land/islands/exclusion-zones; if None and
    `avoid` is set, one is built from the course bbox + this race's zones + island marks. `source`
    (Natural Earth vs NOAA ENC) and `safety_depth` (the active boat draft + margin) flow into it.
    `leg_obstacles` (optional) is one ObstacleField per routed leg, used in place of `obstacles` for
    that leg. `criticality` (opt-in, #379) adds the per-leg time-loss grid (`criticality.py`);
    "lines" / "both" add the reverse isochrone lines (#479, shore only).
    With neither given and `avoid` set, both are built here (`geo.build_leg_fields`): land,
    zones and island disks on every leg, an island's rounding barrier only on the leg that rounds it
    (#141), so a course passing the same island twice, once each way, doesn't wall itself off."""
    marks, skipped, cid = race_def.course_to_marks(definition, course_id)
    if _too_wide([m[3] for m in marks]):          # #444: no one box holds it (whole course, as
        return {"available": False, "note": TOO_WIDE, "skipped": skipped}  # course_bbox checks)
    if from_mark:
        # PACE PLAYS (Playbook v2 Phase C): route the REMAINING course from an intermediate mark —
        # "if you reach this mark N hours late/early, what does the rest of the race become?"
        # start_epoch is then the (delayed) arrival epoch at that mark.
        marks = marks[int(from_mark):]
    # #436: across 180° the route runs on one continuous longitude axis (path lons may pass 180)
    marks = _unwrap_marks(marks)
    crosses_180 = any(m[3] is not None and m[3] > 180.0 for m in marks)
    if len(marks) < 2:
        return {"available": False, "note": "course needs at least a start and one mark/finish",
                "skipped": skipped}
    # #3 rounding side per nav mark, by its place in the course (#447: not by name, a course can
    # round the same mark twice, once each way). `from_mark` keeps each mark's seq, so it lines up.
    sides = race_def.course_sides(definition, course_id)
    xo = None                                    # the boat's sail crossover table (sail calls)
    if polar is not None:
        # an INJECTED polar table [(tws,twa,stw)] — the fleet-retro per-boat path (an ORC cert's
        # Allowances envelope). Own-boat refinements (adjustments/jibs/per-sail curves) don't apply
        # to another boat, so sail-aware routing is off → envelope routing, like SAIL_AWARE=0.
        P = [tuple(p) for p in polar]
        SP = {}
    else:
        P = POL.polars_stw(boat_polar)
        if not P:
            return {"available": False, "note": NO_POLAR, "skipped": skipped}
        xo = sailplan.of(boat_polar)
        # Lab-4 human-approved refined-polar overlay — on the envelope AND the per-sail curves, so a
        # held non-optimal sail (and a gear-loss envelope rebuilt from the curves) sees it too. The
        # helm factor is applied once, later, on whichever speed the router picks.
        SP = POL.adjust_sail_polars(POL.sail_polars(boat_polar), polar_adjustments, P)  # {} → envelope
        P = POL.apply_adjustments(P, polar_adjustments)
    # the boat's rated sails, before any gear loss (a change-down maps to its rated headsail)
    _rated = list(sailplan.model(xo).get("inventory") or []) + [k for k in SP]
    if exclude_sails and SP:
        # GEAR-LOSS PLAYS (Playbook v2 Phase C): route as if a sail is out of service — the router
        # must genuinely sail without it, so its curve is removed AND the envelope is rebuilt as the
        # max over the REMAINING sails (the cert envelope assumes the full inventory).
        gone = {str(s).upper() for s in exclude_sails}
        SP = {s: pts for s, pts in SP.items() if s.upper() not in gone}
        if SP:
            env = {}
            for pts in SP.values():
                for tws, twa, stw in pts:
                    k = (tws, twa)
                    if stw is not None and (k not in env or stw > env[k]):
                        env[k] = stw
            P = sorted((t, a, v) for (t, a), v in env.items())
    if not P:
        return {"available": False, "note": "no polars loaded"}

    _gone = {str(s).upper() for s in (exclude_sails or ())}
    _dom = _sail_domains(SP) if (_gone and SP) else {}
    _rule = run_chart() if polar is None else None    # #501 (not another boat's injected polar)
    _tally = CR.Tally() if _rule is not None else None

    def _headline_sail(tws, twa):
        """Per-leg display sail — remapped to the fastest REMAINING sail under a gear-loss
        exclusion (the crossover table doesn't know a sail is out of service)."""
        if _rule is not None and SP:
            # #501: with a chart the polar's fastest sail, never the crossover table. A leg whose
            # rhumb line is tighter (or deeper) than any sail sails it at the polar's own angle
            dom = _sail_domains(SP)
            a = min(max(twa, min(d[0] for d in dom.values())), max(d[1] for d in dom.values()))
            def speed(k):          # a label: every sail on its own curve (a change-down: its
                return _sail_speed(SP, dom, k, tws, a, sail_config)    # headsail's)
            s = CR.fastest(SP, speed)[0]
            if s is not None:
                here = tuple(n for n in _rule.allowed(tws, a) if str(n).upper() not in _gone)
                return CR.choose(here, s, speed, prefer_polar=False)[0]
        s = sailplan.optimal_sail(tws, twa, jib_crossovers, sail_config, xo=xo)
        if s and _gone and _sail_polar_key(s, _rated, sail_config).upper() in _gone and SP:
            s = max(SP, key=lambda k: _sail_speed(SP, _dom, k, tws, twa, sail_config), default=s)
        if _rule is not None:
            # #501: the locked chart's sail by the router's own rule (shared/chart_route.choose):
            # a charted sail the polar can't sail here keeps the polar's sail, as the route does
            dom = _sail_domains(SP) if SP else {}
            okey = _sail_polar_key(s, _rated, sail_config) if s else None

            def speed(k):
                if not SP:
                    return None
                if okey is not None and _sail_polar_key(k, _rated, sail_config) == okey:
                    return _polar_speed(P, tws, twa)
                return _sail_speed(SP, dom, k, tws, twa, sail_config)
            s = CR.choose(_rule.allowed(tws, twa), s, speed)[0]
        return s

    all_leg_obstacles = leg_obstacles            # every leg of the course (the per-model fan's)
    land_failed = False                          # #51: land was asked for and couldn't be checked
    if obstacles is None and leg_obstacles is None and avoid:
        bbox = course_bbox(definition, course_id)
        if bbox:
            try:
                from .geo import build_leg_fields
                obstacles, all_leg_obstacles = build_leg_fields(
                    definition, cid or course_id, bbox, source=source, safety_depth=safety_depth)
                # PACE PLAYS route from mark `from_mark`: their leg 0 is the course's leg from_mark
                leg_obstacles = all_leg_obstacles[int(from_mark or 0):]
            except Exception as exc:  # noqa: BLE001 — reported on the route, never open water
                print(f"[optimize] obstacle build failed: {type(exc).__name__}: {exc}", flush=True)
                obstacles = leg_obstacles = all_leg_obstacles = None
                land_failed = True
    land_failed = land_failed or _land_failed(obstacles, all_leg_obstacles)

    # reshape gate: does the (spatially-varying) sea state get to BEND the route, or only tax the ETA?
    wave_stats = _wave_field_stats(waves, marks)
    wave_uniform_hs, wave_reshape, wave_reshape_note = _wave_reshape_decision(waves, wave_stats)

    rp = _resolution(resolution)
    if time_budget_s is None:      # caller didn't pin a budget → the preset's, scaled to the course
        time_budget_s = scaled_budget_s(rp["budget"], _legs_nm(marks))
    deadline = time.time() + time_budget_s
    legs = []
    t = float(start_epoch)
    slat, slon = marks[0][2], marks[0][3]
    confs = []
    full_path = [{"lat": slat, "lon": slon, "t": t}]
    isochrones = []
    laylines = []
    cur_sail = None           # the sail carried into a leg — threaded across marks so a peel at a
    route_track = []          # rounding counts once, and the whole-route sail plan is continuous (2g)
    incomplete = None         # #31: set when a leg never reaches its mark — the course stops there
    leg_end_idx = []          # full_path index where each REACHED leg ends — the mark vertices,
                              # known at construction (gpsout/synthesis keep them; no proximity guess)
    crit_legs = []            # #379: each routed leg as the router saw it, for the time-loss grid
    for mi, (seq, name, dlat, dlon) in enumerate(marks[1:], 1):
        # #3 rounding side: route to a small standoff on the legal side of a port/starboard mark (the
        # real mark is still displayed + recorded). Gates pass between, finish/none unchanged.
        side = sides.get(seq, "none")
        rlat, rlon = _rounding_offset(slat, slon, dlat, dlon, side)
        leg_obs = (leg_obstacles[len(legs)] if leg_obstacles and len(legs) < len(leg_obstacles)
                   else obstacles)
        # #242: a start or mark the chart puts on land, in shallow water or a zone can't be
        # reached: stop here at once and say so, instead of searching the whole time budget
        on_chart = None
        blk = getattr(leg_obs, "blocked", None)
        if blk is not None:
            if not legs and blk(slat, slon):
                on_chart = marks[0][1]
            elif blk(dlat, dlon) or blk(rlat, rlon):
                on_chart = name
        if on_chart:
            incomplete = {"leg": len(legs), "to": name, "short_nm": round(_hav_nm(slat, slon, dlat, dlon), 2),
                          "reason": f"{on_chart} is on land, shallow water or a no-go zone on the chart",
                          "blocked_mark": on_chart,
                          "legs_not_routed": [n for _s, n, _a, _o in marks[1:]][len(legs):]}
            break
        leg = route_leg(wf, P, slat, slon, t, rlat, rlon, deadline=deadline, obstacles=leg_obs,
                        capture=emit_exploration, hstep=rp["hstep"], dt_cap=rp["dt_cap"], cur=cur,
                        sail_polars=SP, jib_crossovers=jib_crossovers, start_sail=cur_sail,
                        waves=waves, helm_factor=helm_factor, wave_coeffs=wave_coeffs,
                        wave_uniform_hs=wave_uniform_hs, maneuver_prune_mult=maneuver_prune_mult,
                        sail_config=sail_config, xo=xo, exclude_sails=exclude_sails)
        if criticality and leg.get("reached", True):     # #379: up to the mark approach (no rounding)
            crit_legs.append({"to": name, "slat": slat, "slon": slon, "t0": t, "dlat": rlat,
                              "dlon": rlon, "eta": leg["eta"], "obstacles": leg_obs})
        # #52: round the mark the legal way and leave from the EXIT standoff, not the inbound one
        nxt = marks[mi + 1] if mi + 1 < len(marks) else None
        corner = (_rounding_corner(slat, slon, dlat, dlon, nxt[2], nxt[3], side)
                  if leg.get("reached", True) and nxt is not None and leg["path"] else [])
        if corner:
            last = leg["path"][-1]
            pts = [(last["lat"], last["lon"])] + corner
            rounded = _corner_leg(wf, P, leg, pts, dlat, dlon, leg_obs, helm_factor)
            if rounded is None:
                corner = []            # no clean way round at the standoff: the side check judges
            else:
                leg = rounded
        # sample wind + confidence at the leg's midpoint and end (for the briefing)
        mid = leg["path"][len(leg["path"]) // 2] if leg["path"] else {"lat": dlat, "lon": dlon}
        det = wf.detail_at(mid["lat"], mid["lon"], (t + leg["eta"]) / 2.0)
        if det:
            confs.append(det["confidence"])
        twa = None
        if det:
            twa = abs(_wrap180(_bearing(slat, slon, dlat, dlon) - det["twd"]))
        pos = _point_of_sail(twa) if twa is not None else None
        # #544: with a sail chart the leg's sail is the one the route FLIES at the leg's middle
        # (its sail track, hold rule and all), so the playbook's guidance and the reef call use
        # the sail the route actually flies; the chart's call there only when the track has none
        _sail = _track_sail_at(leg.get("sail_track"), mid.get("t")) if _rule is not None else None
        if _sail is None:
            _sail = (_headline_sail(det["tws"], twa) if det and twa is not None else None)
        # main reef decoration (crew thresholds — depower in breeze / open the A3 slot); label-only
        _reef = (sailplan.reef_for(det["tws"], pos, _sail,
                                   (sail_config or {}).get("main_reefs"), sail_config)
                 if det and _sail else None)
        legs.append({
            "to": name, "seq": seq,
            "direct_nm": leg["direct_nm"], "sailed_nm": leg["sailed_nm"], "tacks": leg["tacks"],
            "leg_minutes": round((leg["eta"] - t) / 60.0, 1),
            "eta_epoch": round(leg["eta"]),
            "first_heading": leg["first_heading"],
            "blocked_steps": leg.get("blocked_steps", 0),
            "point_of_sail": pos,
            "twa": round(twa, 1) if twa is not None else None,   # rhumb-line TWA (#540)
            "sail": _sail,
            "reef": (_reef or {}).get("reef"),
            "reef_why": (_reef or {}).get("why"),
            "peels": leg.get("peels", 0),     # sail changes the router actually made on this leg (2g)
            "realized_factor": leg.get("realized_factor", 1.0),   # % of flat-water polar achieved (helm × sea state)
            "hs_mean": leg.get("hs_mean", 0.0),                   # mean sea state on this leg (m)
            "wind": ({"tws": det["tws"], "twd": det["twd"], "confidence": det["confidence"],
                      # U3a: the fewest models giving wind anywhere on the leg (one = nothing to
                      # agree with, whatever the confidence says); None = the field doesn't say
                      **dict(zip(("models", "conf_min", "no_wind", "runs"), _leg_wind(wf, leg["path"])))}
                     if det else None),
            "reached": leg.get("reached", True),
            "wind_filled": leg.get("wind_filled", 0),    # nodes on borrowed nearby wind (#203)
            "becalmed_h": leg.get("becalmed_h", 0.0),    # hours the route waits out a calm (#326)
            **({"limits": leg["limits"]} if leg.get("limits") else {}),   # #474
        })
        if _tally is not None and leg.get("chart_tally") is not None:
            _tally.merge(leg["chart_tally"])          # #501: what the chart did on this leg
        # accumulate the real sails-flown track + carry the ending sail into the next leg (2g)
        route_track += leg.get("sail_track", [])
        cur_sail = leg.get("sail_end") or cur_sail
        full_path += [p for p in leg["path"][1:]]
        if leg.get("reached", True):
            leg_end_idx.append(len(full_path) - 1)
        if emit_exploration:
            if len(isochrones) < ISO_MAX:
                isochrones += leg.get("isochrones", [])[:ISO_MAX - len(isochrones)]
            # laylines into this mark when the approach is a beat or run (reaches have none)
            if det and pos in ("beat", "run"):
                mc = cur.current_at(dlat, dlon, leg["eta"]) if cur is not None else (None, None)
                laylines += _layline_pair(P, det["tws"], det["twd"], pos, dlat, dlon,
                                          leg["direct_nm"], *mc)
        if not leg.get("reached", True):
            # #31: the leg stalled short of its mark (time budget out / every heading blocked). Stop
            # the course HERE — chaining the next leg from the mark would teleport the boat to it
            # (possibly across land) at no time cost and report a too-short finish.
            incomplete = {"leg": len(legs), "to": name, "short_nm": leg.get("short_nm"),
                          "reason": ("time budget" if (deadline and time.time() > deadline)
                                     else _stop_reason(leg)),
                          "stop": leg.get("stop"),
                          "legs_not_routed": [n for _s, n, _a, _o in marks[1:]][len(legs):]}
            t = leg["eta"]
            break
        # continue from the exit standoff (or the inbound one when there's no corner) ≈ the mark
        slat, slon, t = leg["path"][-1]["lat"], leg["path"][-1]["lon"], leg["eta"]
        if not corner:
            slat, slon = rlat, rlon

    total_min = round((t - float(start_epoch)) / 60.0, 1)
    timed_out = time.time() > deadline
    coverage = _wind_coverage(wf, full_path)
    warnings, degraded = _route_sanity(wf, legs, coverage, P, timed_out)
    if incomplete and incomplete.get("blocked_mark"):
        degraded = True
        warnings.insert(0, f"No route: {incomplete['blocked_mark']} is on land, in shallow water or "
                           "in a no-go zone on the chart. Check the mark.")
    elif incomplete:
        degraded = True
        rest = incomplete["legs_not_routed"]
        warnings.insert(0, f"Route INCOMPLETE. The leg to {incomplete['to']} stopped "
                           f"{incomplete['short_nm']} nm short of the mark ({incomplete['reason']})"
                           + (f". Not routed after it: {', '.join(rest)}" if rest else "")
                           + (". Don't use this route. Try again with a newer forecast."
                              if incomplete.get("stop") in ("forecast_end", "no_wind", "steps")
                              else ". Don't use this route. Run it again, or check for land near that mark."))
    if land_failed:
        degraded = True
        warnings.insert(0, LAND_FAILED)
    if any(l.get("wind_filled") for l in legs):
        warnings.append(GAPS_FILLED)
    held = _forecast_held(wf, full_path, float(start_epoch))
    forecast_end = None
    if held:                       # #51: wind past every model's end is the last frame, held
        degraded = True
        if held == "end":          # #473: when, and how far short, first after any "don't use"
            end = forecast_end_epoch(wf, full_path)
            forecast_end = {"epoch": round(end), "hours_short": hours_short(end, t)}
            warnings.insert(bool(incomplete) + bool(land_failed), forecast_ends_text(end, t))
        else:
            warnings.append(FORECAST_STARTS_LATE)
    for name, n in _leg_self_crossings(full_path, legs, start_epoch).items():
        warnings.append(f"Route crosses itself {n}x on the leg to {name}. Light, shifty wind. "
                        "Don't trust that leg's line. Sail the shifts.")
    # route-level sail plan (2g): the PHYSICALLY-REAL sequence of sails flown, from the isochrone's own
    # sail track (where it actually peeled), collapsed across legs — not a post-hoc per-leg guess. Falls
    # back to the per-leg headline sail when sail-aware routing is off / has no per-sail polars.
    sail_seq = []
    for entry in route_track:
        s = entry.get("sail")
        if s and (not sail_seq or sail_seq[-1]["sail"] != s):
            sail_seq.append({"sail": s, "lat": entry.get("lat"), "lon": entry.get("lon"),
                             "t": round(entry["t"]) if entry.get("t") is not None else None})
    if not sail_seq:                          # sail-aware off → fall back to the per-leg headline sails
        for lg in legs:
            s = lg.get("sail")
            if s and (not sail_seq or sail_seq[-1]["sail"] != s):
                sail_seq.append({"sail": s, "from_leg": lg["to"]})
            elif s and sail_seq:
                sail_seq[-1]["to_leg"] = lg["to"]
    total_peels = sum(l.get("peels", 0) for l in legs)
    # realized (achievable) speed roll-up — time-weighted mean % of the flat-water polar the route
    # sails at (helm skill × sea state), + mean sea state. The gap to 100% is the coaching number;
    # None when nothing degrades it (helm 1.0 + flat water) so the UI hides it.
    realized = None
    if (abs(helm_factor - 1.0) > 1e-3) or (waves is not None and getattr(waves, "loaded", False)):
        wmin = [(l.get("realized_factor", 1.0), l.get("leg_minutes") or 0.0) for l in legs]
        tot = sum(m for _f, m in wmin) or 1.0
        realized = {
            "realized_pct": round(sum(f * m for f, m in wmin) / tot, 3),
            "helm_factor": round(helm_factor, 3),
            "sea_state_hs_mean": round(sum((l.get("hs_mean") or 0.0) * (l.get("leg_minutes") or 0.0)
                                           for l in legs) / tot, 2),
            "wave_source": waves.status().get("source") if waves is not None else None,
            "wave_label": getattr(waves, "label", None) if waves is not None else None,
        }
        if wave_stats is not None:                 # the reshape gate: did the sea bend the route or only tax ETA?
            realized["wave_reshape"] = wave_reshape
            realized["wave_reshape_note"] = wave_reshape_note
            realized["wave_spread_hs"] = wave_stats["spread"]
    # per-model candidate paths (the confidence moat made VISUAL — the fan the blended route summarizes)
    candidate_paths = []
    if per_model and not land_failed:          # no land check → no model routes drawn either
        candidate_paths = _per_model_paths(definition, course_id, start_epoch, wf, obstacles, P, marks,
                                           source, safety_depth, jib_crossovers, total_min / 60.0,
                                           leg_obstacles=all_leg_obstacles,
                                           cur=cur, waves=waves, helm_factor=helm_factor,
                                           wave_coeffs=wave_coeffs, polar=polar,
                                           polar_adjustments=polar_adjustments, sail_config=sail_config,
                                           exclude_sails=exclude_sails, boat_polar=boat_polar)
    safety = route_safety(definition, cid or course_id, marks, full_path, leg_end_idx, incomplete,
                          obstacles, leg_obstacles, land_failed, from_mark=int(from_mark or 0))
    data = sea_data(cur, waves, definition, cid or course_id)
    data["notes"] = data.get("notes", []) + wind_notes(wf)    # #309: "HRRR: not here (US only)."
    if data.get("warning"):            # tidal water routed with no current: first, not buried
        warnings.insert(0, data["warning"])
    chart_summary = None
    if _rule is not None:
        chart_summary = dict(_tally.summary(), version=_rule.version, label=_rule.label,
                             locked=_rule.locked)
        # a chart drawn where the polar can't sail it needs fixing: said with the route's warnings
        warnings += [w for w in chart_summary["warnings"] if w not in warnings]
    crit = {}
    if criticality:      # #379 band / #479 reverse lines; no land check: none either
        from . import criticality as CRIT
        crit = CRIT.course_result(criticality, wf, P, None if land_failed else crit_legs,
                                  start_epoch, t, complete=incomplete is None,
                                  cur=cur, waves=waves, helm_factor=helm_factor,
                                  wave_coeffs=wave_coeffs, wave_uniform_hs=wave_uniform_hs)
    path_out = [{"lat": p["lat"], "lon": p["lon"], "t": round(p["t"])} for p in full_path]
    step_rows = None
    if steps:                  # #477: rebuilt from the final path, after the search
        from . import routesteps
        step_rows = routesteps.route_steps(
            path_out, wf, P, hdg_in=[p.get("hdg_in") for p in full_path],
            no_current=[bool(p.get("corner")) for p in full_path], legs=legs,
            leg_end_idx=leg_end_idx, sail_plan=sail_seq, cur=cur, waves=waves,
            wind_over_water=_wind_over_water, polar_speed=_polar_speed, nearby_wind=_nearby_wind)
    return {
        "available": True, "course_id": cid,
        "safety": safety,                  # #242: can this route be frozen, deployed, sent as GPX?
        "start_epoch": round(float(start_epoch)), "finish_epoch": round(t),
        "total_minutes": total_min, "total_hours": round(total_min / 60.0, 1),
        "total_sailed_nm": round(sum(l["sailed_nm"] for l in legs), 1),
        "total_direct_nm": round(sum(l["direct_nm"] for l in legs), 1),
        "total_tacks": sum(l["tacks"] for l in legs),
        "total_peels": total_peels,
        "realized": realized,
        "route_confidence": round(sum(confs) / len(confs), 2) if confs else None,
        "min_confidence": round(min(confs), 2) if confs else None,
        "wind_coverage": coverage,
        "wind_uncovered": _wind_uncovered(wf, full_path),     # U3a: points with no forecast
        "held": _held_share(wf, full_path),        # U3a: share of the route on an edge frame
        "resolution": (resolution or "auto").strip().lower(),
        "time_budget_s": round(time_budget_s),    # #483 (c): the cap this run had, scaled to the course
        "degraded": degraded,
        "forecast_end": forecast_end,      # #473: {epoch, hours_short} when the route outran it
        "complete": incomplete is None,
        "leg_end_idx": leg_end_idx,
        "incomplete": incomplete,
        "warnings": warnings,
        "data": data,                      # #308: which current and wave sources, or "none: why"
        "legs": legs,
        "sail_plan": sail_seq,
        "roundings": race_def.marks_with_side(definition, course_id),   # crew-facing required sides
        "skipped_marks": skipped,
        "marks": [{"seq": s, "name": n, "lat": la, "lon": lo} for s, n, la, lo in marks],
        "isochrones": isochrones,
        "laylines": laylines,
        "candidate_paths": candidate_paths,
        "path": path_out,
        "windfield": wf.status(),
        "obstacles": dict((_obstacle_summary(obstacles, leg_obstacles) if leg_obstacles
                           else obstacles.summary() if obstacles is not None
                           else {"active": False, "land": "off"}),
                          **({"land": "failed"} if land_failed else {})),
        "obstacle_steps_avoided": sum(l.get("blocked_steps", 0) for l in legs),
        "timed_out": timed_out,
        **({"crosses_180": True} if crosses_180 else {}),   # path lons run past 180 (#436)
        # #379 time lost off the best route / #479 reverse lines — only when asked (opt-in, slower)
        **crit,
        # #501: the locked sail chart this route followed, and what it did (None = no chart)
        **({"sail_chart": chart_summary} if chart_summary is not None else {}),
        **({"steps": step_rows} if steps else {}),     # #477: one row per router step (Lab)
    }


# --- route acceptance (#242) -------------------------------------------------------------------
# The Lab refuses a route it can't prove safe and complete: no freeze, no Deploy, no GPX. The
# problems, in the crew's words. A chart override (reviewed, per mark) only opens the chart at that
# mark; it never waives a problem.
SAFE_LAND_OFF = "Land not checked."
SAFE_LAND_FAILED = "Shoreline didn't load. Land not checked."
SAFE_DEPTH_NONE = "No depth chart. Depths not checked."
SAFE_DEPTH_FAILED = "Depth chart didn't load. Depths not checked."
SAFE_BOX = "Route leaves the chart area."
SAFE_BLOCKED = "{mark} is on land or in shallow water on the chart."
SAFE_UNREACHED = "Route doesn't reach {mark}."
SAFE_SIDE = "Route leaves {mark} on the wrong side."
SAFE_BLOCKED_FIXED = "{mark} is in a race zone, by an island or off the chart."
# what to click, beside each problem (#325): the Lab shows it under the problem; Freeze, Lock-in,
# Deploy and GPX refusals say it too (routesafety.refusal)
FIX_OVERRIDE = "Chart wrong? Click Use anyway."
FIX_MOVE = "Move it in Course & Marks."
FIX_RERUN = "Run it again."
FIX_AVOID = "Tick Avoid land & zones and run again."
FIX_CHARTS = "Pick charts with depths and run again."
# not a problem (Cole's decision on #242): water no chart or depth grid gives a depth for (NOAA ENC
# is US-only). The route isn't refused there; the verdict marks the legs and the Lab shows this.
SAFE_NO_DEPTH = "No depth data: check the paper chart."
# depths from a depth grid that is not a chart (#292): checked, but the leg says which grid
SAFE_GRID_DEPTH = "Depths from {label}, not a chart: check the paper chart."


def _in_ring(lat, lon, ring):
    """Ray cast: is (lat, lon) inside `ring` [(lon, lat), ...]?"""
    inside, n = False, len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _override_helps(definition, course_id, name, marks, fields):
    """Would a chart override open nav mark `name`, which the route found blocked? (#325) An
    override cuts a pocket in the shoreline layers only (land, shoal, obstruction:
    `geo.obstacles.build_for_course`); a race zone, an island disk (the coastline backstop) and
    the edge of the chart are never opened. So: no if the mark already has an override (then
    something else blocks it), lies (or a port/starboard mark's rounding standoff may lie) in a
    race zone or an island disk, or is outside every chart; yes otherwise."""
    from .geo import obstacles as geo
    if name in geo.chart_overrides(definition, course_id):
        return False
    at = next(((la, lo) for _s, n, la, lo in marks if n == name), None)
    if at is None:
        return False
    lat, lon = at
    boxed = [f for f in fields if hasattr(f, "inside")]
    if boxed and not any(f.inside(lat, lon) for f in boxed):
        return False
    # the mark, and anywhere its rounding standoff could be (ROUND_OFFSET_NM off it, either side)
    near = [(lat, lon)]
    # any rounding of it with a side (#447: a mark rounded twice can have a side on either visit)
    sides = race_def.course_sides(definition, course_id)
    if any(sides.get(s) in ("port", "starboard") for s, n, _a, _o in marks if n == name):
        near += [_advance(lat, lon, b, ROUND_OFFSET_NM) for b in range(0, 360, 30)]
    for z in (definition or {}).get("zones") or []:
        if z.get("type") not in ("exclusion", "hazard", "tss"):
            continue
        zr = geo._zone_rings(z.get("geometry"))
        if zr and any(_in_ring(a, o, rings[0]) and not any(_in_ring(a, o, h) for h in rings[1:])
                      for a, o in near for rings in [geo.rings_near(zr, o)]):   # across 180° #440
            return False
    if any(getattr(f, "source", None) != "enc" for f in fields):
        for isl in geo._course_islands(definition or {}, course_id):
            if any(_hav_nm(a, o, isl["lat"], isl["lon"]) <= isl["radius_nm"] for a, o in near):
                return False
    return True


def route_safety(definition, course_id, marks, full_path, leg_end_idx, incomplete, obstacles,
                 leg_obstacles, land_failed, from_mark=0):
    """{ok, problems: [{code, mark, text}], notes: [{code, text, legs}], overrides: [{mark, by, at,
    why}]} for a routed course. `ok` only when land was checked over the whole route, the ENC
    depth chart loaded, every mark was reached and every port/starboard mark and island was left
    on its side. Depths are checked wherever ENC charts them; a leg through water it doesn't
    chart (Canada) isn't refused but listed in `notes` ("no depth data")."""
    from .geo import obstacles as geo
    problems = []

    def add(code, text, mark=None, fix=FIX_RERUN, **extra):
        if not any(p["code"] == code and p.get("mark") == mark for p in problems):
            problems.append(dict({"code": code, "mark": mark, "text": text, "fix": fix}, **extra))

    fields = [f for f in [obstacles] + list(leg_obstacles or []) if f is not None]
    if land_failed:
        add("land", SAFE_LAND_FAILED)
    elif not fields or all(getattr(f, "land", "off") == "off" for f in fields):
        add("land", SAFE_LAND_OFF, fix=FIX_AVOID)
    depths = {getattr(f, "depth", "none") for f in fields}
    if "failed" in depths:
        add("depth", SAFE_DEPTH_FAILED)
    elif not fields or depths != {"ok"}:
        add("depth", SAFE_DEPTH_NONE, fix=FIX_CHARTS)
    if incomplete:
        if incomplete.get("blocked_mark"):
            # the chart (or a race zone / island) puts the mark itself where the boat can't go.
            # `override`: would a chart override open it? (#325) Only the Lab offers the button then
            m = incomplete["blocked_mark"]
            if _override_helps(definition, course_id, m, marks, fields):
                add("blocked", SAFE_BLOCKED.format(mark=m), m, fix=FIX_OVERRIDE, override=True)
            else:
                add("blocked", SAFE_BLOCKED_FIXED.format(mark=m), m, fix=FIX_MOVE, override=False)
        else:
            # the router ran out of time or found no clear heading: the mark itself is open
            # water, so a chart override (a pocket AT the mark) can't help (#325)
            add("unreached", SAFE_UNREACHED.format(mark=incomplete.get("to")), incomplete.get("to"),
                override=False)

    pts = [(p["lat"], p["lon"]) for p in full_path]

    def leg_pts(k):                         # the path of routed leg k, or None if not reached
        if k < 0 or k >= len(leg_end_idx):
            return None
        a = 0 if k == 0 else leg_end_idx[k - 1]
        return pts[a:leg_end_idx[k] + 1]

    no_depth_legs = []
    grid_legs = {}                          # grid label -> legs whose depths came from it (#292)
    for k in range(len(leg_end_idx)):       # every reached leg inside its own field's box (#258)
        f = (leg_obstacles[k] if leg_obstacles and k < len(leg_obstacles) else obstacles)
        lp = leg_pts(k)
        if f is not None and hasattr(f, "inside") and not all(f.inside(*p) for p in lp):
            add("box", SAFE_BOX)
        # depths checked over the whole route: a leg through water no ENC chart covers is marked
        nd = getattr(f, "no_depth", None)
        if "depth" not in {p["code"] for p in problems} and nd is not None and \
                any(nd(*lp[i], *lp[i + 1]) for i in range(len(lp) - 1)):
            a = marks[k][1] if k < len(marks) else "?"
            b = marks[k + 1][1] if k + 1 < len(marks) else "?"
            no_depth_legs.append(f"{a} → {b}")
        nn = getattr(f, "nonnav_labels", None)
        if "depth" not in {p["code"] for p in problems} and nn is not None and lp:
            labels = {lb for i in range(len(lp) - 1) for lb in nn(*lp[i], *lp[i + 1])}
            a = marks[k][1] if k < len(marks) else "?"
            b = marks[k + 1][1] if k + 1 < len(marks) else "?"
            for lb in sorted(labels):
                grid_legs.setdefault(lb, []).append(f"{a} → {b}")

    sides = race_def.course_sides(definition, course_id)     # by place in the course (#447)
    for j in range(1, len(marks) - 1):      # a nav mark: the legs either side of it, touched
        seq, name, mla, mlo = marks[j]
        a, b = leg_pts(j - 1), leg_pts(j)
        if a and b and _wrong_side(a + b[1:], mla, mlo, sides.get(seq, "none"), touch=True):
            add("side", SAFE_SIDE.format(mark=name), name)
    course = geo._course(definition, course_id) or {}
    cmarks = course.get("marks") or []
    for ci, leg in geo.island_legs(definition, course_id).items():   # an island: on its own leg
        m = cmarks[ci]
        seg = leg_pts(leg - from_mark)
        if seg and m.get("lat") is not None and \
                _wrong_side(seg, m["lat"], m["lon"], m.get("rounding", "none"), touch=False):
            name = m.get("name", "island")
            add("side", SAFE_SIDE.format(mark=name), name)

    names = {n for _s, n, _a, _o in marks}
    overrides = [{"mark": n, "by": str(o.get("by") or ""), "at": o.get("at"),
                  "why": str(o.get("why") or "")}
                 for n, o in geo.chart_overrides(definition, course_id).items() if n in names]
    notes = ([{"code": "no_depth", "text": SAFE_NO_DEPTH, "legs": no_depth_legs}]
             if no_depth_legs else [])
    notes += [{"code": "grid_depth:" + lb, "text": SAFE_GRID_DEPTH.format(label=lb), "legs": legs}
              for lb, legs in sorted(grid_legs.items())]
    from . import routesafety           # #405: each check's own state, for the Lab and the iPad
    return {"ok": not problems, "problems": problems, "notes": notes, "overrides": overrides,
            "checks": routesafety.route_checks(
                problems, notes, bool(fields),
                land_everywhere=all(getattr(f, "land", "off") == "ok" for f in fields))}


# #51: the shoreline didn't load. Shown first on the route; the route is marked degraded.
LAND_FAILED = "Shoreline didn't load. Land not checked: the route may cross land. Don't use it."


# #51: past every model's last frame the route sails on that frame, held. Kept, but never silent.
FORECAST_ENDS = "Forecast ends before the finish: last hours use the final forecast."
FORECAST_STARTS_LATE = "Forecast starts after the gun: first hours use the first forecast."


def is_forecast_end(w):
    """Is this warning the forecast-ended one (#473: it now names the time), a play's included?"""
    return isinstance(w, str) and "Forecast ends " in w


def hours_short(end, finish):
    return max(1, round((float(finish) - float(end)) / 3600.0))


def forecast_ends_text(end, finish):
    """'Forecast ends 12 Dec 06:00Z, 30 h before the finish.' (#473)"""
    import datetime as _dt
    when = _dt.datetime.fromtimestamp(float(end), _dt.timezone.utc)
    return f"Forecast ends {when:%d %b %H:%MZ}, {hours_short(end, finish)} h before the finish."


def forecast_end_epoch(wf, full_path):
    """When the forecast the route sailed on ended: the last frame of the series that held the
    wind at the first held point (borrowed nearby wind included, as `_forecast_held`), not a
    model off the boat's position (Codex on #487). Without frames to look at (a scenario's view),
    the first held point's time."""
    first_held, used = None, None
    for p in full_path or []:
        d = wf.detail_at(p["lat"], p["lon"], p["t"])
        if not d:
            q = _nearby_point(wf, p["lat"], p["lon"], p["t"])
            d = wf.detail_at(*q, p["t"]) if q else None
        if d and d.get("held") and d.get("held_side", "end") == "end":
            first_held = float(p["t"])
            used = {str(m).lower() for m in d.get("models") or []}
            break
    series = getattr(wf, "series", None)
    if not isinstance(series, dict):
        series = {}
    ends = [fr[-1].valid_time for k, fr in series.items()
            if fr and (not used or str(k[0]).lower() in used)]
    if first_held is None:
        return max(ends) if ends else float((full_path or [{"t": 0}])[-1]["t"])
    before = [e for e in ends if e <= first_held]
    return max(before) if before else first_held


def _forecast_held(wf, full_path, start_epoch=None):
    """Did the route sail on a held edge frame (no model's forecast reached that time)? → "end"
    (past the last frame), "start" (before the first) or None. A wind field without the `held`
    flag (a fixed test wind, the boat's own) never holds."""
    hit = None
    for p in full_path or []:
        d = wf.detail_at(p["lat"], p["lon"], p["t"])
        if not d:
            # borrowed wind carries its donor's health (Codex on #220): a held frame borrowed
            # from nearby is still a held frame
            q = _nearby_point(wf, p["lat"], p["lon"], p["t"])
            d = wf.detail_at(*q, p["t"]) if q else None
        if d and d.get("held"):
            # the wind field says which edge it held, from the series it actually used (Codex on
            # #200: comparing against every model's bounds, off-position grids included, called a
            # held END a late start)
            if d.get("held_side", "end") == "end":
                return "end"
            hit = "start"
    return hit


def _land_failed(obstacles, leg_obstacles):
    """Was land asked for on any of these fields and failed to load? (geo ObstacleField.land)"""
    return any(getattr(f, "land", None) == "failed" for f in [obstacles] + list(leg_obstacles or []))


def _obstacle_summary(obstacles, leg_obstacles):
    """The result's obstacle summary with per-leg masks: every leg's barriers drawn on the map."""
    from .geo.obstacles import ObstacleField, legs_summary
    fields = [obstacles] + list(leg_obstacles)
    if all(f is None or isinstance(f, ObstacleField) for f in fields):
        return legs_summary(obstacles, leg_obstacles)
    return obstacles.summary() if obstacles is not None else {"active": False}


def _per_model_paths(definition, course_id, start_epoch, wf, obstacles, P, marks,
                     source, safety_depth, jib_crossovers, blended_hours, cur=None,
                     waves=None, helm_factor=1.0, wave_coeffs=None, polar=None,
                     polar_adjustments=None, sail_config=None, exclude_sails=None,
                     leg_obstacles=None, boat_polar=None):
    """Route the course through EACH model's OWN sub-field (its series only) → the per-model candidate
    paths the blended route's confidence number summarizes. Same split as the playbook's `_subfields`,
    but here it feeds the Gameplan map's 'Model routes' overlay (PR-4): the user literally sees the fan
    — tight where the models agree (high confidence), spread where they disagree. Reuses the
    already-built obstacle field (no rebuild) and skips isochrone capture.

    The FAN (which side each model commits to) is the signal, NOT a solo-model ETA — a single model's
    sub-field can be too thin to route honestly. So we DROP any candidate that came back degraded /
    timed-out / wildly off the blended solution (0.5×–1.6× its hours), rather than draw a route we
    don't trust. Returns the kept candidates + a `dropped` count is left to the caller's discretion."""
    by_model = {}
    for (model, member), frames in wf.series.items():
        by_model.setdefault(model, {})[(model, member)] = frames
    if len(by_model) < 2:
        return []                       # one model → no fan to show
    from .wind.windfield import WindField
    rhumb = (_bearing(marks[0][2], marks[0][3], marks[1][2], marks[1][3])
             if len(marks) >= 2 and marks[0][2] is not None and marks[1][2] is not None else None)
    per = max(30, int(PER_MODEL_BUDGET_S / len(by_model)))
    lo, hi = (blended_hours * 0.5, blended_hours * 1.6) if blended_hours else (0, 1e9)
    out = []
    for model, series in by_model.items():
        meta = [m for m in wf.meta if m["model"] == model]
        sub = WindField(series, meta, wf.bbox, wf.t_start, wf.t_end,
                        corrections=getattr(wf, "corrections", None))   # #384: keep the manual fix
        r = optimize_course(definition, course_id, start_epoch, sub, time_budget_s=per,
                            obstacles=obstacles, leg_obstacles=leg_obstacles, avoid=False,
                            source=source, safety_depth=safety_depth,
                            jib_crossovers=jib_crossovers, emit_exploration=False, per_model=False, cur=cur,
                            waves=waves, helm_factor=helm_factor, wave_coeffs=wave_coeffs,
                            polar=polar, polar_adjustments=polar_adjustments, sail_config=sail_config,
                            exclude_sails=exclude_sails, boat_polar=boat_polar)
        hrs = r.get("total_hours")
        if (not r.get("available") or not r.get("path") or r.get("degraded") or r.get("timed_out")
                or hrs is None or hrs < lo or hrs > hi):
            continue                    # untrustworthy single-model route → don't draw it
        fh = (r.get("legs") or [{}])[0].get("first_heading")
        side = "middle"
        if rhumb is not None and fh is not None:
            d = ((fh - rhumb + 540) % 360) - 180
            side = "left" if d < -10 else "right" if d > 10 else "middle"
        out.append({"model": model, "total_hours": hrs, "favored_side": side,
                    "path": [[p["lat"], p["lon"]] for p in r["path"]]})
    return out


# --- course extent / horizon -------------------------------------------------
def wind_notes(wf):
    """The weather models a route's wind field left out because the race is outside their area
    (#309), as plain notes for the `data` block."""
    from .wind.windfield import coverage_notes
    return coverage_notes(getattr(wf, "meta", None))


def sea_data(cur, waves, definition, course_id=None):
    """The `data` block (#308): the current and wave sources a route used, or "none: why", the
    plain notes for what's missing, and the tidal-water warning."""
    from . import seasource
    try:
        bbox = course_bbox(definition, course_id)
    except Exception:
        bbox = None
    return seasource.data_block(cur, waves, definition, bbox)


def _lon_span(lons):
    """(west, east): the smallest longitude span holding every lon in `lons` (#436). A course that
    crosses the 180° line (marks at 179 and -179) comes back as one rising span, west in
    -180..180 and east = west + width, so east passes 180 (179..181) — the form the wind layer's
    `grib.crosses_180` / `unwrap_box_lon` read. Any other course: plain (min, max), unchanged."""
    lo, hi = min(lons), max(lons)
    if hi - lo <= 180.0:
        return lo, hi
    a = sorted(((x + 180.0) % 360.0) - 180.0 for x in lons)
    gaps = [(a[i + 1] - a[i], i) for i in range(len(a) - 1)]
    gap, i = max(gaps)
    if gap <= a[0] + 360.0 - a[-1]:            # the widest gap is the one across 180: no wrap
        return a[0], a[-1]
    if 360.0 - gap > 180.0:
        # wider than half the globe either way (-170, 0, 170): no short way across 180 to take,
        # so keep the plain span rather than turn a leg into a near-circumnavigation (Codex on #437)
        return lo, hi
    return a[i + 1], a[i] + 360.0


TOO_WIDE = "Course is wider than half the globe. Not supported."


class CourseTooWide(ValueError):
    """A course wider than half the globe (#444): no one box holds it (neither the plain span nor
    the short way across 180°), so the Lab refuses it rather than route on a wrong box."""
    plain = True                       # jobs.py shows the message as it is

    def __init__(self):
        super().__init__(TOO_WIDE)


def _too_wide(lons):
    """True when `lons` span more than half the globe every way round (see _lon_span)."""
    lons = [x for x in lons if x is not None]
    if not lons:
        return False
    w, e = _lon_span(lons)
    return e - w > 180.0


def _unwrap_marks(marks):
    """`marks` [(seq, name, lat, lon)] with every longitude on one continuous axis (#436): on a
    course across 180° the router's flat x-steps (lon differences × 60 × cos lat), its node
    advance and its path interpolation would otherwise jump 360°. A mark at -179 on a course
    from 179 becomes 181. Any other course comes back unchanged."""
    lons = [m[3] for m in marks if m[3] is not None]
    if not lons or max(lons) - min(lons) <= 180.0:
        return marks
    w, e = _lon_span(lons)
    if e <= 180.0:                   # no short span across 180 (see _lon_span): leave as is
        return marks

    def on_axis(lo):                 # ±360 only, so a mark already on the axis keeps its exact value
        while lo < w - 1e-6:
            lo += 360.0
        while lo >= w + 360.0 - 1e-6:
            lo -= 360.0
        return lo
    return [(sq, nm, la, lo if lo is None else on_axis(lo)) for sq, nm, la, lo in marks]


def course_bbox(definition: dict, course_id=None, pad=0.5):
    """(north, south, west, east) bounding the course marks, padded. None if no coords. A course
    across 180° gets the small box over the line, east past 180 (e.g. 178.5..181.5), #436. A course
    wider than half the globe raises CourseTooWide (#444): every route, study and field is sized
    from this box, so this is where a wrong one is stopped."""
    marks, _skip, _cid = race_def.course_to_marks(definition, course_id)
    pts = [(la, lo) for _s, _n, la, lo in marks if la is not None]
    if not pts:
        return None
    if _too_wide([p[1] for p in pts]):
        raise CourseTooWide()
    lats = [p[0] for p in pts]
    w, e = _lon_span([p[1] for p in pts])
    return (max(lats) + pad, min(lats) - pad, w - pad, e + pad)


ESTIMATE_TWS_KN = 8.0             # #473: the boat's pace for sizing = its polar at 8 kn of wind,
ESTIMATE_TWA = (45.0, 150.0)       # averaged over these angles, then
ESTIMATE_PACE = 0.8                # this share of it (light spots, tacks, marks)
NO_POLAR_KN = 5.0                  # no polar at all: a nominal 5 kn


def estimate_speed_kn(polar=None):
    """The boat's sizing pace (kn) from its polar block (#473): the mean polar speed at
    ESTIMATE_TWS_KN over ESTIMATE_TWA x ESTIMATE_PACE. No polar (or nothing on it there) → 5 kn."""
    P = POL.polars_stw(polar) if polar else []
    if P:
        lo, hi = ESTIMATE_TWA
        sp = [_polar_speed(P, ESTIMATE_TWS_KN, a) for a in range(int(lo), int(hi) + 1, 5)]
        sp = [v for v in sp if v and v > 0]
        if sp:
            return sum(sp) / len(sp) * ESTIMATE_PACE
    return NO_POLAR_KN


def models_horizon_h(models=None):
    """The longest forecast (h) among these models: names or ModelSource instances (#473). Each
    model's longest run counts (HRRR's `horizon_h` is its 18 h hourly runs; its synoptic runs
    reach 48 h, and those are the ones a long window picks, Codex on #487)."""
    import datetime as _dt
    from .wind.models import DEFAULT_MODELS, MODELS
    hs = []
    for m in models or DEFAULT_MODELS:
        src = MODELS.get(m.lower()) if isinstance(m, str) else m
        h = getattr(src, "horizon_h", None)
        if not h:
            continue
        reach = [float(h)]
        for hr in range(24):
            try:
                reach.append(float(src.horizon_for(_dt.datetime(2000, 1, 1, hr,
                                                                tzinfo=_dt.timezone.utc))))
            except Exception:  # noqa: BLE001 — a source without per-cycle runs: horizon_h
                break
        hs.append(max(reach))
    return max(hs) if hs else 72.0


def estimate_hours(definition: dict, course_id=None, polar=None, models=None, margin=1.6,
                   cap=None, kn=None):
    """Rough course duration (h) from summed direct mark-to-mark distance / the boat's pace —
    used to size the wind-field time window before the route is known. The pace comes from the
    boat's `polar` block (`estimate_speed_kn`; `kn` overrides it), the cap is the longest
    forecast among `models` (#473: it was a fixed 72 h, so long races sailed on frozen wind)."""
    marks, _skip, _cid = race_def.course_to_marks(definition, course_id)
    dist = sum(_hav_nm(marks[i][2], marks[i][3], marks[i + 1][2], marks[i + 1][3])
               for i in range(len(marks) - 1))
    speed = float(kn) if kn else estimate_speed_kn(polar)
    cap = float(cap) if cap else models_horizon_h(models)
    return min(cap, max(2.0, dist / max(1.0, speed) * margin))


# --- briefing ----------------------------------------------------------------
def _route_ctx(result: dict):
    """What fed the route (#602 review 3), as RouteWhy.routeCtx: {"runs", "one_route", "ens"}. Runs
    are the forecasts that gave wind, one per ensemble member (`members`, a deterministic model 1);
    a "not here" row, a skipped one or one with no frames gave none. One run has nothing to check
    it against; one ensemble's members can split. None when the result doesn't list its models."""
    ms = (result.get("windfield") or {}).get("models")
    if ms is None:
        return None
    used = [m for m in ms if m and m.get("model") and not m.get("note") and not m.get("skipped")
            and (m.get("frames") is None or m.get("frames") > 0)]
    # the runs that loaded (members_loaded); an older result says only how many were asked for
    runs = sum(int(m["members_loaded"]) if m.get("members_loaded") is not None
               else max(1, int(m.get("members") or 0)) for m in used)
    return {"runs": runs, "one_route": runs < 2, "ens": len(used) == 1 and runs >= 2}


def _leg_agreement(wind, ctx):
    """(word, notes): one leg's agreement and its caveats, each on its own (#587, #602). The Lab's
    RouteWhy.legState is the same rule (shared cases: tools/lab-web/fixtures/leg_agreement_cases.json).
    The word is the leg's lowest agreement (conf_min, else the midpoint) as high / some / low, or "—"
    when one model fed the route, or the leg is partly on one model and the two agreed where both ran.
    Notes: "no forecast on part", and "one model on part" (beside a split) or "only one model"."""
    ctx = ctx or {"one_route": False, "ens": False}
    one_route, ens = ctx["one_route"], ctx["ens"]
    w = wind or {}
    c = w.get("conf_min") if w.get("conf_min") is not None else w.get("confidence")
    try:
        c = float(c) if c is not None else None
    except (TypeError, ValueError):
        c = None
    known = c is not None and math.isfinite(c) and not (w.get("models") is not None and w["models"] < 1)
    gap = (w.get("no_wind") or 0) > 0
    # one run on part of the leg: its own run count, else (older result) one model name, except on a
    # one-ensemble route, where one name is many runs
    solo = w["runs"] == 1 if w.get("runs") is not None else (w.get("models") == 1 and not ens)
    unit = "run" if ens else "model"
    shown = known and not one_route and (not solo or c < 0.6)
    notes = []
    if gap:
        notes.append("no forecast on part")
    if solo and not one_route:
        notes.append(f"one {unit} on part" if shown else f"only one {unit}")
    return (agree_word(c) if shown else "—"), notes


def _leg_agreement_text(wind, ctx) -> str:
    """The briefing's tail for one leg: " (forecasts agree: low; one model on part)." or "."."""
    word, notes = _leg_agreement(wind, ctx)
    if word != "—":
        return f" (forecasts agree: {word}{'; ' + ', '.join(notes) if notes else ''})."
    return f" ({', '.join(notes)})." if notes else "."


def briefing(result: dict, race_name: str = "") -> str:
    """An Opus-written pre-race routing briefing from the optimizer result. Falls back to a
    deterministic template when no API key is set, so the optimizer always returns a briefing."""
    if not result.get("available"):
        return result.get("note", "No route available.")
    legs = result["legs"]
    warnings = result.get("warnings") or []
    roundings = result.get("roundings") or []
    # one forecast has nothing to agree with (#587): no agreement figure then, as in the Lab
    ctx = _route_ctx(result)
    one_model = None if ctx is None else ctx["one_route"]      # one forecast run, not one model name

    def _round_phrase(r):
        if r.get("side") == "gate":
            return f"{r['name']} (gate — pass between)"
        return f"leave {r['name']} to {r['side']}"
    roundings_text = "; ".join(_round_phrase(r) for r in roundings)

    cur = result.get("current") or {}
    current_text = ""
    if cur.get("loaded"):
        src = cur.get("label") or cur.get("source", "current model")
        if cur.get("source") == "constant":
            bits = f"set {cur.get('set_deg','?')}° / drift {cur.get('drift_kn','?')} kts"
        else:
            bits = f"{cur.get('slices', '?')} time slices"
        current_text = (f"Water current: {src} ({bits}) — leg ETAs already account for set & drift "
                        "(the route crabs into a cross stream).")

    rz = result.get("realized") or {}
    realized_text = ""
    if rz:
        pct = int(round(rz.get("realized_pct", 1.0) * 100))
        helm = int(round(rz.get("helm_factor", 1.0) * 100))
        hs = rz.get("sea_state_hs_mean") or 0.0
        wsrc = rz.get("wave_source")
        wvia = f" ({rz.get('wave_label') or wsrc})" if wsrc and wsrc != "constant" else ""
        sea = f", sea state ~{hs:.1f} m{wvia}" if hs > 0.05 else ""
        reshape = ""
        if hs > 0.05 and "wave_reshape" in rz:
            reshape = (" The sea state varies enough that the route bends toward calmer water."
                       if rz.get("wave_reshape") else
                       " The sea is near-uniform, so it only affects the ETA, not the route shape.")
        realized_text = (f"Achievable speed: routing at ~{pct}% of the flat-water polar "
                         f"(helm {helm}%{sea}) — ETAs are realistic, not theoretical. The gap to 100% "
                         "is the boatspeed left to find (trim, helm, sea-state technique)." + reshape)

    sail_plan_seq = [s["sail"] for s in (result.get("sail_plan") or []) if s.get("sail")]
    facts = {
        "race": race_name, "total_hours": result["total_hours"],
        "total_sailed_nm": result["total_sailed_nm"], "total_tacks": result["total_tacks"],
        "total_peels": result.get("total_peels"),
        "sail_plan": sail_plan_seq,            # the sails actually flown, in order (2g — real, not post-hoc)
        "route_confidence": None if one_model else result["route_confidence"],
        "min_confidence": None if one_model else result["min_confidence"],
        # one model: its confidence of 1.0 isn't agreement, there was nothing to check it against
        **({"agreement": "one model only, no agreement check"} if one_model else {}),
        "wind_coverage": result.get("wind_coverage"),
        "degraded": result.get("degraded", False), "warnings": warnings,
        "models": [m["model"] for m in result["windfield"]["models"]],
        "current": cur if cur.get("loaded") else None,    # set & drift folded into the ETAs (2d)
        "realized": result.get("realized"),               # achievable speed = helm × sea state (2d-d)
        "roundings": roundings,
        "legs": [{"to": l["to"], "minutes": l["leg_minutes"], "point_of_sail": l["point_of_sail"],
                  "tacks": l["tacks"], "sail": l.get("sail"), "peels": l.get("peels"),
                  "wind": ({k: v for k, v in (l["wind"] or {}).items() if k not in ("confidence", "conf_min")}
                           if one_model else l["wind"])} for l in legs],
    }
    if API_KEY:
        try:
            import json

            from . import llm as lab_llm
            txt, _model = lab_llm.complete(
                system="You are a yacht race navigator writing a concise PRE-RACE routing briefing "
                       "for the crew from an optimizer result. Explain the recommended route leg by "
                       "leg, the wind story, where to expect tacks/gybes and sail changes, and — "
                       "importantly — call out where model CONFIDENCE is low (models disagree) so "
                       "the crew sails conservatively there. WIND LANGUAGE: never say 'veer'/'back' — "
                       "say the wind shifts RIGHT/LEFT, and give wind directions in degrees (baseline "
                       "and new value) rather than a bare change. State the required mark ROUNDINGS "
                       "explicitly (which side to leave each mark — from 'roundings'). If 'degraded' is "
                       "true or 'warnings' are present, OPEN with a clear forecast-reliability warning "
                       "(the wind data was sparse) before anything else. Be specific and brief; no preamble.",
                user="Optimizer result:\n" + json.dumps(facts, indent=2),
                max_tokens=1200,
            )
            if txt:
                return txt
        except Exception:
            pass
    # deterministic fallback
    lines = []
    if warnings:
        lines.append("⚠ DEGRADED FORECAST — read before trusting this route:" if result.get("degraded")
                     else "⚠ Notes:")
        lines += [f"  • {w}" for w in warnings]
        lines.append("")
    _peels = result.get("total_peels")
    lines += [f"Optimal route: {result['total_sailed_nm']} nm sailed, "
              f"~{result['total_hours']} h, {result['total_tacks']} tacks/gybes"
              f"{f', {_peels} sail peel(s)' if _peels else ''}.",
              ("One model. No agreement check. Wind coverage " if one_model
               else f"Model agreement (confidence): {result['route_confidence']} "
                    f"(lowest leg {result['min_confidence']}); wind coverage ")
              + f"{int((result.get('wind_coverage') or 0) * 100)}% of the route.", ""]
    if sail_plan_seq:
        lines.append(f"Sail plan: {' → '.join(sail_plan_seq)}.")
        lines.append("")
    if current_text:
        lines.append(current_text)
        lines.append("")
    if realized_text:
        lines.append(realized_text)
        lines.append("")
    if roundings_text:
        lines.append(f"Roundings: {roundings_text}.")
        lines.append("")
    for l in legs:
        w = l["wind"] or {}
        lines.append(f"• To {l['to']}: {l['leg_minutes']} min, {l['point_of_sail'] or '?'}, "
                     f"{l['tacks']} tacks; wind {w.get('tws','?')} kts @ {w.get('twd','?')}°"
                     + _leg_agreement_text(l["wind"], ctx))
    if result.get("skipped_marks"):
        lines.append("")
        lines.append("Marks skipped (no coordinates — review): " + ", ".join(result["skipped_marks"]))
    return "\n".join(lines)

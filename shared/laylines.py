"""Layline maths both sides need (#390): the Pi engine's live laylines and the Lab optimizer's
laylines into a mark. Pure stdlib, no I/O.

Two pieces:
  * **Current.** A boat sails through the WATER; the water moves over the ground. Sailing heading
    `h` at speed `v` in a current (set, drift) the boat tracks over the ground along
    `v·u(h) + C` — the optimizer's crab (#427/#429) and its layline-tack solve use exactly this.
    The layline over the ground is the line through the mark along that track. The wind the sails
    feel is the ground wind minus the current (`wind_over_water`; the optimizer's 2d lever b).
    Aboard, the instrument true wind is already measured through the water, so the engine does
    not apply it again.
  * **Layline bounds.** The plain laylines at the low and high edge of the measured wind over the
    last N minutes (a low and a high percentile of TWD), so the crew sees the range the laylines
    have swung through, not one line.

Angles in degrees (0 = north, clockwise), speeds in knots. A current's `set` is where the water
flows TO. Starboard tack has the wind over the starboard side: heading = TWD - TWA (#41).
"""
import math


def wrap180(a):
    return (a + 180.0) % 360.0 - 180.0


def vec(deg, kn):
    """(east, north) of a speed `kn` toward `deg`."""
    r = math.radians(deg)
    return kn * math.sin(r), kn * math.cos(r)


def course(east, north):
    """(degrees toward, knots) of a vector."""
    return (math.degrees(math.atan2(east, north)) + 360.0) % 360.0, math.hypot(east, north)


def ground_velocity(hdg, spd, cset=None, cdrift=None):
    """(east, north) over the ground of a boat on heading `hdg` at `spd` kn through the water,
    in a current toward `cset` at `cdrift` kn (none: the water velocity)."""
    gx, gy = vec(hdg, spd)
    if cset is not None and cdrift:
        cx, cy = vec(cset, cdrift)
        gx, gy = gx + cx, gy + cy
    return gx, gy


LEEWAY_MAX_DEG = 15.0              # past this a heel/speed reading is noise, not leeway


def leeway_model(heel_deg, stw_kn, coeff):
    """Modelled leeway (deg, >= 0) from heel and speed through the water: coeff * heel / stw^2,
    the usual keelboat form (#469). `coeff` is the boat's own (boat profile `leeway_coeff`).
    None when there is no heel, no speed or no coefficient."""
    if heel_deg is None or not stw_kn or stw_kn <= 0 or not coeff or coeff <= 0:
        return None
    return min(LEEWAY_MAX_DEG, coeff * abs(heel_deg) / (stw_kn * stw_kn))


def course_through_water(hdg, twd, leeway_deg):
    """The boat's course through the water (deg): the heading slid `leeway_deg` to leeward, the
    side away from the wind `twd` (#469). Dead head to wind (no side) or no leeway: the heading."""
    if not leeway_deg or twd is None:
        return hdg % 360.0
    twa = wrap180(twd - hdg)                 # > 0: wind on the starboard bow, the boat slides to port
    if twa == 0 or abs(twa) == 180:
        return hdg % 360.0
    return (hdg - math.copysign(min(abs(leeway_deg), LEEWAY_MAX_DEG), twa)) % 360.0


def wind_over_water(tws, twd, cset, cdrift):
    """The wind the sails feel in a current: the ground wind MINUS the current vector. Returns
    (tws, twd) over the water; no current (or no wind) returns the wind unchanged."""
    if cdrift is None or cdrift <= 0.01 or tws is None or cset is None:
        return tws, twd
    wx, wy = vec((twd + 180.0) % 360, tws)        # the wind blows TOWARD twd + 180
    cx, cy = vec(cset, cdrift)
    to, spd = course(wx - cx, wy - cy)
    return spd, (to + 180.0) % 360                 # back to a FROM bearing


def circ_mean(degs):
    sx = sum(math.cos(math.radians(d)) for d in degs)
    sy = sum(math.sin(math.radians(d)) for d in degs)
    return (math.degrees(math.atan2(sy, sx)) + 360.0) % 360.0


def _pct(sorted_vals, p):
    """Linear-interpolated percentile `p` (0..100) of sorted values."""
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p / 100.0
    lo = int(math.floor(k))
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def twd_range(degs, lo_pct, hi_pct=None):
    """(lo, hi) wind directions: the `lo_pct` and `hi_pct` (default 100 - lo_pct) percentiles of
    `degs`, taken round the circular mean so 355 and 5 are 10° apart, not 350. lo is the left
    (counter-clockwise) edge. None when empty."""
    if not degs:
        return None
    hi_pct = 100.0 - lo_pct if hi_pct is None else hi_pct
    m = circ_mean(degs)
    offs = sorted(wrap180(d - m) for d in degs)
    return (m + _pct(offs, lo_pct)) % 360.0, (m + _pct(offs, hi_pct)) % 360.0


def tack_headings(twd, twa):
    """{'starboard': heading, 'port': heading} through the water at `twa` off the wind."""
    return {"starboard": (twd - twa) % 360.0, "port": (twd + twa) % 360.0}


def from_mark(heading):
    """The layline's bearing FROM the mark: the reciprocal of the course sailed toward it."""
    return (heading + 180.0) % 360.0


def ground_laylines(twd, twa, spd, cset, cdrift):
    """The laylines over the ground: for each tack, the course over ground (deg) the boat makes
    sailing `twa` off the (water) wind at `spd` kn in the current, or None when the current
    carries it backwards (the board makes no way toward the mark: ground speed under a third of
    a knot, or a ground course more than 90° off its heading)."""
    out = {}
    for tack, h in tack_headings(twd, twa).items():
        cog, sog = course(*ground_velocity(h, spd, cset, cdrift))
        out[tack] = cog if sog >= 0.3 and abs(wrap180(cog - h)) < 90.0 else None
    return out

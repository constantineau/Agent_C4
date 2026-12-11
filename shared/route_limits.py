"""Router wind and wave limits (#474): where the boat should not be sent.

A boat profile may set `route_limits` (the boat's own), and a race may override any of them
(`definition["route_limits"]`). Every limit is optional; none set = no limits, and the route is
exactly what it was before limits existed. Any boat, any regatta: there are no default values.

Keys (knots, metres):
  max_gust_kn                       gusts over this. Stored, but NOT checked yet: no wind loader
                                    carries a gust field (#385). The route says so.
  min_tws_up_kn / max_tws_up_kn     true wind speed outside this range, sailing upwind
  min_tws_down_kn / max_tws_down_kn true wind speed outside this range, sailing downwind
  max_hs_m                          significant wave height over this (checked only with waves)

Upwind = true wind angle under 90 degrees; downwind = 90 and over.

A race override: a number replaces the boat's value, `false` turns that limit off for the race,
absent or null keeps the boat's.

Pure stdlib: the Lab, the Pi agent and the Orin all import it.
"""
from __future__ import annotations

import math

KEYS = ("max_gust_kn", "min_tws_up_kn", "max_tws_up_kn",
        "min_tws_down_kn", "max_tws_down_kn", "max_hs_m")
BOUNDS = {"max_gust_kn": (0.0, 100.0), "min_tws_up_kn": (0.0, 80.0),
          "max_tws_up_kn": (0.0, 80.0), "min_tws_down_kn": (0.0, 80.0),
          "max_tws_down_kn": (0.0, 80.0), "max_hs_m": (0.0, 20.0)}
PAIRS = (("min_tws_up_kn", "max_tws_up_kn"), ("min_tws_down_kn", "max_tws_down_kn"))
UPWIND_TWA = 90.0
CHECKED = ("max_tws_up_kn", "min_tws_up_kn", "max_tws_down_kn", "min_tws_down_kn", "max_hs_m")

# the words each limit is shown with (short, plain)
_WORDS = {"max_gust_kn": "gusts over {v:g} kn", "min_tws_up_kn": "upwind under {v:g} kn",
          "max_tws_up_kn": "upwind over {v:g} kn", "min_tws_down_kn": "downwind under {v:g} kn",
          "max_tws_down_kn": "downwind over {v:g} kn", "max_hs_m": "waves over {v:g} m"}
GUST_NOT_CHECKED = "Gust limit not checked: no gust data yet."
WAVES_NOT_CHECKED = "Wave limit not checked: no wave data."


def _num(v):
    try:
        return (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v))
    except OverflowError:
        return False


def errors(d, race=False) -> list:
    """What's wrong with a `route_limits` object, in words ([] = fine). None = no limits. A race
    override may also say `false` (that limit off for the race)."""
    if d is None:
        return []
    if not isinstance(d, dict):
        return ["route_limits must be an object"]
    errs = []
    for k, v in d.items():
        if k not in BOUNDS:
            errs.append(f"unknown limit {k}")
            continue
        if v is None or (race and v is False):
            continue
        lo, hi = BOUNDS[k]
        if not _num(v) or not lo <= v <= hi:
            errs.append(f"{k} must be between {lo:g} and {hi:g}")
    for a, b in PAIRS:
        if _num(d.get(a)) and _num(d.get(b)) and d[a] > d[b]:
            errs.append(f"{a} is above {b}")
    return errs


def clean(d) -> dict:
    """The good limits of `d` as floats: a bad value, or a min above its max, is left out."""
    if not isinstance(d, dict):
        return {}
    out = {}
    for k in KEYS:
        v = d.get(k)
        lo, hi = BOUNDS[k]
        if _num(v) and lo <= v <= hi:
            out[k] = float(v)
    for a, b in PAIRS:
        if a in out and b in out and out[a] > out[b]:
            del out[a], out[b]
    return out


def merge(boat, race):
    """(limits, from): the boat's limits with the race's override on top, and where each one came
    from ({key: "boat"|"race"}). Race: a number replaces, `false` turns it off, null keeps."""
    eff = clean(boat)
    src = {k: "boat" for k in eff}
    if isinstance(race, dict):
        for k in KEYS:
            if race.get(k) is False:
                eff.pop(k, None)
                src.pop(k, None)
        over = clean({k: v for k, v in race.items() if v is not False})
        for k, v in over.items():
            eff[k], src[k] = v, "race"
        for a, b in PAIRS:            # a race min over the boat's max (or the other way): race wins
            if a in eff and b in eff and eff[a] > eff[b]:
                drop = a if src.get(b) == "race" else b
                eff.pop(drop)
                src.pop(drop)
    return eff, src


def check(lim, tws, twa, hs=None):
    """The first limit sailing at `twa` in `tws` (and sea `hs`, None = unknown) breaks, or None.
    Gust is never checked here (no gust data)."""
    out = broken(lim, tws, twa, hs)
    return out[0] if out else None


def broken(lim, tws, twa, hs=None) -> list:
    """Every limit sailing at `twa` in `tws` (sea `hs`, None = unknown) breaks, [] = none. Gust is
    never checked here (no gust data)."""
    if not lim:
        return []
    up = twa < UPWIND_TWA
    mx, mn = ("max_tws_up_kn", "min_tws_up_kn") if up else ("max_tws_down_kn", "min_tws_down_kn")
    out = []
    if mx in lim and tws > lim[mx]:
        out.append(mx)
    if mn in lim and tws < lim[mn]:
        out.append(mn)
    if hs is not None and "max_hs_m" in lim and hs > lim["max_hs_m"]:
        out.append("max_hs_m")
    return out


def words(key, value) -> str:
    return _WORDS[key].format(v=value)


def _hours(s):
    h = s / 3600.0
    return f"{h:.1f} h" if h >= 1 else f"{max(1, round(s / 60.0))} min"


def summary(lim, src, legs, waves_loaded):
    """What the route's limits did, for the result: {set, from, kept_out, broken, notes}. `legs`
    are the optimizer's legs (each may carry `limits`: {hits, broken_s, relaxed}). `notes` are the
    short lines the Lab shows. None when no limit is set."""
    if not lim:
        return None
    hits, broken, relaxed = {}, {}, []
    for lg in legs or []:
        li = lg.get("limits") or {}
        for k, n in (li.get("hits") or {}).items():
            hits[k] = hits.get(k, 0) + n
        for k, s in (li.get("broken_s") or {}).items():
            broken[k] = broken.get(k, 0.0) + s
        if li.get("relaxed"):
            relaxed.append(lg.get("to"))
    notes = [f"No route inside your limits to {m}. This one breaks them." for m in relaxed]
    if broken:
        notes.append("Breaks your limits: " + ", ".join(
            f"{words(k, lim[k])} for {_hours(s)}" for k, s in broken.items() if k in lim) + ".")
    kept = [k for k in CHECKED if hits.get(k) and k not in broken and k in lim]
    if kept:
        notes.append("Kept out of " + ", ".join(words(k, lim[k]) for k in kept) + ".")
    if "max_gust_kn" in lim:
        notes.append(GUST_NOT_CHECKED)
    if "max_hs_m" in lim and not waves_loaded:
        notes.append(WAVES_NOT_CHECKED)
    return {"set": dict(lim), "from": dict(src), "kept_out": kept,
            "broken": {k: round(s) for k, s in broken.items()},
            "no_route_inside": relaxed, "notes": notes}

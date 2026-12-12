"""The router's side of a race-locked sail chart (#501 part 3).

Cole's decision: the router follows the LOCKED chart and shows what that costs against the polar.
A step may only fly a sail whose chart shape holds that step's TWS/TWA; inside an overlap the
faster polar sail of the allowed ones; a cell no shape covers falls back to the polar's best sail
and is said ("Chart has no sail at 25 kn / 170°"). Without a locked chart nothing here runs and the
route is exactly what it was.

One module for every reader of the rule (the Lab optimizer, the Orin re-route through the same
code, the debrief's best route, the Lab's "Chart vs polar" card):

  * `locked`        the chart only when it carries a race lock (a draft is never routed on)
  * `Rule`          which sails the chart allows at a TWS/TWA, memoised for the router's hot loop
  * `fastest`       the fastest allowed sail by a speed function (chart order breaks a tie)
  * `Tally`         what the chart did along a route: where it forced a slower sail, where it
                    had no sail; grouped into cells and said in words
  * `vs_polar`      the whole chart against the polar, cell by cell (no route needed)
  * `cost_text`     "Chart costs 4 min vs polar."

Geometry is shared/sail_chart.py's. Pure stdlib, no boat-specific values.
"""
from __future__ import annotations

from shared import sail_chart as SC

# the router asks thousands of times per leg: answers are memoised on this grid (kn, deg). The
# chart's own points are rounded to 0.1, and a crew can't trim to a quarter knot, so the grid is
# finer than anything the chart says.
Q_TWS = 0.25
Q_TWA = 0.5
# how the route's and the chart's differences are grouped for the words: TWS rows, TWA columns
CELL_TWS = 2.0
CELL_TWA = 5.0
TOP = 3            # cells named in a summary
MIN_KN = 0.05      # a forced sail slower than this isn't named (noise)


def locked(chart, boat_id=None):
    """`chart` when it is a valid chart with a race lock on it, else None. Only a locked chart
    routes: the boat's working draft in the Lab never does. With `boat_id`, a chart locked for
    another boat (its lock names one) is None too."""
    if not isinstance(chart, dict) or not chart.get("locked") or SC.errors(chart):
        return None
    if not chart.get("sails"):
        return None
    lk_boat = (chart.get("locked") or {}).get("boat_id")
    if boat_id is not None and lk_boat is not None and lk_boat != boat_id:
        return None
    return chart


def _key(name):
    return str(name or "").strip().upper()


class Rule:
    """The chart as the router asks it. `allowed(tws, twa)` → the sails the chart allows there, in
    chart order (TWA folded to 0-180), () where no shape covers the cell."""

    def __init__(self, chart):
        self.chart = chart
        self.version = chart.get("version")
        self.label = SC.lock_label(chart)
        self.names = [s["name"] for s in chart.get("sails") or []]
        self._memo = {}

    def allowed(self, tws, twa):
        if tws is None or twa is None:
            return ()
        k = (int(round(float(tws) / Q_TWS)), int(round(SC.fold(twa) / Q_TWA)))
        hit = self._memo.get(k)
        if hit is None:
            if len(self._memo) > 200000:
                self._memo.clear()
            hit = self._memo[k] = tuple(SC.sails_at(self.chart, k[0] * Q_TWS, k[1] * Q_TWA))
        return hit

    def allows(self, sail, tws, twa):
        """Is `sail` (any case) allowed here? True where the chart has no sail at all: an
        uncovered cell falls back to the polar."""
        here = self.allowed(tws, twa)
        return not here or _key(sail) in {_key(n) for n in here}


def fastest(allowed, speed_of):
    """(sail, speed) of the fastest allowed sail by `speed_of(sail)`; ties go to chart order.
    (None, 0.0) when none of them can be sailed (speed 0)."""
    best, bv = None, 0.0
    for s in allowed:
        v = speed_of(s) or 0.0
        if v > bv + 1e-9:
            best, bv = s, v
    return best, bv


# ------------------------------------------------------------------------------------- words

def _kn(t):
    return f"{t:g}"


def _row(tws):
    """The TWS row a wind falls in: its centre, on CELL_TWS steps ('in 14 kn')."""
    return round(float(tws) / CELL_TWS) * CELL_TWS


def _col(twa):
    """The TWA column (dead downwind falls in the last one, not a column of its own)."""
    return min(int(SC.fold(twa) // CELL_TWA), int(round(180.0 / CELL_TWA)) - 1)


def _span(c0, c1):
    lo, hi = c0 * CELL_TWA, min(180.0, (c1 + 1) * CELL_TWA)
    return f"{lo:g}–{hi:g}°"


def forced_text(c):
    """'J3 at 95–110° in 14 kn: polar says Code 0, 0.2 kn faster.'"""
    return (f"{c['sail']} at {_span(c['twa_c0'], c['twa_c1'])} in {_kn(c['tws'])} kn: "
            f"polar says {c['polar']}, {c['kn']:.1f} kn faster.")


def uncovered_text(c):
    """'Chart has no sail at 25 kn / 170°.' (the polar's sail was flown there)."""
    mid = (c["twa_c0"] + c["twa_c1"] + 1) * CELL_TWA / 2.0
    return f"Chart has no sail at {_kn(c['tws'])} kn / {round(mid):g}°."


def cost_text(minutes):
    """'Chart costs 4 min vs polar.' / '... nothing ...' / None (no comparison)."""
    if minutes is None:
        return None
    m = round(minutes)
    if m <= 0:
        return "Chart costs nothing vs polar."
    if m >= 120:
        return f"Chart costs {m // 60} h {m % 60:02d} min vs polar."
    return f"Chart costs {m} min vs polar."


def _group(cells, kind):
    """{(row, col, a, b): {kn, h}} → runs of neighbouring columns in a row with the same pair."""
    out = []
    by_row = {}
    for (row, col, a, b), v in cells.items():
        by_row.setdefault((row, a, b), []).append((col, v))
    for (row, a, b), cols in by_row.items():
        cols.sort()
        run = None
        for col, v in cols:
            if run and col == run["twa_c1"] + 1:
                run["twa_c1"] = col
                run["kn"] = max(run["kn"], v["kn"])
                run["hours"] += v["h"]
                run["lost_h"] += v["lost"]
            else:
                if run:
                    out.append(run)
                run = {"kind": kind, "tws": row, "twa_c0": col, "twa_c1": col, "sail": a,
                       "polar": b, "kn": v["kn"], "hours": v["h"], "lost_h": v["lost"]}
        if run:
            out.append(run)
    return out


def _public(c):
    out = {"tws": c["tws"], "twa_min": c["twa_c0"] * CELL_TWA,
           "twa_max": min(180.0, (c["twa_c1"] + 1) * CELL_TWA)}
    if c["kind"] == "forced":
        out.update(sail=c["sail"], polar=c["polar"], kn=round(c["kn"], 2),
                   text=forced_text(c))
    else:
        out.update(polar=c["polar"], text=uncovered_text(c))
    if c.get("hours"):
        out["minutes"] = round(c["hours"] * 60.0, 1)
        out["lost_min"] = round(c["lost_h"] * 60.0, 1)
    return out


class Tally:
    """What the chart did along one route. `forced(...)` a step where the chart's sail is slower
    than the polar's best; `uncovered(...)` a step no shape covers (the polar's sail flown)."""

    def __init__(self):
        self._forced, self._unc = {}, {}

    def forced(self, tws, twa, sail, polar_sail, v_chart, v_polar, hours):
        kn = max(0.0, (v_polar or 0.0) - (v_chart or 0.0))
        k = (_row(tws), _col(twa), sail, polar_sail)
        c = self._forced.setdefault(k, {"kn": 0.0, "h": 0.0, "lost": 0.0})
        c["kn"] = max(c["kn"], kn)
        c["h"] += hours
        if v_polar and v_polar > 0:
            c["lost"] += hours * kn / v_polar

    def uncovered(self, tws, twa, polar_sail, hours):
        k = (_row(tws), _col(twa), None, polar_sail)
        c = self._unc.setdefault(k, {"kn": 0.0, "h": 0.0, "lost": 0.0})
        c["h"] += hours

    def merge(self, other):
        for mine, theirs in ((self._forced, other._forced), (self._unc, other._unc)):
            for k, v in theirs.items():
                c = mine.setdefault(k, {"kn": 0.0, "h": 0.0, "lost": 0.0})
                c["kn"] = max(c["kn"], v["kn"])
                c["h"] += v["h"]
                c["lost"] += v["lost"]

    def summary(self, top=TOP):
        """{forced: [cell], uncovered: [cell], forced_min, notes: [text]}: the cells where the
        chart cost the most time on this route first (then by speed), each said in words."""
        forced = [c for c in _group(self._forced, "forced") if c["kn"] >= MIN_KN]
        forced.sort(key=lambda c: (-c["lost_h"], -c["kn"], c["tws"], c["twa_c0"]))
        unc = _group(self._unc, "uncovered")
        unc.sort(key=lambda c: (-c["hours"], c["tws"], c["twa_c0"]))
        f = [_public(c) for c in forced[:top]]
        u = [_public(c) for c in unc[:top]]
        return {"forced": f, "uncovered": u,
                "forced_steps_min": round(sum(c["hours"] for c in forced) * 60.0, 1),
                "uncovered_min": round(sum(c["hours"] for c in unc) * 60.0, 1),
                "notes": [c["text"] for c in u]}

    def __bool__(self):
        return bool(self._forced or self._unc)


# -------------------------------------------------------------------- the chart vs the polar

def vs_polar(chart, speed_of, sails, twa=(30.0, 180.0, CELL_TWA), tws=(0.0, 40.0, CELL_TWS),
             top=TOP):
    """The whole chart against the polar, no route needed (the Lab's "Chart vs polar" card).

    At each cell centre the polar's fastest sail (`speed_of(sail, tws, twa)` over `sails`) is
    compared with the fastest sail the chart allows there. → {worse: [cell], uncovered: [cell],
    cells, worse_cells, uncovered_cells}: the cells where the chart's sail is slowest against the
    polar's first."""
    a0, a1, da = twa
    t0, t1, dt = tws
    forced, unc = {}, {}
    n = nw = nu = 0
    t = t0 + dt / 2.0
    while t < t1:
        a = a0 + da / 2.0
        while a < a1:
            speeds = {s: speed_of(s, t, a) or 0.0 for s in sails}
            pbest, pv = fastest(sails, lambda s: speeds[s])
            if pbest is not None:
                n += 1
                here = SC.sails_at(chart, t, a)
                k = (_row(t), _col(a))
                if not here:
                    nu += 1
                    unc[k + (None, pbest)] = {"kn": 0.0, "h": 0.0, "lost": 0.0}
                elif _key(pbest) not in {_key(s) for s in here}:
                    cb, cv = fastest(here, lambda s: speeds.get(s) if s in speeds
                                     else speed_of(s, t, a))
                    if pv - cv >= MIN_KN:
                        nw += 1
                        forced[k + (cb or here[0], pbest)] = {"kn": pv - cv, "h": 0.0,
                                                              "lost": 0.0}
            a += da
        t += dt
    worse = _group(forced, "forced")
    worse.sort(key=lambda c: (-c["kn"], -(c["twa_c1"] - c["twa_c0"]), c["tws"], c["twa_c0"]))
    unc_g = _group(unc, "uncovered")
    unc_g.sort(key=lambda c: (-(c["twa_c1"] - c["twa_c0"]), c["tws"], c["twa_c0"]))
    return {"worse": [_public(c) for c in worse[:top]],
            "uncovered": [_public(c) for c in unc_g[:top]],
            "cells": n, "worse_cells": nw, "uncovered_cells": nu}

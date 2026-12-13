"""The router's side of the sail chart (#501 part 3; single source, part 1).

Cole's decisions: the sail chart is the ONE sail chart. The router follows the race's LOCKED
chart; with no lock, the boat's CURRENT chart ("Unlocked chart v7"). A step may only fly a sail
whose chart shape holds that step's TWS/TWA; inside an overlap the fastest sail by the polar
(chart order breaks a tie); a cell no shape covers flies the polar's fastest sail and is said
("Chart has no sail at 25 kn / 170°"). Never the old crossover table where a chart applies.
Without any chart nothing here runs and the route is exactly what it was.

One module for every reader of the rule (the Lab optimizer, the Orin re-route through the same
code, the debrief's best route, the Lab's "Chart vs polar" card):

  * `locked`        the chart only when it carries a race lock (what the boat routes on aboard)
  * `routable`      a chart the Lab may route on: locked or the boat's current one
  * `effective`     the race's lock, else the boat's current chart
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

# the router asks thousands of times per leg: answers are memoised per cell of this grid (kn, deg),
# only for cells no shape's edge comes near (Rule); near an edge the real wind is tested.
Q_TWS = 0.25
Q_TWA = 0.5
# how the route's and the chart's differences are grouped for the words: TWS rows, TWA columns
CELL_TWS = 2.0
CELL_TWA = 5.0
TOP = 3            # cells named in a summary
MIN_KN = 0.05      # a forced sail slower than this isn't named (noise)
MIN_SPEED = 0.3    # below this a sail can't be sailed (the router's own floor)


def locked(chart, boat_id=None):
    """`chart` when it is a valid chart with a race lock on it (or frozen with a playbook, which
    stamps one), else None: what the boat routes and advises on aboard. With `boat_id`, a chart
    locked for another boat (its lock names one) is None too. The Lab routes on `effective`."""
    if not isinstance(chart, dict) or not chart.get("locked") or SC.errors(chart):
        return None
    if not chart.get("sails"):
        return None
    lk_boat = (chart.get("locked") or {}).get("boat_id")
    if boat_id is not None and lk_boat is not None and lk_boat != boat_id:
        return None
    return chart


def routable(chart, boat_id=None):
    """`chart` when it is a valid chart with sails, locked or not (the Lab routes on the boat's
    current chart when the race locked none), else None. With `boat_id`, a chart locked for
    another boat is None."""
    if not isinstance(chart, dict) or SC.errors(chart) or not chart.get("sails"):
        return None
    lk_boat = (chart.get("locked") or {}).get("boat_id")
    if boat_id is not None and lk_boat is not None and lk_boat != boat_id:
        return None
    return chart


def effective(lock, current, boat_id=None):
    """The chart to route on: the race's `lock` when it is one for this boat, else the boat's
    `current` chart (unlocked), else None. A lock always wins."""
    return locked(lock, boat_id) or routable(current, boat_id)


def _key(name):
    return str(name or "").strip().upper()


class Rule:
    """The chart as the router asks it. `allowed(tws, twa)` → the sails the chart allows there, in
    chart order (TWA folded to 0-180), () where no shape covers the point.

    Exact at the real wind: answers are memoised per small cell (Q_TWS x Q_TWA) only when no
    shape's edge comes near that cell, so the whole cell has one answer. A cell an edge crosses
    (or touches) is tested at the real coordinates every time."""

    _EDGE = object()

    def __init__(self, chart):
        self.chart = chart
        self.version = chart.get("version")
        self.label = SC.chart_label(chart)
        self.locked = bool(chart.get("locked")) and not (chart.get("locked") or {}).get("unlocked")
        self.names = [s["name"] for s in chart.get("sails") or []]
        self._segs = []                  # every edge's bounding box (twa lo, hi, tws lo, hi)
        for s in chart.get("sails") or []:
            poly = s.get("polygon") or []
            for i in range(len(poly)):
                (a1, t1), (a2, t2) = poly[i], poly[(i + 1) % len(poly)]
                self._segs.append((min(a1, a2), max(a1, a2), min(t1, t2), max(t1, t2)))
        self._memo = {}

    def _cell(self, k):
        t0, t1 = (k[0] - 0.5) * Q_TWS, (k[0] + 0.5) * Q_TWS
        a0, a1 = (k[1] - 0.5) * Q_TWA, (k[1] + 0.5) * Q_TWA
        eps = 1e-9
        for sa0, sa1, st0, st1 in self._segs:   # conservative: a box overlap counts as a crossing
            if sa0 <= a1 + eps and sa1 >= a0 - eps and st0 <= t1 + eps and st1 >= t0 - eps:
                return self._EDGE
        return tuple(SC.sails_at(self.chart, k[0] * Q_TWS, k[1] * Q_TWA))

    def allowed(self, tws, twa):
        if tws is None or twa is None:
            return ()
        t, a = float(tws), SC.fold(twa)
        k = (int(round(t / Q_TWS)), int(round(a / Q_TWA)))
        hit = self._memo.get(k)
        if hit is None:
            if len(self._memo) > 200000:
                self._memo.clear()
            hit = self._memo[k] = self._cell(k)
        if hit is self._EDGE:
            return tuple(SC.sails_at(self.chart, t, a))
        return hit

    def allows(self, sail, tws, twa):
        """Is `sail` (any case) allowed here? True where the chart has no sail at all: an
        uncovered cell falls back to the polar."""
        here = self.allowed(tws, twa)
        return not here or _key(sail) in {_key(n) for n in here}


def choose(here, polar_sail, speed_of, prefer_polar=True):
    """The chart's call at one wind → (sail, speed, kind). One rule for the router and the advice:

      uncovered   no shape here: the polar's sail (speed None: the caller's own)
      polar       the chart allows the polar's sail: it (it is the fastest). With
                  `prefer_polar=False` (the router) the fastest allowed sail is taken as below
                  and only named "polar" when it is the polar's sail: a tie (two sails on one
                  curve, a jib change-down) goes to chart order, never to the polar's label
      chart       the fastest allowed sail by `speed_of` (chart order breaks a tie)
      unsailable  the chart draws sails here but the polar has no speed for any of them (a
                  drawing mistake, e.g. a kite on a beat): the polar's sail, and say so
                  (`unsailable_line`). Never blocked: a wrong drawing must not strand a route.

    `speed_of(sail)` → kn, or None when unknown (no per-sail polars: every sail counts as
    sailable, and the first allowed one is the chart's call)."""
    if not here:
        return polar_sail, None, "uncovered"
    if prefer_polar and polar_sail is not None and _key(polar_sail) in {_key(n) for n in here}:
        return polar_sail, speed_of(polar_sail), "polar"
    best, bv = None, -1.0
    for s in here:
        v = speed_of(s)
        if v is None:
            return s, None, "chart"
        if v > bv + 1e-9:
            best, bv = s, v
    if best is None or bv < MIN_SPEED:
        return polar_sail, None, "unsailable"
    if polar_sail is not None and _key(best) == _key(polar_sail):
        return best, bv, "polar"
    return best, bv, "chart"


def unsailable_line(sails, tws, twa, then):
    """"Chart's A3 has no polar speed at 12 kn / 42°. <then>" (`then`: "Flew J1." on a route,
    "Polar says J1." in the live advice)."""
    names = list(sails)
    who = names[0] + " has" if len(names) == 1 else \
        ", ".join(names[:-1]) + " and " + names[-1] + " have"
    return f"Chart's {who} no polar speed at {_kn(tws)} kn / {round(float(twa)):g}°." + \
        (f" {then}" if then else "")


# per-sail polar speeds as the router prices them: a jib change-down or a Code 0 reads the rated
# headsail's curve; outside a curve's TWA span (+/- the margin) a sail can't be sailed (0)
DOMAIN_MARGIN = 5.0


def curve_key(sail, rated, src=None):
    """The per-sail curve a sail is priced on (optimizer._sail_polar_key's rule)."""
    from shared import sail_vocab
    if not sail or sail in rated:
        return sail
    if sail_vocab.family(sail, src) in sail_vocab.HEADSAILS + ("code0",):
        return next((r for r in rated if sail_vocab.family(r, src) in sail_vocab.HEADSAILS), sail)
    return sail


def sail_speeds(sail_polars, src=None, margin=DOMAIN_MARGIN):
    """speed_of(sail, tws, twa) on `sail_polars` ({sail: [(tws, twa, stw)]}), or None when there
    are no per-sail curves (nothing to price a sail with)."""
    from shared import polar as SPOL
    curves = {k: [tuple(float(x) for x in q) for q in v] for k, v in (sail_polars or {}).items()
              if v}
    if not curves:
        return None
    rated = list(curves)
    dom = {k: (min(p[1] for p in v), max(p[1] for p in v)) for k, v in curves.items()}

    def speed_of(sail, tws, twa):
        k = curve_key(sail, rated, src)
        pts = curves.get(k)
        if not pts:
            return 0.0
        a = SC.fold(twa)
        lo, hi = dom[k]
        if a < lo - margin or a > hi + margin:
            return 0.0
        return SPOL.lookup(pts, tws, a, lo_margin=margin)
    return speed_of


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


def _mid(c):
    return round((c["twa_c0"] + c["twa_c1"] + 1) * CELL_TWA / 2.0)


def uncovered_text(c):
    """'Chart has no sail at 25 kn / 170°.' (the polar's sail was flown there)."""
    return f"Chart has no sail at {_kn(c['tws'])} kn / {_mid(c):g}°."


def unsailable_text(c):
    """'Chart's J1 has no polar speed at 8 kn / 40°. Flew S1.' (see `unsailable_line`)."""
    return unsailable_line(c["sail"], c["tws"], _mid(c), f"Flew {c['polar']}." if c.get("polar")
                           else None)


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
    elif c["kind"] == "unsailable":
        out.update(sails=list(c["sail"]), polar=c["polar"], text=unsailable_text(c))
    else:
        out.update(polar=c["polar"], text=uncovered_text(c))
    if c.get("hours"):
        out["minutes"] = round(c["hours"] * 60.0, 1)
        out["lost_min"] = round(c["lost_h"] * 60.0, 1)
    return out


class Tally:
    """What the chart did along one route. `forced(...)` a step where the chart's sail is slower
    than the polar's best; `uncovered(...)` a step no shape covers (the polar's sail flown);
    `unsailable(...)` a step whose charted sails have no polar speed (the polar's sail flown,
    and the chart needs fixing)."""

    def __init__(self):
        self._forced, self._unc, self._bad = {}, {}, {}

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

    def unsailable(self, tws, twa, chart_sails, polar_sail, hours):
        k = (_row(tws), _col(twa), tuple(chart_sails), polar_sail)
        c = self._bad.setdefault(k, {"kn": 0.0, "h": 0.0, "lost": 0.0})
        c["h"] += hours

    def merge(self, other):
        for mine, theirs in ((self._forced, other._forced), (self._unc, other._unc),
                             (self._bad, other._bad)):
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
        bad = _group(self._bad, "unsailable")
        bad.sort(key=lambda c: (-c["hours"], c["tws"], c["twa_c0"]))
        f = [_public(c) for c in forced[:top]]
        u = [_public(c) for c in unc[:top]]
        b = [_public(c) for c in bad[:top]]
        return {"forced": f, "uncovered": u, "unsailable": b,
                "forced_steps_min": round(sum(c["hours"] for c in forced) * 60.0, 1),
                "uncovered_min": round(sum(c["hours"] for c in unc) * 60.0, 1),
                # the chart needs fixing: the router warns with these (optimizer)
                "warnings": [c["text"] for c in b],
                "notes": [c["text"] for c in b] + [c["text"] for c in u]}

    def __bool__(self):
        return bool(self._forced or self._unc or self._bad)


# -------------------------------------------------------------------- the chart vs the polar

def vs_polar(chart, speed_of, sails, twa=(30.0, 180.0, CELL_TWA), tws=(0.0, 40.0, CELL_TWS),
             top=TOP):
    """The whole chart against the polar, no route needed (the Lab's "Chart vs polar" card).

    At each cell centre the polar's fastest sail (`speed_of(sail, tws, twa)` over `sails`) is
    compared with the fastest sail the chart allows there. → {worse: [cell], uncovered: [cell],
    unsailable: [cell], cells, worse_cells, uncovered_cells, unsailable_cells}: the cells where
    the chart's sail is slowest against the polar's first. Unsailable: the chart draws sails the
    polar has no speed for there (the router flies the polar's sail and warns)."""
    a0, a1, da = twa
    t0, t1, dt = tws
    forced, unc, bad = {}, {}, {}
    n = nw = nu = nb = 0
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
                    if cb is None or cv < MIN_SPEED:
                        nb += 1
                        bad[k + (tuple(here), pbest)] = {"kn": 0.0, "h": 0.0, "lost": 0.0}
                    elif pv - cv >= MIN_KN:
                        nw += 1
                        forced[k + (cb or here[0], pbest)] = {"kn": pv - cv, "h": 0.0,
                                                              "lost": 0.0}
            a += da
        t += dt
    worse = _group(forced, "forced")
    worse.sort(key=lambda c: (-c["kn"], -(c["twa_c1"] - c["twa_c0"]), c["tws"], c["twa_c0"]))
    unc_g = _group(unc, "uncovered")
    unc_g.sort(key=lambda c: (-(c["twa_c1"] - c["twa_c0"]), c["tws"], c["twa_c0"]))
    bad_g = _group(bad, "unsailable")
    bad_g.sort(key=lambda c: (-(c["twa_c1"] - c["twa_c0"]), c["tws"], c["twa_c0"]))
    return {"worse": [_public(c) for c in worse[:top]],
            "uncovered": [_public(c) for c in unc_g[:top]],
            "unsailable": [_public(c) for c in bad_g[:top]],
            "cells": n, "worse_cells": nw, "uncovered_cells": nu, "unsailable_cells": nb}

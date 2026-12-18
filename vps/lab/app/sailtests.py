"""Sail tests (#501 part 4): steady stretches of our own sailing, scored per sail, and the sail
chart shape changes they argue for.

Expedition's "sail tests" in C4 terms. From a recording:

1. **Steady stretches.** Runs of the record where the wind and the boat held still, under one
   sail configuration the crew tapped, with no tack, gybe or sail change inside, and a settle
   time after each. Fixes go through the Polar tab's own filters (`obspolar.sample`: measured
   instruments only, the TWA floor, the kite gate, the crew's sail names) and a stretch must be
   at least the Polar tab's 60-second evidence gate (`obspolar.MIN_SECONDS`). A long steady leg
   is cut into stretches of at most `MAX_SECONDS`, so one long reach counts as several tests, as
   Expedition's 2-5 minute tests do.
2. **Per-cell evidence.** Each stretch lands in one TWA x TWS cell of the grid Build from polar
   uses (5 deg x 2 kn, shared/sail_chart.BUILD_*) and is scored as its mean speed over the polar
   target at its mean wind. Per cell and sail: stretches, time, mean % of target.
3. **Proposals.** Where two sails both have enough evidence in the same wind and angle band and
   the chart gives the band to the slower one, propose moving the boundary. Where a sail was
   sailed well outside its shape (not even next to it), propose adding the ground. Thin evidence
   proposes nothing. Every proposal carries its evidence and the exact cells it edits.
4. **The edit.** `apply_edit` redraws only the sails a proposal names, on the build grid (cells
   whose centre is inside the shape, plus or minus the proposal's cells, traced and smoothed the
   way Build from polar traces). Other sails are untouched. Saving it as a new version is the
   caller's job (sailchart_learn.py), behind a person's Accept.

Pure: fixes in, dicts out. No network, no files, no boat-specific values.
"""
import math

from shared import sail_chart as SC
from shared import sail_vocab as SV

from . import obspolar

VERSION = 1

# ---- stretch detection (seconds, knots, degrees): generic sailing numbers -----------------------
MIN_SECONDS = obspolar.MIN_SECONDS   # the Polar tab's evidence gate
MAX_SECONDS = 300.0                  # a longer steady leg is cut into tests of at most this
SMOOTH_S = 10.0                      # steadiness is judged on a +-5 s running mean (wave noise)
TWS_SPREAD_KN, TWS_SPREAD_FRAC = 2.0, 0.15    # TWS may wander max(2 kn, 15%) in a stretch
TWA_SPREAD_DEG = 12.0                         # TWA 12 deg
BSP_SPREAD_KN, BSP_SPREAD_FRAC = 0.6, 0.10    # boat speed max(0.6 kn, 10%)
SETTLE_S = 60.0                      # after a tack, gybe or sail change, nothing counts for this long
PRE_TURN_S = 15.0                    # ...nor this long before one (the bear-away, the peel set-up)
GAP_S = 10.0                         # a hole in the record longer than this (or 3 fixes) splits
NEUTRAL_DEG = 12.0                   # |TWA| this close to 0 or 180: no side (head / dead downwind)

# ---- proposals ----------------------------------------------------------------------------------
BAND_CELLS = 4                       # TWA bands of 4 build cells (20 deg) for comparing sails
MIN_STRETCHES = 3                    # each sail needs this many stretches in the band...
MIN_SIDE_S = 180.0                   # ...and this much time, before anything is proposed
DEADBAND_PCT = 2.0                   # a difference under 2% of target is noise
MIN_KN = 0.1                         # ...or under 0.1 kn
GROW = 3                             # a rejected proposal comes back with 3 more stretches
EDIT_MAX_POINTS = 20                 # a redrawn shape keeps up to this many points

A_EDGES = SC._grid(SC.BUILD_TWA)
T_EDGES = SC._grid(SC.BUILD_TWS)
N_A, N_T = len(A_EDGES) - 1, len(T_EDGES) - 1

AMBIGUOUS = "ambiguous"


# ------------------------------------------------------------------------------- sails & cells

def chart_sail(config, chart_names=(), profile=None):
    """The sail a configuration is a test OF: 'A3+SS' -> 'A3', 'J2' -> 'J2', 'A3+J1' -> 'A3' (the
    driving sail: kite over Code 0 over jib; a staysail or a reef token is not the test).

    Every driving sail logged counts, chart or not: two in one slot (two jibs or two kites up, a
    peel the crew didn't finish tapping) -> AMBIGUOUS, even when only one of them is on the chart
    ('J1+J2' with only J1 charted is not J1 evidence). A chart sail the boat gives no family still
    counts as a driving sail. None for no config or no driving sail."""
    if not config:
        return None
    named = set(chart_names or ())
    fam = lambda t: SV.family(t, profile)  # noqa: E731
    toks = list(dict.fromkeys(t for t in str(config).split("+") if t))
    cands = [t for t in toks if fam(t) != "staysail"
             and (fam(t) in SV.DRIVE_ORDER or t in named)]
    if not cands:
        return None
    cands.sort(key=lambda t: SV.drive_rank(t, profile))
    slot = lambda t: ("head" if fam(t) in SV.HEADSAILS else  # noqa: E731
                      "kite" if fam(t) in SV.KITES else fam(t) or t)
    if len(cands) > 1 and slot(cands[0]) == slot(cands[1]):
        return AMBIGUOUS
    return cands[0]


def cell_of(tws, twa):
    """(ti, ai) of the build grid cell holding this wind, or None off the grid."""
    if tws is None or twa is None or tws < T_EDGES[0] or tws > T_EDGES[-1] \
            or twa < A_EDGES[0] or twa > A_EDGES[-1]:
        return None
    ai = min(N_A - 1, int((twa - A_EDGES[0]) // (A_EDGES[1] - A_EDGES[0])))
    ti = min(N_T - 1, int((tws - T_EDGES[0]) // (T_EDGES[1] - T_EDGES[0])))
    return ti, ai


def centre(ti, ai):
    return (A_EDGES[ai] + A_EDGES[ai + 1]) / 2.0, (T_EDGES[ti] + T_EDGES[ti + 1]) / 2.0


def cell_box(ti, ai):
    """[twa_lo, twa_hi, tws_lo, tws_hi] of a cell (what the page highlights)."""
    return [A_EDGES[ai], A_EDGES[ai + 1], T_EDGES[ti], T_EDGES[ti + 1]]


def raster(chart, name):
    """The build cells whose centre is inside sail `name`'s shape."""
    s = next((x for x in (chart or {}).get("sails") or () if x.get("name") == name), None)
    if not s:
        return set()
    poly = s.get("polygon") or []
    return {(ti, ai) for ti in range(N_T) for ai in range(N_A)
            if SC.inside(poly, *centre(ti, ai))}


# ------------------------------------------------------------------------- 1. steady stretches

def _side(twa_raw):
    a = ((float(twa_raw) + 180.0) % 360.0) - 180.0           # signed -180..180
    if abs(a) < NEUTRAL_DEG or abs(a) > 180.0 - NEUTRAL_DEG:
        return 0
    return 1 if a > 0 else -1


def _config_changes(sail_log):
    """Times the crew's configuration changed (the first entry is a change too: the sails before
    it are unknown)."""
    out, prev = [], object()
    for e in sail_log or ():
        ts = e.get("ts") if e.get("ts") is not None else e.get("t")
        if ts is None:
            continue
        cfg = obspolar._crew_config(obspolar.T.config_at([e], ts))
        if cfg != prev:
            out.append(float(ts))
            prev = cfg
    return out


def _excluded(t, zones):
    return any(a <= t <= b for a, b in zones)


def _smooth(ts, xs, half):
    """Centred running mean over +-half seconds (two pointers, O(n))."""
    out, lo, hi, s = [], 0, 0, 0.0
    n = len(xs)
    for i in range(n):
        while hi < n and ts[hi] <= ts[i] + half:
            s += xs[hi]
            hi += 1
        while ts[lo] < ts[i] - half:
            s -= xs[lo]
            lo += 1
        out.append(s / (hi - lo))
    return out


class _MinMax:
    """Sliding-window min and max (monotonic deques over indices)."""

    def __init__(self, xs):
        self.xs, self.lo, self.hi = xs, [], []

    def push(self, j):
        xs = self.xs
        while self.lo and xs[self.lo[-1]] >= xs[j]:
            self.lo.pop()
        self.lo.append(j)
        while self.hi and xs[self.hi[-1]] <= xs[j]:
            self.hi.pop()
        self.hi.append(j)

    def drop_before(self, i):
        while self.lo and self.lo[0] < i:
            self.lo.pop(0)
        while self.hi and self.hi[0] < i:
            self.hi.pop(0)

    def spread(self):
        return self.xs[self.hi[0]] - self.xs[self.lo[0]]

    def clear(self):
        self.lo, self.hi = [], []


def _steady(mm_tws, mm_twa, mm_bsp, tws_mean, bsp_mean):
    return (mm_tws.spread() <= max(TWS_SPREAD_KN, TWS_SPREAD_FRAC * tws_mean)
            and mm_twa.spread() <= TWA_SPREAD_DEG
            and mm_bsp.spread() <= max(BSP_SPREAD_KN, BSP_SPREAD_FRAC * bsp_mean))


def _segment(run, stride):
    """One run of clean fixes (one config, one side, no holes) -> [(i, j)] steady windows of at
    least MIN_SECONDS, at most MAX_SECONDS, not overlapping. Steadiness is judged on the
    smoothed series; the stretch's numbers are the raw means."""
    if not run:
        return []
    ts = [p["t"] for p in run]
    sm = {k: _smooth(ts, [p[k] for p in run], SMOOTH_S / 2.0) for k in ("tws", "twa", "stw")}
    mms = [_MinMax(sm[k]) for k in ("tws", "twa", "stw")]
    out, i = [], 0
    sum_t = sum_b = 0.0

    def secs(a, b):
        return ts[b] - ts[a] + stride

    j = 0
    while j < len(run):
        for m in mms:
            m.push(j)
        sum_t += sm["tws"][j]
        sum_b += sm["stw"][j]
        n = j - i + 1
        if not _steady(*mms, sum_t / n, sum_b / n):
            # the window up to j-1 was steady: keep it if long enough, then start again at j
            if j > i and secs(i, j - 1) >= MIN_SECONDS:
                out.append((i, j - 1))
                i = j
                for m in mms:
                    m.clear()
                    m.push(j)
                sum_t, sum_b = sm["tws"][j], sm["stw"][j]
            else:
                # slide the start forward until steady again
                while i < j:
                    sum_t -= sm["tws"][i]
                    sum_b -= sm["stw"][i]
                    i += 1
                    for m in mms:
                        m.drop_before(i)
                    n = j - i + 1
                    if _steady(*mms, sum_t / n, sum_b / n):
                        break
        elif secs(i, j) >= MAX_SECONDS:
            out.append((i, j))
            i = j + 1
            for m in mms:
                m.clear()
            sum_t = sum_b = 0.0
        j += 1
    if i < len(run) and secs(i, len(run) - 1) >= MIN_SECONDS:
        out.append((i, len(run) - 1))
    return out


def find_stretches(fixes, sail_log=None, manoeuvres=None, recording=None, stride=None):
    """Steady stretches in one recording's fixes -> (stretches, counts).

    `fixes`: the boat log's fixes ({t, tws, twa (0-360 or signed), stw, cog, ...}), already
    trust-gated. `sail_log`: the crew's taps ({t, flying, reef}). `manoeuvres`: [{t_start,
    t_end}] (maneuvers.analyze); None finds them here. Each stretch: {recording, t0, t1, seconds,
    fixes, tws, twa (folded), stw, config}. `counts` says what was left out and why."""
    fixes = sorted((f for f in fixes or () if f.get("t") is not None), key=lambda f: f["t"])
    stride = stride or obspolar._stride_s(fixes)
    if manoeuvres is None:
        manoeuvres = _manoeuvres(fixes, sail_log)
    zones = [(m["t_start"] - PRE_TURN_S, m["t_end"] + SETTLE_S) for m in manoeuvres or ()
             if m.get("t_start") is not None and m.get("t_end") is not None]
    changes = _config_changes(sail_log)
    zones += [(tc - PRE_TURN_S, tc + SETTLE_S) for tc in changes]
    counts = {"fixes": len(fixes), "used": 0, "no_instruments": 0, "not_sailing": 0,
              "no_sails": 0, "settling": 0,
              "manoeuvres": len(zones) - len(changes), "sail_changes": len(changes)}
    gap = max(GAP_S, 3.0 * stride)
    runs, cur, cfg_run, last_t, hold, last_side = [], [], None, None, None, 0
    for f in fixes:
        t = float(f["t"])
        got = obspolar.sample(f, sail_log)
        if got is None or got == obspolar.NOT_SAILING:
            counts["no_instruments" if got is None else "not_sailing"] += 1
            cur = _flush(runs, cur)
            continue
        tws, twa, stw, cfg = got
        side = _side(f["twa"])
        if side and last_side and side != last_side:
            hold = t + SETTLE_S                  # a tack or gybe, caught or not by the turn list
        if side:
            last_side = side
        if (hold is not None and t < hold) or _excluded(t, zones):
            counts["settling"] += 1
            cur = _flush(runs, cur)
            continue
        if not cfg:
            counts["no_sails"] += 1
            cur = _flush(runs, cur)
            continue
        if cur and (cfg != cfg_run or t - last_t > gap):
            cur = _flush(runs, cur)
        cfg_run = cfg
        cur.append({"t": t, "tws": tws, "twa": twa, "stw": stw, "cfg": cfg})
        last_t = t
    _flush(runs, cur)
    out = []
    for run in runs:
        for i, j in _segment(run, stride):
            seg = run[i:j + 1]
            n = len(seg)
            out.append({"recording": recording, "t0": seg[0]["t"], "t1": seg[-1]["t"],
                        "seconds": round(seg[-1]["t"] - seg[0]["t"] + stride, 1), "fixes": n,
                        "tws": round(sum(p["tws"] for p in seg) / n, 2),
                        "twa": round(sum(p["twa"] for p in seg) / n, 1),
                        "stw": round(sum(p["stw"] for p in seg) / n, 2),
                        "config": seg[0]["cfg"]})
            counts["used"] += n
    return out, counts


def _flush(runs, cur):
    if cur:
        runs.append(cur)
    return []


def _manoeuvres(fixes, sail_log):
    from . import maneuvers
    try:
        return maneuvers.analyze(fixes, sail_log).get("maneuvers") or []
    except Exception:        # the side-change check in find_stretches still splits at a turn
        return []


# --------------------------------------------------------------------------- 2. cell evidence

def score(stretches, target_fn, chart_names=(), profile=None):
    """Each stretch with its sail, its build cell and its % of the polar target. `target_fn(tws,
    twa)` -> knots (0/None: no target). Stretches two sails in one slot, or off the grid, keep
    `sail`/`cell` None and are counted by the caller."""
    out = []
    for s in stretches:
        sail = chart_sail(s.get("config"), chart_names, profile)
        tgt = target_fn(s["tws"], s["twa"]) if target_fn else None
        c = cell_of(s["tws"], s["twa"])
        out.append(dict(s, sail=None if sail == AMBIGUOUS else sail, cell=list(c) if c else None,
                        target=round(tgt, 2) if tgt else None,
                        pct=round(100.0 * s["stw"] / tgt, 1) if tgt else None))
    return out


def _wmean(rows, key):
    w = sum(r["seconds"] for r in rows if r.get(key) is not None)
    if not w:
        return None
    return sum(r[key] * r["seconds"] for r in rows if r.get(key) is not None) / w


def cells(scored):
    """Per build cell and sail: [{ti, ai, box, sail, n, seconds, stw, pct}] (time-weighted means)."""
    groups = {}
    for s in scored:
        if not s.get("sail") or not s.get("cell"):
            continue
        groups.setdefault((s["cell"][0], s["cell"][1], s["sail"]), []).append(s)
    out = []
    for (ti, ai, sail), rows in sorted(groups.items()):
        pct, stw = _wmean(rows, "pct"), _wmean(rows, "stw")
        out.append({"ti": ti, "ai": ai, "box": cell_box(ti, ai), "sail": sail, "n": len(rows),
                    "seconds": round(sum(r["seconds"] for r in rows)),
                    "stw": round(stw, 2) if stw is not None else None,
                    "pct": round(pct, 1) if pct is not None else None})
    return out


# ------------------------------------------------------------------------------- 3. proposals

def _band(ai):
    return ai // BAND_CELLS


def _band_range(b):
    return A_EDGES[b * BAND_CELLS], A_EDGES[min(N_A, (b + 1) * BAND_CELLS)]


def _f(x):
    return f"{x:g}"


def _evidence(rows):
    pct, stw = _wmean(rows, "pct"), _wmean(rows, "stw")
    tgt = _wmean(rows, "target")
    return {"n": len(rows), "seconds": round(sum(r["seconds"] for r in rows)),
            "pct": round(pct, 1) if pct is not None else None,
            "stw": round(stw, 2) if stw is not None else None,
            "target": round(tgt, 2) if tgt is not None else None,
            "recordings": sorted({r.get("recording") for r in rows if r.get("recording") is not None})}


def _enough(ev):
    return ev["n"] >= MIN_STRETCHES and ev["seconds"] >= MIN_SIDE_S


def _runs(xs):
    out = []
    for x in sorted(set(xs)):
        if out and x == out[-1][1] + 1:
            out[-1][1] = x
        else:
            out.append([x, x])
    return out


def propose(scored, chart):
    """Shape changes the stretches argue for, against `chart` -> [proposal].

    proposal: {key, kind: "boundary"|"outside", text, evidence, sails, band, tws, cells (boxes to
    highlight), edit: {add: {sail: [[ti, ai]]}, remove: {sail: [[ti, ai]]}}, n}."""
    names = [s["name"] for s in (chart or {}).get("sails") or ()]
    ras = {n: raster(chart, n) for n in names}
    usable = [s for s in scored if s.get("sail") and s.get("cell") and s.get("pct") is not None]
    by_band = {}
    for s in usable:
        by_band.setdefault(_band(s["cell"][1]), {}).setdefault(s["sail"], []).append(s)
    out, claimed = [], set()
    for b in sorted(by_band):
        sails = sorted(by_band[b])
        for x in range(len(sails)):
            for y in range(x + 1, len(sails)):
                p = _boundary(b, sails[x], sails[y], by_band[b], ras)
                if p:
                    out.append(p)
                    claimed |= {(p["sails"][0], tuple(c)) for c in p["edit"]["add"][p["sails"][0]]}
    # a sail sailed outside its shape is only worth adding where it held our usual speed: the
    # time-weighted % of target over every stretch. Slower than that, it was the sail we had up,
    # not the sail that belonged there.
    usual = _wmean(usable, "pct")
    for b in sorted(by_band):
        for sail, rows in sorted(by_band[b].items()):
            out += _outside(b, sail, rows, by_band[b], ras, claimed, usual)
    return out


def _boundary(b, s1, s2, band_rows, ras):
    r1, r2 = band_rows[s1], band_rows[s2]
    shared = sorted({s["cell"][0] for s in r1} & {s["cell"][0] for s in r2})
    if not shared:
        return None
    e1 = _evidence([s for s in r1 if s["cell"][0] in shared])
    e2 = _evidence([s for s in r2 if s["cell"][0] in shared])
    if not (_enough(e1) and _enough(e2)):
        return None
    diff = e2["pct"] - e1["pct"]
    tgt = _wmean([s for s in r1 + r2 if s["cell"][0] in shared], "target") or 0.0
    kn = diff / 100.0 * tgt
    if abs(diff) < DEADBAND_PCT or abs(kn) < MIN_KN:
        return None
    (win, ew), (lose, el) = ((s2, e2), (s1, e1)) if diff > 0 else ((s1, e1), (s2, e2))
    # the whole band (the text names it): a narrower strip would cut the loser's row in two
    a_lo, a_hi = b * BAND_CELLS, min(N_A, (b + 1) * BAND_CELLS) - 1
    region = [(ti, ai) for ti in shared for ai in range(a_lo, a_hi + 1)]
    add = [c for c in region if c not in ras.get(win, set())]
    if not add:
        return None                                   # the chart already gives it to the winner
    remove = [c for c in add if c in ras.get(lose, set())]
    lo, hi = _band_range(b)
    rows_add = sorted({c[0] for c in add})
    t_lo, t_hi = T_EDGES[rows_add[0]], T_EDGES[rows_add[-1] + 1]
    # the crossover the chart has now, in this band: the winner's own rows next to the new ones
    own = sorted({ti for ti, ai in ras.get(win, set()) if a_lo <= ai <= a_hi})
    n = ew["n"] + el["n"]
    ev = (f"{n} stretches, {win} {abs(kn):.1f} kn faster "
          f"(boat speed vs polar {ew['pct']:.0f}% vs {el['pct']:.0f}%).")
    if own and len(_runs(rows_add)) == 1 and own[0] == rows_add[-1] + 1:
        lighter, heavier = lose, win                  # the winner moves down in wind
        text = (f"Move {lighter}/{heavier} from {_f(T_EDGES[own[0]])} to {_f(t_lo)} kn "
                f"at {_f(lo)}–{_f(hi)}°: {ev}")
    elif own and len(_runs(rows_add)) == 1 and own[-1] == rows_add[0] - 1:
        lighter, heavier = win, lose                  # the winner moves up in wind
        text = (f"Move {lighter}/{heavier} from {_f(T_EDGES[own[-1] + 1])} to {_f(t_hi)} kn "
                f"at {_f(lo)}–{_f(hi)}°: {ev}")
    else:
        text = f"Use {win}, not {lose}, at {_f(t_lo)}–{_f(t_hi)} kn, {_f(lo)}–{_f(hi)}°: {ev}"
    return {"key": f"boundary:{win}>{lose}:{_f(lo)}-{_f(hi)}:{_f(t_lo)}-{_f(t_hi)}",
            "kind": "boundary", "text": text, "sails": [win, lose], "band": [lo, hi],
            "tws": [t_lo, t_hi], "n": n,
            "evidence": {win: ew, lose: el, "kn": round(kn if diff > 0 else -kn, 2),
                         "pct": round(abs(diff), 1)},
            "cells": [cell_box(*c) for c in sorted(set(region))],
            "edit": {"add": {win: [list(c) for c in sorted(add)]},
                     "remove": {lose: [list(c) for c in sorted(remove)]} if remove else {}}}


def _near(cell, ras):
    ti, ai = cell
    return any((ti + dt, ai + da) in ras for dt in (-1, 0, 1) for da in (-1, 0, 1))


def _outside(b, sail, rows, band_rows, ras, claimed, usual=None):
    mine = ras.get(sail, set())
    # every stretch outside the shape counts, grouped in runs of wind rows; a group is "well
    # outside" when it reaches at least one cell not even next to the shape
    outside = [s for s in rows if tuple(s["cell"]) not in mine
               and (sail, tuple(s["cell"])) not in claimed]
    out = []
    for r0, r1 in _runs([s["cell"][0] for s in outside]):
        grp = [s for s in outside if r0 <= s["cell"][0] <= r1]
        if all(_near(tuple(s["cell"]), mine) for s in grp):
            continue
        ev = _evidence(grp)
        if not _enough(ev) or (usual is not None and ev["pct"] < usual - DEADBAND_PCT):
            continue
        cols = [s["cell"][1] for s in grp]
        region = [(ti, ai) for ti in range(r0, r1 + 1) for ai in range(min(cols), max(cols) + 1)]
        # the chart's own sail there was sailed and was clearly faster: our sail was just slow
        others = [s for o, rs in band_rows.items() if o != sail for s in rs
                  if r0 <= s["cell"][0] <= r1 and tuple(s["cell"]) in region
                  and tuple(s["cell"]) in ras.get(o, set())]
        eo = _evidence(others) if others else None
        if eo and _enough(eo) and eo["pct"] - ev["pct"] >= DEADBAND_PCT:
            continue
        lo, hi = _band_range(b)
        t_lo, t_hi = T_EDGES[r0], T_EDGES[r1 + 1]
        text = (f"Add {sail} at {_f(t_lo)}–{_f(t_hi)} kn, {_f(lo)}–{_f(hi)}°: sailed there, "
                f"outside its shape, {ev['n']} stretches, boat speed vs polar {ev['pct']:.0f}%.")
        out.append({"key": f"outside:{sail}:{_f(lo)}-{_f(hi)}:{_f(t_lo)}-{_f(t_hi)}",
                    "kind": "outside", "text": text, "sails": [sail], "band": [lo, hi],
                    "tws": [t_lo, t_hi], "n": ev["n"], "evidence": {sail: ev},
                    "cells": [cell_box(*c) for c in region],
                    "edit": {"add": {sail: [list(c) for c in region if c not in mine]},
                             "remove": {}}})
    return out


def suppressed(proposal, rejected):
    """Is `proposal` one a person rejected, with no more than GROW-1 new stretches since?
    `rejected`: [{key, n}] of rejected proposals."""
    return any(r.get("key") == proposal["key"] and proposal["n"] < int(r.get("n") or 0) + GROW
               for r in rejected or ())


# ------------------------------------------------------------------------------------ 4. edit

def apply_edit(chart, edit, sail_names=()):
    """The chart's sails with a proposal's edit made -> (sails, problem|None, change).

    Only the sails the edit names are redrawn: the build cells whose centre is inside the shape,
    plus the edit's cells, minus its removals, traced and smoothed like Build from polar. Every
    other sail keeps its exact points. A sail the chart lacks gets a new shape.

    `change` is the WHOLE difference, per redrawn sail, so the page can show it before Accept:
    {sail: {added: [[ti, ai]], lost: [[ti, ai]], polygon}}. `lost` includes cells the redraw
    drops that nobody asked to remove (hand-drawn detail snapped to the grid). Nothing is added
    beyond the edit: a redraw that would add other ground, miss the edit's own cells or empty a
    sail comes back as a problem in plain words, with no sails."""
    sails = [dict(s) for s in (chart or {}).get("sails") or ()]
    add = (edit or {}).get("add") or {}
    rem = (edit or {}).get("remove") or {}
    change = {}
    for name in dict.fromkeys(list(add) + list(rem)):
        before = raster(chart, name)
        want_add = {tuple(c) for c in add.get(name) or ()}
        cells = (before | want_add) - {tuple(c) for c in rem.get(name) or ()}
        if not cells:
            return None, f"That would leave {name} with no shape. Edit it by hand.", None
        poly = SC._trace({c: name for c in cells}, name, A_EDGES, T_EDGES)
        poly = [[round(a, 1), round(t, 1)] for a, t in SC.simplify(poly, EDIT_MAX_POINTS)] \
            if poly else None
        if not poly or len(poly) < SC.MIN_POINTS:
            return None, f"Couldn't redraw {name}. Edit it by hand.", None
        after = {(ti, ai) for ti in range(N_T) for ai in range(N_A)
                 if SC.inside(poly, *centre(ti, ai))}
        if want_add - after:
            return None, (f"Can't add this to {name} as one shape: it isn't joined to the shape "
                          f"now. Draw it by hand."), None
        if (after - before) - want_add:
            return None, (f"Redrawing {name} would also add ground nobody proposed. "
                          f"Draw it by hand."), None
        change[name] = {"added": sorted([list(c) for c in after - before]),
                        "lost": sorted([list(c) for c in before - after]), "polygon": poly}
        old = next((s for s in sails if s["name"] == name), None)
        if old:
            old["polygon"] = poly
        else:
            own = list(sail_names or ())
            idx = own.index(name) if name in own else len(sails)
            sails.append({"name": name, "color": SC.PALETTE[idx % len(SC.PALETTE)], "polygon": poly})
    return sails, None, change


def preview(chart, proposal, sail_names=()):
    """What Accept would do, for the page: {problem, change: {sail: {added, lost, polygon,
    added_boxes, lost_boxes}}}. With a problem there is no change and no Accept."""
    _sails, problem, change = apply_edit(chart, proposal.get("edit"), sail_names)
    if problem:
        return {"problem": problem, "change": None}
    for c in change.values():
        c["added_boxes"] = [cell_box(*x) for x in c["added"]]
        c["lost_boxes"] = [cell_box(*x) for x in c["lost"]]
    return {"problem": None, "change": change}

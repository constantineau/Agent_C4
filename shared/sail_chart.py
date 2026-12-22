"""A boat's sail crossover chart (#501): one see-through shape per sail on a TWA x TWS grid.

Each sail is a free-drawn polygon of [twa, tws] points (TWA 0-180 deg, folded port/starboard;
TWS in knots). Where shapes overlap, either sail is fine. The chart is drawn and locked in the
Lab; once locked for a race it is frozen into the playbook and carried aboard with the Deploy push.

Stored on the boat profile as `sail_chart`:

    {version: int, sails: [{name, color, polygon: [[twa, tws], ...]}],
     from?: "polar" | "edit" | "import", updated_at?: epoch s,
     locked?: {race_id, race_name, at}}          # only on a locked copy (race lock, playbook, boat)

Names come from the boat's sail list (`sail_inventory`, shared/sail_vocab.py). Bounded: at most
MAX_SAILS shapes of MIN_POINTS..MAX_POINTS points each.

One module for every reader (the Lab now; the iPad, the agent and the router later):
  * `errors` / `clean`     the shape and its bounds
  * `inside` / `sails_at`  which sails the chart allows at a TWS/TWA
  * `ranges` / `overlaps`  what the Lab's side panel says about one sail
  * `build_from_polar`     the fastest sail per cell from the boat's sail polars, traced into one
                           smoothed shape per sail (a starting point to edit)
  * `targets`              the polar's upwind / downwind target TWA per TWS (an overlay)
  * `to_crossovers`        the older per-TWS crossover table (shared/boat_polar.crossovers_ok)
                           derived from the shapes, so readers of that table work on a chart
  * `polar_with_chart`     a polar block whose crossover table is the chart's (re-versioned)
  * `jib_bands` / `code0_band`  the older jib change-downs and Code 0 band read off the shapes
                           (#544: read-only, the chart is where they are set)

Pure stdlib, no boat-specific values.
"""
from __future__ import annotations

import math
import re

MAX_SAILS = 16
MIN_POINTS = 3
MAX_POINTS = 40
TWA_MAX = 180.0
TWS_MAX = 60.0
FROM = ("polar", "edit", "import")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.+-]{0,23}$")
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
# a palette for new shapes, in sail-list order (any boat); the Lab lets the crew pick another
PALETTE = ("#4f6bed", "#3fbf5f", "#36b9d6", "#b36ad9", "#f2c230", "#e04a5a", "#f08a3c",
           "#3346a8", "#8c6d3f", "#2a9d8f", "#d1495b", "#6c757d", "#ef8354", "#5e548e",
           "#9c6644", "#00a6a6")
# the grid `build_from_polar` and `overlaps` sample (deg, kn)
BUILD_TWA = (30.0, 180.0, 5.0)
BUILD_TWS = (0.0, 40.0, 2.0)
BUILD_MAX_POINTS = 12
# TWS rows of the derived crossover table when the caller gives none
DEFAULT_BUCKETS = (4, 6, 8, 10, 12, 14, 16, 20, 24, 30)


def _n(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


# --------------------------------------------------------------------------------- validation

def errors(chart, sail_names=None) -> list:
    """Shape and bound errors in a `sail_chart` (None is fine: no chart). `sail_names`: the boat's
    sail list; when given (non-empty), every shape must name one of them."""
    if chart is None:
        return []
    if not isinstance(chart, dict):
        return ["bad sail_chart"]
    errs = []
    v = chart.get("version")
    if not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 1_000_000):
        errs.append("sail_chart version must be a whole number from 1")
    if chart.get("from") is not None and chart.get("from") not in FROM:
        errs.append("bad sail_chart from")
    if chart.get("updated_at") is not None and not _n(chart.get("updated_at")):
        errs.append("bad sail_chart updated_at")
    lk = chart.get("locked")
    if lk is not None and not (isinstance(lk, dict) and isinstance(lk.get("race_id"), str)
                               and len(lk["race_id"]) <= 120
                               and (lk.get("race_name") is None
                                    or (isinstance(lk["race_name"], str)
                                        and len(lk["race_name"]) <= 200))
                               and (lk.get("at") is None or _n(lk["at"]))
                               and (lk.get("boat_id") is None
                                    or (isinstance(lk["boat_id"], str)
                                        and len(lk["boat_id"]) <= 60))):
        errs.append("bad sail_chart locked")
    sails = chart.get("sails")
    if not isinstance(sails, list):
        return errs + ["sail_chart sails must be a list"]
    if len(sails) > MAX_SAILS:
        errs.append(f"sail_chart has more than {MAX_SAILS} sails")
    allowed = {str(s).strip().upper() for s in (sail_names or ()) if isinstance(s, str)}
    seen = set()
    for i, s in enumerate(sails[:MAX_SAILS + 1]):
        if not isinstance(s, dict):
            errs.append(f"sail_chart sail {i + 1} is not an object")
            continue
        name = s.get("name")
        if not (isinstance(name, str) and _NAME_RE.match(name)):
            errs.append(f"sail_chart sail {i + 1} has a bad name")
            continue
        if name.upper() in seen:
            errs.append(f"sail_chart has {name} twice")
        seen.add(name.upper())
        if allowed and name.upper() not in allowed:
            errs.append(f"{name} is not in the boat's sail list")
        if s.get("color") is not None and not (isinstance(s["color"], str)
                                               and _COLOR_RE.match(s["color"])):
            errs.append(f"{name}: bad colour")
        poly = s.get("polygon")
        if not isinstance(poly, list) or not MIN_POINTS <= len(poly) <= MAX_POINTS:
            errs.append(f"{name}: shape needs {MIN_POINTS} to {MAX_POINTS} points")
            continue
        for p in poly:
            if not (isinstance(p, (list, tuple)) and len(p) == 2 and _n(p[0]) and _n(p[1])
                    and 0 <= p[0] <= TWA_MAX and 0 <= p[1] <= TWS_MAX):
                errs.append(f"{name}: points must be TWA 0-180 and wind 0-{TWS_MAX:g} kn")
                break
        else:
            if _area(poly) < 1e-6:
                errs.append(f"{name}: shape has no area")
    return errs


def clean(chart):
    """A copy with numbers rounded to 0.1 and only the known keys kept (call after `errors`)."""
    if not isinstance(chart, dict):
        return None
    out = {"version": int(chart["version"]),
           "sails": [{"name": s["name"], "color": s.get("color") or PALETTE[i % len(PALETTE)],
                      "polygon": [[round(float(a), 1), round(float(t), 1)]
                                  for a, t in s["polygon"]]}
                     for i, s in enumerate(chart.get("sails") or [])]}
    for k in ("from", "updated_at", "locked"):
        if chart.get(k) is not None:
            out[k] = chart[k]
    return out


def same_shapes(a, b) -> bool:
    """True when two charts draw the same sails (names, colours, points); versions aside."""
    key = lambda c: [(s.get("name"), s.get("color"), [list(map(float, p)) for p in s.get("polygon")])  # noqa: E731
                     for s in ((c or {}).get("sails") or [])]
    return key(a) == key(b)


# ----------------------------------------------------------------------------------- geometry

def _area(poly):
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def fold(twa):
    """Any TWA (signed, 0-360) -> 0-180 (the chart is port/starboard symmetric)."""
    a = abs(((float(twa) + 180.0) % 360.0) - 180.0)
    return a


def _on_edge(poly, x, y, eps=1e-9):
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
        cross = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)
        if abs(cross) <= eps * max(1.0, abs(x2 - x1) + abs(y2 - y1)) \
                and min(x1, x2) - eps <= x <= max(x1, x2) + eps \
                and min(y1, y2) - eps <= y <= max(y1, y2) + eps:
            return True
    return False


def inside(poly, twa, tws, edges=True) -> bool:
    """Is (twa, tws) inside the polygon [[twa, tws], ...]? A point on an edge counts as inside
    (`edges=False`: as outside, so two shapes that only touch don't overlap)."""
    if not poly or len(poly) < 3:
        return False
    x, y = float(twa), float(tws)
    if _on_edge(poly, x, y):
        return edges
    c = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            c = not c
        j = i
    return c


def tws_cover(poly, twa) -> list:
    """The wind ranges the polygon [[twa, tws], ...] covers at this TWA (not folded), exact: the
    TWS where its edges meet the TWA line, joined where the shape lies between them. Sorted
    [(lo, hi)]; a shape that only touches the line gives (t, t); [] = none (#590)."""
    if not poly or len(poly) < 3:
        return []
    x = float(twa)
    ys = set()
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
        x1, y1, x2, y2 = float(x1), float(y1), float(x2), float(y2)
        if x == x1:
            ys.add(y1)                    # a corner on the line (an edge along it: both ends)
        elif x == x2:
            ys.add(y2)
        elif min(x1, x2) < x < max(x1, x2):
            ys.add(y1 + (y2 - y1) * (x - x1) / (x2 - x1))
    ys = sorted(ys)
    out = []
    for i, y in enumerate(ys):            # every one is on an edge, so covered
        if out and inside(poly, x, (ys[i - 1] + y) / 2.0):
            out[-1] = (out[-1][0], y)
        else:
            out.append((y, y))
    return out


def sails_at(chart, tws, twa) -> list:
    """The sails the chart allows at this wind, in chart order ([] = none, or no chart). TWA is
    folded to 0-180."""
    if tws is None or twa is None:
        return []
    a = fold(twa)
    return [s["name"] for s in ((chart or {}).get("sails") or [])
            if inside(s.get("polygon") or [], a, float(tws))]


def ranges(sail) -> dict:
    """{tws_min, tws_max, twa_min, twa_max} of one sail's shape (its bounding box)."""
    pts = (sail or {}).get("polygon") or []
    if not pts:
        return {}
    return {"tws_min": min(p[1] for p in pts), "tws_max": max(p[1] for p in pts),
            "twa_min": min(p[0] for p in pts), "twa_max": max(p[0] for p in pts)}


def _grid(rng):
    lo, hi, step = rng
    n = int(round((hi - lo) / step))
    return [lo + i * step for i in range(n + 1)]


def overlaps(chart, name, twa_step=2.0, tws_step=0.5) -> list:
    """The other sails whose shapes share some ground with `name`'s (sampled; shapes that only
    touch along an edge don't overlap), in chart order."""
    sails = (chart or {}).get("sails") or []
    me = next((s for s in sails if s.get("name") == name), None)
    if not me:
        return []
    r = ranges(me)
    out = []
    for o in sails:
        if o is me:
            continue
        ro = ranges(o)
        lo_a, hi_a = max(r["twa_min"], ro["twa_min"]), min(r["twa_max"], ro["twa_max"])
        lo_t, hi_t = max(r["tws_min"], ro["tws_min"]), min(r["tws_max"], ro["tws_max"])
        if lo_a > hi_a or lo_t > hi_t:
            continue
        hit = False
        a = lo_a
        while a <= hi_a + 1e-9 and not hit:
            t = lo_t
            while t <= hi_t + 1e-9:
                if inside(me["polygon"], a, t, False) and inside(o["polygon"], a, t, False):
                    hit = True
                    break
                t += tws_step
            a += twa_step
        if hit:
            out.append(o["name"])
    return out


# ------------------------------------------------------------------------- the crossover table

def to_crossovers(chart, tws_buckets=None, twa_step=1.0):
    """The per-TWS crossover table (shared/boat_polar.crossovers_ok shape) drawn from the shapes,
    so every reader of that table works unchanged on a chart:

        {tws_buckets, crossovers: {"<tws>": [{sail, short, label, twa_min, twa_max}]},
         overlaps: {"<tws>": [{sails, twa_min, twa_max}]}, source: "sail chart vN"}

    Per TWS row the TWA axis is sampled every `twa_step`. A zone is a run of one sail; where two
    or more shapes overlap the band is listed under overlaps and its zone boundary falls in the
    middle of the overlap (the sail leaving owns the first half). A gap between two sails is split
    the same way, so a row's zones are contiguous from the first covered TWA to the last."""
    buckets = sorted({float(b) for b in (tws_buckets or DEFAULT_BUCKETS) if _n(b)})
    xo, ol = {}, {}
    sails = (chart or {}).get("sails") or []
    order = [s["name"] for s in sails]
    n = int(round(TWA_MAX / twa_step))
    for tws in buckets:
        key = "%g" % tws
        samples = []
        for i in range(n + 1):
            a = round(i * twa_step, 6)
            # inside proper first: two shapes that only touch at this TWS/TWA are no overlap;
            # a point only on edges still belongs to the shape(s) it lies on
            here = [s["name"] for s in sails if inside(s["polygon"], a, tws, False)] \
                or [s["name"] for s in sails if inside(s["polygon"], a, tws)][:1]
            samples.append((a, here))
        # overlap bands: runs of the same set of 2+ sails
        bands, cur = [], None
        for a, here in samples:
            if len(here) >= 2:
                if cur and cur["sails"] == here and abs(cur["twa_max"] + twa_step - a) < 1e-6:
                    cur["twa_max"] = a
                else:
                    cur = {"sails": list(here), "twa_min": a, "twa_max": a}
                    bands.append(cur)
            else:
                cur = None
        # a single sample is two shapes touching along an edge, not an overlap
        bands = [b for b in bands if b["twa_max"] > b["twa_min"]]
        if bands:
            ol[key] = bands
        # one owner per sample: the only sail there; in an overlap or a gap, decided below
        owner = [here[0] if len(here) == 1 else None for _a, here in samples]
        covered = [bool(here) for _a, here in samples]
        firsts = [i for i, c in enumerate(covered) if c]
        if not firsts:
            xo[key] = []
            continue
        lo_i, hi_i = firsts[0], firsts[-1]
        i = lo_i
        while i <= hi_i:
            if owner[i] is not None:
                i += 1
                continue
            j = i
            while j <= hi_i and owner[j] is None:
                j += 1
            prev = owner[i - 1] if i - 1 >= lo_i else None
            nxt = owner[j] if j <= hi_i else None
            here = samples[i][1]
            if prev is None and nxt is None:
                # a stretch with no single-sail neighbour: the first sail (chart order) there
                fill = here[0] if here else None
                for k in range(i, j):
                    owner[k] = fill or (samples[k][1][0] if samples[k][1] else None)
            else:
                mid = i + (j - i) // 2
                for k in range(i, j):
                    owner[k] = (prev if k < mid else nxt) or prev or nxt
            i = j
        zones = []
        for k in range(lo_i, hi_i + 1):
            s = owner[k]
            if s is None:
                continue
            a = samples[k][0]
            if zones and zones[-1]["sail"] == s:
                zones[-1]["twa_max"] = a
            else:
                if zones:          # the boundary halfway between the last sample and this one
                    edge = round((zones[-1]["twa_max"] + a) / 2.0, 1)
                    zones[-1]["twa_max"] = edge
                    zones.append({"sail": s, "short": s, "label": s, "twa_min": edge,
                                  "twa_max": a})
                else:
                    zones.append({"sail": s, "short": s, "label": s, "twa_min": a, "twa_max": a})
        xo[key] = [dict(z, twa_min=float(z["twa_min"]), twa_max=float(z["twa_max"]))
                   for z in zones]
    return {"source": f"sail chart v{(chart or {}).get('version')}", "inventory": order,
            "sail_names": {s: s for s in order},
            "tws_buckets": [int(b) if b == int(b) else b for b in buckets],
            "crossovers": xo, "overlaps": ol}


# --------------------------------------------- the older jib bands and Code 0 band (#544)

def _r1(x):
    return round(float(x), 1)


def jib_bands(chart, src=None) -> list:
    """The chart's headsails as the older jib change-down list [{sail, tws_min, tws_max}] (the
    shape boat_profile `jib_crossovers` and the boat's fit check read), one per headsail shape,
    lightest first (then chart order). Each band is the shape's TWS range; two jibs' shapes may
    overlap, as they do on the chart. A shape from 0 kn has no lower limit (tws_min None).
    `src` names the sails' families (the boat profile, shared/sail_vocab). [] = no chart or no
    headsail on it. Read-only: the chart is where these are set (#544)."""
    from shared import sail_vocab as SV
    out = []
    for i, s in enumerate((chart or {}).get("sails") or []):
        if not isinstance(s, dict) or SV.family(s.get("name"), src) not in SV.HEADSAILS:
            continue
        r = ranges(s)
        if not r:
            continue
        lo = _r1(r["tws_min"])
        out.append((lo, i, {"sail": s["name"], "tws_min": lo if lo > 0 else None,
                            "tws_max": _r1(r["tws_max"])}))
    return [b for _lo, _i, b in sorted(out, key=lambda x: (x[0], x[1]))]


def code0_band(chart, src=None) -> dict:
    """The chart's Code 0 as the older band {enabled, tws_max, twa_min, twa_max} (the shape
    boat_profile `code0` reads), plus the shape itself as `polygon` [[twa, tws]]: the first Code 0
    shape in chart order. The box is only its bounding ranges (what older readers and the Boat
    Agent's words use); the fit check judges the polygon (`code0_fit`). {} = no chart or no Code 0
    on it. Read-only (#544)."""
    from shared import sail_vocab as SV
    for s in (chart or {}).get("sails") or []:
        if isinstance(s, dict) and SV.family(s.get("name"), src) == "code0":
            r = ranges(s)
            if r:
                return {"enabled": True, "tws_max": _r1(r["tws_max"]),
                        "twa_min": _r1(r["twa_min"]), "twa_max": _r1(r["twa_max"]),
                        "polygon": [[float(p[0]), float(p[1])] for p in s["polygon"]]}
    return {}


def code0_fit(band, tws, twa):
    """How a flown Code 0 fits the wind, judged on the band's shape (`polygon`, from
    `code0_band`), not its bounding box: "in_range" inside the shape; else at this TWA the shape
    lies only below this wind ("overpowered"), only above it ("underpowered"), or not at all
    ("wrong_angle"). None when the band has no usable polygon (an older profile: the caller judges
    the box) or there is no wind."""
    poly = (band or {}).get("polygon")
    if not isinstance(poly, list) or len(poly) < MIN_POINTS or tws is None or twa is None:
        return None
    try:
        poly = [[float(p[0]), float(p[1])] for p in poly]
    except (TypeError, ValueError, IndexError):
        return None
    a, t = fold(twa), max(0.0, float(tws))
    if inside(poly, a, t):
        return "in_range"
    # the shape's exact wind ranges at this TWA (#590: a 0.5 kn scan missed a thin part)
    cover = tws_cover(poly, a)
    below = any(lo < t for lo, _hi in cover)
    above = any(hi > t for _lo, hi in cover)
    if below and not above:
        return "overpowered"
    if above and not below:
        return "underpowered"
    if below and above:       # a notch in the shape at this wind: out of range, either way
        return "overpowered"
    return "wrong_angle"


def polar_with_chart(block, chart):
    """A copy of polar `block` whose crossover table is the one `chart` draws (same TWS rows as
    the polar's own table, when it has one), re-versioned so a carried copy still checks. The
    block unchanged when there is no chart."""
    if not block or not chart or not (chart.get("sails")):
        return block
    from shared import boat_polar as BP
    own = (block.get("crossovers") or {}).get("tws_buckets")
    out = {k: v for k, v in block.items() if k != "version"}
    out["crossovers"] = to_crossovers(chart, own or None)
    out["sail_chart_version"] = chart.get("version")
    out["version"] = BP._version(out)
    return out


# --------------------------------------------------------------------------- build from polar

def _interp_row(row, twa):
    """Linear speed at `twa` along one TWS row [(twa, stw)] (sorted); None outside its span."""
    if not row or twa < row[0][0] - 1e-9 or twa > row[-1][0] + 1e-9:
        return None
    for (a1, v1), (a2, v2) in zip(row, row[1:]):
        if a1 <= twa <= a2:
            return v1 if a2 == a1 else v1 + (v2 - v1) * (twa - a1) / (a2 - a1)
    return row[-1][1] if abs(twa - row[-1][0]) < 1e-9 else row[0][1]


def _curve(points):
    """[(tws, twa, stw)] -> [(tws, [(twa, stw)])] sorted."""
    rows = {}
    for t, a, v in points:
        rows.setdefault(float(t), []).append((float(a), float(v)))
    return [(t, sorted(r)) for t, r in sorted(rows.items())]


def speed(curve, tws, twa):
    """A sail's speed at (tws, twa) from its curve: linear in TWA along its two nearest TWS rows,
    then linear in TWS; TWS beyond its rows is held at the end row. None outside its TWA span."""
    if not curve:
        return None
    if tws <= curve[0][0]:
        return _interp_row(curve[0][1], twa)
    if tws >= curve[-1][0]:
        return _interp_row(curve[-1][1], twa)
    for (t1, r1), (t2, r2) in zip(curve, curve[1:]):
        if t1 <= tws <= t2:
            v1, v2 = _interp_row(r1, twa), _interp_row(r2, twa)
            if v1 is None or v2 is None:
                return v1 if v2 is None else v2
            return v1 + (v2 - v1) * (tws - t1) / (t2 - t1)
    return None


def _jib_for(tws, jib_crossovers):
    for j in jib_crossovers or ():
        lo, hi = j.get("tws_min"), j.get("tws_max")
        if (lo is None or tws >= float(lo)) and (hi is None or tws < float(hi)):
            return j.get("sail")
    return None


def best_grid(sail_polars, jib_crossovers=None, code0=None, code0_name="C0", headsails=(),
              twa=BUILD_TWA, tws=BUILD_TWS):
    """{(i_tws, i_twa): sail} — the fastest sail at each cell centre of the build grid.

    Cells past every sail's TWA span in a row take the sail of the nearest covered cell (the
    beat sail below the beat angle, the run sail past the run). The boat's own jib change-downs
    (`jib_crossovers`, by TWS) rename a rated headsail's cells, and its Code 0 band (`code0`:
    {enabled, tws_max, twa_min, twa_max}) takes the cells it covers, as the sail plan calls them."""
    curves = {s: _curve(pts) for s, pts in (sail_polars or {}).items() if pts}
    a_edges, t_edges = _grid(twa), _grid(tws)
    grid = {}
    c0 = code0 if isinstance(code0, dict) and code0.get("enabled", True) is not False \
        and all(_n(code0.get(k)) for k in ("tws_max", "twa_min", "twa_max")) else None
    for ti in range(len(t_edges) - 1):
        tc = (t_edges[ti] + t_edges[ti + 1]) / 2.0
        row = []
        for ai in range(len(a_edges) - 1):
            ac = (a_edges[ai] + a_edges[ai + 1]) / 2.0
            best, bv = None, -1.0
            for s, cv in curves.items():
                v = speed(cv, tc, ac)
                if v is not None and v > bv:
                    best, bv = s, v
            row.append(best)
        have = [i for i, s in enumerate(row) if s]
        if not have:
            continue
        for i in range(len(row)):
            if row[i] is None:
                row[i] = row[min(have, key=lambda k: (abs(k - i), k))]
        for ai, s in enumerate(row):
            ac = (a_edges[ai] + a_edges[ai + 1]) / 2.0
            if jib_crossovers and s in headsails:
                s = _jib_for(tc, jib_crossovers) or s
            if c0 and tc <= float(c0["tws_max"]) and float(c0["twa_min"]) <= ac <= float(c0["twa_max"]):
                s = code0_name
            grid[(ti, ai)] = s
    return grid


def _runs(cells):
    """Sorted ints -> [(start, end)] of consecutive runs."""
    out = []
    for c in sorted(cells):
        if out and c == out[-1][1] + 1:
            out[-1][1] = c
        else:
            out.append([c, c])
    return [tuple(r) for r in out]


def _trace(grid, sail, a_edges, t_edges):
    """One sail's cells -> a staircase polygon [[twa, tws]] around its largest block of rows (each
    row's longest run of cells), or None. Cell (ti, ai) spans a_edges[ai..ai+1] x
    t_edges[ti..ti+1]."""
    rows = {}
    for (ti, ai), s in grid.items():
        if s == sail:
            rows.setdefault(ti, []).append(ai)
    if not rows:
        return None
    span = {ti: max(_runs(c), key=lambda r: (r[1] - r[0], -r[0])) for ti, c in rows.items()}
    blocks = _runs(span.keys())

    def weight(b):
        return sum(span[t][1] - span[t][0] + 1 for t in range(b[0], b[1] + 1))
    b0, b1 = max(blocks, key=weight)
    left, right = [], []
    for ti in range(b0, b1 + 1):
        lo, hi = span[ti]
        t_lo, t_hi = t_edges[ti], t_edges[ti + 1]
        left += [[a_edges[lo], t_lo], [a_edges[lo], t_hi]]
        right += [[a_edges[hi + 1], t_lo], [a_edges[hi + 1], t_hi]]
    return left + right[::-1]


def _dp(pts, eps, scale):
    """Douglas-Peucker on an open polyline, in scaled units."""
    if len(pts) < 3:
        return list(pts)
    (x1, y1), (x2, y2) = [(p[0] / scale[0], p[1] / scale[1]) for p in (pts[0], pts[-1])]
    dx, dy = x2 - x1, y2 - y1
    norm = math.hypot(dx, dy)
    best, idx = -1.0, 0
    for i in range(1, len(pts) - 1):
        x, y = pts[i][0] / scale[0], pts[i][1] / scale[1]
        d = math.hypot(x - x1, y - y1) if norm == 0 else abs(dy * x - dx * y + x2 * y1 - y2 * x1) / norm
        if d > best:
            best, idx = d, i
    if best <= eps:
        return [pts[0], pts[-1]]
    return _dp(pts[:idx + 1], eps, scale)[:-1] + _dp(pts[idx:], eps, scale)


def simplify(poly, max_points=BUILD_MAX_POINTS, scale=(150.0, 40.0)):
    """A closed polygon with fewer points (Douglas-Peucker, tolerance raised until it has at most
    `max_points`), duplicate and in-line points dropped. Never fewer than 3 points."""
    pts = []
    for p in poly:
        if not pts or p != pts[-1]:
            pts.append(list(p))
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) <= 3:
        return pts
    # split the ring at its first point and the point farthest from it
    far = max(range(len(pts)), key=lambda i: math.hypot((pts[i][0] - pts[0][0]) / scale[0],
                                                       (pts[i][1] - pts[0][1]) / scale[1]))
    eps = 0.004
    while True:
        a = _dp(pts[:far + 1], eps, scale)
        b = _dp(pts[far:] + [pts[0]], eps, scale)
        out = a[:-1] + b[:-1]
        if len(out) <= max_points or eps > 1.0:
            break
        eps *= 1.4
    if len(out) < 3 or _area(out) < 1e-6:
        return pts[:3] if _area(pts[:3]) > 1e-6 else pts[:max_points]
    return out


def build_from_polar(block, profile=None, now=None):
    """A new chart from the boat's sail polars (`block["sail_polars"]`): the fastest sail per
    TWA x TWS cell, traced into one smoothed shape per sail. Names: the polar's sail matched to
    the boat's sail list where it can be; the boat's jib change-downs and Code 0 band split the
    cells the way its sail plan calls them. → (chart without a version, note|None)."""
    from shared import sail_vocab as SV
    prof = profile if isinstance(profile, dict) else {}
    sp = (block or {}).get("sail_polars") or {}
    if not sp:
        return None, "No sail polars for this boat. Draw the shapes by hand."
    own = SV.names(prof)
    named = {}
    for s, pts in sp.items():
        n = SV.match(s, prof) if own else None
        named.setdefault(n or str(s).upper(), []).extend(pts)
    heads = tuple(s for s in named if SV.family(s, prof) in SV.HEADSAILS)
    c0_names = SV.of_family("code0", prof) if own else []
    grid = best_grid(named, jib_crossovers=prof.get("jib_crossovers") or None,
                     code0=prof.get("code0"), code0_name=(c0_names[0] if c0_names else "C0"),
                     headsails=heads)
    sails = shapes_from_grid(grid, _grid(BUILD_TWA), _grid(BUILD_TWS), own)
    if not sails:
        return None, "The sail polars gave no shapes."
    chart = {"sails": sails, "from": "polar"}
    if now is not None:
        chart["updated_at"] = int(now)
    return chart, None


def shapes_from_grid(grid, a_edges, t_edges, own=()):
    """{(ti, ai): sail} cells -> [{name, color, polygon}]: one traced, smoothed shape per sail, in
    the boat's sail-list order (`own`), then first seen. Shared by Build from polar and the
    Expedition table import."""
    present = []
    for key in sorted(grid):
        s = grid[key]
        if s and s not in present:
            present.append(s)
    own = list(own or ())
    order = [s for s in own if s in present] + [s for s in present if s not in own]
    sails = []
    for i, s in enumerate(order[:MAX_SAILS]):
        poly = _trace(grid, s, a_edges, t_edges)
        if not poly:
            continue
        poly = [[round(a, 1), round(t, 1)] for a, t in simplify(poly)]
        if len(poly) < MIN_POINTS or _area(poly) < 1e-6:
            continue
        idx = own.index(s) if s in own else len(own) + i
        sails.append({"name": s, "color": PALETTE[idx % len(PALETTE)], "polygon": poly})
    return sails


# ------------------------------------------------------------- Expedition basic sail chart table
# Expedition's basic sail chart file: a plain text table, TWA across (the header row), TWS down
# (the first cell of each row), a sail name (or blank) in each cell, tab separated. Excel edits it.

TABLE_TWA = (30.0, 180.0, 5.0)
TABLE_TWS = (0.0, 40.0, 2.0)
MAX_TABLE_CELLS = 20000


def _num_tok(t):
    try:
        v = float(str(t).strip().rstrip("°").replace(",", "."))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _split(line):
    """Cells of one line: tab separated; else comma or semicolon (a CSV from Excel); else runs of
    spaces (blank cells can't be told apart then)."""
    if "\t" in line:
        return [c.strip() for c in line.split("\t")]
    for sep in (";", ","):
        if sep in line:
            return [c.strip() for c in line.split(sep)]
    return line.split()


def _edges(centres, lo, hi):
    """Cell edges around sorted cell centres: halfway between neighbours, half a step past the
    ends, kept inside [lo, hi]."""
    if len(centres) == 1:
        c = centres[0]
        return [max(lo, c - 1.0), min(hi, c + 1.0)]
    mids = [(a + b) / 2.0 for a, b in zip(centres, centres[1:])]
    first = centres[0] - (centres[1] - centres[0]) / 2.0
    last = centres[-1] + (centres[-1] - centres[-2]) / 2.0
    return [max(lo, first)] + mids + [min(hi, last)]


def parse_table(text):
    """An Expedition basic sail chart table -> ({twa: [..], tws: [..], cells: {(ti, ai): raw}},
    error|None). Tolerant of CRLF, a corner cell or none, blank cells, spaces for tabs, a
    BOM, blank lines; rows are sorted by TWS and columns by TWA."""
    if not isinstance(text, str) or not text.strip():
        return None, "The file is empty."
    lines = [ln for ln in text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
             .split("\n") if ln.strip()]
    head = _split(lines[0])
    corner = bool(head) and _num_tok(head[0]) is None
    cols = head[1:] if corner else head
    twa = [_num_tok(c) for c in cols]
    while twa and twa[-1] is None:          # trailing blank cells
        twa.pop()
    if not twa or any(a is None or not 0 <= a <= TWA_MAX for a in twa):
        return None, "The first row must be the wind angles (0-180)."
    if len(twa) * len(lines) > MAX_TABLE_CELLS:
        return None, "The table is too big."
    rows = []
    for ln in lines[1:]:
        cells = _split(ln)
        t = _num_tok(cells[0]) if cells else None
        if t is None or not 0 <= t <= TWS_MAX:
            return None, f"Each row must start with a wind speed (0-{TWS_MAX:g}): '{ln[:30]}'"
        names = cells[1:] + [""] * max(0, len(twa) - len(cells) + 1)
        rows.append((t, [n.strip() or None for n in names[:len(twa)]]))
    if not rows:
        return None, "No rows under the wind angles."
    a_order = sorted(range(len(twa)), key=lambda i: twa[i])
    rows.sort(key=lambda r: r[0])
    tws = [r[0] for r in rows]
    if len(set(tws)) != len(tws) or len(set(twa)) != len(twa):
        return None, "A wind speed or angle is listed twice."
    cells = {}
    for ti, (_t, names) in enumerate(rows):
        for ai, src in enumerate(a_order):
            if names[src]:
                cells[(ti, ai)] = names[src]
    return {"twa": [twa[i] for i in a_order], "tws": tws, "cells": cells}, None


def import_table(text, profile=None, mapping=None, now=None):
    """An Expedition basic sail chart table -> {chart|None, unknown: [names], note|None}.

    Names are matched to the boat's sail list (shared/sail_vocab.match). `mapping` {raw name: the
    boat's sail | a new name | "" (leave out)} settles the rest. A name still unknown is listed and
    no chart is made, so the Lab can ask. Cells are traced like Build from polar."""
    from shared import sail_vocab as SV
    prof = profile if isinstance(profile, dict) else {}
    table, err = parse_table(text)
    if err:
        return {"chart": None, "unknown": [], "note": err}
    own = SV.names(prof)
    mapping = {str(k).strip().upper(): v for k, v in (mapping or {}).items()} \
        if isinstance(mapping, dict) else {}
    named, unknown = {}, []
    for key, raw in table["cells"].items():
        up = raw.strip().upper()
        if up in mapping:
            n = str(mapping[up] or "").strip().upper() or None
        else:
            n = SV.match(raw, prof) if own else (up if _NAME_RE.match(up) else None)
            if n is None and raw not in unknown:
                unknown.append(raw)
        if n:
            named[key] = n
    if unknown:
        return {"chart": None, "unknown": sorted(unknown), "note": "Some sails are not in the boat's sail list."}
    a_edges = _edges(table["twa"], 0.0, TWA_MAX)
    t_edges = _edges(table["tws"], 0.0, TWS_MAX)
    sails = shapes_from_grid(named, a_edges, t_edges, own)
    if not sails:
        return {"chart": None, "unknown": [], "note": "The table has no sails in it."}
    chart = {"sails": sails, "from": "import"}
    if now is not None:
        chart["updated_at"] = int(now)
    return {"chart": chart, "unknown": [], "note": None}


def to_table(chart, twa=TABLE_TWA, tws=TABLE_TWS):
    """The chart sampled back onto a grid as an Expedition basic sail chart table (tab separated,
    CRLF). Where shapes overlap, the first sail in chart order is written; outside every shape,
    the cell is blank."""
    a_vals, t_vals = _grid(twa), _grid(tws)
    lines = ["TWS\\TWA\t" + "\t".join("%g" % a for a in a_vals)]
    for t in t_vals:
        cells = []
        for a in a_vals:
            here = sails_at(chart, t, a)
            cells.append(here[0] if here else "")
        lines.append("%g\t" % t + "\t".join(cells))
    return "\r\n".join(lines) + "\r\n"


# ------------------------------------------------------------------------------------ overlays

def targets(block):
    """The polar's target angles per TWS: {"up": [[twa, tws]], "down": [[twa, tws]]}, the TWA of
    best VMG up (TWA under 90) and down (over 90) on each envelope TWS row."""
    rows = {}
    for r in (block or {}).get("envelope") or ():
        try:
            t, a, v = float(r[0]), float(r[1]), float(r[2])
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(t) and math.isfinite(a) and math.isfinite(v):
            rows.setdefault(t, []).append((a, v))
    up, down = [], []
    for t in sorted(rows):
        pts = rows[t]
        u = [(v * math.cos(math.radians(a)), a) for a, v in pts if a < 90]
        d = [(-v * math.cos(math.radians(a)), a) for a, v in pts if a > 90]
        if u:
            up.append([round(max(u)[1], 1), t])
        if d:
            down.append([round(max(d)[1], 1), t])
    return {"up": up, "down": down}


# ---------------------------------------------------------------------------------------- lock

def locked_copy(chart, race_id, race_name=None, at=None, boat_id=None):
    """The chart as a race locks it: a frozen copy that names the race (and the boat). Editing the
    boat's chart later never changes it."""
    out = clean(chart)
    out["locked"] = {"race_id": str(race_id), "race_name": race_name, "at": at,
                     "boat_id": boat_id}
    return out


def frozen_copy(chart, race_id, race_name=None, at=None, boat_id=None):
    """The boat's current (unlocked) chart as a playbook freezes it when the race locked none:
    stamped like a lock (so the Deploy push carries it and the boat routes and advises on it),
    with `locked.unlocked` saying no one locked it. Its label stays "Unlocked chart vN"."""
    out = locked_copy(chart, race_id, race_name, at, boat_id)
    out["locked"]["unlocked"] = True
    return out


def lock_label(chart):
    """'Locked for <race> (vN)' — or None for an unlocked chart (see `chart_label`)."""
    lk = (chart or {}).get("locked")
    if not lk:
        return None
    if lk.get("unlocked"):
        return f"Unlocked chart v{chart.get('version')}"
    return f"Locked for {lk.get('race_name') or lk.get('race_id')} (v{chart.get('version')})"


def chart_label(chart):
    """Which chart a route used, in words: 'Locked for <race> (vN)' or 'Unlocked chart vN'."""
    if not isinstance(chart, dict):
        return None
    return lock_label(chart) or f"Unlocked chart v{chart.get('version')}"


# ------------------------------------------------------------------------------- live advice

# How far the wind may go past the SET sail's shape before the chart calls it out of range: the
# set sail stays "in range" this close to its edge, so a wind that wobbles across a boundary
# doesn't flip the advice (the live wind is also averaged before it gets here).
STICK_TWS = 1.0           # kn
STICK_TWA = 4.0           # deg
_SCAN_STEP = 0.5          # kn: "J3 from 16 kn" is found on this grid


def _fmt_kn(t):
    t = round(t * 2) / 2
    return f"{t:g}"


def _segs_cross(p1, p2, q1, q2):
    def o(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return (v > 1e-12) - (v < -1e-12)
    d1, d2, d3, d4 = o(p1, p2, q1), o(p1, p2, q2), o(q1, q2, p1), o(q1, q2, p2)
    if d1 != d2 and d3 != d4:
        return True
    on = lambda a, b, c: (min(a[0], b[0]) - 1e-12 <= c[0] <= max(a[0], b[0]) + 1e-12  # noqa: E731
                          and min(a[1], b[1]) - 1e-12 <= c[1] <= max(a[1], b[1]) + 1e-12)
    return ((d1 == 0 and on(p1, p2, q1)) or (d2 == 0 and on(p1, p2, q2))
            or (d3 == 0 and on(q1, q2, p1)) or (d4 == 0 and on(q1, q2, p2)))


def _near(poly, twa, tws, d_twa=STICK_TWA, d_tws=STICK_TWS):
    """Does the box twa +/- d_twa, tws +/- d_tws touch the shape? (a vertex in the box, a box
    corner in the shape, or an edge crossing a box side), so a narrow shape is never missed."""
    if not poly or len(poly) < 3:
        return False
    a0, a1, t0, t1 = twa - d_twa, twa + d_twa, tws - d_tws, tws + d_tws
    if any(a0 <= p[0] <= a1 and t0 <= p[1] <= t1 for p in poly):
        return True
    box = [(a0, t0), (a0, t1), (a1, t1), (a1, t0)]
    if any(inside(poly, x, y) for x, y in box):
        return True
    for i in range(len(poly)):
        p, q = tuple(poly[i]), tuple(poly[(i + 1) % len(poly)])
        for j in range(4):
            if _segs_cross(p, q, box[j], box[(j + 1) % 4]):
                return True
    return False


def _by_name(chart):
    return {str(s.get("name")).upper(): s for s in ((chart or {}).get("sails") or [])
            if isinstance(s, dict) and s.get("name")}


def _next_sail(chart, sail, twa, tws, up=True):
    """Moving the wind up (or down) from `tws` at this TWA while `sail`'s shape lasts: the first
    other sail the chart allows, and the wind where it starts → (name, kn) or None."""
    poly = sail.get("polygon") or []
    now = set(sails_at(chart, tws, twa))
    k = math.floor(tws / _SCAN_STEP) + 1 if up else math.ceil(tws / _SCAN_STEP) - 1
    while 0 <= k * _SCAN_STEP <= TWS_MAX:
        t = k * _SCAN_STEP
        other = [n for n in sails_at(chart, t, twa) if n != sail["name"] and n not in now]
        if other:
            return other[0], t
        if not inside(poly, twa, t):
            return None
        k += 1 if up else -1
    return None


def advice(chart, tws, twa, flying=()) -> dict | None:
    """The chart's plain advice at this (already smoothed) wind for the sails the crew set.

    None when there is no chart. Else
        {line, level: ok|warn|none, allowed, lit, set, in_range, overlap, up, down}
      line     "In J2. J3 from 16 kn." / "J2 or J3: either is fine." /
               "J2 is out of range here. Chart says J3." / "No live wind"
      level    warn = the set sail is out of range (amber); none = nothing to judge
      allowed  the sails the chart allows here, in chart order
      lit      allowed, plus the set sail while it is still within STICK_* of its shape
      set      the crew-set sail drawn strongest (the first set sail in range, else the first
               set sail on the chart), or None
      out      every set sail on the chart that is out of range here (each one is named, amber)
      up/down  {sail, tws}: the next sail as the wind builds / drops, or None
    Any boat: only names on the chart are judged; a set sail not on the chart is ignored."""
    sails = _by_name(chart)
    if not sails:
        return None
    on_chart = []
    for f in flying or ():
        s = sails.get(str(f).strip().upper()) if isinstance(f, str) else None
        if s and s["name"] not in on_chart:
            on_chart.append(s["name"])
    out = {"line": "", "level": "none", "allowed": [], "lit": [], "set": None, "out": [],
           "in_range": None, "overlap": False, "up": None, "down": None}
    if tws is None or twa is None or not (_n(tws) and _n(twa)):
        out.update(line="No live wind", set=on_chart[0] if on_chart else None)
        return out
    tws, a = max(0.0, float(tws)), fold(twa)
    allowed = sails_at(chart, tws, a)
    stick = [n for n in on_chart
             if n in allowed or _near(sails[n.upper()]["polygon"], a, tws)]
    order = [s["name"] for s in chart["sails"]]
    lit = [n for n in order if n in allowed or n in stick]
    out.update(allowed=allowed, lit=lit)
    # every charted sail that is set is judged: one in range never hides another out of range
    # (J2 + A3 up, A3 out: amber "A3 is out of range here. Chart says J2.")
    gone = [n for n in on_chart if n not in stick]
    out["out"] = gone
    if gone:
        say = [n for n in allowed if n not in on_chart] or allowed
        out.update(set=stick[0] if stick else gone[0], in_range=False, level="warn")
        out["line"] = " ".join(f"{n} is out of range here." for n in gone) + (
            f" Chart says {' or '.join(say)}." if allowed else " No sail on the chart here.")
        return out
    if stick:
        cur = stick[0]
        others = [n for n in allowed if n != cur]
        out.update(set=cur, in_range=True, overlap=bool(others), level="ok")
        if others:
            out["line"] = f"{' or '.join([cur] + others)}: either is fine."
            return out
        sail = sails[cur.upper()]
        up = _next_sail(chart, sail, a, tws, up=True)
        down = _next_sail(chart, sail, a, tws, up=False)
        out["up"] = {"sail": up[0], "tws": up[1]} if up else None
        out["down"] = {"sail": down[0], "tws": down[1]} if down else None
        line = f"In {cur}."
        if up:
            line += f" {up[0]} from {_fmt_kn(up[1])} kn."
        if down:
            line += f" {down[0]} below {_fmt_kn(down[1])} kn."
        out["line"] = line
        return out
    if not allowed:
        out["line"] = "No sail on the chart here."
    elif len(allowed) == 1:
        out.update(line=f"Chart says {allowed[0]}.", level="ok")
    else:
        out.update(line=f"{' or '.join(allowed)}: either is fine.", level="ok", overlap=True)
    return out

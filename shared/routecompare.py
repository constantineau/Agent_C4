"""Two runs of the same route, compared (#478): did it move, and where?

The Lab keeps every route run per race and course (vps/lab/app/routehistory.py); the iPad's
re-route history (#129) can use the same comparison. Pure stdlib: runs in, a dict out.

A run here is a dict with:
  path          [[lat, lon, t], ...] or [{lat, lon, t}, ...]
  leg_end_idx   the path index where each reached leg ends (the optimizer's own)
  legs          [{to: mark name}, ...], one per leg
  finish_epoch  when it finishes (None: it doesn't)
  complete      False when the route stopped short of the finish
  course_hash   what course it routed (shared/race_def.course_hash)

`compare(old, new)` says how `new` differs from `old`:
  eta_min       new finish minus old finish, minutes (+ = later); None if either doesn't finish
  side          the first leg where the route now goes the other side of the direct line
  split         where the two lines first part (on the new route), and on which leg
  widest        the widest gap between the two lines, nm, and where
  course_changed  the two runs routed different courses
  text          one plain line: "ETA 25 min later. Now goes right of the direct line to M3.
                Splits at M2."

Distances are on a flat local projection around the two routes (nm). Good for a comparison at
course scale; not a navigation distance.
"""
import math

SAMPLES = 200          # points along each route the comparison looks at
MAX_VERTS = 600        # the other route is thinned to at most this many vertices
SPLIT_MIN_NM = 0.2     # two lines closer than this are the same line...
SPLIT_FRAC = 0.01      # ...or closer than 1% of the route's length, whichever is more
PART_FRAC = 0.25       # a split is placed where the lines first part by a quarter of that
SIDE_MIN_NM = 0.1      # a leg is "right" or "left" when it averages this far off the direct line...
SIDE_FRAC = 0.05       # ...or 5% of the leg's length, whichever is more
SAME_ETA_MIN = 1.0     # an ETA change under a minute is the same ETA


def _pts(path):
    out = []
    for p in path or ():
        if isinstance(p, dict):
            la, lo = p.get("lat"), p.get("lon")
        else:
            la, lo = (p[0], p[1]) if len(p) >= 2 else (None, None)
        if la is None or lo is None:
            continue
        out.append((float(la), float(lo)))
    return out


def _wrap(d):
    return (d + 180.0) % 360.0 - 180.0


class _Proj:
    """Flat local x/y in nm around a reference point (lon differences wrapped across 180)."""

    def __init__(self, pts):
        self.lat0 = sum(p[0] for p in pts) / len(pts)
        self.lon0 = pts[0][1]
        self.k = math.cos(math.radians(self.lat0)) * 60.0

    def xy(self, p):
        return (_wrap(p[1] - self.lon0) * self.k, (p[0] - self.lat0) * 60.0)


def _seg_dist(p, a, b):
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 <= 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def _length(xy):
    return sum(math.hypot(xy[i + 1][0] - xy[i][0], xy[i + 1][1] - xy[i][1])
               for i in range(len(xy) - 1))


def _leg_of(i, leg_end_idx):
    """The leg index path vertex `i` belongs to (vertex at a leg's end counts to that leg). Past
    the last reached mark (a route that stopped short) it is the next leg, the one it was on."""
    for k, e in enumerate(leg_end_idx or ()):
        if i <= e:
            return k
    return len(leg_end_idx) if leg_end_idx else None


def _samples(xy, leg_end_idx, n=SAMPLES):
    """`n` points evenly along the line: [(x, y, along_nm, leg, vertex_i)]."""
    if len(xy) == 1:
        return [(xy[0][0], xy[0][1], 0.0, _leg_of(0, leg_end_idx), 0)]
    cum = [0.0]
    for i in range(len(xy) - 1):
        cum.append(cum[-1] + math.hypot(xy[i + 1][0] - xy[i][0], xy[i + 1][1] - xy[i][1]))
    total = cum[-1]
    out, j = [], 0
    for s in range(n):
        d = total * s / (n - 1) if n > 1 else 0.0
        while j < len(xy) - 2 and cum[j + 1] < d:
            j += 1
        seg = cum[j + 1] - cum[j]
        f = 0.0 if seg <= 0 else (d - cum[j]) / seg
        x = xy[j][0] + f * (xy[j + 1][0] - xy[j][0])
        y = xy[j][1] + f * (xy[j + 1][1] - xy[j][1])
        out.append((x, y, d, _leg_of(j + 1 if f > 0.5 else j, leg_end_idx), j))
    return out


def _thin(xy, keep=()):
    if len(xy) <= MAX_VERTS:
        return xy
    step = math.ceil(len(xy) / MAX_VERTS)
    idx = sorted(set(range(0, len(xy), step)) | {len(xy) - 1} | {i for i in keep if i < len(xy)})
    return [xy[i] for i in idx]


def _dist_to_line(p, line):
    if len(line) == 1:
        return math.hypot(p[0] - line[0][0], p[1] - line[0][1])
    return min(_seg_dist(p, line[i], line[i + 1]) for i in range(len(line) - 1))


def _leg_name(run, k):
    legs = run.get("legs") or []
    if k is None or k < 0 or k >= len(legs):
        return None
    return legs[k].get("to")


def _from_name(run, k):
    """Where leg `k` starts: the previous leg's mark, or None for the first leg (the start)."""
    return _leg_name(run, k - 1) if k and k > 0 else None


def leg_sides(run, proj=None):
    """Per leg: which side of the direct line (leg start to leg end) the route sails —
    'right' / 'left' looking along the leg, or 'middle'. [{to, side, off_nm}]."""
    pts = _pts(run.get("path"))
    ends = list(run.get("leg_end_idx") or [])
    if len(pts) < 2 or not ends:
        return []
    proj = proj or _Proj(pts)
    xy = [proj.xy(p) for p in pts]
    out = []
    for k, e in enumerate(ends):
        a = 0 if k == 0 else ends[k - 1]
        seg = xy[a:e + 1]
        if len(seg) < 2:
            out.append({"to": _leg_name(run, k), "side": "middle", "off_nm": 0.0})
            continue
        (sx, sy), (ex, ey) = seg[0], seg[-1]
        dx, dy = ex - sx, ey - sy
        L = math.hypot(dx, dy)
        if L <= 0:
            out.append({"to": _leg_name(run, k), "side": "middle", "off_nm": 0.0})
            continue
        # length-weighted mean signed distance off the direct line (+ = left of travel)
        num = den = 0.0
        for i in range(len(seg) - 1):
            (x1, y1), (x2, y2) = seg[i], seg[i + 1]
            w = math.hypot(x2 - x1, y2 - y1)
            mx, my = (x1 + x2) / 2 - sx, (y1 + y2) / 2 - sy
            num += w * (dx * my - dy * mx) / L
            den += w
        off = num / den if den else 0.0
        lim = max(SIDE_MIN_NM, SIDE_FRAC * L)
        side = "left" if off > lim else "right" if off < -lim else "middle"
        out.append({"to": _leg_name(run, k), "side": side, "off_nm": round(abs(off), 2)})
    return out


def _dur(minutes):
    m = int(round(abs(minutes)))
    if m < 60:
        return f"{m} min"
    h, r = divmod(m, 60)
    return f"{h} h {r} min" if r else f"{h} h"


def _finishes(run):
    return bool(run.get("finish_epoch")) and run.get("complete", True) is not False


def _latlon(proj, x, y):
    lat = proj.lat0 + y / 60.0
    lon = _wrap(proj.lon0 + (x / proj.k if proj.k else 0.0))
    return round(lat, 5), round(lon, 5)


def _parting(samples, dists, xy, ends, run, lim):
    """Where `run` (sampled along its own line) first leaves the other line, or None: the
    first sample past `lim`, walked back to where it starts to part, named by leg and mark."""
    first = next((i for i, d in enumerate(dists) if d > lim), None)
    if first is None:
        return None
    i = first
    while i > 0 and dists[i - 1] > PART_FRAC * lim:      # a slow parting is placed where it starts
        i -= 1
    s = samples[i]
    k = s[3]
    cum_end = [_length(xy[:e + 1]) for e in ends]
    leg_start = cum_end[k - 1] if k and k - 1 < len(cum_end) else 0.0
    leg_end = cum_end[k] if k is not None and k < len(cum_end) else None
    at, to = None, _leg_name(run, k)
    if s[2] - leg_start <= 2 * lim:                       # parted right where the leg starts
        at = _from_name(run, k) if k else "the start"
    elif leg_end is not None and leg_end - s[2] <= 2 * lim and _leg_name(run, k + 1):
        at, to = _leg_name(run, k), _leg_name(run, k + 1)    # ...or at the mark it ends on
        k += 1
    return {"leg": k, "to": to, "at": at, "along_nm": round(s[2], 2), "x": s[0], "y": s[1]}


def compare(old, new):
    """How run `new` differs from run `old` (see the module doc)."""
    old, new = old or {}, new or {}
    out = {"course_changed": bool(old.get("course_hash") and new.get("course_hash")
                                  and old["course_hash"] != new["course_hash"]),
           "eta_min": None, "side": None, "split": None, "widest": None}
    if _finishes(old) and _finishes(new):
        out["eta_min"] = round((float(new["finish_epoch"]) - float(old["finish_epoch"])) / 60.0, 1)
    out["finishes"] = {"old": _finishes(old), "new": _finishes(new)}

    pa, pb = _pts(new.get("path")), _pts(old.get("path"))
    if pa and pb:
        proj = _Proj(pa + pb)
        xa, xb = [proj.xy(p) for p in pa], [proj.xy(p) for p in pb]
        ends_a, ends_b = new.get("leg_end_idx") or [], old.get("leg_end_idx") or []
        line_a, line_b = _thin(xa, ends_a), _thin(xb, ends_b)
        lim = max(SPLIT_MIN_NM, SPLIT_FRAC * max(_length(xa), _length(xb)))
        sa = _samples(xa, ends_a)
        da = [_dist_to_line((s[0], s[1]), line_b) for s in sa]
        sb = _samples(xb, ends_b)
        db = [_dist_to_line((s[0], s[1]), line_a) for s in sb]
        # either line can leave the other: a new route that cuts a detour the old one sailed is
        # on the old line all the way, but the old one is not on it. The split is the earlier
        # of the two partings, named on the route that leaves.
        parts = [p for p in (_parting(sa, da, xa, ends_a, new, lim),
                             _parting(sb, db, xb, ends_b, old, lim)) if p]
        if parts:
            sp = min(parts, key=lambda p: p["along_nm"])
            sp["lat"], sp["lon"] = _latlon(proj, sp.pop("x"), sp.pop("y"))
            out["split"] = sp
        wa = max(range(len(da)), key=lambda i: da[i]) if da else None
        wb = max(range(len(db)), key=lambda i: db[i]) if db else None
        best = None
        if wa is not None:
            best = (da[wa], sa[wa], new)
        if wb is not None and (best is None or db[wb] > best[0]):
            best = (db[wb], sb[wb], old)
        if best and best[0] > lim:
            d, s, run = best
            lat, lon = _latlon(proj, s[0], s[1])
            out["widest"] = {"nm": round(d, 2), "leg": s[3], "to": _leg_name(run, s[3]),
                             "lat": lat, "lon": lon}
        sides_a, sides_b = leg_sides(new, proj), leg_sides(old, proj)
        for k, (na, ob) in enumerate(zip(sides_a, sides_b)):
            if na["to"] != ob["to"]:
                break                       # the legs no longer line up (course changed)
            if na["side"] != "middle" and na["side"] != ob["side"]:
                out["side"] = {"leg": k, "to": na["to"], "old": ob["side"], "new": na["side"]}
                break
    out["same"] = (out["split"] is None and out["side"] is None
                   and (out["eta_min"] is None or abs(out["eta_min"]) < SAME_ETA_MIN)
                   and out["finishes"]["old"] == out["finishes"]["new"]
                   and not out["course_changed"])
    out["text"] = text(out)
    return out


def text(c):
    """The comparison in one short plain line."""
    parts = []
    if c.get("course_changed"):
        parts.append("Course changed.")
    fin = c.get("finishes") or {}
    e = c.get("eta_min")
    if e is not None:
        parts.append("Same ETA." if abs(e) < SAME_ETA_MIN
                     else f"ETA {_dur(e)} {'later' if e > 0 else 'earlier'}.")
    else:                       # no ETA change when either one stops short: say which
        if not fin.get("old"):
            parts.append("Earlier run didn't finish.")
        if not fin.get("new"):
            parts.append("This run doesn't finish.")
    s = c.get("side")
    if s:
        where = f" to {s['to']}" if s.get("to") else ""
        parts.append(f"Now goes {s['new']} of the direct line{where}.")
    sp = c.get("split")
    if sp:
        if sp.get("at"):
            parts.append(f"Splits at {sp['at']}.")
        elif sp.get("to"):
            parts.append(f"Splits on the leg to {sp['to']}.")
        else:
            parts.append("Splits.")
        w = c.get("widest")
        if w:
            parts.append(f"Up to {w['nm']:.1f} nm apart.")
    elif not c.get("course_changed"):
        parts.append("Same line.")
    return " ".join(parts)

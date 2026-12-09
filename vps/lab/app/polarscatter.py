"""Log points behind the observed polar (#376) — the raw evidence the p80 cells are built from.

The Polar tab draws one point per (TWS, TWA, config) cell: the p80 of every sample in it. A cell
says nothing about how the samples spread, so a navigator can't tell a tight cluster from a
smear. This module keeps a THINNED copy of the same samples the cells were built from — after
the trust gate, the TWA floor and the per-recording second de-duplication — so the scatter can
never show a point the polar refused.

Only the points of cells that passed the seconds gate are thinned, and each such cell is promised
a few dots, so every polar point on screen has evidence behind it (#402). Thinning is even in
time within each (TWS bucket, race) group, so a group keeps its shape (the
share of time on each sail, each angle), and capped in total so the page stays light: a 7-hour
race at 1 Hz is 25 000 fixes, and the tab loads the whole artifact.

Packed as rows of a fixed field list, not dicts: a few thousand points as dicts is most of the
payload in key names.
"""
import math

# `band` / `twa_bin` are the polar cell's own TWS and TWA bins (obspolar's rounding), so the page
# never re-derives them: Python rounds 9 kn to the 8 kn cell, JS Math.round would say 10.
# Two samples share the rows. `pooled` = 1: the row is in the all-races sample (thinned from the
# samples that counted in the pooled polar — overlapping windows give a second to each race's own
# view but to the pooled view once). `race` = 1: the row is in its race's own sample. Thinning
# them separately means a race whose unique stretch is short still has pooled dots, instead of
# losing them to a thinning of the whole race. With no overlap the two samples are the same rows.
FIELDS = ("t", "tws", "twa", "stw", "config", "recording", "band", "twa_bin", "pooled", "race")
PER_GROUP = 250      # points kept per (TWS bucket, race); a bucket the boat sat in all day
TOTAL = 6000         # ...and in all, so many races can't grow the page without bound
RESERVE = 3          # dots promised to each accepted cell, inside both caps (#402)


def _thin(rows, n):
    """`n` rows of `rows`, spread evenly through it (first and last kept). Order is kept."""
    if n >= len(rows):
        return list(rows)
    if n <= 0:
        return []
    if n == 1:
        return [rows[0]]
    step = (len(rows) - 1) / (n - 1)
    return [rows[int(round(i * step))] for i in range(n)]


def _band(p, tws_step):
    return p["band"] if p.get("band") is not None else round(p["tws"] / tws_step) * tws_step


def _share(sizes, total):
    """Scale group sizes to sum to at most `total` — floors first, then the leftover to the
    largest remainders. A group may get zero when there are more groups than points to give."""
    have = sum(sizes.values())
    if have <= total:
        return sizes
    f = total / float(have)
    out = {k: int(math.floor(n * f)) for k, n in sizes.items()}
    left = total - sum(out.values())
    for k in sorted(sizes, key=lambda k: (-(sizes[k] * f - out[k]), k[0], k[1] or 0))[:left]:
        out[k] += 1
    return out


def decimate(points, tws_step, per_group=PER_GROUP, total=TOTAL, reserved=()):
    """Thin `points` (dicts with at least t, tws, recording) to at most `per_group` per
    (TWS band, recording) and at most `total` overall. Returns `(kept, n_in)`.

    `reserved` (a subset of `points`) is kept whatever the thinning and counts against both
    caps; the rest of each group is thinned evenly into what is left.

    When the per-group caps still add up to more than `total`, every group is scaled by the same
    factor, so a short race isn't squeezed out by a long one more than its share."""
    res = {id(p) for p in reserved}
    groups, taken = {}, {}
    for p in points:
        k = (_band(p, tws_step), p.get("recording"))
        if id(p) in res:
            taken[k] = taken.get(k, 0) + 1
        else:
            groups.setdefault(k, []).append(p)
    sizes = _share({k: max(0, min(len(v), per_group - taken.get(k, 0))) for k, v in groups.items()},
                   max(0, total - len(res)))
    kept = [p for p in points if id(p) in res]
    for k in sorted(groups, key=lambda k: (k[0], k[1] or 0)):
        rows = sorted(groups[k], key=lambda p: p["t"])
        kept.extend(_thin(rows, sizes[k]))
    return kept, len(points)


# A view's cells, as the build lists them, keyed like the points that fall in them.
_POINT_FIELD = {"tws": "band", "twa": "twa_bin", "config": "config", "recording": "recording"}


def _view(cells, fields):
    return {tuple(c.get(f) for f in fields) for c in cells}, tuple(_POINT_FIELD[f] for f in fields)


def _sample(points, tws_step, per_group, total, views):
    """One sample (pooled, or the races' own). With `views` (a list of the build's cell lists,
    each with the key fields it is split by), only points in a cell some view shows are thinned:
    a refused cell has no dots to show, so it must not use up the sample (#402). And each shown
    cell is promised `RESERVE` dots (fewer when there are too many cells for the cap), so thinning
    a long race can't leave an accepted polar point bare."""
    if views is None:
        return decimate(points, tws_step, per_group, total)
    views = [_view(c, f) for c, f in views]
    by_cell = [{} for _ in views]
    keep = []
    for p in points:
        hit = False
        for (ok, pf), bucket in zip(views, by_cell):
            k = tuple(p.get(f) for f in pf)
            if k in ok:
                bucket.setdefault(k, []).append(p)
                hit = True
        if hit:
            keep.append(p)
    n_cells = sum(len(b) for b in by_cell)
    per_cell = min(RESERVE, max(1, total // max(1, n_cells)))
    # one dot per cell per round, so when a group's cap is short every cell gets one before any
    # gets a second (Codex on #449); each dot counts against decimate's (band, race) group cap
    picks = [_thin(sorted(bucket[k], key=lambda p: p["t"]), per_cell)
             for bucket in by_cell for k in sorted(bucket, key=lambda k: tuple(str(x) for x in k))]
    reserved, per_grp = {}, {}
    for rnd in range(per_cell):
        for cell in picks:
            if rnd >= len(cell):
                continue
            p = cell[rnd]
            g = (_band(p, tws_step), p.get("recording"))
            if id(p) in reserved or per_grp.get(g, 0) >= per_group:
                continue
            per_grp[g] = per_grp.get(g, 0) + 1
            reserved[id(p)] = p
    reserved = list(reserved.values())[:total]
    return decimate(keep, tws_step, per_group, total, reserved)


def pack(points, tws_step, per_group=PER_GROUP, total=TOTAL, cells=None, race_cells=None,
         race_curves=None):
    """The artifact block: thinned rows under `FIELDS`, plus what was left out (counted, like
    every other gate on this tab). Each of the two samples keeps to `per_group` and `total`.

    `cells` / `race_cells` / `race_curves` are the build's accepted cells. Given, each sample is
    thinned from the points of the cells it is drawn behind — the pooled sample from `cells`, the
    races' own from `race_cells` (one race, by sail) and `race_curves` (lines by race) — and
    `total` counts those points only. Left out, every point is thinned (tests, old callers)."""
    in_pool = [p for p in points if p.get("pooled", 1)]
    pool_views = None if cells is None else [(cells, ("tws", "twa", "config"))]
    race_views = None if race_cells is None and race_curves is None else [
        (race_cells or [], ("tws", "twa", "config", "recording")),
        (race_curves or [], ("tws", "twa", "recording"))]
    kept_pool, n_pool = _sample(in_pool, tws_step, per_group, total, pool_views)
    kept_race, n_in = _sample(points, tws_step, per_group, total, race_views)
    pool_ids, race_ids = {id(p) for p in kept_pool}, {id(p) for p in kept_race}
    union = {id(p): p for p in kept_race + kept_pool}.values()
    union = sorted(union, key=lambda p: (_band(p, tws_step), p.get("recording") or 0, p["t"]))
    rows = [[round(p["t"], 1), round(p["tws"], 1), round(p["twa"], 1), round(p["stw"], 2),
             p.get("config"), p.get("recording"), _band(p, tws_step), p.get("twa_bin"),
             int(id(p) in pool_ids), int(id(p) in race_ids)]
            for p in union]
    return {"fields": list(FIELDS), "rows": rows, "kept": len(kept_race), "total": n_in,
            "kept_pooled": len(kept_pool), "total_pooled": n_pool,
            "per_group": per_group, "cap": total}

"""Score each weather model against our OWN logged wind (#383, part of #372 item 3a).

The shore-station skill (`modelskill`) scores models against METAR/NDBC wind near the venue. This
scores them against the boat's own instruments over a race: after the debrief, per model, how far
its past forecast was from the wind we logged along our track.

  logged wind  (the boat log's TWS + COG/TWA, trust-gated, brought down to 10 m — `windcheck`)
  forecast     (Open-Meteo's archive of each model's past forecast — the SAME product the shore
                skill scores, so the two can be pooled — sampled where and when the boat was)
      → per model: TWS bias and RMS, TWD bias and RMS (circular), sample count, coverage

Ground truth it is not (Codex grill on #383): sensor calibration, heel, upwash and mast motion
bias the logged wind. So:
  - only fixes outside the trust sweep's danger windows count, and a recording whose sweep never
    ran is scored for the card but never counts toward weights (`trusted` False);
  - for the weights, the offset every model shares this race is taken out first (a steady sensor
    error looks the same against every model), and the per-model de-bias stays the shore
    stations' alone: a sensor bias never reaches the forecast;
  - each run is kept with its raw 10-minute samples, every change (a run added, left out, put back,
    the area switched on or off) is logged, and the area's switch is OFF until someone turns it on.

Stored per AREA (the venue key: a race's venue_tag, a venue study's key, or the auto 0.5° cell —
never a venue name in logic), in the learning DB beside `model_skill`.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sqlite3
import time

from . import windcheck

BIN_S = 600                 # the log is averaged into 10-minute samples
MIN_BIN_MIN = 5             # a bin needs this many good minutes of log
MIN_DIR_TWS = 4.0           # below this (kn, logged) direction is noise: speed only
MIN_BINS = 6                # a model with fewer matched samples isn't scored (1 h of log)
CELL_DEG = 0.25             # forecast points: the track is grouped into cells this size...
MAX_CELLS = 16              # ...coarsened until there are at most this many (calls = models × cells)
FETCH_BUDGET_S = float(os.environ.get("OWN_SKILL_FETCH_BUDGET_S", "150"))
MAX_GAP_S = 3 * 3600        # don't interpolate a forecast across a longer hole

# Pooling into the blend weights (modelskill.venue_weights). One hour of our log on the course
# counts OWN_HOUR_WEIGHT shore-station matches; one race counts at most RACE_CAP_H hours; and our
# log is at most OWN_MAX_SHARE of the pooled evidence for a model, so it can't swing it wholly.
OWN_HOUR_WEIGHT = float(os.environ.get("OWN_SKILL_HOUR_WEIGHT", "4"))
RACE_CAP_H = float(os.environ.get("OWN_SKILL_RACE_CAP_H", "12"))
OWN_MAX_SHARE = float(os.environ.get("OWN_SKILL_MAX_SHARE", "0.5"))


def _db_path():
    from . import modelskill
    return modelskill.SKILL_DB


# ------------------------------------------------------------------------------------- vectors
def _uv(tws, twd):
    r = math.radians(twd)
    return (-tws * math.sin(r), -tws * math.cos(r))


def _tws_twd(u, v):
    return math.hypot(u, v), (math.degrees(math.atan2(-u, -v)) % 360.0)


def _wrap180(a):
    return (a + 180.0) % 360.0 - 180.0


# ------------------------------------------------------------------------------------- the log
def log_bins(track, t0, t1, height_m=None, bin_s=BIN_S):
    """Our logged wind over [t0, t1], trust-gated, at 10 m, averaged into `bin_s` bins.

    → {bins: [{t, lat, lon, tws, twd, n}], trusted, refused, minutes}. `twd` is None for a bin of
    light air (< MIN_DIR_TWS). `trusted`: the trust sweep ran on this recording. `refused`: minutes
    left out because they fell in one of its danger windows."""
    from . import replay
    from . import track as TR
    trust = (track or {}).get("trust") or {}
    danger = replay.danger_intervals(trust)
    per_min, refused, last = [], 0, None
    for f in sorted((track or {}).get("fixes") or [], key=lambda f: f.get("t") or 0):
        t, tws = f.get("t"), f.get("tws")
        if t is None or tws is None or tws < 0 or f.get("lat") is None or f.get("lon") is None:
            continue
        if not TR.absolute_clock(t) or t < t0 or t > t1:
            continue
        if last is not None and t - last < 60:
            continue
        twd = windcheck._log_twd(f)
        if twd is None:
            continue
        last = t
        if any(a <= t <= b for a, b in danger):
            refused += 1
            continue
        per_min.append((float(t), float(f["lat"]), float(f["lon"]),
                        windcheck.to_10m(float(tws), height_m), twd))
    groups = {}
    for row in per_min:
        groups.setdefault(int((row[0] - t0) // bin_s), []).append(row)
    bins = []
    for k in sorted(groups):
        g = groups[k]
        if len(g) < MIN_BIN_MIN:
            continue
        us = [_uv(r[3], r[4]) for r in g]
        tws = sum(r[3] for r in g) / len(g)                  # mean speed (not the vector mean's)
        _s, twd = _tws_twd(sum(u for u, _ in us), sum(v for _, v in us))
        bins.append({"t": round(sum(r[0] for r in g) / len(g)), "lat": round(sum(r[1] for r in g) / len(g), 4),
                     "lon": round(sum(r[2] for r in g) / len(g), 4), "tws": round(tws, 2),
                     "twd": round(twd, 1) if tws >= MIN_DIR_TWS else None, "n": len(g)})
    return {"bins": bins, "trusted": trust.get("available") is True, "refused": refused,
            "minutes": len(per_min)}


# ------------------------------------------------------------------------------------- forecast
def _cells(bins, max_cells=MAX_CELLS):
    """Group bins into forecast cells: {(clat, clon): [bin index]}, coarsened to <= max_cells."""
    size = CELL_DEG
    while True:
        cells = {}
        for i, b in enumerate(bins):
            key = (round(round(b["lat"] / size) * size, 3), round(round(b["lon"] / size) * size, 3))
            cells.setdefault(key, []).append(i)
        if len(cells) <= max_cells or size >= 4.0:
            return cells
        size *= 2


def _interp(series, t):
    """(tws, twd) from an hourly {epoch: (tws, twd)} series at time t (vector-linear), or None."""
    if not series:
        return None
    if t in series:
        return series[t]
    times = sorted(series)
    import bisect
    i = bisect.bisect_left(times, t)
    if i == 0 or i == len(times):
        return None
    a, b = times[i - 1], times[i]
    if b - a > MAX_GAP_S:
        return None
    f = (t - a) / (b - a)
    ua, va = _uv(*series[a])
    ub, vb = _uv(*series[b])
    return _tws_twd(ua + (ub - ua) * f, va + (vb - va) * f)


def openmeteo_forecasts(models, bins, fetch=None, budget_s=FETCH_BUDGET_S, log=None):
    """Each model's past forecast at each bin → ({model: [(tws, twd) | None per bin]}, notes).
    One Open-Meteo call per (model, cell). `fetch(lat, lon, sd, ed, model)` → {epoch: (tws, twd)}
    (defaults to `modelskill.fetch_forecast`; tests stub it). Models outside their area at a bin
    get None there. Stops asking after `budget_s` seconds and says so."""
    from . import modelskill
    fetch = fetch or (lambda la, lo, sd, ed, m: modelskill.fetch_forecast(la, lo, sd, ed, m,
                                                                           timeout=30, strict=True))
    cells = _cells(bins)
    out = {m: [None] * len(bins) for m in models}
    notes, t_stop, cut, offline = [], time.monotonic() + budget_s, False, False
    for m in models:
        if offline:
            break
        if not any(modelskill.covers(m, b["lat"], b["lon"]) for b in bins):
            notes.append(modelskill.coverage_note(m) + ".")
            continue
        for (clat, clon), idx in cells.items():
            if not modelskill.covers(m, clat, clon):
                continue
            if time.monotonic() > t_stop:
                cut = True
                break
            ts = [bins[i]["t"] for i in idx]
            sd = dt.datetime.fromtimestamp(min(ts) - 3600, dt.timezone.utc).date().isoformat()
            ed = dt.datetime.fromtimestamp(max(ts) + 3600, dt.timezone.utc).date().isoformat()
            try:
                series = fetch(clat, clon, sd, ed, m) or {}
            except OSError:                         # no connection: stop asking at all
                offline = True
                break
            except Exception:                       # noqa: BLE001 — a missing model is skipped
                series = {}
            for i in idx:
                out[m][i] = _interp(series, bins[i]["t"])
        if log:
            log(f"own-log skill: {m} {sum(1 for x in out[m] if x)}/{len(bins)} samples")
    if offline:
        notes.append("Couldn't reach the forecast archive. Run the debrief again later.")
    if cut:
        notes.append("Ran out of time asking for past forecasts. Some readings are missing.")
    return out, notes


# ------------------------------------------------------------------------------------- scoring
def _stats(pairs, spd_off=0.0, dir_off=0.0):
    """pairs [(log_tws, log_twd|None, fc_tws, fc_twd)] → stats dict. `spd_off` / `dir_off` are added
    to the log first (the race's common offset, for the relative error the weights use)."""
    ds, dd, vsq = [], [], []
    for lt, ld, ft, fd in pairs:
        lt = max(0.0, lt + spd_off)
        ds.append(ft - lt)
        if ld is not None:
            ld = (ld + dir_off) % 360.0
            dd.append(_wrap180(fd - ld))
            uo, vo = _uv(lt, ld)
            uf, vf = _uv(ft, fd)
            vsq.append((uf - uo) ** 2 + (vf - vo) ** 2)
        else:
            vsq.append((ft - lt) ** 2)              # light air: the speed error alone
    n = len(ds)
    out = {"n": n,
           "tws_bias_kn": round(sum(ds) / n, 2),
           "tws_rms_kn": round(math.sqrt(sum(x * x for x in ds) / n), 2),
           "vector_rmse_kn": round(math.sqrt(sum(vsq) / n), 2),
           "n_dir": len(dd), "twd_bias_deg": None, "twd_rms_deg": None}
    if len(dd) >= MIN_BINS:
        s = sum(math.sin(math.radians(x)) for x in dd)
        c = sum(math.cos(math.radians(x)) for x in dd)
        out["twd_bias_deg"] = round(math.degrees(math.atan2(s, c)), 1)
        out["twd_rms_deg"] = round(math.sqrt(sum(x * x for x in dd) / len(dd)), 1)
    return out


def score(bins, forecasts, t0, t1, bin_s=BIN_S):
    """Per-model error vs the log → {model: stats | None}. Each stats dict has n, coverage (share
    of the window's bins this model was compared on), the TWS/TWD bias + RMS, `vector_rmse_kn`,
    and `vector_rmse_rel_kn`: the same after removing the offset the scored models share this race
    (what the blend weights use). Bias sign: + = the model had more wind / was to the right."""
    pairs = {}
    for m, vals in forecasts.items():
        p = [(b["tws"], b["twd"], v[0], v[1]) for b, v in zip(bins, vals) if v and v[0] is not None]
        pairs[m] = p if len(p) >= MIN_BINS else None
    slots = max(1, int(math.ceil((t1 - t0) / float(bin_s))))
    out = {m: (dict(_stats(p), coverage=round(min(1.0, len(p) / slots), 2)) if p else None)
           for m, p in pairs.items()}
    # The relative error needs a shared offset to remove, and that needs at least two models
    # compared on the SAME samples (Codex on #459: with one model, its own bias is the "offset"
    # and a steady 5 kn error would read as none). Only the bins where two or more scored models
    # have a value count; a model with fewer than MIN_BINS of them gets no relative score, and
    # then this race doesn't move the weights (the card still shows the plain scores).
    scored_m = [m for m, st in out.items() if st]
    per_bin = [sum(1 for m in scored_m if forecasts[m][i] and forecasts[m][i][0] is not None)
               for i in range(len(bins))]
    over = {}
    for m in scored_m:
        p = [(b["tws"], b["twd"], v[0], v[1]) for i, (b, v) in enumerate(zip(bins, forecasts[m]))
             if v and v[0] is not None and per_bin[i] >= 2]
        if len(p) >= MIN_BINS:
            over[m] = p
    common = None
    if len(over) >= 2:
        sts = {m: _stats(p) for m, p in over.items()}
        spd = sum(st["tws_bias_kn"] for st in sts.values()) / len(sts)
        dirs = [st["twd_bias_deg"] for st in sts.values() if st["twd_bias_deg"] is not None]
        dro = (math.degrees(math.atan2(sum(math.sin(math.radians(x)) for x in dirs),
                                       sum(math.cos(math.radians(x)) for x in dirs))) if dirs else 0.0)
        common = {"tws_kn": round(spd, 2), "twd_deg": round(dro, 1), "models": len(over)}
    for m in scored_m:
        rel = common is not None and m in over
        out[m]["vector_rmse_rel_kn"] = (_stats(over[m], common["tws_kn"], common["twd_deg"])
                                        ["vector_rmse_kn"] if rel else None)
        out[m]["n_rel"] = len(over[m]) if rel else 0     # the shared samples behind that score
    return out, common


def line(model, s):
    """"GFS: wind 1.2 kn light, 8° left on average." — one plain line per model."""
    name = str(model).upper()
    if not s:
        return f"{name}: not enough to compare."
    b = s["tws_bias_kn"]
    spd = "wind about right" if abs(b) < 0.5 else f"wind {abs(b):.1f} kn {'strong' if b > 0 else 'light'}"
    d = s.get("twd_bias_deg")
    if d is None:
        return f"{name}: {spd} on average."
    drc = "direction about right" if abs(d) < 3 else f"{abs(round(d))}° {'right' if d > 0 else 'left'}"
    return f"{name}: {spd}, {drc} on average."


def score_race(track, t0, t1, models, height_m=None, fetch=None, log=None):
    """The debrief's card: every model vs our log over [t0, t1]. Never raises.
    → {available, trusted, models: [row], lines, n_log, hours, refused_min, common, bins, notes}."""
    try:
        lb = log_bins(track, t0, t1, height_m)
        bins = lb["bins"]
        if len(bins) < MIN_BINS:
            return {"available": False, "note": "Not enough logged wind on this track to score the "
                    "models.", "trusted": lb["trusted"]}
        from . import modelskill
        names = [m for m in models if m in modelskill.OM_MODELS]
        fcs, notes = openmeteo_forecasts(names, bins, fetch=fetch, log=log)
        scores, common = score(bins, fcs, t0, t1)
        rows = sorted(({"model": m, **s} for m, s in scores.items() if s),
                      key=lambda r: r["vector_rmse_kn"])
        if not rows:
            return {"available": False, "trusted": lb["trusted"],
                    "note": "No past forecasts matched our log.", "notes": notes}
        notes = list(notes)
        if lb["trusted"] and not any(r.get("vector_rmse_rel_kn") is not None for r in rows):
            notes.append("Fewer than two forecasts to compare on the same stretch, so this race "
                         "won't change how much each forecast counts.")
        if not lb["trusted"]:
            notes.append("Wind sensor not checked on this recording, so it isn't used to score "
                         "the forecasts.")
        if lb["refused"]:
            notes.append(f"{lb['refused']} min left out: the sensor check flagged them.")
        if height_m:
            notes.append("Our log brought down to 10 m.")
        return {"available": True, "trusted": lb["trusted"], "window": [round(t0), round(t1)],
                "models": rows, "lines": [line(r["model"], r) for r in rows],
                "missing": [m for m in names if not scores.get(m)],
                "n_log": len(bins), "hours": round(len(bins) * BIN_S / 3600.0, 1),
                "refused_min": lb["refused"], "height_m": height_m or None, "common": common,
                "source": "Open-Meteo past forecasts (same as the shore-station scores)",
                "notes": notes,
                "bins": [{**b, "fc": {m: ([round(v[0], 2), round(v[1], 1)] if v else None)
                                      for m, vals in fcs.items() for v in (vals[i],)}}
                         for i, b in enumerate(bins)]}
    except Exception as exc:                       # noqa: BLE001 — never fails the debrief
        return {"available": False, "note": f"Couldn't score the models ({type(exc).__name__})."}


# ------------------------------------------------------------------------------------- store
def _conn():
    path = _db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path, timeout=10)
    c.execute("""CREATE TABLE IF NOT EXISTS own_skill_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, area_key TEXT, race_id TEXT, recording REAL,
        boat_id TEXT, label TEXT, created_at REAL, trusted INTEGER, use INTEGER, report_json TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS own_skill_area (
        area_key TEXT PRIMARY KEY, enabled INTEGER, changed_at REAL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS own_skill_log (
        at REAL, area_key TEXT, action TEXT, detail TEXT)""")
    return c


def _log(c, area, action, detail=""):
    c.execute("INSERT INTO own_skill_log (at, area_key, action, detail) VALUES (?,?,?,?)",
              (time.time(), area, action, detail))


def save_run(area_key, report, race_id=None, recording=None, boat_id=None, label=None):
    """Keep one debrief's scores (with its raw samples) for the area. A re-run of the same
    recording by the same boat updates the stored run in place: same id, and still left out if it was. → run id
    or None."""
    if not area_key or not (report or {}).get("available"):
        return None
    with _conn() as c:
        # one run per area, race, recording AND boat (Codex on #459: two boats can share a race
        # and a recording start)
        old = c.execute("""SELECT id FROM own_skill_runs WHERE area_key=? AND race_id IS ?
                           AND recording IS ? AND boat_id IS ? ORDER BY id""",
                        (area_key, race_id, recording, boat_id)).fetchall()
        trusted = 1 if report.get("trusted") else 0
        kept = []
        if old:
            # updated in place: an archived debrief's buttons hold this id (Codex on #459), and
            # `use` (left out or not) is the navigator's call, so it stays
            rid = old[0][0]
            prev = c.execute("SELECT report_json, created_at FROM own_skill_runs WHERE id=?",
                             (rid,)).fetchone()
            report, kept = _merge_kept(json.loads(prev[0] or "{}"), prev[1], report)
            c.execute("""UPDATE own_skill_runs SET label=?, created_at=?, trusted=?, report_json=?
                         WHERE id=?""", (label, time.time(), trusted, json.dumps(report), rid))
            if len(old) > 1:          # duplicates from before this rule: keep the first
                c.executemany("DELETE FROM own_skill_runs WHERE id=?", [(r[0],) for r in old[1:]])
        else:
            rid = c.execute("""INSERT INTO own_skill_runs (area_key, race_id, recording, boat_id,
                               label, created_at, trusted, use, report_json)
                               VALUES (?,?,?,?,?,?,?,1,?)""",
                            (area_key, race_id, recording, boat_id, label, time.time(), trusted,
                             json.dumps(report))).lastrowid
        _log(c, area_key, "replaced" if old else "added",
             f"{label or race_id or 'sail'}: " + ", ".join(
                 f"{r['model']} {r['vector_rmse_kn']} kn" for r in report.get("models") or [])
             + (f"; kept {', '.join(m.upper() for m in kept)} from the earlier run (not fetched "
                "this time)" if kept else ""))
        return rid


def _merge_kept(prev, prev_at, new):
    """A re-run that couldn't fetch a model (the forecast archive partly down) keeps that model's
    scores and samples from the earlier run; refreshed models replace theirs (Codex on #459).
    → (merged report, [kept model names])."""
    have = {r["model"] for r in new.get("models") or []}
    kept_rows = [dict(r, kept_from=r.get("kept_from") or prev_at)
                 for r in prev.get("models") or [] if r.get("model") not in have]
    if not kept_rows:
        return new, []
    names = [r["model"] for r in kept_rows]
    out = dict(new, models=list(new.get("models") or []) + kept_rows)
    # their raw samples ride along: {model: [[t, log tws, log twd, [fc tws, fc twd]]]}
    kb = dict(prev.get("kept_bins") or {})
    for m in names:
        if m not in kb:
            kb[m] = [[b.get("t"), b.get("tws"), b.get("twd"), (b.get("fc") or {}).get(m)]
                     for b in prev.get("bins") or [] if (b.get("fc") or {}).get(m)]
    out["kept_bins"] = {m: v for m, v in kb.items() if m in names}
    out["missing"] = [m for m in (new.get("missing") or []) if m not in names]
    return out, names


def set_enabled(area_key, enabled):
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO own_skill_area (area_key, enabled, changed_at) VALUES (?,?,?)",
                  (area_key, 1 if enabled else 0, time.time()))
        _log(c, area_key, "on" if enabled else "off")


def set_use(run_id, use):
    """Leave one run out of the weights (False) or put it back. → True if the run exists."""
    with _conn() as c:
        row = c.execute("SELECT area_key, label, race_id FROM own_skill_runs WHERE id=?",
                        (int(run_id),)).fetchone()
        if not row:
            return False
        c.execute("UPDATE own_skill_runs SET use=? WHERE id=?", (1 if use else 0, int(run_id)))
        _log(c, row[0], "put back" if use else "left out", row[1] or row[2] or "sail")
        return True


def area_state(area_key, with_log=True):
    """{area_key, enabled, runs: [{id, label, race_id, recording, created_at, trusted, use, hours,
    models}], log: [...]} — for the Lab, without the raw samples."""
    with _conn() as c:
        en = c.execute("SELECT enabled, changed_at FROM own_skill_area WHERE area_key=?",
                       (area_key,)).fetchone()
        rows = c.execute("""SELECT id, label, race_id, recording, created_at, trusted, use, report_json
                            FROM own_skill_runs WHERE area_key=? ORDER BY created_at DESC""",
                         (area_key,)).fetchall()
        lg = (c.execute("""SELECT at, action, detail FROM own_skill_log WHERE area_key=?
                           ORDER BY at DESC LIMIT 50""", (area_key,)).fetchall() if with_log else [])
    runs = []
    for r in rows:
        rep = json.loads(r[7] or "{}")
        runs.append({"id": r[0], "label": r[1], "race_id": r[2], "recording": r[3],
                     "race_t": (rep.get("window") or [None])[0] or r[3],   # when it was sailed
                     "created_at": r[4], "trusted": bool(r[5]), "use": bool(r[6]),
                     "hours": rep.get("hours"),
                     "models": [{k: m.get(k) for k in ("model", "n", "coverage", "tws_bias_kn",
                                                       "tws_rms_kn", "twd_bias_deg", "twd_rms_deg",
                                                       "vector_rmse_kn", "vector_rmse_rel_kn",
                                                       "n_rel", "kept_from")}
                                for m in rep.get("models") or []]})
    return {"area_key": area_key, "enabled": bool(en and en[0]), "changed_at": en[1] if en else None,
            "runs": runs, "log": [{"at": a, "action": b, "detail": d} for a, b, d in lg]}


def run_for(area_key, race_id, recording, boat_id=None):
    """{id, use, enabled} of a stored run (the debrief card's 'leave out' button), or None."""
    if not area_key:
        return None
    try:
        with _conn() as c:
            r = c.execute("""SELECT id, use FROM own_skill_runs WHERE area_key=? AND race_id IS ?
                             AND recording IS ? AND boat_id IS ?""",
                          (area_key, race_id, recording, boat_id)).fetchone()
            en = c.execute("SELECT enabled FROM own_skill_area WHERE area_key=?", (area_key,)).fetchone()
    except sqlite3.Error:
        return None
    return {"id": r[0], "use": bool(r[1]), "enabled": bool(en and en[0])} if r else None


# ------------------------------------------------------------------------------------- pooling
def _counts(run, before):
    """Does this run count toward weights for a route on `before` (epoch; None = any time)? Only
    races sailed before it: a backtest must not learn from later debriefs (Codex on #459)."""
    if not (run["use"] and run["trusted"]):
        return False
    if before is None:
        return True
    return run.get("race_t") is not None and run["race_t"] < before


def pooled(area_key, before=None):
    """Our log's evidence for the blend, per model, over the area's runs that count (trusted, not
    left out, sailed before `before` when given) — or {} when the area is switched off. →
    {model: {w, vector_rmse_kn, races, hours, newest}}; `w` is in shore-match units (hours of
    shared samples × OWN_HOUR_WEIGHT, each race capped)."""
    st = area_state(area_key, with_log=False)
    if not st["enabled"]:
        return {}
    acc = {}
    for run in st["runs"]:
        if not _counts(run, before):
            continue
        for m in run["models"]:
            # a relative error of 0 is real (every model shared the same offset): keep it. None:
            # no second model on the same samples, so nothing to compare against — not counted
            # (the absolute error would carry the sensor's offset into the weights)
            rm = m.get("vector_rmse_rel_kn")
            # weighed by the shared samples the relative score is built on, not every match
            n = m.get("n_rel") if m.get("n_rel") is not None else m.get("n")
            if rm is None or not n:
                continue
            h = min(RACE_CAP_H, n * BIN_S / 3600.0)
            a = acc.setdefault(m["model"], {"w": 0.0, "sse": 0.0, "races": 0, "hours": 0.0,
                                            "newest": 0.0})
            w = h * OWN_HOUR_WEIGHT
            a["w"] += w
            a["sse"] += w * rm * rm
            a["races"] += 1
            a["hours"] += n * BIN_S / 3600.0
            a["newest"] = max(a["newest"], run["created_at"] or 0.0)
    return {m: {"w": round(a["w"], 2), "vector_rmse_kn": round(math.sqrt(a["sse"] / a["w"]), 2),
                "races": a["races"], "hours": round(a["hours"], 1), "newest": a["newest"]}
            for m, a in acc.items() if a["w"] > 0}


def combine(shore, own):
    """Pool shore-station scores with our log's (`pooled`) → new scores for `derive_weights`.
    Our log moves only the error (`vector_rmse_kn`) and the weight's count (`n_weight`; `n` stays
    the shore stations' count, which shrinks the de-bias); each model's speed and
    direction de-bias stays the shore stations'. Our share of a model's evidence is capped at
    OWN_MAX_SHARE. A model with no shore score is scored on our log alone (no de-bias)."""
    out = {m: (dict(s) if s else s) for m, s in (shore or {}).items()}
    for m, o in (own or {}).items():
        s = out.get(m)
        ns = float((s or {}).get("n") or 0)
        w = o["w"]
        if ns > 0 and OWN_MAX_SHARE < 1.0:
            w = min(w, ns * OWN_MAX_SHARE / (1.0 - OWN_MAX_SHARE))
        if s and s.get("vector_rmse_kn") is not None:
            mse = (ns * s["vector_rmse_kn"] ** 2 + w * o["vector_rmse_kn"] ** 2) / (ns + w)
            s.update({"vector_rmse_kn": round(math.sqrt(mse), 2), "n_weight": int(round(ns + w)),
                      "shore_n": int(ns), "shore_rmse_kn": (shore[m] or {}).get("vector_rmse_kn"),
                      "own_w": round(w, 1), "own_rmse_kn": o["vector_rmse_kn"],
                      "own_races": o["races"]})
        else:
            out[m] = {"n": int(round(w)), "n_weight": int(round(w)), "vector_rmse_kn": o["vector_rmse_kn"], "speed_bias_kn": 0.0,
                      "dir_bias_deg": 0.0, "own_w": round(w, 1), "own_rmse_kn": o["vector_rmse_kn"],
                      "own_races": o["races"], "shore_n": 0, "window": None, "n_years": 0}
    return out


def for_blend(area_key, models, before=None):
    """(pooled evidence for `models`, info for the blend notes). `before`: the route's start
    (epoch); only races sailed before it count. Never raises: any trouble is 'not used'.
    info = {enabled, used, races, hours, newest, counted_runs, note}."""
    try:
        st = area_state(area_key, with_log=False)
        own = ({m: o for m, o in pooled(area_key, before).items() if m in set(models)}
               if st["enabled"] else {})
    except Exception:                              # noqa: BLE001
        return {}, {"enabled": False, "used": False, "note": None}
    counted = [r for r in st["runs"] if _counts(r, before)]
    info = {"enabled": st["enabled"], "used": bool(own), "runs": len(st["runs"]),
            "counted_runs": len(counted),
            "hours": round(sum(r.get("hours") or 0 for r in counted), 1),
            "newest": max((r["created_at"] or 0 for r in counted), default=None) or None}
    if own:
        info["note"] = f"Also our log ({len(counted)} race{'s' if len(counted) != 1 else ''})"
    elif st["enabled"]:
        info["note"] = "Our log: on, but no checked race here yet"
    else:
        info["note"] = None
    return own, info

"""Router check (#418, the rest of #407): route past races blind on the weather that was known at
the gun, and compare with the elapsed times actually sailed.

Two kinds of case, both routed through the code the Lab already has (no second router harness):
  - fleet: every boat of a tracked fleet in the retro archive (`retrostore`). The routes are the
    retro fleet batch's own `gun_forecast` runs (`retro.run_fleet`: the boat's ORC polar, the
    forecast posted by its division's gun, pinned GRIBs). A nightly refresh re-runs that batch
    for a few finished boats per race, so the check follows the router as it changes. The sailed
    time is the tracker's elapsed time (`results.elapsed_s`).
  - own: our own recordings (`track.list_tracks`) of a library race with a gun. The route is
    `routerun.run_course` on the active boat and the gun forecast (`wind.archive.gun_sources`).
    The sailed time is gun to the first fix near the finish after passing every mark in order
    (`sailed_hours`); a recording that can't prove that is left out, with the reason. One case
    per race: of several recordings of one race, the most complete counts.

Blind: the router never sees a track or a result. The only thing a sailed time touches before
routing is the length of the weather window for our own recordings (so a slow race doesn't run
out of weather), the same thing the debrief does (#404).

The suite reports each case's error (routed minus sailed) and the spread: the standard deviation
of the % error, over all cases and over our own recordings alone. A constant bias (routes faster
than real boats sail) cancels when two routes are compared, so the spread, not the bias, is what
says how far apart two routes must be to mean anything. `tie_for` turns OUR spread into the
Study card's tie threshold (#414's hook): the fleet spread also holds every crew's speed against
its rating, which is not the router's error, so it shows on the page but doesn't set the tie.

Results are one JSON file on the retro volume (the last run) plus a short history. The retro
batch lock (`retrostore.batch_lock`) keeps one run at a time, and no retro fleet batch during a
run, across the Lab jobs and the nightly CLI:
    python -m app.valsuite run [--fleet-limit N] [--no-refresh] [--no-own]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time

from . import atomicio
from . import retrostore as rs

MIN_CASES = 3          # fewer of OUR races than this: no measured tie, the Study keeps the default
TIE_FLOOR_MIN = 5.0    # the Study tie is never under this (the old rough constant, study.TIE_MIN)...
TIE_CAP_PCT = 3.0      # ...and never over this share of the baseline's time
MARK_NM = 0.5          # a fix this close to a mark counts as passing it (a gate is its midpoint)
FINISH_NM = 0.5        # a fix this close to the finish mark counts as finishing...
SAILED_SHARE = 0.8     # ...once the track has covered this share of the course's mark-to-mark length
START_GAP_S = 120      # the fixes either side of the gun must each be this close to it (#457)
FLEET_LIMIT = int(os.environ.get("VALSUITE_FLEET_LIMIT", "6"))   # boats re-routed per race nightly
HISTORY_N = 30
OUT_DIR = os.environ.get("VALSUITE_DIR") or os.path.join(os.path.dirname(rs.RETRO_DB), "valsuite")

BUSY = "Route vs real races or a fleet review is already running."
ONE_PER_RACE = "Another recording of this race was used."
NO_BOATLOG = "Boat log not reachable, so whose boat sailed this is unknown."
NO_RESULTS = "No results yet. Run the check."
TIE_MEASURED = "Too close to call: ±{m:g} min, from {n} of our races (range ±{s:g}%)."
TIE_CAPPED = "Too close to call: ±{m:g} min, at most {c:g}% of the route. Our {n} races range ±{s:g}%."
TIE_FLOORED = "Too close to call: ±{m:g} min, the least. Our {n} races put it lower."
TIE_DEFAULT = "Too close to call: default {m:g} min. Fewer than {k} of our races checked."


def _path(name):
    return os.path.join(OUT_DIR, name)


# ---- one case ----------------------------------------------------------------------------------
def case_row(source, race, boat, sailed_h, routed_h, *, basis, ran_at=None, note=None):
    """One compared case. `error_min` > 0: the route was slower than the boat really sailed."""
    row = {"source": source, "race": race, "boat": boat, "basis": basis, "ran_at": ran_at,
           "sailed_h": None, "routed_h": None, "error_min": None, "error_pct": None, "note": note}
    try:
        s, r = float(sailed_h), float(routed_h)
    except (TypeError, ValueError):
        return row
    if not (s > 0 and r > 0 and math.isfinite(s) and math.isfinite(r)):
        return row
    row.update(sailed_h=round(s, 3), routed_h=round(r, 3), error_min=round((r - s) * 60, 1),
               error_pct=round((r / s - 1) * 100, 2))
    return row


def summarize(cases):
    """Spread over the cases that have both times. Pure."""
    errs = [c["error_pct"] for c in cases if c.get("error_pct") is not None]
    mins = [abs(c["error_min"]) for c in cases if c.get("error_min") is not None]
    out = {"n": len(errs), "bias_pct": None, "spread_pct": None, "p10_pct": None,
           "p90_pct": None, "mean_abs_min": None}
    if not errs:
        return out
    out["bias_pct"] = round(statistics.median(errs), 2)
    out["mean_abs_min"] = round(sum(mins) / len(mins), 1)
    if len(errs) >= 2:
        out["spread_pct"] = round(statistics.stdev(errs), 2)
        q = sorted(errs)
        out["p10_pct"] = round(_pct(q, 0.1), 2)
        out["p90_pct"] = round(_pct(q, 0.9), 2)
    return out


def _pct(q, p):
    """Linear-interpolated percentile of the sorted list `q`."""
    k = (len(q) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return q[lo] + (q[hi] - q[lo]) * (k - lo)


def tie_for(hours, results=None):
    """(tie_min, note) for a route of `hours`, always a number and a plain note: the spread of OUR
    recordings (router vs our own boat; never the fleet's, which holds crew speed) as minutes on
    this route, capped at TIE_CAP_PCT of it and never under TIE_FLOOR_MIN; the floor itself while
    fewer than MIN_CASES of our races have been checked."""
    res = load() if results is None else results
    s = (res or {}).get("summary_own") or {}
    n, spread = s.get("n") or 0, s.get("spread_pct")
    try:
        h = float(hours)
    except (TypeError, ValueError):
        h = 0.0
    if n < MIN_CASES or not spread or not h > 0:
        return TIE_FLOOR_MIN, TIE_DEFAULT.format(m=TIE_FLOOR_MIN, k=MIN_CASES)
    m = spread / 100.0 * h * 60.0
    cap = TIE_CAP_PCT / 100.0 * h * 60.0
    if m > cap:
        m = round(max(cap, TIE_FLOOR_MIN), 1)
        return m, TIE_CAPPED.format(m=m, c=TIE_CAP_PCT, n=n, s=spread)
    if m < TIE_FLOOR_MIN:
        return TIE_FLOOR_MIN, TIE_FLOORED.format(m=TIE_FLOOR_MIN, n=n)
    m = round(m, 1)
    return m, TIE_MEASURED.format(m=m, n=n, s=spread)


# ---- sailed time for our own recordings ---------------------------------------------------------
def _hav_nm(a, b):
    from .track import _hav_nm as hav
    return hav(a, b)


def sailed_hours(fixes, gun, marks, islands=()):
    """Hours from the gun to the finish on a recording, or (None, why). See `_finish`."""
    h, _n, why = _finish(fixes, gun, marks, islands)
    return h, why


def course_islands(definition, course_id=None):
    """#457: (islands, unplaced). `islands` = the course's islands to leave on a set hand, in
    course order: [(after, name, lat, lon, side)]. `after` = how many of `course_to_marks`' marks
    come before it (the start is 1), so it lies on the leg from mark after-1 to mark after; it is
    counted by `course_to_marks` itself on the marks before the island, so a gate or a mark it
    keeps or drops is counted the same way. An island with no side is an obstacle only and isn't
    listed. `unplaced` = names of islands missing a coordinate (the race can't be checked)."""
    from shared import race_def
    courses = (definition or {}).get("courses") or []
    course = next((c for c in courses if c.get("id") == course_id), None) or \
        (courses[0] if courses else None)
    if not course:
        return [], []
    out, unplaced = [], []
    marks = course.get("marks") or []
    for k, m in enumerate(marks):
        if m.get("type") != "island":
            continue
        name = m.get("name") or "island"
        if m.get("lat") is None or m.get("lon") is None:
            unplaced.append(name)
            continue
        if m.get("rounding") not in ("port", "starboard"):
            continue
        head = {"courses": [{"id": course.get("id"), "start": course.get("start"),
                             "marks": marks[:k]}]}
        n = len(race_def.course_to_marks(head, course.get("id"))[0])
        out.append((max(n, 1), name, m["lat"], m["lon"], m["rounding"]))
    return out, unplaced


ISLAND_SWEEP_DEG = 90.0   # the track must swing at least this far round an island to say a side


def _left_on(track, lo, hi, island):
    """Which hand the track leaves `island` (lat, lon) on between fixes lo..hi: 'port' or
    'starboard', or None when it can't tell. Judged on the whole passage, not one fix's heading
    (a tack abeam the island could point either way): from the last fix well before the closest
    approach to the first fix well after it (twice the closest distance, at least MARK_NM), the
    bearing from the island to the boat is summed step by step. Leaving it to port turns that
    bearing anticlockwise, to starboard clockwise; less than ISLAND_SWEEP_DEG either way is not
    a clear passage."""
    seg = track[lo:hi + 1]
    if len(seg) < 2:
        return None
    d = [_hav_nm((f["lat"], f["lon"]), island) for f in seg]
    i = min(range(len(seg)), key=d.__getitem__)
    far = max(2.0 * d[i], MARK_NM)
    a = next((k for k in range(i, -1, -1) if d[k] >= far), 0)
    b = next((k for k in range(i, len(seg)) if d[k] >= far), len(seg) - 1)
    kx = math.cos(math.radians(island[0]))

    def ang(f):
        return math.atan2(f["lat"] - island[0], (f["lon"] - island[1]) * kx)

    sweep = 0.0
    for k in range(a, b):
        x = ang(seg[k + 1]) - ang(seg[k])
        sweep += (x + math.pi) % (2 * math.pi) - math.pi
    sweep = math.degrees(sweep)
    if abs(sweep) < ISLAND_SWEEP_DEG:
        return None
    return "port" if sweep > 0 else "starboard"


def _finish(fixes, gun, marks, islands=()):
    """(hours from the gun to the finish, fixes sailed in that time, None) or (None, 0, why).

    The finish counts only once the track has passed every mark between start and finish, IN
    ORDER, each within MARK_NM, and has covered SAILED_SHARE of the course's mark-to-mark length;
    then it is the first fix within FINISH_NM of the last mark. So a boat that sails off and back
    near a start/finish line hasn't finished (Codex on #454). Each island in `islands`
    (`course_islands`) must be left on its hand on its leg, judged on the passage (#457).
    Needs a wall clock on the fixes and a recording that was running at the gun: the fixes either
    side of it each within START_GAP_S (one at or after the gun if it started just after). (The onboard navigator's mark ratchet lives in the
    Pi engine, not in the Lab, and is a live line-crossing state machine; this is the offline
    closest-approach version.)"""
    from .track import absolute_clock
    if not gun or not marks or len(marks) < 2:
        return None, 0, "No gun or course."
    pts = [f for f in fixes or [] if f.get("t") is not None and f.get("lat") is not None
           and f.get("lon") is not None]
    if len(pts) < 2 or not absolute_clock(pts[0]["t"]):
        return None, 0, "No clock on the track."
    pts.sort(key=lambda f: f["t"])
    after = [f for f in pts if f["t"] >= gun]
    if not after:
        return None, 0, "Recording ended before the gun."
    if pts[0]["t"] > gun + START_GAP_S:
        return None, 0, "Recording starts after the gun."
    before = [f for f in pts if f["t"] < gun]
    # #457: one fix before the gun and the next hours later doesn't show the boat at the start
    if after[0]["t"] > gun + START_GAP_S or (before and before[-1]["t"] < gun - START_GAP_S
                                             and after[0]["t"] > gun):
        return None, 0, "Recording has a gap at the gun."
    course_nm = sum(_hav_nm((marks[i][2], marks[i][3]), (marks[i + 1][2], marks[i + 1][3]))
                    for i in range(len(marks) - 1))
    need = marks[1:-1]                     # the marks to pass, in order
    finish = (marks[-1][2], marks[-1][3])
    k, sailed, prev = 0, 0.0, after[0]
    passed = [0]                           # index in `after` where each mark was passed
    for n, f in enumerate(after[1:], start=2):
        here = (f["lat"], f["lon"])
        sailed += _hav_nm((prev["lat"], prev["lon"]), here)
        prev = f
        if k < len(need):
            if _hav_nm(here, (need[k][2], need[k][3])) <= MARK_NM:
                k += 1
                passed.append(n - 1)
            continue
        if sailed >= SAILED_SHARE * course_nm and _hav_nm(here, finish) <= FINISH_NM:
            passed.append(n - 1)
            for at, name, la, lo, side in islands or ():
                a = min(max(at, 1), len(passed) - 1)
                got = _left_on(after, passed[a - 1], passed[a], (la, lo))
                if got is None:
                    return None, 0, f"Can't tell which side of {name} it passed."
                if got != side:
                    return None, 0, f"Didn't leave {name} to {side}."
            return (f["t"] - gun) / 3600.0, n, None
    if k < len(need):
        return None, 0, f"Didn't pass {need[k][1] or f'mark {k + 1}'}."
    return None, 0, "Never reached the finish."


# ---- whose recording ----------------------------------------------------------------------------
def _sessions():
    """The boat log's recorded sessions (the agent's /racelog/sessions, with the Lab's boat
    edits), or None when the boat log can't be reached."""
    from . import monitor, sessionboat
    try:
        return (monitor.agent_json(sessionboat.sessions_path(), timeout=30) or {}).get(
            "sessions") or []
    except Exception:  # noqa: BLE001
        return None


def whose(t, recording, boat, sessions):
    """None when this stored recording is OUR boat's (the one routed), else why not (Codex on
    #454). A boat-log recording is matched to its session and the session's boat decides it, the
    rule the debrief's recordings list uses (`sessionboat.effective`); a tracker track carries the
    boat it was fetched for; an uploaded GPX names no boat, so it is left out."""
    from . import replay, sessionboat
    boat = boat or {}
    src = t.get("source")
    if src == "boatlog":
        if sessions is None:
            return NO_BOATLOG
        ses = next((x for x in sessions
                    if any(v is not None and recording is not None
                           and abs(float(v) - float(recording)) < 1.0
                           for v in ((x.get("window") or {}).get("start_ts"), x.get("start_ts")))),
                   None)
        if ses is None:
            return "No boat log session for this recording."
        eb = sessionboat.effective(ses)
        if eb["source"] == "active" or (eb["boat_id"] and eb["boat_id"] == boat.get("boat_id")):
            return None
        return "Another boat's session."
    if t.get("boat"):
        if replay._same_boat(t.get("boat"), boat.get("name")):
            return None
        return f"Another boat's track ({t.get('boat')})."
    return "Can't tell whose boat this GPX is." if src == "gpx" else \
        "Can't tell whose boat this track is."


# ---- collect ------------------------------------------------------------------------------------
def _course_of(run):
    """(def_race_id, course_id) a retro run routed on, or None."""
    try:
        cfg = json.loads(run.get("config_json") or "{}")
    except ValueError:
        return None
    return (cfg.get("def_race_id"), cfg.get("course_id")) if cfg.get("def_race_id") else None


def _race_course(runs):
    """The course of the race's newest retro run that names one: the one fleet cases compare on
    and the nightly refresh re-routes on. None when no run names a course."""
    return next((c for c in (_course_of(r) for r in sorted(runs, key=lambda r: r["id"],
                                                           reverse=True)) if c), None)


def fleet_cases():
    """→ (cases, skipped): the newest blind gun-forecast route of every archived fleet boat vs the
    elapsed time it sailed. Only routes on ONE course per race count (Codex on #454): the course
    of the race's newest run, the one the nightly refresh re-routes on. A boat whose newest route
    is on another course, or with no finish time, is skipped."""
    cases, skipped = [], []
    for race in rs.list_races():
        rid = race["race_id"]
        boats = {e["team_id"]: e.get("boat") for e in rs.get_entries(rid)}
        sailed = {}
        for r in rs.get_results(rid):
            if r.get("finished") and r.get("elapsed_s"):
                sailed.setdefault(r["team_id"], r["elapsed_s"] / 3600.0)
        runs = rs.latest_runs(rid, "gun_forecast")
        course = _race_course(runs)
        for run in runs:
            boat = boats.get(run["team_id"]) or str(run["team_id"])
            if _course_of(run) != course:
                skipped.append({"source": "fleet", "race": rid, "boat": boat,
                                "note": "Routed on another course."})
                continue
            try:
                hours = json.loads(run.get("result_json") or "{}").get("total_hours")
            except ValueError:
                hours = None
            if run["team_id"] not in sailed:
                skipped.append({"source": "fleet", "race": rid, "boat": boat,
                                "note": "No finish time."})
                continue
            case = case_row("fleet", rid, boat, sailed[run["team_id"]], hours,
                            basis="gun forecast", ran_at=run.get("created_at"))
            case["course"] = course[1] if course else None
            cases.append(case)
    return cases, skipped


def refresh_fleet(limit=FLEET_LIMIT, say=None):
    """Re-route up to `limit` boats per archived race through the retro fleet batch (the course
    its last run used), so the fleet cases reflect today's router. Only boats the batch can route
    and the check can compare count toward the limit: finished with an elapsed time, a track and
    a matched polar. The caller holds the batch lock. → per-race {race, ran, failed, note}."""
    from . import retro
    say = say or (lambda *_: None)
    notes = []
    if not limit:
        return notes
    for race in rs.list_races():
        rid = race["race_id"]
        runs = rs.latest_runs(rid, "gun_forecast")
        course = _race_course(runs)
        if not course:
            continue                       # never scored in Retro: no course to route it on
        cfg = {"def_race_id": course[0], "course_id": course[1]}
        finished = {r["team_id"] for r in rs.get_results(rid) if r.get("finished") and r.get("elapsed_s")}
        ok = finished & rs.teams_with_tracks(rid) & {p["team_id"] for p in rs.get_polars(rid)}
        teams = [e["boat"] for e in rs.get_entries(rid) if e["team_id"] in ok and e.get("boat")]
        teams = teams[:int(limit)]
        if not teams:
            continue
        say(f"fleet {rid}: routing {len(teams)} boats")
        r = retro.run_fleet_held(rid, cfg["def_race_id"], cfg.get("course_id"), teams=teams,
                                 on_progress=say)
        notes.append({"race": rid, "ran": r.get("ran", 0), "failed": r.get("failed") or [],
                      "note": r.get("note")})
    return notes


def own_cases(route=True, say=None, boat=None):
    """→ (cases, skipped): our races (library races with a gun), one case each from the most
    complete recording that proves a finish, routed blind on the gun forecast with the active
    boat, vs gun-to-finish on that recording."""
    from shared import race_def
    from . import boats as boats_mod, optimizer, racestart, retro, routerun, store, track
    from .wind.archive import gun_sources
    say = say or (lambda *_: None)
    boat = boat if boat is not None else boats_mod.active_boat()
    cases, skipped = [], []
    sessions, fetched = None, False        # fetched once, on the first boat-log recording
    for meta in store.list_races():
        rid = meta["race_id"]
        tracks = track.list_tracks(rid)
        if not tracks:
            continue
        d = store.get_race(rid) or {}
        gun = (racestart.race_start(d) or {}).get("epoch")
        cid = retro.default_course(d)
        marks, unplaced = (race_def.course_to_marks(d, cid)[:2]) if cid else ([], [])
        islands, lost = course_islands(d, cid) if cid else ([], [])
        label = d.get("name") or rid
        if unplaced:                       # a mark we can't prove was passed (Codex on #454)
            skipped.append({"source": "own", "race": label, "boat": None,
                            "note": f"Mark {unplaced[0]} has no position."})
            continue
        if lost:                           # an island we can't check the side of (#457)
            skipped.append({"source": "own", "race": label, "boat": None,
                            "note": f"Island {lost[0]} has no position."})
            continue
        # one race, one case (Codex on #454): every valid recording of this race is a candidate,
        # and only the most complete (most fixes from the gun to the finish) is routed and counted
        cands = []
        for tm in tracks:
            t = track.load_track(rid, tm.get("recording")) or {}
            if t.get("source") == "boatlog" and not fetched:
                sessions, fetched = _sessions(), True
            why = whose(t, tm.get("recording"), boat, sessions)
            if why:
                skipped.append({"source": "own", "race": label, "boat": t.get("boat"), "note": why})
                continue
            sailed, n, why = _finish(t.get("fixes"), gun, marks, islands)
            if sailed is None:
                skipped.append({"source": "own", "race": label, "boat": t.get("boat"), "note": why})
                continue
            cands.append((n, tm.get("recording"), t, sailed))
        if not cands:
            continue
        cands.sort(key=lambda c: c[0], reverse=True)
        for _n, _rec, t, _s in cands[1:]:
            skipped.append({"source": "own", "race": label, "boat": t.get("boat"),
                            "note": ONE_PER_RACE})
        _n, rec, t, sailed = cands[0]
        if not route:
            continue
        say(f"own {label}: routing on the gun forecast")
        # the weather window: the usual estimate, stretched for a race that ran long (#404)
        est = optimizer.estimate_hours(d, cid, polar=boats_mod.polar_for(boat))
        t_end = gun + max(2 * est, 1.25 * sailed) * 3600
        try:
            from . import sailchart
            r = routerun.run_course(d, cid, gun, gun_sources(gun, context=f"valsuite:{rid}"),
                                    boat=boat, model_skill=False, briefing=False,
                                    grids=False, t_end=t_end, on_progress=say,
                                    # #501: the sail chart, as Find route routes on it
                                    sail_chart=sailchart.route_chart_for(d, boat))
        except Exception as exc:  # noqa: BLE001 — one bad race must not sink the suite
            r = {"available": False, "note": f"{type(exc).__name__}: {exc}"}
        why = optimizer.incomplete_reason(r, (marks[-1][2], marks[-1][3]))
        if why:
            skipped.append({"source": "own", "race": label, "boat": t.get("boat"),
                            "note": f"Route failed: {why}"})
            continue
        case = case_row("own", label, t.get("boat") or (boat or {}).get("name"),
                        sailed, r.get("total_hours"), basis="gun forecast", ran_at=time.time())
        case["recording"] = rec
        cases.append(case)
    return cases, skipped


# ---- run, store, load ---------------------------------------------------------------------------
def running():
    """True while the router check or a retro fleet batch holds the batch lock."""
    return rs.batch_busy()


def run(*, refresh=True, own=True, fleet_limit=FLEET_LIMIT, on_progress=None):
    """Blocking: (optionally) re-route the fleets, route our recordings, compare, save."""
    say = on_progress or (lambda *_: None)
    with rs.batch_lock() as ok:
        if not ok:
            return {"ok": False, "note": BUSY}
        t0 = time.time()
        refreshed = refresh_fleet(fleet_limit, say) if refresh else []
        say("reading fleet routes")
        cases, skipped = fleet_cases()
        if own:
            oc, osk = own_cases(say=say)
            cases += oc
            skipped += osk
        cases.sort(key=lambda c: (c["source"], str(c["race"]), str(c["boat"])))
        out = {"ok": True, "ran_at": time.time(), "seconds": round(time.time() - t0),
               "summary": summarize(cases),
               "summary_own": summarize([c for c in cases if c["source"] == "own"]),
               "cases": cases, "skipped": skipped[:50],
               "refreshed": refreshed}
        save(out)
        say(f"done: {out['summary']['n']} races compared")
        return out


def save(out):
    os.makedirs(OUT_DIR, exist_ok=True)
    with atomicio.atomic_open(_path("last.json"), "w") as fh:
        json.dump(out, fh)
    hist = history()
    hist.append({"ran_at": out.get("ran_at"), **(out.get("summary") or {}),
                 "own": out.get("summary_own")})
    with atomicio.atomic_open(_path("history.json"), "w") as fh:
        json.dump(hist[-HISTORY_N:], fh)


def _read(name, default):
    try:
        with open(_path(name)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def load():
    """The last run, or None."""
    return _read("last.json", None)


def history():
    return _read("history.json", [])


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m app.valsuite")
    ap.add_argument("cmd", choices=["run", "show"])
    ap.add_argument("--fleet-limit", type=int, default=FLEET_LIMIT)
    ap.add_argument("--no-refresh", action="store_true", help="don't re-route the fleets")
    ap.add_argument("--no-own", action="store_true", help="skip our own recordings")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        print(json.dumps((load() or {}).get("summary") or {"note": NO_RESULTS}, indent=1))
        return 0
    out = run(refresh=not a.no_refresh, own=not a.no_own, fleet_limit=a.fleet_limit,
              on_progress=lambda m: print(m, flush=True))
    print(json.dumps(out.get("summary") or out, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

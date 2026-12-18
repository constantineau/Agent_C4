"""Debrief — the Lab-4 post-race judge loop.

After a race the optimizer becomes an ORACLE: re-route the course on the wind that actually blew
(best-available analysis / latest GRIB over the race window) → the hindsight-optimal route. Compare
it to the frozen PLAYBOOK we carried (the plan made on the pre-race forecast) to measure REGRET — the
cost of the plan vs perfect foresight — and which side of the first beat actually paid vs what we
recommended. Opus then critiques the plan and proposes write-back: a Learnings bullet for the next
regatta + an onboard-brain adjustment + a boat-model note. The write-back is human-reviewed before it
lands (apply promotes the Learnings note onto the race).

Scoring the boat's ACTUAL track (helm execution vs the optimal) is the next enrichment — a slot is
reserved in the report (`actual_track`). Today the judge runs the oracle-vs-plan comparison + critique,
which is the heart of the loop and fully runnable from the frozen playbook + live GRIB.
"""
import json
import math
import os
import time

from shared import race_def

from . import (atomicio, store, pbstore, optimizer, track, learning, boats, oraclewind, retime,
               windcheck)

API_KEY = os.environ.get("ANTHROPIC_API_KEY")
# the debrief is read by the crew (jargon pass): the Lab's plain words, in the model's text too
PLAIN_WORDS_PROMPT = ("PLAIN WORDS: the crew reads this. Say 'race plan', not 'playbook'; 'locked', not "
               "'frozen'; 'best route in hindsight', not 'oracle'; '% of Polar' (flat water) for "
               "helm_pct; 'readings', not 'samples' or 'cells'. Never print a field name.")

_R_NM = 3440.065


def _dist_nm(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, [a[0], a[1], b[0], b[1]])
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * _R_NM * math.asin(min(1.0, math.sqrt(h)))


def _bearing(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, [a[0], a[1], b[0], b[1]])
    dlon = lon2 - lon1
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _xtrack_nm(start, mark, p):
    """Signed cross-track distance (nm) of p from the start→mark line. +right of rhumb / -left."""
    d13 = _dist_nm(start, p) / _R_NM
    b13 = math.radians(_bearing(start, p))
    b12 = math.radians(_bearing(start, mark))
    return math.asin(max(-1.0, min(1.0, math.sin(d13) * math.sin(b13 - b12)))) * _R_NM


def _first_beat_side(path, start, first_mark, band_nm=0.4):
    """Which side of the first-beat rhumb the route worked: left | middle | right."""
    if not path or not first_mark:
        return "middle"
    beat = []
    for p in path:
        pp = (p["lat"], p["lon"])
        beat.append(pp)
        if _dist_nm(pp, first_mark) < 0.5:
            break
    if len(beat) < 2:
        return "middle"
    xs = [_xtrack_nm(start, first_mark, pp) for pp in beat]
    ext = max(xs, key=abs)
    if abs(ext) < band_nm:
        return "middle"
    return "right" if ext > 0 else "left"


def _plan_route(pb):
    """(hours, path) of the route the carried plan expected — the recommended variant's, else the
    consensus, else the quickest variant. `path` is None when the bundle saved no route."""
    variants = pb.get("variants") or []
    rec = pb.get("recommended")

    def _path(x):
        return ((x or {}).get("route") or {}).get("path") or (x or {}).get("path") or None
    for v in variants:
        if v.get("id") == rec or v.get("side") == rec:
            if v.get("total_hours"):
                return v["total_hours"], _path(v)
    cons = pb.get("consensus") or {}
    if cons.get("total_hours"):
        return cons["total_hours"], _path(cons)
    timed = [v for v in variants if v.get("total_hours")]
    if not timed:
        return None, None
    best = min(timed, key=lambda v: v["total_hours"])
    return best["total_hours"], _path(best)


def _playbook_predicted_hours(pb):
    """The hours the carried plan expected — the recommended variant's, else the consensus/min."""
    return _plan_route(pb)[0]


# The live NOMADS sources keep about ten days of cycles. A debrief is by nature about a race that
# is over — often weeks over (the Jul 15/18 2026 recordings were first judged in September) — and
# for those the live cycle picker returns TODAY's cycle, which has no valid time inside the race
# window: the field loaded zero frames, the judge answered "no wind data", and nothing was archived.
# The bins had read the instruments since item C; it was the ORACLE that still needed the wind. The
# retro study's archive-backed GFS/HRRR sources (AWS open data, pinned durably) serve any past
# window, so a race older than the live horizon goes straight to the archive, and a recent one
# falls back to it if the live sources come up empty.
LIVE_WINDOW_DAYS = float(os.environ.get("JUDGE_LIVE_WINDOW_DAYS", "9"))
# #404: once a race is over, the best route sails each run's own analysis where the archive has
# them (HRRR in US waters, GFS elsewhere: `wind.archive.ANALYSIS_SOURCES`, #416), not a forecast.
# Off with JUDGE_ORACLE_ANALYSES=0.
ORACLE_ANALYSES = os.environ.get("JUDGE_ORACLE_ANALYSES", "1") != "0"
# The "already posted" wait is per analysis source now (#432): `wind.archive.analysis_ready_at`.


ANALYSIS_MAX_GAP_S = 3 * 3600  # longest stretch between analyses the field may interpolate across
# Same for a forecast (#432). Every model we load steps 3 h or finer over a race window (GFS, GEFS,
# ECMWF to f144, ICON, GEM every 3 h; HRRR, RRFS hourly), so a longer gap is frames that failed to
# download, and the best route would sail a straight-line blend across the hole. A model whose own
# step is longer at that lead time (ECMWF 6 h past f144) is allowed its step (#434, `_model_gap`).
FORECAST_MAX_GAP_S = 3 * 3600


def _frame_times(wf):
    """Every frame time in the field, sorted (all models and members together)."""
    return sorted(f.valid_time for frames in (getattr(wf, "series", None) or {}).values()
                  for f in frames or [] if getattr(f, "valid_time", None) is not None)


def _model_gap(wf, model, max_gap):
    """→ allowed(a): the longest gap a frame at `a` of this model's series may have to the next
    (#434): the model's own forecast step at that lead time (from the source registry and its
    cycle in the field's meta), never under `max_gap`. ECMWF steps 6 h past f144, so its frames
    there are no hole. Unknown model or cycle → `max_gap`."""
    import datetime as _dt

    from .wind.models import MODELS
    src = MODELS.get(model) if isinstance(model, str) else None
    cyc = next((m.get("cycle") for m in (getattr(wf, "meta", None) or [])
                if isinstance(m, dict) and m.get("model") == model), None)
    try:
        c0 = _dt.datetime.strptime(str(cyc), "%Y-%m-%d %HZ").replace(
            tzinfo=_dt.timezone.utc).timestamp()
        fh = sorted(src.fhrs(src.horizon_h))
    except Exception:  # noqa: BLE001 — no registry entry / not a cycle: the flat rule
        return lambda a: max_gap

    def allowed(a):
        lead = (a - c0) / 3600.0
        nxt = next((f for f in fh if f > lead + 1e-6), None)
        prev = max((f for f in fh if f <= lead + 1e-6), default=None)
        if nxt is None or prev is None:
            return max_gap
        return max(max_gap, (nxt - prev) * 3600.0)
    return allowed


def _coverage_gap(wf, start, t_end, max_gap, per_model=False):
    """Where the frames fail to cover [start, t_end] → None (covered) | "start" | "gap" | "end".
    A frame at or before the start, at or past the end (#432: no hour of held wind at the finish),
    and none further apart than `max_gap`. "end" too when there are no frames at all.
    `per_model` (forecasts, #434): each model's frames may be as far apart as its own forecast
    step at that lead time (a 6-hourly-only model is no hole); the pooled check is then left to
    the per-series and span checks below, which imply it."""
    ts = _frame_times(wf)
    if not ts or ts[-1] < t_end:
        return "end"
    if ts[0] > start:
        return "start"

    def holed(times, allowed=lambda a: max_gap):
        # only frame pairs that overlap the race count: a gap after the finish is no hole in it
        # (Codex on #433)
        return any(b - a > allowed(a) for a, b in zip(times, times[1:]) if b > start and a < t_end)
    if not per_model and holed(ts):
        return "gap"
    # Each model also on its own: the field interpolates every series across its own frames and
    # only then blends them, so one model's 12 h hole is blended in even when another model's
    # frames fill the pooled timeline (Codex on #433). A series that ends early stops contributing.
    spans = []
    for key, frames in (getattr(wf, "series", None) or {}).items():
        own = sorted(f.valid_time for f in frames or [] if getattr(f, "valid_time", None) is not None)
        model = key[0] if isinstance(key, tuple) and key else key
        if holed(own, _model_gap(wf, model, max_gap) if per_model else (lambda a: max_gap)):
            return "gap"
        if own:
            spans.append((own[0], own[-1]))
    # ...and every moment of the race inside at least one series' own span: model A ending at
    # hour 3 and model B starting at hour 6 leave 3-6 h on held edge frames (Codex on #433)
    reach = start
    for a, b in sorted(spans):
        if a > reach:
            break
        reach = max(reach, b)
        if reach >= t_end:
            break
    return None if reach >= t_end else "gap"


def _enough_analyses(wf, start, t_end):
    """Do the analyses cover the WHOLE race window: a frame at or before the start, one at or past
    the end, and no gap longer than ANALYSIS_MAX_GAP_S? A count alone isn't enough (Codex on #412):
    frames all in the first half would leave the field holding its last one for the rest."""
    if not wf.loaded:
        return False
    return _coverage_gap(wf, start, t_end, ANALYSIS_MAX_GAP_S) is None


def _frames_end(wf):
    """The last frame time in the field, or None when it doesn't list its frames."""
    ts = _frame_times(wf)
    return ts[-1] if ts else None


def _covers(wf, basis, start, t_end):
    """Does the wind field cover [start, t_end]? Analyses and forecasts by the same rule (#432),
    each with its own longest gap. A forecast that doesn't list its frames is taken as covering."""
    if basis == "analyses":
        return _enough_analyses(wf, start, t_end)
    if not _frame_times(wf):
        return True
    return _coverage_gap(wf, start, t_end, FORECAST_MAX_GAP_S, per_model=True) is None


_GAP_NOTES = {
    "start": "Wind data starts after the gun. Tactics not checked.",
    "gap": "Wind data has a gap during the race. Tactics not checked.",
    "end": "Wind data stops before the best route finishes. Tactics not checked.",
}


def _coverage_note(wf, basis, start, t_end):
    """None when the wind covers [start, t_end], else the plain refusal note."""
    if _covers(wf, basis, start, t_end):
        return None
    if basis == "analyses":
        return _GAP_NOTES[_coverage_gap(wf, start, t_end, ANALYSIS_MAX_GAP_S) or "end"]
    return _GAP_NOTES[_coverage_gap(wf, start, t_end, FORECAST_MAX_GAP_S, per_model=True) or "end"]


def _rough_analyses(wf):
    """Analyses with forecast frames between them (GFS: 3-h forecasts between 6-hourly runs)."""
    return any(m.get("fill_fhrs") for m in (getattr(wf, "meta", None) or []))


def wind_basis_for(start_epoch, now=None):
    """'live' while the live sources can still serve the gun, 'archive' for an older race."""
    now = time.time() if now is None else now
    return "archive" if start_epoch < now - LIVE_WINDOW_DAYS * 86400 else "live"


def _oracle_windfield(bbox, start, t_end, models, race_id, log, analyses=True):
    """The wind the oracle routes through → (WindField, basis). Pure routing of the decision above;
    `build_windfield` is unchanged (archive sources are ModelSource instances and pass through).
    basis: "analyses" (each run's analysis, a race that is over) | "live" | "archive".
    `analyses=False` skips the analyses (the routed finish outran them, #416)."""
    from .wind import build_windfield
    from .wind import archive as _ar
    spec = _ar.analysis_source(bbox) if analyses and ORACLE_ANALYSES else None
    if spec is not None and _ar.analysis_ready_at(spec, t_end) < time.time():
        log("building the oracle wind from each hour's analysis…")
        try:
            wf = _ar.analysis_field(bbox, start, t_end, context=f"debrief:{race_id}", on_progress=log)
        except Exception as e:                 # the forecasts below still serve the debrief
            log(f"analyses failed ({type(e).__name__}) — using the forecasts")
            wf = None
        if wf is not None and _enough_analyses(wf, start, t_end):
            return wf, "analyses"
        log("not enough analyses for this race — using the forecasts")
    live_wf = None
    if wind_basis_for(start) == "live":
        log("building the actual-wind field (oracle)…")
        wf = (build_windfield(bbox, start, t_end, models=models, on_progress=log) if models
              else build_windfield(bbox, start, t_end, on_progress=log))
        if t_end > time.time() or (wf.loaded and _covers(wf, "live", start, t_end)):
            return wf, "live"
        live_wf = wf
        # #432: the live cycle can start after the gun, or have holes; the archive's doesn't
        log("the live sources don't cover that window — falling back to the archive"
            if wf.loaded else
            "the live sources hold nothing for that window — falling back to the archive")
    from .wind.archive import gun_sources
    log("building the oracle wind from the GFS/HRRR archive (cycle as of the gun)…")
    wf = build_windfield(bbox, start, t_end, models=gun_sources(start, context=f"debrief:{race_id}"),
                         on_progress=log)
    if not wf.loaded and live_wf is not None and live_wf.loaded:
        return live_wf, "live"          # a partial live field still serves the speed scoring
    return wf, "archive"


def _sea_fields(bbox, start, t_end, log):
    """The actual current and sea-state fields over [start, t_end] → (cur, wave); None on failure."""
    log("building the actual-current field (for through-water scoring)…")
    try:
        from .current import build_currentfield
        cur = build_currentfield(bbox, start, t_end, on_progress=log)
    except Exception:
        cur = None
    log("building the actual sea-state field (to separate helm from the seaway)…")
    try:
        from .wave import build_wavefield
        wv = build_wavefield(bbox, start, t_end, on_progress=log)
    except Exception:
        wv = None
    return cur, wv


WIDEN_TRIES = 2        # times the window may grow to follow a slower best route (#416)


def _routed_end(oracle, pb, start):
    """When the routed race ends: the best route's finish or the plan's, whichever is later."""
    return start + max(oracle.get("total_hours") or 0, _plan_route(pb)[0] or 0) * 3600


_ACTIVE = object()     # "read the active boat now" (callers that did not capture it at start)


NO_RACE_NOTE = "Practice sail: no race, so no tactics."


def run_judge(race_id, playbook_id=None, models=None, on_progress=None, recording=None,
              boat_id=None, archive_guard=None, name=None):
    """Debrief one RECORDING of a race — or, with `race_id` None, of a practice sail that has no
    race (#322): the performance half only (it needs no course), the tactics half skipped by name.
    `name` labels a practice sail's report (the session's name).

    Two halves, and they have different prerequisites — which is the whole point:
      - the PERFORMANCE half (boat speed vs its polar, the trust sweep, the bins the learning loop
        refines the boat model from) needs only the recording and the cert polars. It runs always.
      - the TACTICS half (oracle re-route on the wind that blew, which side paid, regret vs the
        plan we carried) needs a frozen playbook. Before 2026-09-15 the whole debrief refused
        without one, so a race nobody wrote a playbook for could not be debriefed AT ALL — the
        crew's own speed, which needs no plan to be true, was hostage to the plan. It is now
        reported unavailable BY NAME and everything else runs.
    """
    log = on_progress or (lambda *_: None)
    # The boat this debrief is FOR, read once at the start: a job runs minutes, and switching the
    # active boat meanwhile must not file the result (or score it) under the other one (#49).
    # `boat_id`: the boat the recorded session was SAILED on (#320), when the caller knows it.
    boat = (boats.get_boat(boat_id) if boat_id else boats.active_boat()) or {}
    if boat_id and not boat:
        return {"available": False, "note": "No profile for this session's boat."}
    wave_coeffs = boats.wave_coeffs(boat)        # None = the optimizer's env priors
    no_race = race_id is None
    if no_race:
        # a practice sail: no race definition, no course, no playbook. Everything that needs a
        # course (the oracle route, marks, sides, regret) is skipped; the boat's speed is not.
        d, pbs, pb = {"name": name or "Practice sail"}, [], None
    else:
        d = store.get_race(race_id)
        if not d:
            return {"available": False, "note": "unknown race"}
    t = track.load_track(race_id, recording)
    if not no_race:
        pbs = [b for b in pbstore.list_bundles() if b.get("race_id") == race_id]
        pid = playbook_id or (pbs[0]["id"] if pbs else None)
        pb = pbstore.get(pid) if pid else None
    else:
        pid = None
    if not pb and not t:
        return {"available": False, "playbooks": pbs,
                "note": "Nothing to debrief yet. Upload a GPX above, or load the boat's log for "
                        "a race." if not no_race else "No track for this sail on the boat log."}
    # the recorded finish sizes the oracle's wind window (#404): a slow race outlasts the estimate
    _span = _track_span(t, float((pb or {}).get("start_epoch") or 0)) if (pb and t) else None
    tac = _tactics(d, race_id, pb, models, log, boat=boat,
                   finish_hint=_span[1] if _span else None) if pb else {
        "available": False,
        "note": NO_RACE_NOTE if no_race else
                "No locked race plan for this race, so this checks speed only. Lock a race plan "
                "in Find route next time to check tactics too."}
    if pb and not tac.get("available") and not t:
        return {"available": False, "note": tac.get("note"),
                "windfield": tac.get("windfield"), "log": []}

    # The gun when there is a plan; otherwise the recording's own start — a wall-clock track is
    # scored on its own clock either way (`track.absolute_clock`), and this is what a relative
    # (YB) track anchors on.
    start = tac.get("start_epoch") or ((t or {}).get("window") or {}).get("start_ts") or 0
    gun = None
    if pb and tac.get("start_epoch"):
        gun = (start, start + optimizer.estimate_hours(
            d, pb.get("course_id"), polar=boats.polar_for(boat), models=models) * 3600)
    cur, wv = _own_speed_fields(t, tac, gun, start, log)
    log("scoring the boat's track…")
    scored = _score_actual_track(t, tac.get("oracle") or {}, tac.get("marks") or [], start,
                                 tac.get("wf"), cur, wv, wave_coeffs=wave_coeffs, boat=boat)
    report = {
        "available": True, "race_id": race_id, "race_name": d.get("name"), "no_race": no_race,
        "playbook_id": pid if pb else None, "course_id": tac.get("course_id"),
        "start_epoch": start, "recording": (t or {}).get("window"),
        "tactics_available": bool(tac.get("available")),
        "tactics_note": None if tac.get("available") else tac.get("note"),
        "oracle": tac.get("oracle_summary") or {},
        "playbook": tac.get("playbook") or {},
        "regret": tac.get("regret") or {},
        "windfield": tac.get("windfield") or {},
        "oracle_weather": _with_vs_log(tac.get("weather") or {}, t, tac.get("wf"), start,
                                       (tac.get("oracle_summary") or {}).get("total_hours"),
                                       boat=boat),
        "actual_track": scored,
        "caveat": tac.get("caveat") or "",
        "data": _sea_data(cur, wv, d, tac.get("course_id") or (pb or {}).get("course_id"), t),
    }
    report["own_skill"], own_area = _own_skill(t, d, tac, pb, start, _span, boat, no_race, log)
    # #309: the weather models left out because the race is outside their area, said plainly
    report["data"]["notes"] = ((report["data"].get("notes") or [])
                               + optimizer.wind_notes(tac.get("wf")))
    log("writing the critique…")
    report["critique"] = _critique(report) or _deterministic_critique(report)
    # `archive_guard()`: a context manager yielding (ok, note), held across the archive write, so
    # the caller can refuse to file a debrief whose session changed boats meanwhile (#320)
    import contextlib
    guard = archive_guard or (lambda: contextlib.nullcontext((True, None)))
    with guard() as (file_ok, why):
        if not file_ok:
            report["archive_note"] = why
            (report.get("own_skill") or {}).pop("bins", None)
            return report
        _save_own_skill(report, own_area, race_id, t, boat)   # #383 (drops the raw samples)
        try:                               # archive to the ongoing learning DB (best-effort)
            bid = boat.get("boat_id")
            report["archived_id"] = learning.archive_debrief(report, bid)
        except Exception:
            pass
    return report


def _own_skill(t, d, tac, pb, start, span, boat, no_race, log):
    """Every model vs our own logged wind over the race (#383) → (card block, area key). The area
    is the venue key the route's model skill uses (venue_tag / venue study / 0.5° cell); a
    practice sail is keyed by its own track. Never fails the debrief."""
    from . import modelskill, ownskill, venue as venue_mod
    try:
        if not t:
            return {"available": False, "note": "No track."}, None
        sp = span or _track_span(t, start)
        if not sp:
            return {"available": False, "note": "This track has no clock."}, None
        t0 = max(sp[0], start) if (start and not no_race) else sp[0]
        t1 = sp[1]
        if not no_race and pb is not None and (tac.get("oracle_summary") or {}).get("total_hours"):
            t1 = min(t1, start + tac["oracle_summary"]["total_hours"] * 3600 * 1.5)
        pv = [m for m in ((pb or {}).get("provenance") or {}).get("models") or [] if isinstance(m, str)]
        models = [m for m in (pv or modelskill.DEFAULT_MODELS) if m not in modelskill.REFERENCE_ONLY]
        log("scoring each model against our wind log…")
        block = ownskill.score_race(t, t0, t1, models, height_m=boats.masthead_height_m(boat),
                                    log=log)
        if no_race:
            bb = _track_bbox(t, 0.0)
            v = venue_mod.resolve_from_bbox(bb) if bb else None
        else:
            v = venue_mod.resolve(d, tac.get("course_id") or (pb or {}).get("course_id"))
        area = (v or {}).get("key")
        block["area_key"] = area
        return block, area
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "note": f"Couldn't score the models ({type(exc).__name__})."}, None


def _save_own_skill(report, area, race_id, t, boat):
    """Keep the scores (and their raw samples) for the area (#383); the card then says whether
    they count toward the weights. The stored report keeps the card, not the samples."""
    from . import ownskill
    blk = report.get("own_skill") or {}
    try:
        rec = ((t or {}).get("window") or {}).get("start_ts")
        bid = (boat or {}).get("boat_id")
        rid = ownskill.save_run(area, blk, race_id=race_id, recording=rec, boat_id=bid,
                                label=report.get("race_name"))
        if rid:
            blk["run"] = ownskill.run_for(area, race_id, rec, bid)
    except Exception:
        pass
    blk.pop("bins", None)


def _with_vs_log(weather, t, wf, start, route_hours=None, boat=None):
    """The weather block plus how far its wind was from our logged wind (#416), over the routed
    race. Never fails the debrief: a block with no hours, or any error, leaves it as it was."""
    if not weather or not t or wf is None:
        return weather
    try:
        # `hours` counts hourly samples, both ends included: one more than the hours elapsed
        # (Codex on #430). Use the best route's own time when there is one.
        span_h = route_hours or max(1, (weather.get("hours") or 1) - 1)
        end = start + span_h * 3600
        # the log brought down to 10 m when the profile knows the masthead height (#432)
        return {**weather, "vs_log": windcheck.vs_log(t, wf, start, end,
                                                      height_m=boats.masthead_height_m(boat))}
    except Exception:
        return weather


def score_recording(t, wave_coeffs=None, on_progress=None, boat=_ACTIVE):
    """The PERFORMANCE half alone, on today's evidence code: one recording → the scored track
    (polar %, perf_bins, trust, current/wave flags). The re-score (#245) runs this over the
    archived recordings; it needs no playbook and archives nothing. The current and sea-state
    fields are built over the recording's own time and area (#68)."""
    log = on_progress or (lambda *_: None)
    start = ((t or {}).get("window") or {}).get("start_ts") or 0
    cur, wv = _own_speed_fields(t, {}, None, start, log)
    return _score_actual_track(t, {}, [], start, None, cur, wv, wave_coeffs=wave_coeffs, boat=boat)


def _track_span(t, start_epoch):
    """(first, last) epoch the recording covers, or None when its fixes carry no clock. Same clock
    rule as `track.score_track`: a wall clock as is, a race-relative (YB) one anchored on the gun."""
    t = t or {}
    w = t.get("window") or {}
    if w.get("start_ts") is not None and w.get("end_ts") is not None:
        return float(w["start_ts"]), float(w["end_ts"])
    ts = [f["t"] for f in (t.get("fixes") or []) if f.get("t") is not None]
    if len(ts) < 2:
        return None
    a, b = min(ts), max(ts)
    if track.absolute_clock(a):
        return a, b
    if not start_epoch:
        return None
    return start_epoch, start_epoch + (b - a)


def _track_bbox(t, pad=0.1):
    pts = [(f["lat"], f["lon"]) for f in ((t or {}).get("fixes") or [])
           if f.get("lat") is not None and f.get("lon") is not None]
    if not pts:
        return None
    lats, lons = [p[0] for p in pts], [p[1] for p in pts]
    return (max(lats) + pad, min(lats) - pad, min(lons) - pad, max(lons) + pad)


def _own_speed_fields(t, tac, gun, start_epoch, log):
    """The current and sea-state fields the boat's OWN speed is scored on → (cur, wave).

    They must cover the time the recording was sailed. The tactics half builds them over the
    playbook's gun window; those are reused only when the recording lies inside that window. A
    recording from another day (Bayview carries the Jul 15 practice sail) would otherwise read
    race-day Hs by end-clamping (#49), and a debrief with no playbook had no fields at all, so
    a fair tide read as overspeed and the seaway as a helm loss (#68). Otherwise they are built
    over the recording's own span and the track's own area."""
    span = _track_span(t, start_epoch)
    if span is None:
        return tac.get("cur"), tac.get("wave")
    if gun and ("cur" in tac or "wave" in tac) and gun[0] - 60 <= span[0] and span[1] <= gun[1] + 60:
        return tac.get("cur"), tac.get("wave")
    bbox = _track_bbox(t)
    if not bbox:
        return None, None
    log("building the current and sea state for this recording's own time…")
    try:
        from .current import build_currentfield
        cur = build_currentfield(bbox, span[0], span[1], on_progress=log)
    except Exception:
        cur = None
    try:
        from .wave import build_wavefield
        wv = build_wavefield(bbox, span[0], span[1], on_progress=log)
    except Exception:
        wv = None
    return cur, wv


def _sea_data(cur, wv, d, course_id, t):
    """The debrief's `data` block (#308): the current and wave sources the boat's speed was scored
    on, or "none: why". A field that could not be built at all counts as no data."""
    from . import seasource
    from .current import ZeroCurrent
    from .wave import ZeroWave
    cur = cur if cur is not None else ZeroCurrent(seasource.NO_DATA)
    wv = wv if wv is not None else ZeroWave(seasource.NO_DATA)
    if course_id is not None or (d or {}).get("courses"):
        return optimizer.sea_data(cur, wv, d, course_id)
    try:
        bbox = _track_bbox(t) if t else None
    except Exception:          # a track with no usable fixes: no area, so no tidal check
        bbox = None
    return seasource.data_block(cur, wv, d, bbox)


def _regret_basis(cur, wv, boat_from="plan", plan_waves=True, polar_changed=False):
    """Which sea-state fields the oracle routed through (#244). Regret measures the strategy call
    only, so the oracle sails the same current and waves as the boat. When a field could not be
    built for the race time (outside the model domain, or the cycle is no longer served), the
    regret is still shown but says plainly what it leaves out."""
    has_cur, has_wv = bool(getattr(cur, "loaded", False)), bool(getattr(wv, "loaded", False))
    missing = [n for n, ok in (("current", has_cur), ("waves", has_wv)) if not ok]
    notes = []
    if not plan_waves:
        # a plan routed on flat water is compared with a flat-water oracle: otherwise the seaway
        # alone would read as "time lost" (Codex on #282)
        has_wv = False
        missing = [n for n in missing if n != "waves"]
        notes.append("Time lost is without waves: the plan didn't use them.")
    if missing:
        notes.append(f"Time lost is without {' and '.join(missing)}: no data for the race time.")
    if boat_from != "plan":
        notes.append("Boat settings are today's: this plan didn't save its own.")
    if polar_changed:
        notes.append("Boat polar changed since this plan.")
    return {"current": has_cur, "waves": has_wv, "boat": boat_from,
            "current_source": getattr(cur, "source", None) if has_cur else None,
            "waves_source": getattr(wv, "source", None) if has_wv else None,
            "note": " ".join(notes) or None}


def _oracle_boat_kwargs(boat, pb):
    """The same achievable boat the plan was routed on (#244) → (kwargs, "plan" | "now"): helm
    factor, approved polar and sea-state calibration, jib bands, sail config, and the chart the
    bundle was frozen with. The playbook routes with all of these (`main.playbook_synthesize`), so
    an oracle without them would turn boat-model differences into "regret". A bundle frozen since
    #244 carries its own (`routing`); an older one falls back to the debrief's boat, and says so."""
    r = pb.get("routing")
    if isinstance(r, dict):
        kw = {"helm_factor": boats.helm_factor(r),
              "polar_adjustments": boats.polar_adjustments(r) or None,
              "wave_coeffs": boats.wave_coeffs(r),
              "jib_crossovers": r.get("jib_crossovers") or None,
              "sail_config": r.get("sail_config") or None,
              # the maneuver costs the plan was routed with (#483); a bundle frozen before
              # they were kept routes on the router's defaults, as it was built
              "tack_cost_s": boats.tack_cost_s(r), "peel_cost_s": boats.peel_cost_s(r),
              "peel_hold_tol": boats.peel_hold_tol(r),
              # and the wind + wave limits it was routed with, boat + race as frozen (#474);
              # none on a bundle frozen before them. _tactics drops today's race override.
              "route_limits": boats.route_limits({"route_limits": r.get("route_limits")})}
        boat_from = "plan"
    else:
        kw = {"helm_factor": boats.helm_factor(boat),
              "polar_adjustments": boats.polar_adjustments(boat) or None,
              "wave_coeffs": boats.wave_coeffs(boat),
              "jib_crossovers": boats.jib_crossovers(boat) or None,   # the chart's (#544)
              "sail_config": boats.sail_config(boat),
              "route_limits": {}}         # no frozen limits: none (#474)
        boat_from = "now"
    # the race boat's OWN polar (#303), never a default; the plan names the one it was routed on
    kw["boat_polar"] = boats.polar_for(boat)
    chart = pb.get("chart") or {}
    if chart.get("source"):
        kw["source"] = chart["source"]
    if chart.get("safety_depth_m") is not None:
        kw["safety_depth"] = chart["safety_depth_m"]
    # #501: the sail chart frozen with the playbook (never the race's lock as it stands now); a
    # bundle frozen without one routes on the polar, as it was built
    kw["sail_chart"] = pb.get("sail_chart") if isinstance(pb.get("sail_chart"), dict) else None
    return kw, boat_from


MAX_RACE_S = 7 * 86400       # a recording longer than this past the gun isn't the race window


def _tactics(d, race_id, pb, models, log, boat=None, finish_hint=None):
    """The tactics half: the hindsight-optimal route on the wind that actually blew, vs the frozen
    plan. Every refusal names itself and carries `start_epoch` where it knows it, so the caller can
    still score the boat's own speed.

    REGRET MEASURES THE STRATEGY CALL ONLY (Cole, #244). The oracle routes through the same current
    and sea-state fields the boat's own speed is scored on, with the same boat model the playbook
    was routed on, so sea-state and helm losses are not blamed on route choice. The plan's predicted
    hours were routed by the playbook WITH its forecast current and waves and that boat model, so
    both sides of the gap are on the same speed basis. Helm and sea-state losses get their own
    lines once the actual track is scored.

    `finish_hint`: when the recording ended (epoch). The wind window runs at least that far, and
    once routed it must reach the routed finish (#404, Codex on #412)."""
    if boat is None:
        boat = boats.active_boat() or {}
    course_id = pb.get("course_id")
    start = float(pb.get("start_epoch") or 0)
    if not start:
        return {"available": False, "note": "The locked race plan has no start time."}
    bbox = optimizer.course_bbox(d, course_id)
    if not bbox:
        return {"available": False, "start_epoch": start, "note": "course has no geocoded marks"}
    hours = optimizer.estimate_hours(d, course_id, polar=boats.polar_for(boat),
                                     models=models or (pb.get("provenance") or {}).get("models"))
    t_end = start + hours * 3600
    if finish_hint and start < finish_hint <= start + MAX_RACE_S:
        t_end = max(t_end, float(finish_hint) + 3600)
    pv_models = (pb.get("provenance") or {}).get("models") or None
    wf, wind_basis = _oracle_windfield(bbox, start, t_end, models or pv_models, race_id, log)
    # The actual-current and sea-state fields come BEFORE any refusal below: every return from here
    # on lets the caller score the boat's own speed, and that score (polar %, helm %, the learning
    # bins) must be through-water and wave-separated whether or not the tactics half survives —
    # a following current would otherwise read as overspeed and the seaway as a helm deficit (#31).
    cur, wv = _sea_fields(bbox, start, t_end, log)

    if not wf.loaded:
        return {"available": False, "start_epoch": start, "cur": cur, "wave": wv,
                "windfield": {**wf.status(), "basis": wind_basis},
                "note": "No wind data for the race time, so tactics can't be checked."}
    log("routing the hindsight-optimal (oracle) course…")
    boat_kw, boat_from = _oracle_boat_kwargs(boat, pb)
    oracle_def = dict(d, route_limits=None)
    plan_waves = (pb.get("routing") or {}).get("use_waves", True) is not False

    def _oracle_waves(wv):
        if plan_waves:
            return wv
        from .wave import ZeroWave
        return ZeroWave()          # the boat's own speed is still scored on `wv`

    def _route(wf, cur, wv):
        # exactly the wind + wave limits the plan was frozen with (#474): the race's override as it
        # stands now is not laid on again
        return optimizer.optimize_course(oracle_def, course_id, start, wf, avoid=True, cur=cur,
                                         waves=_oracle_waves(wv), **boat_kw)
    def _wider_sea(cur, wv, sea_short, new_end):
        """Current and waves rebuilt for a wider window → (cur, wv, sea_short). A failed rebuild
        keeps the old field, but says it stops short (Codex on #430)."""
        cur2, wv2 = _sea_fields(bbox, start, new_end, log)
        sea_short = set(sea_short)
        for name, old_f, new_f in (("current", cur, cur2), ("waves", wv, wv2)):
            if getattr(old_f, "loaded", False) and not getattr(new_f, "loaded", False):
                sea_short.add(name)
            elif getattr(new_f, "loaded", False):
                sea_short.discard(name)
        cur = cur2 if getattr(cur2, "loaded", False) or cur is None else cur
        wv = wv2 if getattr(wv2, "loaded", False) or wv is None else wv
        return cur, wv, sea_short

    oracle = _route(wf, cur, wv)
    # The analyses must reach the ROUTED finish (the best route's, or the plan's if later), not
    # just the estimate: past their last frame the field holds stale wind (Codex on #412). Widen
    # the window and route again; a slower route on the wider field can outrun it again, so this
    # rechecks after every routing (#416). Current and waves are rebuilt for the wider window too,
    # or they would hold their last values past the old end.
    routed_end = _routed_end(oracle, pb, start)
    sea_short = set()
    for _try in range(WIDEN_TRIES + 1):
        on_an = wind_basis == "analyses"
        if _covers(wf, wind_basis, start, routed_end):
            break
        if not on_an and _try == WIDEN_TRIES:
            break                     # a forecast still outrun: the guard below refuses tactics
        # analyses still outrun on the last try: route on the forecasts so the label matches the
        # wind actually used. A forecast is widened like the analyses (Codex on #430).
        last = on_an and _try == WIDEN_TRIES
        if last:
            log("the best route still runs past the analyses — using the forecasts")
        else:
            log("the best route runs past the wind window — widening it and routing again…")
        new_end = max(t_end, routed_end + 3600)
        wf2, basis2 = _oracle_windfield(bbox, start, new_end, models or pv_models, race_id, log,
                                        analyses=on_an and not last)
        if not wf2.loaded and on_an and not last:
            # the wider analyses didn't load: go straight to the forecasts (Codex on #430)
            log("no wider analyses — using the forecasts")
            wf2, basis2 = _oracle_windfield(bbox, start, new_end, models or pv_models, race_id,
                                            log, analyses=False)
            last = True
        if not wf2.loaded:
            break
        if new_end > t_end:
            cur, wv, sea_short = _wider_sea(cur, wv, sea_short, new_end)
            t_end = new_end
        wf, wind_basis = wf2, basis2
        oracle = _route(wf, cur, wv)
        routed_end = _routed_end(oracle, pb, start)
        if last:
            break
    if t_end < routed_end:
        # the last routing (on the forecasts) ran past the sea fields' window (Codex on #430)
        sea_short |= {n for n, f in (("current", cur), ("waves", wv)) if getattr(f, "loaded", False)}
    # The wind must cover the whole routed race: from the gun, with no hole, to a frame at or
    # past the routed finish (#432; analyses and forecasts alike). Else the route sailed held or
    # straight-line wind, so don't score it (Codex on #430).
    gap_note = _coverage_note(wf, wind_basis, start, routed_end)
    if gap_note:
        return {"available": False, "start_epoch": start, "wf": wf, "cur": cur, "wave": wv,
                "windfield": {**wf.status(), "basis": wind_basis}, "note": gap_note}
    plan_polar = ((pb.get("routing") or {}).get("polar") or {}).get("version")
    now_polar = (boat_kw.get("boat_polar") or {}).get("version")

    def _basis(cur, wv, sea_short):
        b = _regret_basis(cur, wv, boat_from, plan_waves,
                          polar_changed=bool(plan_polar and now_polar and plan_polar != now_polar))
        if sea_short:
            names = " and ".join(sorted(sea_short)).capitalize()
            short = f"{names} {'stop' if len(sea_short) > 1 else 'stops'} before the best route ends."
            b["note"] = f"{b['note']} {short}" if b.get("note") else short
        return b
    basis = _basis(cur, wv, sea_short)
    if not oracle.get("available", True) and oracle.get("note"):
        return {"available": False, "start_epoch": start, "wf": wf, "cur": cur, "wave": wv,
                "windfield": {**wf.status(), "basis": wind_basis},
                "note": "best-route check failed: " + oracle["note"]}
    # COMPLETENESS GUARD (#31, same rule as retro.py): an oracle that never reaches the finish
    # (time budget out / a leg blocked) would score regret, time-behind and XTE against half a
    # course. Refuse the tactics half by name; the boat's own speed is still scored on the same
    # wind / current / sea-state fields as a complete debrief.
    _mk, _, _ = race_def.course_to_marks(d, course_id)
    why = optimizer.incomplete_reason(oracle, (_mk[-1][2], _mk[-1][3]) if _mk else None)
    if why:
        return {"available": False, "start_epoch": start, "wf": wf, "cur": cur, "wave": wv,
                "windfield": {**wf.status(), "basis": wind_basis},
                "note": f"The best route didn't finish ({why}). Tactics not checked."}

    marks, _, _ = race_def.course_to_marks(d, course_id)
    start_pt = (marks[0][2], marks[0][3]) if marks else None
    first_mark = (marks[1][2], marks[1][3]) if len(marks) > 1 else None
    predicted, plan_path = _plan_route(pb)

    def _retime(wf, oracle, cur, wv):
        """The plan's own route re-timed on this wind → (hours | None, why)."""
        try:
            return retime.calibrated_hours(
                plan_path, oracle.get("path") or [], oracle.get("total_hours"), wf,
                retime.boat_table(boat_kw.get("boat_polar"), boat_kw.get("polar_adjustments")),
                start, helm_factor=boat_kw.get("helm_factor") or 1.0, cur=cur,
                waves=_oracle_waves(wv), wave_coeffs=boat_kw.get("wave_coeffs"))
        except Exception as e:                 # never lose the debrief over the split
            return None, f"re-timing failed: {type(e).__name__}"

    # #404: split that gap. The plan's own route re-timed on the oracle wind (same boat, current,
    # waves) → route call = it minus the best route; forecast error = it minus the plan's ETA.
    log("re-timing the plan's route on the same wind…")
    plan_on_h, split_why = _retime(wf, oracle, cur, wv)
    if plan_on_h is not None and not _covers(wf, wind_basis, start, start + plan_on_h * 3600):
        # #432: the plan's route, re-timed, finishes past the wind: its last hours sailed held
        # wind. Widen once (same basis) and route and re-time again, or drop the split.
        log("the plan's route runs past the wind window — widening it and re-timing…")
        new_end = start + plan_on_h * 3600 + 3600
        wf2, basis2 = _oracle_windfield(bbox, start, new_end, models or pv_models, race_id, log,
                                        analyses=wind_basis == "analyses")
        took = False
        if wf2.loaded and basis2 == wind_basis and _covers(wf2, basis2, start, new_end - 3600):
            cur2, wv2, short2 = ((cur, wv, sea_short) if new_end <= t_end
                                 else _wider_sea(cur, wv, sea_short, new_end))
            oracle2 = _route(wf2, cur2, wv2)
            ok = (oracle2.get("available", True)
                  and not optimizer.incomplete_reason(
                      oracle2, (_mk[-1][2], _mk[-1][3]) if _mk else None)
                  and _covers(wf2, basis2, start, _routed_end(oracle2, pb, start)))
            p2, why2 = _retime(wf2, oracle2, cur2, wv2) if ok else (None, None)
            if p2 is not None and _covers(wf2, basis2, start, start + p2 * 3600):
                wf, oracle, cur, wv, sea_short = wf2, oracle2, cur2, wv2, short2
                t_end = max(t_end, new_end)
                routed_end = _routed_end(oracle, pb, start)
                plan_on_h, split_why, took = p2, why2, True
                basis = _basis(cur, wv, sea_short)
        if not took:
            plan_on_h, split_why = None, "the plan's route runs past the wind data"
    oracle_path = oracle.get("path") or []
    side_paid = _first_beat_side(oracle_path, start_pt, first_mark)
    oracle_hours = oracle.get("total_hours")
    vs_forecast_h = (predicted - oracle_hours) if (predicted and oracle_hours) else None
    if plan_on_h is not None:
        regret_h, regret_kind = plan_on_h - oracle_hours, "same_wind"
        fc_err_h = (plan_on_h - predicted) if predicted else None
    else:
        regret_h, regret_kind, fc_err_h = vs_forecast_h, "vs_forecast", None
    weather = oraclewind.describe(wf, wind_basis, start,
                                  max(t_end, routed_end, start + (plan_on_h or 0) * 3600))
    rec_side = pb.get("recommended")
    variants = [{"side": v.get("id") or v.get("side"), "total_hours": v.get("total_hours"),
                 "share": v.get("share")} for v in (pb.get("variants") or [])]
    winning = next((v for v in variants if v["side"] == side_paid), None)
    return {
        "available": True, "start_epoch": start, "course_id": course_id, "marks": marks,
        "oracle": oracle, "wf": wf, "cur": cur, "wave": wv,
        "oracle_summary": {"total_hours": oracle_hours, "favored_side": side_paid,
                           "route_confidence": oracle.get("route_confidence"), "path": oracle_path,
                           "tacks": oracle.get("tacks")},
        "playbook": {"recommended": rec_side, "predicted_hours": predicted, "variants": variants,
                     "headline": pb.get("headline"), "agreement": pb.get("agreement")},
        "regret": {"hours": regret_h,
                   "minutes": (round(regret_h * 60) if regret_h is not None else None),
                   "side_paid": side_paid, "recommended_side": rec_side,
                   "side_matched": (rec_side == side_paid), "winning_variant": winning,
                   "basis": basis,
                   # #404: `minutes` is the route call alone when kind is "same_wind"
                   "kind": regret_kind,
                   "plan_on_actual_hours": (round(plan_on_h, 3) if plan_on_h is not None else None),
                   "forecast_error_minutes": (round(fc_err_h * 60) if fc_err_h is not None
                                              else None),
                   "vs_forecast_minutes": (round(vs_forecast_h * 60) if vs_forecast_h is not None
                                           else None),
                   # only the analyses are the wind that blew; on a forecast this "error"
                   # is the difference between two forecasts (Codex on #412)
                   # "rough": analyses with forecast frames between them (GFS, Codex on #430)
                   "forecast_check": ("two_forecasts" if wind_basis != "analyses" else
                                      "rough" if _rough_analyses(wf) else "real"),
                   "split_note": None if plan_on_h is not None else (
                       f"Time lost includes {_fc_words(wind_basis)}: {split_why}.")},
        "windfield": {**wf.status(), "basis": wind_basis},
        "weather": weather,
        "caveat": _caveat(wind_basis, basis, plan_on_h is None and split_why,
                          rough=_rough_analyses(wf)),
    }


def _fc_words(wind_basis):
    """What the ETA gap measures: forecast error only against the analyses."""
    return ("forecast error" if wind_basis == "analyses"
            else "the difference between two forecasts")


def _caveat(wind_basis, basis, split_why=None, rough=False):
    """The tactics caveat: what weather the best route used, then what time lost leaves out."""
    if wind_basis == "analyses" and rough:
        text = ("The best route uses the models' own analyses, with short forecasts between them: "
                "close to the wind that really blew.")
    elif wind_basis == "analyses":
        text = ("The best route uses the models' own analyses, the closest to the wind that "
                "really blew.")
    elif wind_basis == "archive":
        text = ("The best route uses the forecast from the start, not the wind that really "
                "blew. Speed scores use the boat's own instruments.")
    else:
        text = "The best route uses the best forecast available, not the wind that really blew."
    if split_why:
        text += f" Time lost includes {_fc_words(wind_basis)}: {split_why}."
    return text + (" " + basis["note"] if basis["note"] else "")


def _score_actual_track(t, oracle, marks, start_epoch, wf=None, cur=None, wave=None,
                        wave_coeffs=_ACTIVE, boat=_ACTIVE):
    """Score the recording against the oracle line (helm execution) — and, with no oracle at all,
    against the boat's own polar alone. `cur` (the actual-current field) lets the polar%/bins use
    speed-through-water, so a measured >100% reflects real boat speed rather than a fair tide.
    `wave` (the actual sea-state field) separates the flat-water helm number from the seaway (so
    helm_factor refinement doesn't double-count waves). A no-track default keeps the slot honest."""
    if not t or not t.get("fixes"):
        return {"available": False,
                "note": "No boat track for this recording. Load the boat's log or upload a GPX."}
    from . import polars as POL
    from shared import boat_polar as BP
    # the debrief boat's OWN polar (#303): "% of polar" against another boat's is meaningless
    bpol = boats.polar_for(boats.active_boat() if boat is _ACTIVE else boat)
    if not POL.polars_stw(bpol):
        return {"available": False, "note": BP.NO_POLAR}
    try:
        scored = track.score_track(t, oracle, marks, start_epoch, wf=wf, polars=POL.polars_stw(bpol),
                                   cur=cur, wave=wave,
                                   wave_coeffs=(boats.active_wave_coeffs()
                                                if wave_coeffs is _ACTIVE else wave_coeffs))
        # Boat-log tracks know the window they were cut to (derived vs the ⏺ LOG button). Every
        # number above is a number ABOUT that window, so it travels with them.
        if t.get("window"):
            scored = {**scored, "window": t["window"]}
            # A recording that ENDED before the gun is not this race — Bayview 2026 carries the
            # Jul 15 practice sail under the race's id. Its bins are real (they read the
            # instruments); its tactics metrics compare a different day with the race oracle.
            end = (t["window"] or {}).get("end_ts")
            if end is not None and start_epoch and end < start_epoch:
                days = (start_epoch - end) / 86400.0
                scored["caveats"] = list(scored.get("caveats") or []) + [
                    f"this recording ended {days:.1f} day(s) BEFORE the gun — a practice or delivery "
                    "sail under this race's id. Time-behind, XTE, side and regret compare it with the "
                    "race oracle and mean nothing here; the polar/helm bins are the boat's measured "
                    "speed and stand."]
                scored["predates_gun"] = True
        return scored
    except Exception as e:
        return {"available": False, "note": f"track scoring failed: {type(e).__name__}"}


def _performance_critique(r):
    """The critique when there was no plan to judge — speed, not tactics. Says what the boat did
    against its own polar and points at the refinement, and never invents a side that paid."""
    at = r.get("actual_track") or {}
    if not at.get("available"):
        return {"assessment": r.get("tactics_note") or "Nothing to score.", "key_lesson": "",
                "proposed_learnings": "", "brain_edit": "", "boat_model_note": "",
                "model": "deterministic"}
    pol, helm = at.get("polar_pct"), at.get("helm_pct")
    nbins = len(at.get("perf_bins") or [])
    hrs = at.get("elapsed_hours")
    bits = [f"boat speed vs polar {pol}%" if pol is not None else None,
            f"{at['polar_samples']} readings" if at.get("polar_samples") else None,
            f"{nbins} measured points for the boat model" if nbins else None]
    assess = (f"Performance debrief over {hrs:.1f} h" if hrs else "Performance debrief") + \
             ((": " + ", ".join(b for b in bits if b) + ".") if any(bits) else ".")
    if at.get("trust", {}).get("refused_samples"):
        assess += (f" {at['trust']['refused_samples']} reading(s) were left out of the learning "
                   f"on {', '.join(at['trust'].get('refused_channels') or ['a sensor'])}: "
                   "the instruments disagreed there.")
    assess += (" Practice sail, no race, so nothing here judges the tactics." if r.get("no_race")
               else " No locked race plan, so nothing here judges the tactics.")
    lesson = ""
    if helm is not None:
        lesson = (f"The boat sailed {helm}% of Polar (no waves) over this recording: "
                  + ("above the cert: the rating is soft where that came from."
                     if helm > 100 else "the gap is the coaching target."))
    return {"assessment": assess, "key_lesson": lesson,
            "proposed_learnings": (f"[{r.get('race_name')}] {hrs:.1f} h recording, boat speed vs polar {pol}%"
                                   f"; {nbins} measured points saved." if hrs and pol else ""),
            "brain_edit": "",
            "boat_model_note": (f"{nbins} measured points saved. Review the suggestion in "
                                "Sail settings before it changes the boat model." if nbins else ""),
            "model": "deterministic"}


def _deterministic_critique(r):
    if not r.get("tactics_available"):
        return _performance_critique(r)
    reg = r["regret"]
    matched = reg["side_matched"]
    side_paid, rec = reg["side_paid"], reg["recommended_side"]
    mins = reg["minutes"]
    same_wind = reg.get("kind") == "same_wind"
    fc = reg.get("forecast_error_minutes") if same_wind else None
    fc_real = reg.get("forecast_check", "real") in ("real", "rough")
    if matched:
        assess = (f"The plan's recommended side ({rec}) is the side the wind ended up favoring. "
                  "The pre-race read held up.")
        lesson = f"Recommended {rec} and {rec} paid — the high-agreement call was right; keep that read."
    else:
        assess = (f"The plan recommended {rec} but the wind favored {side_paid}. The pre-race forecast "
                  "pointed the other way" + (
                      "." if mins is None else
                      f" — on the same wind its route was about the same as the best." if
                      same_wind and abs(mins) < 1 else
                      f" — on the same wind its route was about {abs(mins)} min "
                      + ("slower" if mins > 0 else "faster") + " than the best."
                      if same_wind else
                      f" — about {abs(mins)} min slower than the best route in hindsight."))
        if mins is not None and (reg.get("basis") or {}).get("note"):
            assess += " " + reg["basis"]["note"]
        lesson = (f"{side_paid} paid, not the recommended {rec}. Watch the first-beat trigger more "
                  f"closely next time; the switch to {side_paid} should have come.")
    if fc is not None and abs(fc) >= 1:
        if fc_real:
            assess += (f" The forecast was off too: the plan's route took {abs(fc)} min "
                       + ("longer" if fc > 0 else "less") + " on the real wind than forecast.")
        else:
            assess += (f" On the forecast the best route used (not the real wind) the plan's route "
                       f"took {abs(fc)} min " + ("longer" if fc > 0 else "less")
                       + " than on its own forecast.")
    _b = reg.get("basis")              # older reports carry no basis: say nothing about it
    _lacks = [n for n in ("current", "waves") if _b and not _b.get(n)]
    at = r.get("actual_track") or {}
    note = ""
    if at.get("available"):
        bits = []
        if at.get("time_behind_optimal_min") is not None:
            bits.append(f"{at['time_behind_optimal_min']} min behind the best route in hindsight")
        if at.get("extra_distance_pct") is not None:
            bits.append(f"{at['extra_distance_pct']}% extra distance")
        if at.get("polar_pct") is not None:
            bits.append(f"boat speed vs polar {at['polar_pct']}%")
        if at.get("wave_corrected") and at.get("helm_pct") is not None \
                and (at["helm_pct"] - (at.get("polar_pct") or 0)) >= 3:
            bits.append(f"~{at['helm_pct']}% of Polar with the waves taken out (~{at.get('sea_state_hs_mean', 0)} m "
                        "waves cost the rest)")
        if at.get("side_worked"):
            sw = at["side_worked"]
            bits.append(f"worked the {sw} side" + (" (= the side that paid)" if sw == side_paid else f", paid was {side_paid}"))
        if bits:
            note = " Boat track: " + ", ".join(bits) + "."
        assess += note
    return {"assessment": assess, "key_lesson": lesson,
            "proposed_learnings": f"[{r['race_name']}] First beat: {side_paid} paid"
                                  + (f" (recommended {rec})" if not matched else "")
                                  + ((f"; route cost ~{mins} min on the same wind" if same_wind
                                      else f"; ~{mins} min behind the best route")
                                     if mins is not None else "")
                                  + ((f"; forecast off by {fc} min" if fc_real
                                      else f"; {fc} min between two forecasts") if fc else "")
                                  + (f" (without {' and '.join(_lacks)})"
                                     if mins is not None and _lacks else "")
                                  + (" (today's boat settings)"
                                     if mins is not None and _b and _b.get("boat") == "now" else "")
                                  + "."
                                  + (f" Sailed {at['extra_distance_pct']}% extra distance, boat speed vs polar {at.get('polar_pct','?')}%."
                                     if at.get("available") and at.get("extra_distance_pct") is not None else ""),
            "brain_edit": ("Tighten the first-beat side trigger — bias toward switching when early "
                           f"pressure shows on the {side_paid} side.") if not matched else
                          "Keep the current first-beat read; it matched the outcome.",
            "boat_model_note": ("~%d%% of Polar with the waves taken out. Consider moving the "
                                "boat's %% of Polar toward that; review trim and steering."
                                % (at.get("helm_pct") or at.get("polar_pct")))
                                if (at.get("available") and (at.get("helm_pct") or at.get("polar_pct"))
                                    and (at.get("helm_pct") or at.get("polar_pct")) < 92) else "",
            "model": "deterministic"}


def _critique(r):
    if not API_KEY:
        return None
    at = r.get("actual_track") or {}
    tactics = bool(r.get("tactics_available"))
    facts = {"race": r["race_name"]}
    if tactics:
        facts.update({"playbook": r["playbook"],
                      "oracle": {"favored_side": r["oracle"]["favored_side"],
                                 "total_hours": r["oracle"]["total_hours"]},
                      "regret": r["regret"], "caveat": r["caveat"],
                      "oracle_weather": {k: (r.get("oracle_weather") or {}).get(k)
                                         for k in ("kind", "summary", "note", "vs_log")}})
    else:
        facts["no_playbook"] = r.get("tactics_note")
        facts["perf_cells"] = len(at.get("perf_bins") or [])
        facts["trust"] = at.get("trust")
    if at.get("available"):
        facts["actual_track"] = {k: at.get(k) for k in (
            "source", "elapsed_hours", "time_behind_optimal_min", "sailed_nm", "optimal_nm",
            "extra_distance_pct", "xte_mean_nm", "xte_p90_nm", "xte_max_nm", "side_worked",
            "polar_pct", "helm_pct", "sea_state_hs_mean", "wave_corrected", "polar_samples")}
    perf_system = (
        "You are an expert yacht-racing coach running a POST-RACE PERFORMANCE debrief. There was no "
        "frozen pre-race playbook, so you have NO tactical plan and NO oracle route: say nothing "
        "about which side paid, about regret, or about the strategy — you cannot know. What you have "
        "is the boat's own recorded track scored against its ORC polar: polar_pct (% of the "
        "flat-water polar achieved), helm_pct (the same with the sea-state loss divided back out, "
        "when wave_corrected), elapsed_hours, sailed_nm, and the count of measured (TWS,TWA) cells "
        "archived for the boat model. `trust` reports samples REFUSED from the learning inputs "
        "because the instruments contradicted each other — mention it if any were. Separate helm "
        "execution from conditions. A >100% of polar is real when the current was corrected (a soft "
        "rating), not a mistake. Be concrete, concise, no preamble. Return STRICT JSON only with "
        "keys: assessment (2-3 sentences on the speed the boat showed), key_lesson (one sentence), "
        "proposed_learnings (one bullet for the boat's Learnings), brain_edit (empty string — there "
        "is no plan to adjust), boat_model_note (what the measured cells suggest for the polar/helm "
        "refinement, else empty string). " + PLAIN_WORDS_PROMPT)
    system = (
        "You are an expert yacht-racing coach running a POST-RACE DEBRIEF (the judge loop). You are "
        "given the frozen pre-race PLAYBOOK we carried (recommended first-beat side + variants) and the "
        "ORACLE result — the hindsight-optimal route on the wind that actually blew (which side paid, "
        "the optimal time) — plus the REGRET (plan vs perfect foresight). The oracle sails the same boat model and "
        "the same current and waves as the boat did, so regret carries no sea-state-model or boat-model "
        "difference. When regret.kind is 'same_wind', regret.minutes is the plan's OWN route re-timed "
        "on the oracle wind minus the oracle route: the route call alone, forecast error removed; "
        "regret.forecast_error_minutes is how much longer (+) or shorter (-) the plan's route took on "
        "that wind than its forecast said: forecast error, not the crew's call. Keep the two apart. "
        "That is real forecast error ONLY when regret.forecast_check is 'real' (analyses), or "
        "rough forecast error when it is 'rough' (analyses with short forecasts between them); "
        "when it is 'two_forecasts' the oracle wind is itself a forecast, so call it the difference "
        "between two forecasts and never call that wind the real wind. "
        "When regret.kind is 'vs_forecast' the split was not possible and regret.minutes compares the "
        "plan's FORECAST time with the oracle's time, so it includes forecast error. ORACLE_WEATHER "
        "says which wind the oracle used: 'analyses' (each hour's analysis, closest to what blew), "
        "'archive' (the forecast out at the start: forecast error can't show) or 'live' (the latest "
        "forecast). oracle_weather.vs_log, when available, says how far that wind was from the boat's own "
        "logged wind: tws_diff_kn (typical speed gap), tws_bias_kn (+ = the model had more wind), "
        "twd_diff_deg (typical direction gap). A big gap means trust the regret less; say so in one "
        "plain phrase. If regret.basis.note is set, say what it says when you use the regret number. When ACTUAL_TRACK is present "
        "you also have the boat's REAL sailed track scored vs the oracle line: time_behind_optimal_min, "
        "extra_distance_pct (oversail), XTE off the optimal route, the first-beat side the boat actually "
        "WORKED (vs the side that paid / we recommended), and polar_pct (% of the flat-water polar the "
        "helm achieved). When wave_corrected is true, helm_pct is the FLAT-WATER-EQUIVALENT speed (the "
        "sea-state loss at sea_state_hs_mean divided back out) — so helm_pct > polar_pct means the gap "
        "was the seaway, not the crew; attribute that difference to CONDITIONS. SEPARATE three causes: "
        "tactical (wrong side/strategy), helm execution (low helm_pct, high XTE, oversail = steering/"
        "trim/sail-handling), and conditions/luck (a big polar_pct→helm_pct gap = a rough sea). The boat "
        "NEVER sails the optimal line exactly — these are coaching deltas, not pass/fail; judge PROCESS "
        "not just outcome (a good +EV call that didn't pay is still good). Be concrete, concise, no "
        "preamble. Return STRICT JSON only with keys: assessment (2-3 sentences on what the plan + helm "
        "got right/wrong), key_lesson (one sentence), proposed_learnings (one bullet to add to the "
        "boat's Learnings for the next regatta), brain_edit (a concrete adjustment to the onboard "
        "decision brain — how to weight the first-beat side trigger next time), boat_model_note (any "
        "polar/crossover/helm_factor refinement the track suggests, else empty string). " + PLAIN_WORDS_PROMPT)
    try:
        from . import llm as lab_llm
        txt, model = lab_llm.complete(system if tactics else perf_system,
                                      json.dumps(facts, indent=2), max_tokens=1200)
        if txt.startswith("```"):
            txt = txt.strip("`")
            txt = txt[4:].strip() if txt.lower().startswith("json") else txt
        out = json.loads(txt)
        out["model"] = model
        return out
    except Exception:
        return None


def apply_writeback(race_id, learnings_text):
    """Human-reviewed write-back v1: promote the debrief's Learnings bullet onto the race's
    learnings_notes (carried into the next prep). Deeper write-back (onboard_brain / polars) is staged
    in the report for review."""
    d = store.get_race(race_id)
    if not d:
        return {"saved": False, "note": "unknown race"}
    note = (learnings_text or "").strip()
    if not note:
        return {"saved": False, "note": "nothing to write"}
    existing = (d.get("learnings_notes") or "").strip()
    d["learnings_notes"] = (existing + "\n" + note).strip() if existing else note
    import re
    rid = re.sub(r"[^a-z0-9_-]", "", str(d.get("race_id", "")).lower())
    ingested = os.environ.get("INGESTED_DIR", "/srv/ingested")
    os.makedirs(ingested, exist_ok=True)
    atomicio.write_json(os.path.join(ingested, f"{rid}.json"), d, indent=2)
    return {"saved": True, "learnings_notes": d["learnings_notes"]}

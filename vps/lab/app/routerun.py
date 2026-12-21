"""One full route run: weather → wind field → optimizer → result. Shared by the Lab and the Orin.

The Lab's "Optimize" button (`main._run_optimize`) and the boat's onboard re-route
(`pi/orin/reroute`, issue #124) both call `run_course`. The Lab passes its active boat and its
chart source; the Orin passes the boat profile it carries, its own weather sources (the plume's
GRIB cache first, downloads only within a time budget) and its own obstacle field. Everything the
two share — model-skill weighting, the wind field, current + sea state, the boat overlays, the
optimizer call — lives here once, so a route on the boat is the Lab's route.

Pure: no FastAPI, no labstate. Callers pick the boat and the chart.
"""
from __future__ import annotations

import datetime
import os

from shared import boat_profile

from . import boats, optimizer


def boat_inputs(boat, boat_polar=None, sail_chart=None):
    """The optimizer kwargs that come from a boat profile dict. The polar is the boat's own
    (#303): `boat_polar` when the caller already has it (the Orin's carried one), else resolved
    from the profile (its polar files, else its ORC cert). No boat or no polar → the optimizer
    refuses ("No polar for this boat."), never another boat's polar. The jib change-downs and
    Code 0 band are the sail chart's (#544): `sail_chart` (the one the route follows), else the
    boat's own."""
    b = boat or {}
    return {
        "boat_polar": boat_polar if boat_polar is not None else boats.polar_for(boat),
        "safety_depth": boats.safety_depth_m(boat),
        "jib_crossovers": boats.jib_crossovers(b, sail_chart),
        "sail_config": boats.sail_config(boat, sail_chart),
        "helm_factor": boats.helm_factor(boat),
        "polar_adjustments": boats.polar_adjustments(boat),
        "wave_coeffs": boats.wave_coeffs(boat),
        "tack_cost_s": boats.tack_cost_s(boat),
        "peel_cost_s": boats.peel_cost_s(boat),
        "peel_hold_tol": boats.peel_hold_tol(boat),
        "route_limits": boats.route_limits(boat),      # #474 (the race's override: optimizer)
    }


class _Log(list):
    """A list whose .append also mirrors to on_progress (the job status shows it live)."""

    def __init__(self, on_progress=None):
        super().__init__()
        self._cb = on_progress

    def append(self, msg):
        list.append(self, msg)
        if self._cb:
            try:
                self._cb(msg)
            except Exception:
                pass


def venue_skill(definition, course_id, bbox, start_epoch, models, say=None):
    """The venue's model-skill weighting for this race → (skill, model_weights, model_bias); the
    two drop-ins are None when there is none. ONE implementation for the route run and the
    playbook (#51: the playbook used to route on the plain blend). Best-effort, never raises."""
    say = say or (lambda *_: None)
    try:
        from . import venue as venue_mod, modelskill
        names = [m if isinstance(m, str) else m.name for m in models]
        v = venue_mod.resolve(definition, course_id, bbox=bbox)
        race_date = datetime.datetime.fromtimestamp(start_epoch, datetime.timezone.utc).date()
        skill = (modelskill.venue_weights(v, models=names, race_date=race_date)
                 if v else {"enabled": False})
        if skill.get("enabled"):
            src = skill.get("station") or ""
            if (skill.get("own_skill") or {}).get("used"):     # #383: our log pooled in
                src = (src + " + our log").lstrip(" +")
            say(f"model-skill: {v['key']} via {src} → "
                + ", ".join(f"{m}×{w}" for m, w in skill["model_weights"].items()))
            return skill, skill["model_weights"], skill["model_bias"]
        return skill, None, None
    except Exception as exc:  # noqa: BLE001
        say(f"model-skill: skipped ({exc})")
        return {"enabled": False}, None, None


def run_course(definition, course_id, start_epoch, models, *, ensemble_members=0, avoid=True,
               per_model=False, resolution="auto", use_waves=True, use_current=True,
               on_progress=None, boat=None, chart_source=None, model_skill=True,
               obstacles=None, time_budget_s=None, fallback_tries=None, bbox=None, t_end=None,
               briefing=True, grids=True, on_phase=None, leg_obstacles=None, boat_polar=None,
               offline=False, corrections=None, criticality=False, windfield=None, currents=None,
               seastate=None, speed_scale=1.0, sail_chart=None, chart_compare=False, steps=None):
    """Blocking: build the multi-model wind field, route the course, write the briefing.

    `models` are model names or ModelSource instances (the Orin passes cache-first wrappers).
    `bbox` / `t_end` override the course box and window (the Orin widens the box to the one its
    GRIB cache already holds). `obstacles` is a prebuilt ObstacleField (else the optimizer builds
    one from the course box). `briefing` / `grids` drop the Lab-only extras (the Opus briefing, the
    map's wind/current/sea-state grids). `on_phase(name)` hears "weather" then "routing" (the
    Orin's progress). Lab defaults reproduce the Lab route exactly. `boat_polar` = the boat's
    polar block when the caller holds it (the Orin's, from Deploy); else the profile's own. A boat
    with no polar is refused before any download. `offline` = no internet (the Orin at sea): the
    current and waves asked for are not fetched, and the result says so. `corrections` = manual
    per-model rotate/scale/time-shift (+ fade), applied in the wind field before the blend
    (#384); the result's `corrections` says which were used, in words. `criticality` adds the
    per-leg time-loss grid (#379, opt-in: slower). `windfield` / `currents` / `seastate` = fields
    the caller already built (the Study batch, #378, loads them once for many runs): no download,
    no model-skill pass, and any corrections are the field's own. `speed_scale` multiplies the
    boat's speed (the Study's "Boat 95%"). `sail_chart` = the race-locked sail chart to route on
    (#501; None: none). `chart_compare` also routes the course once on the polar alone, on the
    same loaded fields, to say what the chart costs (`compare_chart`). `steps` = the per-step route
    table (#477); None: with the Lab extras (`grids`), so the Orin never pays for it."""
    from .wind import build_windfield
    from shared.boat_polar import NO_POLAR
    binputs = boat_inputs(boat, boat_polar, sail_chart)
    if speed_scale != 1.0:
        binputs["helm_factor"] = binputs["helm_factor"] * float(speed_scale)
    if not binputs["boat_polar"]:
        return {"available": False, "note": NO_POLAR}
    try:
        bbox = bbox or optimizer.course_bbox(definition, course_id)
    except optimizer.CourseTooWide as exc:
        return {"available": False, "note": str(exc)}
    if not bbox:
        return {"available": False, "note": "No mark positions yet. Fix them in Course & Marks."}
    auto_window = t_end is None and windfield is None     # #473: we sized it, we may resize it
    if t_end is None:
        t_end = start_epoch + optimizer.estimate_hours(
            definition, course_id, polar=binputs["boat_polar"], models=models) * 3600
    log = _Log(on_progress)
    phase = on_phase or (lambda _p: None)
    phase("weather")
    # venue-specific model-skill weighting: weight each model by its measured past accuracy here,
    # de-bias its persistent offset. Best-effort — any failure falls back to the static-priority blend.
    skill, mweights, mbias = (venue_skill(definition, course_id, bbox, start_epoch, models, log.append)
                              if model_skill and windfield is None else ({"enabled": False}, None, None))
    extra = {"corrections": corrections} if corrections else {}   # #384 (only when asked)

    def weather_and_route(t_end, wf=None):
        wf = wf if wf is not None else build_windfield(
            bbox, start_epoch, t_end, models=models,
            ensemble_members=ensemble_members, on_progress=log.append,
            model_weights=mweights, model_bias=mbias, fallback_tries=fallback_tries, **extra)
        if getattr(wf, "corrections", None):
            for line in corr_text(wf):
                log.append("correction: " + line)
        if not wf.loaded:
            return wf, None, None, None
        if currents is not None and seastate is not None:
            cur, waves = currents, seastate
        else:
            cur, waves = sea_fields(bbox, start_epoch, t_end, use_current=use_current,
                                    use_waves=use_waves, offline=offline, say=log.append)
        phase("routing")
        result = optimizer.optimize_course(definition, course_id, start_epoch, wf, avoid=avoid,
                                           source=chart_source, obstacles=obstacles,
                                           leg_obstacles=leg_obstacles,
                                           time_budget_s=time_budget_s, per_model=per_model,
                                           resolution=resolution, cur=cur, waves=waves,
                                           criticality=criticality,
                                           steps=grids if steps is None else steps,
                                           sail_chart=(sail_chart if sail_chart is not None
                                                       else optimizer.KEEP), **binputs)
        return wf, cur, waves, result

    wf, cur, waves, result = weather_and_route(t_end, windfield)
    if result is None:
        return {"available": False, "note": "No forecast could be loaded (not out yet, or no "
                "internet).", "windfield": wf.status(), "log": log}
    # #473: the route outran a window we sized and a model reaches further: load to the route's
    # own ETA + 20% (within the models' reach) and route once more. Never at the cost of the
    # first route: any failure keeps it, with a note.
    try:
        longer = longer_window(wf, result, start_epoch, t_end) if auto_window else None
        if longer:
            log.append(f"Route outran the weather window: loading to {_hm(longer)} and routing again")
            phase("weather")
            got = weather_and_route(longer)
            if reaches_further(result, got[3]):
                wf, cur, waves, result = got
                t_end = longer
            else:
                log.append("Longer weather window didn't reach further: kept the first route")
    except Exception as exc:  # noqa: BLE001
        log.append(f"Longer weather window failed ({type(exc).__name__}): kept the first route")
    if chart_compare and result.get("sail_chart") is not None:
        phase("routing")
        compare_chart(result, lambda: optimizer.optimize_course(
            definition, course_id, start_epoch, wf, avoid=avoid, source=chart_source,
            obstacles=obstacles, leg_obstacles=leg_obstacles, time_budget_s=time_budget_s,
            per_model=False, resolution=resolution, cur=cur, waves=waves,
            emit_exploration=False, sail_chart=None, **binputs), log.append)
    result["current"] = cur.status()
    result["waves"] = waves.status()
    result["model_skill"] = skill                # venue model-skill weights + scorecard (UI panel)
    if getattr(wf, "corrections", None):          # #384: absent = raw forecasts
        result["corrections"] = wf.status().get("corrections")
    if briefing:
        result["briefing"] = optimizer.briefing(result, definition.get("name", ""))
    result["boat"] = boat_profile.summary(boat) if boat else None
    from shared import boat_polar as BP
    result["polar"] = BP.summary(binputs["boat_polar"])       # which polar this route sailed on
    if grids:
        wg = wind_grid(wf, bbox, start_epoch, result.get("finish_epoch", t_end))
        result["wind_grid"] = wg
        if cur.status().get("loaded"):                       # current overlay on the SAME times as wind
            cg = current_grid(cur, wg["bbox"], wg["times"], wg["step_deg"])
            if cg:                                           # only when some cell actually flows
                result["current_grid"] = cg
        if waves.status().get("loaded"):                     # sea-state heatmap on the SAME times as wind
            sg = wave_grid(waves, wg["bbox"], wg["times"], wg["step_deg"])
            if sg:                                           # only when there's meaningful sea state
                result["wave_grid"] = sg
    result["log"] = log
    return result


def compare_chart(result, route_polar, say=None):
    """#501: what the locked sail chart costs against the polar, into `result["sail_chart"]`.

    The same course routed once more on the polar alone (`route_polar()`, on the fields already
    loaded: no second download) and the finish times compared → `cost_min`, `polar_finish_epoch`,
    `text` ("Chart costs 4 min vs polar."). Always, when a chart applies: the chart can push the
    search onto a slower way whose sails it happens to allow, so a route that flew no forbidden
    sail can still have cost time (Codex on #509). A route that doesn't finish (either one) gets
    no number, and says why."""
    say = say or (lambda *_: None)
    sc = result["sail_chart"]
    if not result.get("complete") or not result.get("finish_epoch"):
        sc.update(cost_min=None, compared=False, text="No chart cost: the route doesn't finish.")
        return
    import time as _t
    t0 = _t.time()
    say("sail chart: routing once more on the polar alone, to see what the chart costs")
    try:
        ref = route_polar()
    except Exception as exc:  # noqa: BLE001 — the chart's route stands; only the number is lost
        say(f"sail chart: polar route failed ({type(exc).__name__})")
        ref = None
    sc["compare_s"] = round(_t.time() - t0, 1)
    if not ref or not ref.get("available") or not ref.get("complete") \
            or not ref.get("finish_epoch"):
        sc.update(cost_min=None, compared=True,
                  text="No chart cost: the polar route doesn't finish.")
        return
    from shared import chart_route as CR
    cost = (result["finish_epoch"] - ref["finish_epoch"]) / 60.0
    sc.update(cost_min=round(max(0.0, cost), 1), compared=True,
              polar_finish_epoch=ref["finish_epoch"],
              polar_total_hours=ref.get("total_hours"),
              text=CR.cost_text(max(0.0, cost)))


SECOND_PASS_MARGIN = 1.2      # #473: the reload reaches the first route's ETA x this


def _hm(epoch):
    return f"{datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc):%d %b %H:%MZ}"


def model_reach(wf):
    """The latest valid time any loaded model's run reaches (its cycle + its horizon), or None."""
    from .wind.models import MODELS
    best = None
    for m in getattr(wf, "meta", None) or []:
        cyc, src = m.get("cycle") if isinstance(m, dict) else None, None
        if cyc:
            src = MODELS.get(str(m.get("model") or "").lower())
        if not (cyc and src):
            continue
        try:                    # an Open-Meteo model's cycle is words ("open-meteo … (latest run)")
            c = datetime.datetime.strptime(cyc, "%Y-%m-%d %HZ").replace(
                tzinfo=datetime.timezone.utc)
            t = c.timestamp() + src.horizon_for(c) * 3600.0
        except (TypeError, ValueError):
            continue
        best = t if best is None or t > best else best
    return best


def reaches_further(first, second):
    """Is the second-pass route better covered than the first (Codex on #487)? Available,
    complete if the first was, and either no held end or a later forecast end. A partial reload
    that ends sooner keeps the first route."""
    if not (second and second.get("available")):
        return False
    if first.get("complete", True) and not second.get("complete", True):
        return False
    fe1, fe2 = first.get("forecast_end") or {}, second.get("forecast_end")
    if not fe2:
        return True
    return float(fe2.get("epoch") or 0) > float(fe1.get("epoch") or 0)


def longer_window(wf, result, start_epoch, t_end):
    """#473: the window to reload to (epoch) when the route ran past the forecast's end only
    because the window was too short, and a model reaches further; else None."""
    fe = (result or {}).get("forecast_end")
    finish = (result or {}).get("finish_epoch")
    if not fe or not finish:
        return None
    reach = model_reach(wf)
    if reach is None or reach <= t_end + 3600:
        return None
    want = start_epoch + (float(finish) - start_epoch) * SECOND_PASS_MARGIN
    new_end = min(max(want, float(finish) + 3600), reach)
    return new_end if new_end > t_end + 3600 else None


def sea_fields(bbox, t_start, t_end, *, use_current=True, use_waves=True, offline=False, say=None):
    """→ (current field, wave field) for the route window. Water current and sea state are each
    opt-out per run (compare with vs without); `offline` (the Orin at sea) fetches neither. The
    current comes from the source that covers the area (seasource.pick); a miss or an opt-out is a
    Zero field that says why. The helm factor still applies without waves (it's crew efficiency)."""
    from . import current, seasource, wave
    if not use_current:
        cur = current.ZeroCurrent(seasource.OFF)
    elif offline:
        cur = current.ZeroCurrent(seasource.OFFLINE)
    else:
        cur = current.build_currentfield(bbox, t_start, t_end, on_progress=say)
    if not use_waves:
        waves = wave.ZeroWave(seasource.OFF)
    elif offline:
        waves = wave.ZeroWave(seasource.OFFLINE)
    else:
        waves = wave.build_wavefield(bbox, t_start, t_end, on_progress=say)
    return cur, waves


def corr_text(wf):
    """The manual corrections a wind field carries, one plain line per model (#384)."""
    from .wind import corrections as C
    return C.describe(getattr(wf, "corrections", None))


WIND_GRID_STEP_H = float(os.environ.get("WIND_GRID_STEP_H", "1"))     # forecast frame cadence (hours)
WIND_GRID_MAX_FRAMES = int(os.environ.get("WIND_GRID_MAX_FRAMES", "72"))
WIND_GRID_CELLS = int(os.environ.get("WIND_GRID_CELLS", "16"))


def wind_grid(wf, bbox, start_epoch, finish_epoch, n_cells=WIND_GRID_CELLS):
    """Multi-time wind-field grid for the map overlay + forecast time slider ([C]).

    Sampled at HOURLY (`WIND_GRID_STEP_H`) steps across the route window (capped at
    `WIND_GRID_MAX_FRAMES`); ~`n_cells` cells across the bbox. The slider scrubs the frames + moves
    the boat marker; each point carries confidence (model agreement) for the fuzzy-adherence shading."""
    n, s, w, e = bbox
    step = max(0.05, max(n - s, e - w) / n_cells)
    span = max(1.0, float(finish_epoch) - float(start_epoch))
    step_s = max(900.0, WIND_GRID_STEP_H * 3600.0)               # >= 15 min between frames
    if span / step_s + 1 > WIND_GRID_MAX_FRAMES:                 # #473: a long route spreads its
        step_s = span / (WIND_GRID_MAX_FRAMES - 1)               # frames to the finish
    n_times = min(WIND_GRID_MAX_FRAMES, max(2, int(span / step_s) + 1))
    times = [round(start_epoch + min(span, i * step_s)) for i in range(n_times)]
    if times[-1] < round(start_epoch + span):
        times.append(round(start_epoch + span))                  # always include the finish time
    frames = [on_route_frame(wf.sample_grid(t, step, bbox), bbox) for t in times]
    return {"step_deg": round(step, 3), "step_h": round(step_s / 3600.0, 2), "bbox": [n, s, w, e],
            "times": times, "frames": frames}


def on_route_frame(points, bbox):
    """Grid points [{lat, lon, ...}] on the route's longitude axis (#438). Across 180° the route
    runs past 180 (west in -180..180, east = west + width), while the fields sample in
    -180..180; a point west of the box moves +360 so the barbs draw beside the route, not on the
    other copy of the world. A box near -180 padded past it (west < -180, e.g. -180.4..-178.9):
    a point east of the box moves -360 the same way (#440). Any other box: the points unchanged."""
    n, s, w, e = bbox
    if w < -180.0 and w <= e:
        return [dict(p, lon=round(p["lon"] - 360.0, 4)) if p.get("lon") is not None
                and p["lon"] > e else p for p in points]
    if not (w > e or e > 180.0):
        return points
    return [dict(p, lon=round(p["lon"] + 360.0, 4)) if p.get("lon") is not None and p["lon"] < w
            else p for p in points]


def current_grid(cur, bbox, times, step):
    """Set/drift grid for the map's CURRENT overlay (routing fidelity 2d follow-up), on the SAME bbox +
    times as `wind_grid` so one slider scrubs both. Returns None when nothing flows (drift < 0.05 kn
    everywhere) so a no-current race draws no overlay. Frames mirror the wind frames' lattice."""
    frames = [on_route_frame(cur.sample_grid(t, step, bbox), bbox) for t in times]
    peak = max((c.get("drift", 0.0) for fr in frames for c in fr), default=0.0)
    if peak < 0.05:
        return None
    return {"step_deg": step, "bbox": bbox, "times": times, "frames": frames,
            "peak_drift_kn": round(peak, 2)}


WAVE_GRID_MIN_HS = float(os.environ.get("WAVE_GRID_MIN_HS", "0.25"))   # below this = effectively flat


def wave_grid(waves, bbox, times, step):
    """Significant-wave-height grid for the map's SEA-STATE heatmap (realized-speed follow-up), on the
    SAME bbox + times as `wind_grid` so one slider scrubs wind/current/waves together. Returns None
    when the sea is effectively flat (peak Hs < `WAVE_GRID_MIN_HS`) so a calm day draws no overlay."""
    frames = [on_route_frame(waves.sample_grid(t, step, bbox), bbox) for t in times]
    peak = max((c.get("hs", 0.0) for fr in frames for c in fr), default=0.0)
    if peak < WAVE_GRID_MIN_HS:
        return None
    return {"step_deg": step, "bbox": bbox, "times": times, "frames": frames,
            "peak_hs_m": round(peak, 1)}

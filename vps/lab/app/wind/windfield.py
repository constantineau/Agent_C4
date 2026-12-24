"""WindField — the multi-model, blended wind field the optimizer routes through.

`build_windfield(bbox, t_start, t_end, models, ...)` ingests each selected model's 10 m wind over
the race bbox + time window into per-(model, member) frame series. `WindField.wind_at(lat, lon,
epoch)` then samples every series (bilinear/nearest in space, linear in time), blends them by model
priority into one (tws_kn, twd_deg), and — crucially — reports the SPREAD across models/members as
a confidence (the fuzzy-adherence principle: models disagree → lower confidence → the optimizer and
the strategy card should be more conservative).

Drop-in for the agent's `weather.wind_at`, so the isochrone optimizer can route through it
unchanged. Ingestion is best-effort: a model/field that isn't posted yet is skipped, and the field
still works on whatever did load (degrades to fewer models, honestly reflected in the spread).
"""
from __future__ import annotations

import datetime as dt
import math
import os

from . import corrections as corr_mod
from . import grib
from .models import MODELS, DEFAULT_MODELS, NOT_HERE, ModelSource

KN_PER_MS = grib.KN_PER_MS
MAX_FRAMES_PER_MEMBER = 64        # safety cap on downloads per series
CYCLE_FALLBACK_TRIES = int(os.environ.get("GRIB_CYCLE_FALLBACK", "2"))   # step back N cycles if sparse
MIN_FRAME_FRAC = float(os.environ.get("GRIB_MIN_FRAME_FRAC", "0.5"))     # "enough coverage" threshold
_PAD = 3 * 3600                  # keep frames just outside the window so we can bracket the ends
EDGE_HOLD_S = 3 * 3600           # a one-frame series counts this far either side of its frame


def _debias_uv(u, v, speed_bias_kn, dir_bias_deg):
    """Remove a model's measured bias (venue-skill Phase 2) from a wind vector before blending.
    `speed_bias_kn` = model − obs speed (kn); `dir_bias_deg` = model − obs veer (deg). u,v are m/s."""
    tws_kn, twd = grib.uv_to_tws_twd(u, v)         # m/s -> (kn, FROM deg)
    tws_kn = max(0.0, tws_kn - speed_bias_kn)
    twd = (twd - dir_bias_deg) % 360.0
    tws_ms = tws_kn / KN_PER_MS
    rad = math.radians(twd)
    return (-tws_ms * math.sin(rad), -tws_ms * math.cos(rad))   # FROM-bearing -> (u_east, v_north) m/s


def _members_for(source, ensemble_members):
    if source.kind == "ensemble":
        return [] if ensemble_members <= 0 else list(source.members[:ensemble_members])
    return ["det"]


def _fhrs_for_cycle(source, cycle, t_start, t_end):
    """The forecast-hours of `source` from `cycle` that fall inside [t_start, t_end] (+pad), capped
    at the horizon this cycle actually reaches (per-cycle — HRRR's off-synoptic cycles stop at 18 h)."""
    return _pick_fhrs(source, cycle, t_start, t_end)[0]


# #473: a long window is thinned, not cut: frames every 1 h for the first 48 h of the window, 3 h
# to 120 h, 6 h beyond; still over the budget, the coarser 3/6/12 h. Only past that is it cut.
THIN_TIERS = ((1.0, 3.0, 6.0), (3.0, 6.0, 12.0))


def thin(items, offset_h, budget, tiers=THIN_TIERS):
    """Up to `budget` of `items` (sorted by time), spaced by how far into the window they are.
    `offset_h(item)` = hours from the window start. The first and the last item are always kept,
    so the result still brackets both ends. All of them when they fit; None when even the
    coarsest tier is over the budget (the caller cuts)."""
    items = list(items)
    if len(items) <= budget:
        return items
    for near, mid, far in tiers:
        kept = [items[0]]
        for it in items[1:-1]:
            off = offset_h(it)
            gap = near if off <= 48.0 else mid if off <= 120.0 else far
            if off - offset_h(kept[-1]) >= gap - 1e-6:
                kept.append(it)
        kept.append(items[-1])
        if len(kept) <= budget:
            return kept
    return None


def _pick_fhrs(source, cycle, t_start, t_end):
    """→ (fhrs, capped_until). Over MAX_FRAMES_PER_MEMBER, the cap is spent on the window the
    route needs: the pad goes first (one frame either side is kept to bracket the ends); if the
    window is still too long it is thinned (`thin`, #473); only if even that is over the cap, the
    first frames are kept and `capped_until` is the valid time of the last one (the model drops
    out after it: the caller says so). Else None."""
    horizon = math.ceil((t_end - cycle.timestamp()) / 3600.0) + source.fhr_step
    horizon = min(max(horizon, source.fhr_step), source.horizon_for(cycle))
    fhrs = [f for f in source.fhrs(horizon)
            if t_start - _PAD <= source.valid_time(cycle, f) <= t_end + _PAD]
    if len(fhrs) <= MAX_FRAMES_PER_MEMBER:
        return fhrs, None
    inside = [f for f in fhrs if t_start <= source.valid_time(cycle, f) <= t_end]
    if inside:                                     # #384: trim the pad, keep one bracket frame
        i0, i1 = fhrs.index(inside[0]), fhrs.index(inside[-1])
        fhrs = fhrs[max(0, i0 - 1):i1 + 2]
    if len(fhrs) <= MAX_FRAMES_PER_MEMBER:
        return fhrs, None
    thinned = thin(fhrs, lambda f: (source.valid_time(cycle, f) - t_start) / 3600.0,
                   MAX_FRAMES_PER_MEMBER)
    if thinned is not None:
        return thinned, None
    fhrs = fhrs[:MAX_FRAMES_PER_MEMBER]
    return fhrs, source.valid_time(cycle, fhrs[-1])


def _load_model(source, bbox, t_start, t_end, members, on_progress, parser=None, fallback_tries=None,
                corr=None, route=None):
    """Ingest one model's frame-series with CYCLE-FALLBACK: if the freshest cycle is too sparse (not
    fully posted yet) step back a cycle and retry, up to CYCLE_FALLBACK_TRIES. Returns (series, meta).

    `parser` (an IsolatedGribParser) runs the cfgrib parse out-of-process so a native segfault on a
    frame is survived (that frame is skipped, like any other unreadable one) instead of crashing.
    `fallback_tries` (None → CYCLE_FALLBACK_TRIES): how many older cycles to try when sparse. The
    Orin's offline re-route passes 0 — it already picked the best cycle it has on disk.
    `corr` / `route` (#401): the model's manual correction and the unshifted route (t0, t1) when
    [t_start, t_end] is widened for a time shift; notes then speak in route time."""
    tries = CYCLE_FALLBACK_TRIES if fallback_tries is None else int(fallback_tries)
    need_h = max(0, math.ceil((t_end - dt.datetime.now(dt.timezone.utc).timestamp()) / 3600.0))
    cycle = source.pick_cycle(min_horizon_h=need_h)
    r0, r1 = route or (t_start, t_end)
    shift = (corr or {}).get("shift_h") or 0.0
    series, loaded, expected, fallbacks = {}, 0, 0, 0
    for attempt in range(tries + 1):
        fhrs, capped_until = _pick_fhrs(source, cycle, t_start, t_end)
        expected = len(fhrs) * max(1, len(members))
        series, loaded = {}, 0
        for member in members:
            frames = []
            for fhr in fhrs:
                path = source.fetch(cycle, fhr, member, bbox)
                if not path:
                    continue
                try:
                    frames.append(grib.GribFrame.from_file(
                        path, source.name, member, source.valid_time(cycle, fhr),
                        parser=parser).crop(bbox))
                except Exception:
                    continue
            if frames:
                frames.sort(key=lambda fr: fr.valid_time)
                series[(source.name, member)] = frames
                loaded += len(frames)
        if expected == 0 or loaded >= MIN_FRAME_FRAC * expected or attempt == tries:
            break
        if on_progress:
            on_progress(f"{source.name}: sparse ({loaded}/{expected}) — retrying previous cycle")
        cycle = source.prev_cycle(cycle)
        fallbacks += 1
    meta = {"model": source.name, "cycle": cycle.strftime("%Y-%m-%d %HZ"),
            # members: asked for; members_loaded: the runs that gave frames (#602: what agreement counts)
            "members": len(members), "members_loaded": len(series), "frames": loaded, "expected_frames": expected,
            "cycle_fallbacks": fallbacks, "priority": source.priority, "kind": source.kind}
    # #401: the cap is a forecast time; say it in route time. #453: a fast − fade can read past
    # it at the start, come back under it and pass it again: the first loss and any return said.
    gaps = corr_mod.gaps_past(corr, capped_until, r0, r1) if capped_until is not None else []
    if gaps:                          # said, like an ended forecast
        meta["capped_until"] = gaps[0][0]
        meta["cap_note"] = (f"{str(source.name).upper()}: only {MAX_FRAMES_PER_MEMBER} forecast "
                            f"hours loaded, so " + _gaps_said(gaps))
        if on_progress:
            on_progress(meta["cap_note"])
    # #401: a + shift reads the model before its run time (no frames there). Said in route time
    # from the faded sampling, so a shift that has faded out by the route start says nothing.
    starts = corr_mod.route_epoch(corr, cycle.timestamp(), r0) if shift > 0 else r0
    if starts > r0:
        meta["shift_note"] = (f"{str(source.name).upper()}: its forecast run doesn't cover the "
                              f"{shift:g} h shift, so " + (f"it starts at {_hm(starts)}" if starts < r1
                                              else "no wind on this route"))
        if on_progress:
            on_progress(meta["shift_note"])
    if on_progress:
        tail = f" (after {fallbacks} cycle-fallback)" if fallbacks else ""
        on_progress(f"{source.name}: {loaded}/{expected} frames @ {cycle:%Y-%m-%d %HZ}{tail}")
    return series, meta


def _gaps_said(gaps):
    """'no wind 08:00Z to 08:36Z, then it stops at 11:00Z' from gaps_past's stretches."""
    parts = [f"no wind {_hm(a)} to {_hm(b)}" if b is not None else f"it stops at {_hm(a)}"
             for a, b in gaps]
    return ", then ".join(parts)


def _hm(epoch):
    return f"{dt.datetime.fromtimestamp(epoch, dt.timezone.utc):%d %b %H:%MZ}"


def not_here_meta(source):
    """The meta row for a model left out because the race is outside its area (#309)."""
    return {"model": source.name, "cycle": None, "members": 0, "frames": 0, "expected_frames": 0,
            "cycle_fallbacks": 0, "priority": source.priority, "kind": source.kind,
            "skipped": NOT_HERE, "note": source.not_here_note()}


def coverage_notes(meta):
    """Plain notes for the models a wind field left out as outside their area, e.g.
    "HRRR: not here (US only).", and for a model the frame cap cut short before the route's end
    (it drops out of the blend after that; past every model's end the route is marked held).
    Empty when every model asked for covers the race."""
    return ([m["note"] + "." for m in (meta or [])
             if isinstance(m, dict) and m.get("skipped") == NOT_HERE and m.get("note")]
            + [m[k] + "." for m in (meta or [])     # a model cut short by the frame cap, or
               for k in ("cap_note", "shift_note")    # a + time shift its run doesn't cover (#401)
               if isinstance(m, dict) and m.get(k)])


def build_windfield(bbox, t_start: float, t_end: float, models=DEFAULT_MODELS,
                    ensemble_members: int = 0, on_progress=None,
                    model_weights=None, model_bias=None, fallback_tries=None, corrections=None):
    """Ingest the selected models over `bbox` for valid times spanning [t_start, t_end].

    bbox = (north, south, west, east). Returns a WindField. `on_progress(msg)` is called with
    short status strings as each model loads (for UI/log feedback). Per model: picks the freshest
    cycle that reaches the race window, requests only the forecast-hours that cycle actually has, and
    falls back to the previous cycle if the freshest is still too sparse to route on.
    `corrections` = the navigator's manual per-model corrections (#384, `corrections.normalize`)."""
    series = {}                   # (model, member) -> [GribFrame sorted by valid_time]
    meta = []
    corrections = corr_mod.normalize(corrections)
    parser = grib.IsolatedGribParser() if grib.ISOLATE else None   # crash-isolated cfgrib parse (1/build)
    try:
        for name in models:
            # a ModelSource INSTANCE passes through (the retro study injects archive-backed sources
            # pinned to a historical as-of moment; the Orin's re-route wraps the live ones around
            # its GRIB cache); a string resolves from the live registry.
            source = MODELS.get(name) if isinstance(name, str) else name
            if source is None:
                continue
            inside = getattr(source, "covers_bbox", None)
            if inside is not None and not inside(bbox):   # #309: outside the model's area (HRRR
                meta.append(not_here_meta(source))       # off the US): no download, said plainly
                if on_progress:
                    on_progress(source.not_here_note())
                continue
            # #384: a time-shifted model is read earlier/later than the route window, so load it
            # over the model times the route reads (#453: fade applied, so a shift that has faded
            # out doesn't spend the frame cap before the route; the field keeps the route start)
            w0, w1 = corr_mod.sampled_window(corrections.get(str(source.name).lower()),
                                             t_start, t_end)
            if hasattr(source, "load_series"):        # API-grid source (ICON via Open-Meteo) —
                m_series, m_meta = source.load_series(bbox, w0, w1, on_progress)
                series.update(m_series)               # whole-series ingest, no per-frame GRIB fetch
                meta.append(m_meta)
                continue
            members = _members_for(source, ensemble_members)
            m_series, m_meta = _load_model(source, bbox, w0, w1, members, on_progress,
                                           parser=parser, fallback_tries=fallback_tries,
                                           corr=corrections.get(str(source.name).lower()),
                                           route=(t_start, t_end))
            series.update(m_series)
            meta.append(m_meta)
    finally:
        if parser is not None:
            parser.close()
    return WindField(series, meta, bbox, t_start, t_end,
                     model_weights=model_weights, model_bias=model_bias, corrections=corrections)


class WindField:
    def __init__(self, series, meta, bbox, t_start, t_end, model_weights=None, model_bias=None,
                 corrections=None):
        self.series = series          # (model, member) -> [GribFrame]
        self.meta = meta
        self.bbox = bbox
        self.t_start = t_start
        self.t_end = t_end
        # venue-skill weighting (Phase 2): per-model blend-weight multiplier + a (speed_kn, dir_deg)
        # bias to REMOVE from each model before the vector mean. Empty => today's static-priority blend.
        self.model_weights = model_weights or {}
        self.model_bias = model_bias or {}
        # #384: manual per-model rotate/scale/time-shift (+ fade), applied before the blend
        self.corrections = corr_mod.normalize(corrections)

    @property
    def loaded(self) -> bool:
        return any(self.series.values())

    @staticmethod
    def _in_span(frames, epoch):
        """Is `epoch` within one frame step of this series' frames? Past that, the series has
        ended (or not begun): its edge frame is NOT a forecast for that time (#51). Inside that
        step but outside its frames, it only counts when no other series covers the time (#434)."""
        if len(frames) > 1:
            before = frames[1].valid_time - frames[0].valid_time
            after = frames[-1].valid_time - frames[-2].valid_time
        else:
            before = after = EDGE_HOLD_S
        return frames[0].valid_time - before <= epoch <= frames[-1].valid_time + after

    def _series_uv(self, frames, lat, lon, epoch, hold=False):
        """Time-interpolated (u, v) from one frame series at a position, or None. Outside the
        series' own span (more than one frame step past its ends) it is None, unless `hold`:
        then the edge frame stands in (the caller marks that sample as held)."""
        if not frames:
            return None
        if not hold and not self._in_span(frames, epoch):
            return None
        if epoch <= frames[0].valid_time:
            return frames[0].sample_uv(lat, lon)
        if epoch >= frames[-1].valid_time:
            return frames[-1].sample_uv(lat, lon)
        for a, b in zip(frames, frames[1:]):
            if a.valid_time <= epoch <= b.valid_time:
                ua = a.sample_uv(lat, lon)
                ub = b.sample_uv(lat, lon)
                if ua is None or ub is None:
                    return ua or ub
                f = (epoch - a.valid_time) / max(1.0, b.valid_time - a.valid_time)
                return (ua[0] + (ub[0] - ua[0]) * f, ua[1] + (ub[1] - ua[1]) * f)
        return None

    def detail_at(self, lat: float, lon: float, epoch: float):
        """Blended wind + per-member spread/confidence at a position/time, or None.

        Only models whose forecast reaches `epoch` blend (an ended model's last frame used to keep
        blending for the rest of the race, #51). When NO model reaches it, the nearest edge frames
        stand in so the route still has wind, and the result carries `held: True`: the optimizer
        marks that route degraded, never silently."""
        samples, edge_side = self._samples(lat, lon, epoch, hold=False)
        held = False
        if not samples:
            samples, side = self._samples(lat, lon, epoch, hold=True)
            held = bool(samples)
        if not samples:
            return None
        out = self._blend(samples)
        if edge_side and not held:
            # U3a: no model's own frames reach this time; a series' edge frame within one frame
            # step stands in (#434). Not `held` (the route isn't degraded for it), but it isn't a
            # forecast for this time either: the Lab's coverage check counts it with the held.
            out["edge_side"] = edge_side
        if held:
            out["held"] = True
            # which edge stood in, from the series actually used (not every model's bounds):
            # "end" = past its last frame, "start" = before its first
            out["held_side"] = side
        return out

    def _model_epoch(self, model, epoch):
        """The time to sample `model` at for real time `epoch` (its manual time shift, #384)."""
        c = self.corrections.get(model)
        return corr_mod.sample_epoch(c, epoch, self.t_start) if c else epoch

    def _samples(self, lat, lon, epoch, hold):
        """→ (samples, held side or None)."""
        side = None
        items = [(k, fr, self._model_epoch(k[0], epoch)) for k, fr in self.series.items()]
        if hold:
            # stand-in only from the series whose forecast ends (or begins) NEAREST this time: an
            # 18 h model's last frame must not blend into hour 120 beside a 72 h model's
            def gap(fr, e):
                return max(fr[0].valid_time - e, e - fr[-1].valid_time, 0.0)
            # ...among the series that actually cover this POSITION (Codex on #200: a nearer-ending
            # model whose grid misses the boat must not hide a usable one → no wind at all)
            items = [(k, fr, e) for k, fr, e in items
                     if fr and self._series_uv(fr, lat, lon, e, hold=True) is not None]
            if items:
                best = min(gap(fr, e) for _k, fr, e in items)
                items = [(k, fr, e) for k, fr, e in items if gap(fr, e) <= best + 1.0]
                side = "end" if items[0][2] > items[0][1][-1].valid_time else "start"
        samples, edge = [], []        # (u, v, weight, model); edge = one step outside own frames
        edge_side = None
        for (model, _member), frames, e in items:
            uv = self._series_uv(frames, lat, lon, e, hold=hold)
            if uv is None:
                continue
            own = frames[0].valid_time <= e <= frames[-1].valid_time
            out = edge if (not hold and not own) else samples
            if out is edge and edge_side is None:
                edge_side = "end" if e > frames[-1].valid_time else "start"
            u, v = uv
            bias = self.model_bias.get(model)
            if bias:                                  # de-bias this model before it enters the mean
                u, v = _debias_uv(u, v, bias[0], bias[1])
            corr = self.corrections.get(model)
            if corr:                                  # the navigator's manual correction (#384)
                u, v = corr_mod.apply_uv(corr, u, v, epoch, self.t_start)
            src = MODELS.get(model)            # a source not in the registry blends at x1, never raises
            weight = (src.priority if src else 1.0) * self.model_weights.get(model, 1.0)
            out.append((u, v, weight, model))
        # #434: a series one step past its own frames holds its edge frame. It only counts when no
        # series covers this time and place inside its own frames; beside one that does, it drops
        # (the debrief's coverage check asks for the same: every moment inside some own span).
        if samples or hold:
            return samples, side
        return edge, (edge_side if edge else None)

    @staticmethod
    def _blend(samples):
        wsum = sum(s[2] for s in samples) or 1.0
        mu = sum(s[0] * s[2] for s in samples) / wsum
        mv = sum(s[1] * s[2] for s in samples) / wsum
        tws, twd = grib.uv_to_tws_twd(mu, mv)

        tws_each = [math.hypot(u, v) * KN_PER_MS for u, v, *_ in samples]
        n = len(tws_each)
        tws_mean = sum(tws_each) / n
        tws_std = math.sqrt(sum((t - tws_mean) ** 2 for t in tws_each) / n) if n > 1 else 0.0
        # circular spread of direction: mean resultant length of unit wind vectors
        cx = sum(u / max(1e-6, math.hypot(u, v)) for u, v, *_ in samples) / n
        cy = sum(v / max(1e-6, math.hypot(u, v)) for u, v, *_ in samples) / n
        R = min(1.0, math.hypot(cx, cy))
        twd_std_deg = math.degrees(math.sqrt(-2.0 * math.log(R))) if R > 1e-6 else 90.0
        # confidence 0..1: tight when models agree on speed and direction
        conf = max(0.0, min(1.0, 1.0 - tws_std / (0.4 * tws + 4.0) - twd_std_deg / 70.0))
        return {
            "tws": round(tws, 2), "twd": round(twd, 1),
            "tws_spread_kn": round(tws_std, 2), "twd_spread_deg": round(twd_std_deg, 1),
            "confidence": round(conf, 2),
            "n_samples": n, "models": sorted({s[3] for s in samples}),
        }

    def wind_at(self, lat: float, lon: float, epoch: float):
        """(tws_kn, twd_deg) — the drop-in the isochrone optimizer samples."""
        d = self.detail_at(lat, lon, epoch)
        return (d["tws"], d["twd"]) if d else None

    def sample_grid(self, epoch: float, step_deg: float, bbox=None):
        """Sample the blended wind on a lat/lon grid at one time → [{lat,lon,tws,twd,confidence}].

        For the map's wind overlay (barbs rotated by TWD, coloured by TWS, faded by confidence).
        Points with no model coverage are dropped. `bbox`=(n,s,w,e); defaults to the field bbox."""
        n, s, w, e = bbox or self.bbox
        wrap = grib.crosses_180((n, s, w, e))
        if wrap:                              # #434: walk 170..190, report -180..180
            w, e = grib.unwrap_box_lon(w, e)
        step = max(0.02, float(step_deg))
        pts = []
        lat = s
        while lat <= n + 1e-9:
            lon = w
            while lon <= e + 1e-9:
                d = self.detail_at(lat, lon, epoch)
                if d:
                    out_lon = (lon + 180.0) % 360.0 - 180.0 if wrap else lon
                    pts.append({"lat": round(lat, 4), "lon": round(out_lon, 4),
                                "tws": d["tws"], "twd": d["twd"], "confidence": d["confidence"]})
                lon += step
            lat += step
        return pts

    def status(self):
        out = {"loaded": self.loaded, "models": self.meta,
               "window": [round(self.t_start), round(self.t_end)], "bbox": self.bbox,
               "series": len(self.series),
               "total_frames": sum(len(f) for f in self.series.values()),
               "skill_weighted": bool(self.model_weights or self.model_bias)}
        if self.corrections:          # #384: only when asked, so a raw run's status is unchanged
            out["corrections"] = corr_mod.summary(self.corrections,
                                                  {k[0] for k, fr in self.series.items() if fr})
        return out

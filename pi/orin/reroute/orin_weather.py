"""Weather for the onboard re-route: the plume's GRIB cache first, downloads only when allowed.

The Orin's plume service (pi/orin/plume) keeps a GRIB cache in the Lab's own layout (GRIB_CACHE,
one file per model/cycle/forecast-hour/box). The re-route reads that same cache, so there is one
download layer on the boat. The Lab's wind loader (`app.wind.build_windfield`) runs unchanged; it
just gets these wrapped model sources instead of the live ones:

  * `GribSource.fetch` returns the cached file when there is one. Otherwise it downloads, but only
    while the internet is up and the run's download budget lasts (each request is capped too).
  * Offline, `GribSource.pick_cycle` picks the cycle the cache covers best for this run's window
    (newest on a tie), and the caller turns the loader's step-back-a-cycle retry off.
  * `ApiSource` (RRFS/ICON/GEM via Open-Meteo) only runs online, inside the budget. Offline it
    is skipped and named in the warnings ("No forecast from rrfs.").

Cache files are keyed by the exact download box, so the run uses a box the cache already has when
one covers the course (`choose_bbox`): the plume's box (its route + 0.5°) or one a past re-route
used. A wider box than needed costs nothing; the frames are cropped to the course anyway.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import threading
import time

from app.wind import models as M
from app.wind import windfield as WFM

REQUEST_TIMEOUT_S = float(os.environ.get("REROUTE_REQUEST_TIMEOUT_S", "20"))
DOWNLOAD_BUDGET_S = float(os.environ.get("REROUTE_DOWNLOAD_BUDGET_S", "180"))
API_TIMEOUT_S = float(os.environ.get("REROUTE_API_TIMEOUT_S", "60"))   # one RRFS/ICON/GEM load, in all
BOXES_FILE = "boxes.json"        # the boxes past re-routes downloaded for (in REROUTE_DIR)
MAX_BOXES = 8


class Budget:
    """Whether this run may download, and for how long. Shared by every wrapped source."""

    def __init__(self, online, budget_s=DOWNLOAD_BUDGET_S, request_s=REQUEST_TIMEOUT_S,
                 api_s=API_TIMEOUT_S):
        self.online = bool(online)
        self.deadline = time.monotonic() + budget_s
        self.request_s = request_s
        self.api_s = api_s
        self.downloads = 0
        self.exhausted = False

    def left(self):
        return self.deadline - time.monotonic()

    def can_download(self):
        if not self.online:
            return False
        if self.left() <= 0.5:
            self.exhausted = True
            return False
        return True


def _tag(bbox):
    """The cache-file tag the Lab's sources use for a box (ModelSource._cache_path)."""
    return hashlib.md5(repr(bbox).encode()).hexdigest()[:6]


def cached_fhrs(name, member, bbox, cache_dir=None):
    """{cycle datetime: {fhr, ...}} of the files cached for this model, member and box."""
    cache_dir = cache_dir or M.CACHE
    suffix = f"_{_tag(bbox)}.grib2"
    out = {}
    try:
        names = os.listdir(os.path.join(cache_dir, name))
    except OSError:
        return out
    pre = f"{name}_"
    for n in names:
        if not (n.startswith(pre) and n.endswith(suffix)):
            continue
        parts = n[len(pre):-len(suffix)].split("_")       # YYYYMMDDHH, member, fNNN
        if len(parts) != 3 or parts[1] != member or not parts[2].startswith("f"):
            continue
        try:
            cyc = dt.datetime.strptime(parts[0], "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)
            fhr = int(parts[2][1:])
        except ValueError:
            continue
        try:
            if os.path.getsize(os.path.join(cache_dir, name, n)) <= 100:
                continue
        except OSError:
            continue
        out.setdefault(cyc, set()).add(fhr)
    return out


class GribSource:
    """A live GRIB model source behind the cache-first, budgeted rules (see the module doc).
    `alt_boxes`: other cached download boxes that hold this run's box. Their files serve too (the
    loader crops every frame to the course), so the plume's files count even when the run
    downloads for its own box. `window`: the forecast times the route reads (#401: a time-shifted
    model reads before or after the run, fade applied, `corrections.sampled_window`); default the
    run's.
    The cached cycle is picked by the frames in that window; `now` stays the run's start."""

    def __init__(self, src, budget, bbox, t_start, t_end, alt_boxes=(), window=None,
                 download_until=None):
        self._src, self._budget = src, budget
        self._dl_until = download_until   # #473: no live download past this valid time
        self._bbox, self._t0, self._t1 = bbox, t_start, t_end
        self._w0, self._w1 = window or (t_start, t_end)
        self._alt = [tuple(b) for b in alt_boxes if tuple(b) != tuple(bbox) and _contains(b, bbox)]
        self.fell_back_to = None      # the cached cycle used after a live download came out short

    def __getattr__(self, k):
        return getattr(self._src, k)

    def cached(self):
        """{cycle: {fhr}} cached for this model under this run's box or any box holding it."""
        out = {}
        for b in [self._bbox] + self._alt:
            for cyc, fh in cached_fhrs(self._src.name, "det", b).items():
                out.setdefault(cyc, set()).update(fh)
        return out

    def cached_count(self, cyc):
        return len(set(WFM._fhrs_for_cycle(self._src, cyc, self._w0, self._w1))
                   & self.cached().get(cyc, set()))

    def best_cached_cycle(self):
        """The cached cycle with the most frames in this run's window; newest on a tie. None if
        nothing is cached for this box."""
        best = None
        for cyc in self.cached():
            n = self.cached_count(cyc)
            if n and (best is None or (n, cyc) > best):
                best = (n, cyc)
        return best[1] if best else None

    def pick_cycle(self, now=None, min_horizon_h=0):
        # The run's own "now" (its window start), not the wall clock: the job is told what time it
        # is (`job.run(now=...)`), and a replay or test with a fixed now must get the cycle that
        # was freshest then. On the boat the two are the same moment.
        if now is None and self._t0 is not None:
            now = dt.datetime.fromtimestamp(float(self._t0), dt.timezone.utc)
        if self._budget.online:
            return self._src.pick_cycle(now, min_horizon_h=min_horizon_h)
        return self.best_cached_cycle() or self._src.pick_cycle(now, min_horizon_h=min_horizon_h)

    def prev_cycle(self, cycle):
        """The loader found `cycle` too sparse. Online, the next try is the best cycle already
        cached (a failed or unfinished download must never hide a forecast aboard), and the loader
        stays on it: it keeps its LAST attempt, which must not be worse. Nothing cached: the live
        step back."""
        if self._budget.online:
            if self.fell_back_to is not None:
                return self.fell_back_to
            best = self.best_cached_cycle()
            if best is not None:
                self.fell_back_to = best
                return best
        return self._src.prev_cycle(cycle)

    def reach(self, cycle):
        """The last valid time this cycle has on disk inside the run's window (None if none)."""
        want = set(WFM._fhrs_for_cycle(self._src, cycle, self._t0, self._t1))
        have = want & self.cached().get(cycle, set())
        return max((self._src.valid_time(cycle, f) for f in have), default=None)

    def fetch(self, cycle, fhr, member, bbox, timeout=None):
        for b in [bbox] + self._alt:
            path = self._src._cache_path(cycle, fhr, member, b)
            if os.path.exists(path) and os.path.getsize(path) > 100:
                return path
        if not self._budget.can_download():
            return None
        if self._dl_until is not None and self._src.valid_time(cycle, fhr) > self._dl_until:
            return None              # a long window reads what's aboard, downloads only near-term
        try:
            got = self._src.fetch(cycle, fhr, member, bbox,
                                  timeout=min(self._budget.request_s, max(1.0, self._budget.left())))
        except Exception:  # noqa: BLE001 — a failed frame is skipped, like the Lab does
            return None
        if got:
            self._budget.downloads += 1
        return got


class ApiSource:
    """RRFS/ICON/GEM (Open-Meteo): no files to reuse, so online only, inside the budget."""

    def __init__(self, src, budget, download_until=None):
        self._src, self._budget = src, budget
        self._dl_until = download_until   # #473: the request stops here (all of it is network)

    def __getattr__(self, k):
        return getattr(self._src, k)

    def _empty(self, why):
        return {}, {"model": self._src.name, "cycle": None, "members": 1, "frames": 0,
                    "expected_frames": 0, "cycle_fallbacks": 0, "priority": self._src.priority,
                    "kind": self._src.kind, "skipped": why}

    def load_series(self, bbox, t_start, t_end, on_progress=None):
        if not self._budget.can_download():
            if on_progress:
                on_progress(f"{self._src.name}: skipped (offline)")
            return self._empty("offline")
        if self._dl_until is not None and t_end > self._dl_until:
            t_end = max(t_start, self._dl_until)
        box = {}

        def work():
            try:
                box["r"] = self._src.load_series(bbox, t_start, t_end, on_progress)
            except Exception:  # noqa: BLE001
                pass

        th = threading.Thread(target=work, daemon=True)
        th.start()
        # one model's whole API load gets REROUTE_API_TIMEOUT_S, never the rest of the budget
        th.join(max(0.5, min(self._budget.api_s, self._budget.left())))
        if "r" not in box:
            self._budget.exhausted = self._budget.exhausted or self._budget.left() <= 0.5
            return self._empty("timed out" if th.is_alive() else "failed")
        series, meta = box["r"]
        if series:
            self._budget.downloads += 1
        return series, meta


def sources_for(names, budget, bbox, t_start, t_end, known=(), corrections=None,
                download_until=None):
    """Wrapped sources for the model names (unknown names and ensembles are dropped). `known`:
    the other cached boxes; those that hold `bbox` serve files too. `corrections`: the run's
    manual model corrections (#401: a time-shifted model picks its cached cycle by the frames in
    the model times the route reads, fade applied)."""
    corr = WFM.corr_mod.normalize(corrections)
    out = []
    for n in names:
        src = M.MODELS.get(n)
        if src is None or src.kind != "deterministic":
            continue
        out.append(ApiSource(src, budget, download_until) if hasattr(src, "load_series")
                   else GribSource(src, budget, bbox, t_start, t_end, alt_boxes=known,
                                   download_until=download_until,
                                   window=WFM.corr_mod.sampled_window(corr.get(n.lower()),
                                                                      t_start, t_end)))
    return out


def _gap_ok(fhr, gap, step):
    """May a cached series skip `gap` h at forecast hour `fhr`? Up to the coarsest thinning step
    the route itself would use there (windfield.THIN_TIERS), never less than the model's step."""
    near, mid, far = WFM.THIN_TIERS[-1]
    tier = near if fhr <= 48 else mid if fhr <= 120 else far
    return gap <= max(tier, step)


def cached_until(names, bbox, known=(), now=None):
    """How far the forecasts aboard actually run for this box (or a cached box holding it):
    the last valid time of an unbroken cached series, from a frame at or before `now` (or the
    cycle's first frame) with no gap wider than the thinning step. One stray long-range file
    (a lone f240) does not count (Codex on #487: it widened the window and the downloads).
    None if nothing usable is cached."""
    boxes = [tuple(bbox)] + [tuple(b) for b in known if tuple(b) != tuple(bbox) and _contains(b, bbox)]
    best = None
    for n in names:
        src = M.MODELS.get(n)
        step = float(getattr(src, "fhr_step", 3) or 3)
        per_cycle = {}
        for b in boxes:
            for cyc, fhrs in cached_fhrs(n, "det", b).items():
                per_cycle.setdefault(cyc, set()).update(fhrs)
        for cyc, fhrs in per_cycle.items():
            hrs = sorted(fhrs)
            c0 = cyc.timestamp()
            if now is not None:          # the series must start at or before now
                lead = [h for h in hrs if c0 + h * 3600.0 <= now]
                if not lead:
                    continue
                hrs = hrs[hrs.index(lead[-1]):]
            last = hrs[0]
            for h in hrs[1:]:
                if not _gap_ok(last, h - last, step):
                    break
                last = h
            t = c0 + last * 3600.0
            best = t if best is None or t > best else best
    return best


# ---- which box ----------------------------------------------------------------------------------
def _contains(outer, inner, tol=1e-6):
    return (outer[0] >= inner[0] - tol and outer[1] <= inner[1] + tol
            and outer[2] <= inner[2] + tol and outer[3] >= inner[3] - tol)


def _area(b):
    return max(0.0, b[0] - b[1]) * max(0.0, b[3] - b[2])


def _overlap(a, b):
    n, s, w, e = min(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2]), min(a[3], b[3])
    return _area((n, s, w, e)) if n > s and e > w else 0.0


def load_boxes(state_dir):
    try:
        with open(os.path.join(state_dir, BOXES_FILE)) as f:
            return [tuple(float(x) for x in b) for b in json.load(f)][:MAX_BOXES]
    except (OSError, ValueError, TypeError):
        return []


def remember_box(state_dir, bbox):
    """Keep the box this run used, newest first, so the next run can find its files."""
    boxes = [b for b in load_boxes(state_dir) if b != tuple(bbox)]
    boxes.insert(0, tuple(bbox))
    try:
        os.makedirs(state_dir, exist_ok=True)
        tmp = os.path.join(state_dir, BOXES_FILE + ".tmp")
        with open(tmp, "w") as f:
            json.dump([list(b) for b in boxes[:MAX_BOXES]], f)
        os.replace(tmp, os.path.join(state_dir, BOXES_FILE))
    except OSError:
        pass


def choose_bbox(need, known, online):
    """The download box for this run → (bbox, why). The smallest known box that holds the whole
    course box. None does: online → the course box itself (it gets downloaded); offline → the
    known box that overlaps the course most (at least half of it), else the course box."""
    holds = [tuple(b) for b in known if _contains(b, need)]
    if holds:
        return min(holds, key=_area), "cache"
    if online or not known:
        return tuple(need), "course"
    best = max(known, key=lambda b: _overlap(b, need))
    if _overlap(best, need) >= 0.5 * _area(need):
        return tuple(best), "cache (part of the course)"
    return tuple(need), "course"


# ---- what the result says about the weather ---------------------------------------------------
def cycle_epoch(cycle):
    """The Lab's meta cycle string ('2026-11-01 12Z') → epoch, or None (ICON/GEM have none)."""
    try:
        return dt.datetime.strptime(str(cycle), "%Y-%m-%d %HZ").replace(
            tzinfo=dt.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def summarize(status, now, budget, bbox_why, sources=(), requested=()):
    """The weather block of the result: which models and cycles, how old, online or not, which
    requested models gave nothing, how far the forecast reaches, and which models fell back to a
    saved run after a live download came out short."""
    by_name = {getattr(s, "name", None): s for s in sources}
    used, ages, reaches, fell = [], [], [], []
    for m in (status or {}).get("models") or []:
        if not m.get("frames"):
            continue
        ce = cycle_epoch(m.get("cycle"))
        age_h = round((now - ce) / 3600.0, 1) if ce else None
        if age_h is not None:
            ages.append(age_h)
        src = by_name.get(m.get("model"))
        until = None
        if isinstance(src, GribSource) and ce:
            cyc = dt.datetime.fromtimestamp(ce, dt.timezone.utc)
            until = src.reach(cyc)
            if until:
                reaches.append(until)
            if src.fell_back_to is not None and src.fell_back_to == cyc:
                fell.append(m.get("model"))
        elif m.get("last_valid"):                  # an API model (RRFS/ICON/GEM) says how far it reached
            until = float(m["last_valid"])
            reaches.append(until)
        used.append({"model": m.get("model"), "cycle": m.get("cycle"),
                     "cycle_epoch": int(ce) if ce else None, "age_h": age_h,
                     "frames": m.get("frames"), "expected_frames": m.get("expected_frames"),
                     "partial": bool(m.get("expected_frames")
                                     and m.get("frames") < m.get("expected_frames")),
                     "until": int(until) if until else None})
    got = {u["model"] for u in used}
    # #309: a model whose area misses the race (HRRR off the US) is not "missing": it is said in
    # the route's data notes instead ("HRRR: not here (US only).")
    not_here = {m.get("model") for m in (status or {}).get("models") or []
                if m.get("skipped") == M.NOT_HERE}
    api_ok = any((u["model"] not in by_name or not isinstance(by_name[u["model"]], GribSource))
                 and not u["until"] for u in used)
    return {"models": used,
            "missing": [n for n in requested
                        if n not in got and n in by_name and n not in not_here],
            "newest_age_h": min(ages) if ages else None,
            "oldest_age_h": max(ages) if ages else None,
            # past this, every model holds its last frame; unknown when an API model in the
            # blend didn't say how far its series reaches
            "forecast_until": int(max(reaches)) if reaches and not api_ok else None,
            "online": budget.online, "downloads": budget.downloads,
            "download_budget_spent": budget.exhausted,
            "from_cache_after_failed_download": fell,
            "box": bbox_why}

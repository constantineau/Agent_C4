"""Weather model sources for the wind field.

Each `ModelSource` knows one model's public layout (NOMADS GRIB-filter URL or the ECMWF open-data
client), run cadence, forecast-hour grid, availability lag and ensemble membership. The WindField
asks a source to FETCH the 10 m-wind GRIB subset for a (cycle, forecast-hour, member) over the
race bbox; the source returns a local file path (downloading + caching as needed) or None if that
field is not posted yet.

All sources are key-free. Deterministic models (GFS / HRRR / RRFS / ECMWF-HRES) give MODEL spread as
a confidence signal even without ensembles; GEFS / ECMWF-ENS add ENSEMBLE spread and are opt-in
(many members → many downloads). bbox is (north, south, west, east) in decimal degrees.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import os
import threading
import time
import urllib.parse

from .. import atomicio
from . import grib

CACHE = os.environ.get("GRIB_CACHE", "/srv/gribcache")
NOMADS = "https://nomads.ncep.noaa.gov/cgi-bin"

# ECMWF open-data hardening. The ecmwf-opendata client downloads via multiurl.robust, whose default
# retry is maximum_tries=500 / retry_after=120 s — so a single 429 (rate limit) blocks the request
# for minutes (it was hanging /api/optimize past the gateway timeout → an HTML 504 the UI can't parse
# as JSON). We cap those retries and, once ECMWF rate-limits, trip a cooldown so the rest of the
# frames skip instantly and the route just proceeds on the NOMADS models (best-effort, like them).
ECMWF_MAX_TRIES = int(os.environ.get("ECMWF_MAX_TRIES", "2"))        # vs multiurl's 500
ECMWF_RETRY_AFTER = int(os.environ.get("ECMWF_RETRY_AFTER", "5"))    # seconds, vs multiurl's 120
ECMWF_COOLDOWN = float(os.environ.get("ECMWF_COOLDOWN", "600"))      # back off this long after a rate-limit
# HARD wall-clock per ECMWF frame. The ecmwf-opendata Client has no socket timeout we control, so a
# SLOW (not erroring) server hangs the retrieve indefinitely — the 429 cooldown only trips on an
# EXCEPTION, so a hang blew /api/optimize past the gateway. This bounds each fetch: on a hang we trip
# the cooldown so every remaining frame skips instantly and the route proceeds on the NOMADS models.
ECMWF_FETCH_TIMEOUT = float(os.environ.get("ECMWF_FETCH_TIMEOUT", "75"))


def _cap_multiurl_retries():
    """Shrink multiurl.robust's default retry budget (500×120 s) so an ECMWF 429 can't hang the
    request. robust is a shared function object, so patching its defaults caps every caller (the
    index fetch AND the data download). Idempotent + defensive across multiurl versions."""
    try:
        import multiurl
        d = list(getattr(multiurl.robust, "__defaults__", ()) or ())
        if len(d) >= 2 and d[0] != ECMWF_MAX_TRIES:
            d[0], d[1] = ECMWF_MAX_TRIES, ECMWF_RETRY_AFTER
            multiurl.robust.__defaults__ = tuple(d)
    except Exception:
        pass


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _freshest_cycle(now: dt.datetime, cycles, lag_h: float) -> dt.datetime:
    """Most recent valid cycle hour (in `cycles`) whose data should be posted by `now` given `lag_h`."""
    probe = now - dt.timedelta(hours=lag_h)
    for back in range(0, 30):
        c = (probe - dt.timedelta(hours=back)).replace(minute=0, second=0, microsecond=0)
        if c.hour in cycles:
            return c
    return probe.replace(minute=0, second=0, microsecond=0)


def _frange(stop, step, dense_to=None, dense_step=1):
    """Forecast-hour list: dense hourly up to `dense_to`, then `step` to `stop` (inclusive)."""
    hrs, h = [], 0
    while h <= stop:
        hrs.append(h)
        h += dense_step if (dense_to is not None and h < dense_to) else step
    return hrs


class ModelSource:
    name = "base"
    kind = "deterministic"            # or "ensemble"
    cycles = (0, 6, 12, 18)
    lag_h = 4.0                       # typical hours from cycle time to data availability
    horizon_h = 120
    fhr_step = 3                      # forecast-hour spacing we sample for routing
    dense_to = None                   # hours that are available hourly before fhr_step kicks in
    members = ("det",)
    priority = 1.0                    # blend weight (higher = trusted more)
    # Where the model has data (#309): a (south, north, west, east) box, or None for a global
    # model. Approximate is enough: a race inside the box but off the real grid just gets no frames.
    coverage = None
    coverage_label = None             # the plain words for that area, e.g. "US only"

    def covers_point(self, lat, lon) -> bool:
        if self.coverage is None:
            return True
        s, n, w, e = self.coverage
        lon = ((lon + 180.0) % 360.0) - 180.0      # a route across 180° samples at e.g. 181 (#436)
        return s <= lat <= n and w <= lon <= e

    def covers_bbox(self, bbox) -> bool:
        """Does any of the race box bbox=(n, s, w, e) fall inside this model's area?"""
        if self.coverage is None or not bbox:
            return True
        n, s, w, e = bbox
        cs, cn, cw, ce = self.coverage
        if grib.crosses_180(bbox):           # #434: the two halves either side of 180°
            w, e = grib.unwrap_box_lon(w, e)
            return any(not (n < cs or s > cn or ee < cw or ww > ce)
                       for ww, ee in ((w, min(e, 180.0)), (max(w, 180.0) - 360.0, e - 360.0))
                       if ww <= ee)
        return not (n < cs or s > cn or e < cw or w > ce)

    def not_here_note(self) -> str:
        where = f" ({self.coverage_label})" if self.coverage_label else ""
        return f"{self.name.upper()}: not here{where}"

    def fhrs(self, horizon_h: int):
        h = min(horizon_h, self.horizon_h)
        return _frange(h, self.fhr_step, self.dense_to, 1)

    def horizon_for(self, cycle: dt.datetime) -> int:
        """Forecast horizon (h) this model reaches from `cycle`. Cycle-independent by default; HRRR
        overrides (only its synoptic cycles run long)."""
        return self.horizon_h

    def pick_cycle(self, now: dt.datetime | None = None, min_horizon_h: int = 0) -> dt.datetime:
        """Freshest cycle whose data should be posted by `now` (accounting for lag). `min_horizon_h`
        lets a model prefer a longer-reaching cycle for a long race (used by HRRR)."""
        return _freshest_cycle(now or _utcnow(), self.cycles, self.lag_h)

    def prev_cycle(self, cycle: dt.datetime) -> dt.datetime:
        """The valid cycle immediately before `cycle` — for the not-yet-posted cycle-fallback retry."""
        for back in range(1, 30):
            c = (cycle - dt.timedelta(hours=back)).replace(minute=0, second=0, microsecond=0)
            if c.hour in self.cycles:
                return c
        return cycle - dt.timedelta(hours=6)

    # --- per-model implementations override these ---
    def _url(self, cycle, fhr, member, bbox):
        raise NotImplementedError

    def _cache_path(self, cycle, fhr, member, bbox):
        tag = f"{self.name}_{cycle:%Y%m%d%H}_{member}_f{fhr:03d}_" + \
              hashlib.md5(repr(bbox).encode()).hexdigest()[:6]
        return os.path.join(CACHE, self.name, tag + ".grib2")

    def fetch(self, cycle, fhr, member, bbox, timeout=60):
        """Return a local GRIB path for the field, or None if it isn't available."""
        path = self._cache_path(cycle, fhr, member, bbox)
        if os.path.exists(path) and os.path.getsize(path) > 100:
            return path
        url = self._url(cycle, fhr, member, bbox)
        try:
            return grib.http_download(url, path, timeout=timeout)
        except Exception:
            return None

    def valid_time(self, cycle: dt.datetime, fhr: int) -> float:
        return (cycle + dt.timedelta(hours=fhr)).timestamp()


def _nomads_qs(base_cgi, file, dir_, bbox, var_lev="lev_10_m_above_ground=on"):
    n, s, w, e = bbox
    if grib.crosses_180(bbox):           # #436: one rising span, e.g. leftlon 178 rightlon 182
        w, e = grib.unwrap_box_lon(w, e)
    qs = urllib.parse.urlencode({
        "file": file, "var_UGRD": "on", "var_VGRD": "on",
        "subregion": "", "leftlon": w, "rightlon": e, "toplat": n, "bottomlat": s,
        "dir": dir_,
    })
    # var_lev is a bare flag (no value vocabulary in urlencode), prepend it
    return f"{NOMADS}/{base_cgi}?{var_lev}&{qs}"


class GFS(ModelSource):
    name = "gfs"
    cycles = (0, 6, 12, 18)
    lag_h = 3.8
    horizon_h = 384       # GFS 0.25° posts 1-hourly to f120 + 3-hourly f123–f384; our 3-hourly grid
    fhr_step = 3          # spans the whole range (the old 120 cap made a race >5 days out route on
    dense_to = 0          # ZERO frames — the "0/0 frames" no-route failure)
    priority = 1.0

    def _url(self, cycle, fhr, member, bbox):
        file = f"gfs.t{cycle.hour:02d}z.pgrb2.0p25.f{fhr:03d}"
        dir_ = f"/gfs.{cycle:%Y%m%d}/{cycle.hour:02d}/atmos"
        return _nomads_qs("filter_gfs_0p25.pl", file, dir_, bbox)


class HRRR(ModelSource):
    name = "hrrr"
    cycles = tuple(range(24))         # hourly cycles
    lag_h = 1.2
    horizon_h = 18                    # standard cycles; 00/06/12/18 run to 48
    fhr_step = 1
    dense_to = 48
    priority = 1.2                    # 3 km, freshest → trust most for near-term
    coverage = (21.1, 52.7, -134.1, -60.9)   # the CONUS grid's lat/lon extent
    coverage_label = "US only"

    def horizon_for(self, cycle):
        return 48 if cycle.hour in (0, 6, 12, 18) else 18

    def pick_cycle(self, now=None, min_horizon_h: int = 0):
        """HRRR runs hourly but only its SYNOPTIC cycles (00/06/12/18) reach 48 h — the off-synoptic
        cycles stop at 18 h. For a race needing more than that, pick the freshest synoptic cycle so the
        back half of the course isn't left on fallback wind (the HRRR per-cycle-horizon fix)."""
        cycles = (0, 6, 12, 18) if min_horizon_h > self.horizon_h else self.cycles
        return _freshest_cycle(now or _utcnow(), cycles, self.lag_h)

    def fhrs(self, horizon_h: int):
        return _frange(min(horizon_h, 48), 1, 0, 1)

    def _url(self, cycle, fhr, member, bbox):
        file = f"hrrr.t{cycle.hour:02d}z.wrfsfcf{fhr:02d}.grib2"
        dir_ = f"/hrrr.{cycle:%Y%m%d}/conus"
        return _nomads_qs("filter_hrrr_2d.pl", file, dir_, bbox)


class GEFS(ModelSource):
    name = "gefs"
    kind = "ensemble"
    cycles = (0, 6, 12, 18)
    lag_h = 5.0
    horizon_h = 240
    fhr_step = 3
    priority = 0.9
    # control + perturbed members; default-capped by ENSEMBLE_MEMBERS env at ingest time
    members = ("gec00",) + tuple(f"gep{i:02d}" for i in range(1, 31))

    def _url(self, cycle, fhr, member, bbox):
        file = f"{member}.t{cycle.hour:02d}z.pgrb2a.0p50.f{fhr:03d}"
        dir_ = f"/gefs.{cycle:%Y%m%d}/{cycle.hour:02d}/atmos/pgrb2ap5"
        return _nomads_qs("filter_gefs_atmos_0p50a.pl", file, dir_, bbox)


class ECMWF(ModelSource):
    """ECMWF IFS open data via the ecmwf-opendata client (HRES; ENS opt-in).

    Unlike NOMADS this isn't a single URL — the client retrieves to a target file — so it overrides
    `fetch`. ALL four cycles publish under stream `oper` now (the separate 06/18 `scda` stream is
    gone from the open-data server — requesting it 404s; verified 2026-07-17); 06/18 just stop at
    f144 where 00/12 reach f240. Slowest to publish (~7-8 h).
    """
    name = "ecmwf"
    cycles = (0, 6, 12, 18)
    lag_h = 8.0
    horizon_h = 240                # IFS open data: 3-hourly to f144, 6-hourly f150–f240
    fhr_step = 3
    priority = 1.15
    members = ("det",)
    _cooldown_until = 0.0          # circuit breaker: skip ECMWF until this epoch after a rate-limit

    def fhrs(self, horizon_h: int):
        """IFS open data posts 3-hourly steps to f144 and 6-hourly f150–f240 — generate the REAL
        grid so the f147/f153-style steps that don't exist are never requested."""
        h = min(horizon_h, self.horizon_h)
        out = list(range(0, min(h, 144) + 1, 3))
        out += list(range(150, h + 1, 6))
        return out

    def horizon_for(self, cycle):
        """06/18 runs stop at f144; 00/12 reach f240 (same split for ENS). Keeps the loader from
        requesting steps past the short cycles' horizon."""
        return 144 if cycle.hour in (6, 18) else self.horizon_h

    def _stream_type(self, cycle, member):
        if member == "det":
            return "oper", "fc", None
        return "enfo", "pf", int(member)

    def fetch(self, cycle, fhr, member, bbox, timeout=None):
        timeout = timeout or ECMWF_FETCH_TIMEOUT
        path = self._cache_path(cycle, fhr, member, bbox)
        if os.path.exists(path) and os.path.getsize(path) > 100:
            return path
        if time.time() < ECMWF._cooldown_until:
            return None            # ECMWF rate-limited us recently — skip, don't hang the request
        try:
            from ecmwf.opendata import Client
        except Exception:
            return None
        _cap_multiurl_retries()    # bound the 429 retry storm before any ECMWF HTTP call
        stream, typ, number = self._stream_type(cycle, member)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        req = dict(date=cycle.strftime("%Y%m%d"), time=cycle.hour, stream=stream, type=typ,
                   step=int(fhr), param=["10u", "10v"], target=path)
        if number is not None:
            req["number"] = number

        # Run the retrieve in a worker thread with a HARD wall-clock join — the Client itself has no
        # timeout we can set, so a slow (non-erroring) server would otherwise hang here forever.
        result = {}

        def _do():
            try:
                Client(source="ecmwf").retrieve(**req)
                result["path"] = path if os.path.exists(path) and os.path.getsize(path) > 100 else None
            except Exception as e:  # noqa: BLE001
                # A 404 means THIS frame isn't posted (cycle still publishing / past this cycle's
                # horizon) — skip it WITHOUT the cooldown, or one missing frame silently blanks the
                # rest of the request (that's how the scda retirement zeroed every ECMWF run).
                if "404" in str(e):
                    result["missing"] = True
                else:
                    result["err"] = True   # 429/network — treated same as a hang below

        th = threading.Thread(target=_do, daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive() or result.get("err"):
            # hung past our wall clock, or errored (likely a 429) — back off so the remaining frames
            # skip instantly and the route proceeds on the NOMADS models instead of stalling on ECMWF.
            ECMWF._cooldown_until = time.time() + ECMWF_COOLDOWN
            return None
        return result.get("path")


class ECMWF_ENS(ECMWF):
    """ECMWF ENS (ensemble) open data — the control run + 50 perturbed members.

    A SEPARATE source from the HRES `ecmwf` deterministic run (which stays `kind="deterministic"` so
    it still loads when ensembles are off): `_members_for` returns `["det"]` for a deterministic
    source regardless of its `members`, so an ensemble had to be its own source to be member-driven.
    Opt-in + member-capped by the request's `ensemble_members` (50 members × frames = many downloads;
    pairs with the sparse/degraded-GRIB hardening + the 429 cap/cooldown inherited from ECMWF)."""
    name = "ecmwf-ens"
    kind = "ensemble"
    priority = 1.1
    # control ("c" → enfo/cf) first so a small member cap still includes the central estimate, then
    # the 50 perturbed members ("1".."50" → enfo/pf/N).
    members = ("c",) + tuple(str(i) for i in range(1, 51))

    def _stream_type(self, cycle, member):
        if member == "c":
            return "enfo", "cf", None
        return "enfo", "pf", int(member)


class ICON(ModelSource):
    """DWD ICON-global, routed via the Open-Meteo forecast API (regular lat-lon regrid).

    DWD's own open data publishes ICON-global only on its native ICOSAHEDRAL mesh — the GRIB
    embeds no lat/lon (an external grid-definition file is required), so it doesn't fit the
    cfgrib path the other sources share. Open-Meteo serves the SAME regridded `icon_global`
    data the venue model-skill backtest measured (tied-top at Mackinac 2026), so routing on it
    is consistent with how it was scored. Opt-in for A/B — deliberately NOT in DEFAULT_MODELS.

    This is the first API-grid source: instead of `_url`/`fetch` per frame it implements
    `load_series` (the windfield loader's API-source seam) — one batched multi-point call
    covering the whole bbox × window, reshaped into regular-grid GribFrames.
    """
    name = "icon"
    cycles = (0, 6, 12, 18)
    lag_h = 4.0
    horizon_h = 180
    fhr_step = 3
    priority = 1.15               # venue backtest: tied-top with HRRR/ECMWF at Mackinac

    OM_MODEL = "icon_global"      # Open-Meteo model id (subclasses override)
    GRID_STEP = 0.25              # ≈ the 13 km icon-global cell — honest, no invented resolution
    CHUNK = 90                    # locations per API call (URL length + courtesy)
    MAX_FRAMES = 64               # mirrors the loader's per-member frame cap
    API = os.environ.get("ICON_OM_URL", "https://api.open-meteo.com/v1/forecast")
    TIMEOUT = float(os.environ.get("ICON_OM_TIMEOUT", "45"))

    def _step(self, bbox):
        """Grid spacing (degrees) for this box. ICON/GEM: fixed; RRFS coarsens it on a big box."""
        return self.GRID_STEP

    def _grid(self, bbox):
        n, s, w, e = bbox
        if grib.crosses_180(bbox):           # #434: one ascending span (e.g. 170..190)
            w, e = grib.unwrap_box_lon(w, e)
        step = self._step(bbox)
        lats = [round(s + i * step, 4) for i in range(int((n - s) / step) + 2)]
        lons = [round(w + i * step, 4) for i in range(int((e - w) / step) + 2)]
        return lats, lons

    def on_grid(self, lat, lon) -> bool:
        """Does Open-Meteo serve this model at (lat, lon)? Global models: everywhere. A regional
        model (RRFS) says no off its grid, and those points are never asked for: Open-Meteo answers
        a whole batch with HTTP 400 when any one point in it is off the grid."""
        return True

    def _fetch_points(self, points, t_start, t_end):
        """One batched Open-Meteo call for `points` [(lat,lon)…] → list of per-point hourly dicts."""
        import gzip
        import json as _json
        import urllib.request
        iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:00")
        qs = urllib.parse.urlencode({
            "latitude": ",".join(str(p[0]) for p in points),
            "longitude": ",".join(str(round((p[1] + 180.0) % 360.0 - 180.0, 4)) for p in points),
            "hourly": "wind_speed_10m,wind_direction_10m",
            "models": self.OM_MODEL, "wind_speed_unit": "ms",
            "timeformat": "unixtime", "timezone": "UTC",
            "start_hour": iso(t_start), "end_hour": iso(t_end),
        })
        # cache by (points, window, current UTC hour) — re-runs within the hour are free and a new
        # hour naturally picks up the next Open-Meteo refresh
        key = hashlib.md5((qs + _utcnow().strftime("%Y%m%d%H")).encode()).hexdigest()[:16]
        cpath = os.path.join(CACHE, self.name, f"om_{key}.json")
        if os.path.exists(cpath) and os.path.getsize(cpath) > 100:
            with open(cpath) as f:
                return _json.load(f)
        import urllib.error
        # gzip: the JSON shrinks several-fold, which matters aboard on a phone link
        req = urllib.request.Request(self.API + "?" + qs,
                                     headers={"User-Agent": "Agent_C4-C4PerformanceLab/1.0",
                                              "Accept-Encoding": "gzip"})
        for attempt in (1, 2, 3):
            try:
                with urllib.request.urlopen(req, timeout=self.TIMEOUT) as r:
                    raw = r.read()
                    if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                    data = _json.loads(raw.decode())
                break
            except urllib.error.HTTPError as he:
                # per-minute rate limit — a short backoff usually clears it (two API-grid models
                # loading back-to-back is enough to trip it); anything else is a real failure
                if he.code == 429 and attempt < 3:
                    time.sleep(3.0 * attempt)
                    continue
                raise
        if isinstance(data, dict):                     # single-location responses aren't wrapped
            data = [data]
        os.makedirs(os.path.dirname(cpath), exist_ok=True)
        atomicio.write_json(cpath, data)
        return data

    def _fetch_chunk(self, points, t_start, t_end, splits):
        """`_fetch_points`, but a batch Open-Meteo refuses as "no data for this location" (a point
        just off a regional grid that `on_grid` let through) is split in two and retried, so one
        edge point costs that point, not the batch. `splits` = [retries left], shared per load."""
        import urllib.error
        try:
            got = self._fetch_points(points, t_start, t_end)
        except urllib.error.HTTPError as he:
            if he.code != 400 or splits[0] <= 0:
                raise
            try:
                why = he.read().decode(errors="replace")
            except Exception:  # noqa: BLE001
                why = ""
            if "no data" not in why.lower():
                raise                                  # a bad request, not an off-grid point
            if len(points) == 1:
                return [None]
            splits[0] -= 1
            mid = len(points) // 2
            return (self._fetch_chunk(points[:mid], t_start, t_end, splits)
                    + self._fetch_chunk(points[mid:], t_start, t_end, splits))
        if len(got) != len(points):
            raise OSError(f"expected {len(points)} points, got {len(got)}")
        return got

    def load_series(self, bbox, t_start, t_end, on_progress=None):
        """Whole-series ingest: bbox grid × [t_start, t_end] → {(icon, det): [GribFrame]}, meta.
        Grid points off the model's grid (`on_grid`) stay NaN, so a sample there is None (the
        blend skips the model at that spot) instead of borrowed wind."""
        import math as _math

        import numpy as np

        from . import grib as g
        lats, lons = self._grid(bbox)
        points = [(la, lo) for la in lats for lo in lons]
        want = [i for i, p in enumerate(points) if self.on_grid(*p)]
        pad = 3 * 3600
        try:
            if not want:
                raise OSError("no grid point inside the model's area")
            per_point = [None] * len(points)
            splits = [16]
            for i in range(0, len(want), self.CHUNK):
                idx = want[i:i + self.CHUNK]
                got = self._fetch_chunk([points[k] for k in idx], t_start - pad, t_end + pad, splits)
                for k, pp in zip(idx, got):
                    per_point[k] = pp
            first = next((pp for pp in per_point if pp), None)
            if first is None:
                raise OSError("no grid point answered")
            times = (first.get("hourly") or {}).get("time") or []
            asked = np.zeros((len(lats), len(lons)), dtype=bool)
            for k, pp in enumerate(per_point):
                if pp:
                    asked[k // len(lons), k % len(lons)] = True
            # 3-hourly sampling (matches the GRIB sources' fhr grid), capped like the loader
            keep = [k for k, t in enumerate(times) if t % (self.fhr_step * 3600) == 0][:self.MAX_FRAMES]
            frames = []
            la_arr = np.asarray(lats, dtype="float64")
            lo_arr = np.asarray(lons, dtype="float64")
            for k in keep:
                u = np.full((len(lats), len(lons)), np.nan)
                v = np.full((len(lats), len(lons)), np.nan)
                for idx, pp in enumerate(per_point):
                    if not pp:
                        continue
                    hh = pp.get("hourly") or {}
                    spd = (hh.get("wind_speed_10m") or [])
                    drn = (hh.get("wind_direction_10m") or [])
                    if k >= len(spd) or spd[k] is None or k >= len(drn) or drn[k] is None:
                        continue
                    r = _math.radians(float(drn[k]))                  # direction FROM
                    u[idx // len(lons), idx % len(lons)] = -float(spd[k]) * _math.sin(r)
                    v[idx // len(lons), idx % len(lons)] = -float(spd[k]) * _math.cos(r)
                if np.isnan(u).all():
                    continue
                # the odd null point (API gap) must not poison the bilinear sample — fill with the
                # frame mean rather than let NaN propagate into the blend. Points never asked for
                # (off a regional grid) stay NaN: no wind there from this model.
                gap = asked & np.isnan(u)
                u = np.where(gap, np.nanmean(u), u)
                v = np.where(gap, np.nanmean(v), v)
                frames.append(g.GribFrame(self.name, "det", float(times[k]), la_arr, lo_arr, u, v, True))
            frames.sort(key=lambda fr: fr.valid_time)
            series = {(self.name, "det"): frames} if frames else {}
            meta = {"model": self.name, "cycle": f"open-meteo {self.OM_MODEL} (latest run)",
                    "members": 1, "frames": len(frames), "expected_frames": len(keep),
                    "cycle_fallbacks": 0, "priority": self.priority, "kind": self.kind}
            if frames:
                meta["last_valid"] = int(frames[-1].valid_time)   # how far this series reaches
            if on_progress:
                on_progress(f"{self.name}: {len(frames)}/{len(keep)} frames via Open-Meteo "
                            f"({len(want)} grid points @ {self._step(bbox)}°)")
            return series, meta
        except Exception as exc:  # noqa: BLE001 — best-effort like every other source
            if on_progress:
                on_progress(f"{self.name}: unavailable ({type(exc).__name__}) — skipped")
            return {}, {"model": self.name, "cycle": f"open-meteo {self.OM_MODEL}", "members": 1,
                        "frames": 0, "expected_frames": 0, "cycle_fallbacks": 0,
                        "priority": self.priority, "kind": self.kind}


class GEM(ICON):
    """ECCC GEM/GDPS via the Open-Meteo regrid — same API-grid path as ICON.

    Venue backtest at Mackinac: 4.40 kn vector RMSE — mid-pack (below ICON/HRRR/ECMWF, clearly
    ahead of GFS at 4.79), so it earns an A/B checkbox but not default-blend status. GDPS runs
    00/12 only, ~15 km grid, 240 h horizon.
    """
    name = "gem"
    cycles = (0, 12)
    lag_h = 5.5
    horizon_h = 240
    priority = 1.0

    OM_MODEL = "gem_global"



# The NCEP CONUS 3 km Lambert grid HRRR and RRFS's `conus` output share (checked against a live
# RRFS 2dfld GRIB, 2026-11-16: 1799 x 1059 points, 3 km, first point 21.138N 122.7195W, LoV
# 262.5E, both standard parallels 38.5N, sphere radius 6371229 m). `conus3km_ij` turns a lat/lon
# into fractional grid indexes, so "is this point on the grid" is exact, not a lat/lon box
# (the box's corners are far off the grid: south of Cuba, the open Atlantic east of Bermuda).
_LCC_R = 6371229.0
_LCC_N = math.sin(math.radians(38.5))
_LCC_F = math.cos(math.radians(38.5)) * math.tan(math.pi / 4 + math.radians(38.5) / 2) ** _LCC_N / _LCC_N
_CONUS_NX, _CONUS_NY, _CONUS_DX = 1799, 1059, 3000.0


def _lcc_xy(lat, lon):
    rho = _LCC_R * _LCC_F / math.tan(math.pi / 4 + math.radians(lat) / 2) ** _LCC_N
    th = _LCC_N * math.radians(((lon + 97.5 + 180.0) % 360.0) - 180.0)
    return rho * math.sin(th), -rho * math.cos(th)


_CONUS_X0, _CONUS_Y0 = _lcc_xy(21.138123, -122.719528)


def conus3km_ij(lat, lon):
    """(i, j) fractional indexes of (lat, lon) on the CONUS 3 km grid (i east, j north)."""
    if not -89.0 < lat < 89.0:
        return (-1.0, -1.0)
    x, y = _lcc_xy(lat, lon)
    return (x - _CONUS_X0) / _CONUS_DX, (y - _CONUS_Y0) / _CONUS_DX


def on_conus3km(lat, lon, margin=2) -> bool:
    """Is (lat, lon) on the CONUS 3 km grid, at least `margin` cells in from its edge?"""
    i, j = conus3km_ij(lat, lon)
    return margin <= i <= _CONUS_NX - 1 - margin and margin <= j <= _CONUS_NY - 1 - margin


class RRFS(ICON):
    """NOAA RRFS (Rapid Refresh Forecast System), operational 2026-11, which replaced NAM (#360).

    Hourly cycles; 00/06/12/18 run to 84 h, the others to 18 h (`horizon_for` / `pick_cycle`
    mirror HRRR's rule). Fetched as Open-Meteo's `ncep_rrfs_conus` (the 3 km CONUS grid, the
    same Lambert grid as HRRR) through the ICON API-grid path, not from NOMADS: NOMADS has no
    grib filter for RRFS, so a NOMADS frame is the whole-domain U+V messages by .idx byte
    range (about 1.8 MB an hour on the 13 km North America grid, 3.8 MB on the 3 km one), or
    150-320 MB for an 84 h forecast. Open-Meteo sends just the race box (a few hundred KB,
    gzipped), the same data the venue study scores RRFS on, and it is light enough aboard.

    Normal weight (priority 1.0): venue-study weights take over once it has enough scored
    history. Off its grid it is "not here", and grid points off it are never asked for.
    """
    name = "rrfs"
    cycles = tuple(range(24))         # hourly cycles
    lag_h = 2.0
    horizon_h = 84                    # synoptic cycles; the others stop at 18
    fhr_step = 1                      # hourly frames, like HRRR
    dense_to = 84
    priority = 1.0                    # normal weight (#360): no boost
    coverage = (21.1, 52.7, -134.1, -60.9)   # the CONUS 3 km grid's lat/lon extent (box test)
    coverage_label = "US only"

    OM_MODEL = "ncep_rrfs_conus"
    GRID_STEP = 0.1                   # finest step (~10 km on a 3 km model)...
    MAX_POINTS = 450                  # ...coarsened on a big box: 5 calls, Open-Meteo's courtesy
    MAX_FRAMES = 96                   # hourly to f84 plus the window's pad

    def horizon_for(self, cycle):
        return 84 if cycle.hour in (0, 6, 12, 18) else 18

    def pick_cycle(self, now=None, min_horizon_h: int = 0):
        """Like HRRR: a race reaching past 18 h prefers the freshest synoptic (84 h) cycle."""
        cycles = (0, 6, 12, 18) if min_horizon_h > 18 else self.cycles
        return _freshest_cycle(now or _utcnow(), cycles, self.lag_h)

    def _step(self, bbox):
        n, s, w, e = bbox
        if grib.crosses_180(bbox):
            w, e = grib.unwrap_box_lon(w, e)
        step = self.GRID_STEP
        while ((n - s) / step + 2) * ((e - w) / step + 2) > self.MAX_POINTS:
            step *= 1.25
        return round(step, 3)

    def on_grid(self, lat, lon):
        return on_conus3km(lat, lon)

    def covers_point(self, lat, lon):
        return on_conus3km(lat, lon, margin=0)

    def covers_bbox(self, bbox):
        """Any of the race box on the grid? The box test first, then the actual grid points the
        load would ask for (a box south of Cuba overlaps the lat/lon extent but not the grid)."""
        if not bbox:
            return True
        if not super().covers_bbox(bbox):
            return False
        n, s, w, e = bbox
        if any(on_conus3km(la, lo, 0) for la, lo in ((n, w), (n, e), (s, w), (s, e),
                                                     ((n + s) / 2, (w + e) / 2))):
            return True
        lats, lons = self._grid(bbox)
        return any(self.on_grid(la, lo) for la in lats for lo in lons)

MODELS = {m.name: m for m in (GFS(), HRRR(), RRFS(), GEFS(), ECMWF(), ECMWF_ENS(), ICON(), GEM())}
# Default blend: the fast, reliable deterministic models (model spread = confidence). Ensembles
# (gefs, ecmwf-ens) are opt-in via the request because they multiply the download count.
# NAM was retired by NOAA on 2026-11-03 and is gone from here; RRFS replaced it (#360). A saved
# selection that still names "nam" is dropped quietly wherever names are resolved (MODELS.get).
DEFAULT_MODELS = ("gfs", "hrrr", "rrfs")


NOT_HERE = "not here"      # the `skipped` reason a model outside its area carries in the windfield meta


def _source(model):
    return MODELS.get(model) if isinstance(model, str) else model


def covers(model, lat, lon) -> bool:
    """True if `model` (a name or a source) has forecasts at (lat, lon). Unknown names count as
    global: the caller drops them anyway."""
    src = _source(model)
    return src is None or src.covers_point(lat, lon)


def covers_bbox(model, bbox) -> bool:
    src = _source(model)
    return src is None or src.covers_bbox(bbox)


def coverage_note(model) -> str:
    """"HRRR: not here (US only)": what a result says for a model outside its area."""
    src = _source(model)
    if src is None:
        return f"{str(model).upper()}: not here"
    return src.not_here_note()


def available_models():
    return {name: {"kind": m.kind, "horizon_h": m.horizon_h, "members": len(m.members),
                   "priority": m.priority, "coverage": m.coverage_label or "global"}
            for name, m in MODELS.items()}

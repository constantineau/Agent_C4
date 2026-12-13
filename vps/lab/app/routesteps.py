"""Per-step route table (#477): one row per router step along the final route.

Recomputed from the route's own path after the search, never carried on the search nodes. The
heading is the router's own (each final path point keeps the heading sailed into it). The speed
through the water comes back from the step's geometry: the ground step is the distance sailed
along that heading plus the current's drift while sailing (a tack or sail change adds clock but
no drift, as in `route_leg`). Wind, current and sea state are sampled where the router sampled
them (the step's start), and the sail comes from the route's sail plan. Lab only: the Orin
re-route never asks for it.

Each row is the step LEAVING that point; the last row is the finish (no heading, no speeds).

  t, lat, lon     the point (epoch s)
  leg             the mark this step sails to
  hdg, cog        heading (through the water) and course over the ground, deg
  bsp, sog        speed through the water and over the ground on this step, kn (tack and sail
                  change time included, so a step with a tack is slower)
  target          the polar's speed at this TWS/TWA, kn (flat water, no helm factor)
  tws, twd        forecast wind (over the ground), kn / deg from
  twa             wind angle on the boat, deg 0..180, against the wind over the water (what the
                  router steered on: the same as the forecast with no current)
  tack            "port" / "stbd" (None while waiting out a calm)
  aws, awa        apparent wind from twa + bsp
  sail            the sail flown on this step (None when the route has no sail plan)
  cur_set, cur_drift   current, deg toward / kn (None when no current loaded)
  hs              significant wave height, m (None when no waves loaded)
  conf            forecast confidence 0..1 (None where the route sailed on borrowed wind)
"""
import bisect
import math

from shared import laylines as LL

STEP_FIELDS = ["t", "lat", "lon", "leg", "hdg", "cog", "bsp", "sog", "target", "tws", "twd",
               "twa", "tack", "aws", "awa", "sail", "cur_set", "cur_drift", "hs", "conf"]


def _r(v, n=1):
    return None if v is None else round(float(v), n)


def _wrap180(d):
    return (d + 180.0) % 360.0 - 180.0


def _apparent(tws, twa, bsp):
    """(aws, awa) from the true wind and the boat's speed through the water."""
    a = math.radians(twa)
    x, y = tws * math.cos(a) + bsp, tws * math.sin(a)
    return math.hypot(x, y), math.degrees(math.atan2(y, x))


def _sail_lookup(sail_plan, legs):
    """sail(end_t, leg_index): the route's sail on a step ending at `end_t`. A sail plan entry
    marks the point the sail was first flown INTO, so the step ending there flew it."""
    timed = [(e["t"], e["sail"]) for e in (sail_plan or []) if e.get("t") is not None and e.get("sail")]
    if timed:
        ts = [t for t, _s in timed]

        def by_time(end_t, _li):
            k = bisect.bisect_right(ts, end_t) - 1
            return timed[max(0, k)][1]
        return by_time
    return lambda _end_t, li: (legs[li].get("sail") if 0 <= li < len(legs) else None)


def _water_step(gx, gy, dt_h, cx, cy, hdg):
    """Distance through the water (nm) on a step that went (gx, gy) nm over the ground in `dt_h`,
    in a current (cx, cy) kn, sailed on heading `hdg`. The router drifts the boat only while it
    sails: a tack or sail change adds clock with no drift. So the ground step is L along the
    heading plus s hours of drift, s <= dt_h: solved for L and s. A current along the heading
    can't tell them apart: then it drifted the whole step."""
    ux, uy = math.sin(math.radians(hdg)), math.cos(math.radians(hdg))
    det = ux * cy - uy * cx
    if abs(det) > 0.02:
        s = (ux * gy - uy * gx) / det
        if -1e-3 <= s <= dt_h * 1.001 + 1e-3:
            return max(0.0, (gx * cy - gy * cx) / det)
    return max(0.0, (gx - cx * dt_h) * ux + (gy - cy * dt_h) * uy)


def route_steps(path, wf, P, *, hdg_in=None, no_current=None, legs=(), leg_end_idx=(), sail_plan=None, cur=None, waves=None,
                wind_over_water=None, polar_speed=None, nearby_wind=None):
    """The step table for a routed course. `path` = the result's path ([{lat, lon, t}]), `P` the
    polar the router sailed on, `hdg_in[k]` the heading the router sailed INTO path[k] (None: a
    calm wait; no list: worked out from the geometry, all of the step drifting), `no_current[k]`
    True when the step INTO path[k] was sailed without the current (a mark-rounding board: the
    router prices those on the forecast wind, no drift), `legs` / `leg_end_idx` / `sail_plan` the result's own.
    `wind_over_water(tws, twd, set, drift)` and `polar_speed(P, tws, twa)` are the router's
    (passed in so the numbers are the router's). `nearby_wind(wf, lat, lon, t)` = its borrowed
    wind where the forecast has none."""
    if not path:
        return []
    legs = list(legs or [])
    ends = list(leg_end_idx or [])
    cur_on = bool(getattr(cur, "loaded", False))
    waves_on = bool(getattr(waves, "loaded", False))

    def leg_of(k):
        """Index of the leg the step ending at path[k] belongs to."""
        i = bisect.bisect_left(ends, k)
        return min(i, len(legs) - 1) if legs else 0

    sail_at = _sail_lookup(sail_plan, legs)
    rows = []
    n = len(path)
    for k in range(n):
        p = path[k]
        lat, lon, t = p["lat"], p["lon"], p["t"]
        det = wf.detail_at(lat, lon, t)
        conf = None
        if det:
            tws, twd, conf = det["tws"], det["twd"], det.get("confidence")
        else:
            w = nearby_wind(wf, lat, lon, t) if nearby_wind else None
            tws, twd = (w[0], w[1]) if w else (None, None)
        cset, cdrift = cur.current_at(lat, lon, t) if cur is not None else (0.0, 0.0)
        hs = waves.wave_at(lat, lon, t) if waves_on else None
        last = k == n - 1
        li = leg_of(k if last else k + 1)
        row = {"t": round(t), "lat": lat, "lon": lon,
               "leg": legs[li]["to"] if legs else None,
               "hdg": None, "cog": None, "bsp": None, "sog": None, "target": None,
               "tws": _r(tws), "twd": None if twd is None else round(twd) % 360,
               "twa": None, "tack": None, "aws": None, "awa": None,
               "sail": None if last else sail_at(path[k + 1]["t"], li),
               "cur_set": round(cset) % 360 if cur_on else None,
               "cur_drift": _r(cdrift, 2) if cur_on else None,
               "hs": _r(hs, 2) if waves_on else None,
               "conf": _r(conf, 2)}
        if not last:
            q = path[k + 1]
            dt_h = (q["t"] - t) / 3600.0
            if dt_h > 0:
                coslat = max(0.1, math.cos(math.radians(lat)))
                gx, gy = (q["lon"] - lon) * 60.0 * coslat, (q["lat"] - lat) * 60.0
                cog, sog = LL.course(gx / dt_h, gy / dt_h)
                drifts = bool(cdrift and cdrift > 0.01) and not (no_current and no_current[k + 1])
                cx, cy = LL.vec(cset, cdrift) if drifts else (0.0, 0.0)
                if hdg_in is not None:       # the router's own heading on this step
                    hdg = hdg_in[k + 1]
                    bsp = 0.0 if hdg is None else _water_step(gx, gy, dt_h, cx, cy, hdg) / dt_h
                else:
                    hdg, bsp = LL.course(gx / dt_h - cx, gy / dt_h - cy)
                    hdg = hdg if bsp >= 0.05 else None
                row.update(cog=round(cog) % 360, sog=_r(sog, 2), bsp=_r(bsp, 2))
                if hdg is not None:          # sailing (not waiting out a calm)
                    row["hdg"] = round(hdg) % 360
                    if tws is not None:
                        wt, wd = (wind_over_water(tws, twd, cset, cdrift)
                                  if wind_over_water and drifts else (tws, twd))
                        signed = _wrap180(wd - hdg)
                        twa = abs(signed)
                        aws, awa = _apparent(wt, twa, bsp)
                        row.update(twa=round(twa), tack="stbd" if signed > 0 else "port",
                                   aws=_r(aws), awa=round(awa),
                                   target=_r(polar_speed(P, wt, twa), 2) if polar_speed else None)
        rows.append(row)
    return rows

"""How far the best route's wind was from our own logged wind along the track (#404, #416).

The debrief's best route sails a model wind (analyses or a forecast). Where the boat log carries
the instruments' own true wind, this compares the two at the boat's position and time, so a
debrief can say how much to trust that wind. TWD from the log is COG + TWA (the stored track has
no heading; same rule as `replay.channels_from_fixes`). The instruments read at masthead and the
models at 10 m. When the boat profile gives the masthead height, the logged speed is brought down
to 10 m first (#432); otherwise a steady gap of a knot or so can be height alone, and the bias is
shown on its own so that stays visible.
"""
import statistics

STEP_S = 60            # one sample a minute: a boat-log track carries one fix a second
MIN_SAMPLES = 10       # fewer than this is not a comparison
# Wind grows with height. The usual power law: speed at 10 m = speed at h × (10 / h) ** ALPHA.
# 0.11 is the common over-water value (smoother than land, where 1/7 is used).
ALPHA = 0.11


def to_10m(tws, height_m):
    """Logged wind speed at `height_m` brought down to the models' 10 m (power law above)."""
    if not height_m or height_m <= 0:
        return tws
    return tws * (10.0 / height_m) ** ALPHA


def _wrap180(a):
    return (a + 180.0) % 360.0 - 180.0


def _log_twd(f):
    twa, cog = f.get("twa"), f.get("cog")
    if twa is None or cog is None:
        return None
    twa = float(twa)
    if twa > 180.0:
        twa -= 360.0                 # the record wraps the signed angle to 0..360
    return (float(cog) + twa) % 360.0


def vs_log(track, wf, t0, t1, step_s=STEP_S, height_m=None):
    """{available, n, tws_diff_kn, tws_bias_kn, twd_diff_deg, height_m, summary} — typical (median)
    gaps between the model wind and the logged wind over [t0, t1]. `tws_bias_kn` > 0: the model had
    more wind than the log. `height_m`: the masthead height the log was brought down from (None:
    left as logged). {available: False, note} when the track has no logged wind."""
    from . import track as TR
    if wf is None or not getattr(wf, "loaded", False):
        return {"available": False, "note": "No model wind to compare."}
    dws, dds, last = [], [], None
    for f in sorted((track or {}).get("fixes") or [], key=lambda f: f.get("t") or 0):
        t, tws = f.get("t"), f.get("tws")
        if t is None or tws is None or tws <= 0 or f.get("lat") is None or f.get("lon") is None:
            continue
        if not TR.absolute_clock(t) or t < t0 or t > t1:
            continue
        if last is not None and t - last < step_s:
            continue
        try:
            w = wf.wind_at(f["lat"], f["lon"], t)
        except Exception:
            w = None
        if not w or w[0] is None:
            continue
        last = t
        dws.append(float(w[0]) - to_10m(float(tws), height_m))
        twd = _log_twd(f)
        if twd is not None and w[1] is not None:
            dds.append(abs(_wrap180(float(w[1]) - twd)))
    if len(dws) < MIN_SAMPLES:
        return {"available": False, "note": "No logged wind on this track."}
    spread = round(statistics.median(abs(x) for x in dws), 1)
    bias = round(statistics.median(dws), 1)
    ddeg = round(statistics.median(dds)) if len(dds) >= MIN_SAMPLES else None
    return {"available": True, "n": len(dws), "tws_diff_kn": spread, "tws_bias_kn": bias,
            "twd_diff_deg": ddeg, "height_m": height_m or None,
            "summary": summary(spread, bias, ddeg) + (" Log adjusted to 10 m." if height_m else "")}


def summary(spread, bias, ddeg):
    """"Typically 2.1 kn and 14° off our log, 1.2 kn windier." """
    off = f"{spread:.1f} kn" + (f" and {ddeg}°" if ddeg is not None else "")
    line = f"Typically {off} off our log"
    if abs(bias) >= 0.5:
        line += f", {abs(bias):.1f} kn " + ("windier" if bias > 0 else "lighter")
    return line + "."

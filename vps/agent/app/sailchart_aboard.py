"""The locked sail chart aboard, for the iPad's view-only chart and its sail buttons (#501 part 2).

The chart comes aboard only one way: a race locks it in the Lab, and the Deploy push carries that
locked copy inside the boat profile (vps/lab/app/orinassets.py → POST /reroute/assets, kept in
orin-assets.json). This reads it from there, never from the boat library (which leaves the Lab's
draft ashore) and never anything without a lock on it. It serves only the boat being sailed now:
a push for another boat shows nothing.

`get()` answers GET /sail/chart:

    {available: true, chart: {version, sails, locked}, label: "Chart v3 · locked for Race 1",
     wind: {tws, twa, live, note?, window_s}, flying: [...], advice: shared.sail_chart.advice(...)}
    {available: false, note: "No sail chart aboard."}

The wind is the last WINDOW_S of true wind, averaged (each TWA folded to 0-180 first), so the dot
and the advice don't flicker across a boundary; the advice also keeps the set sail in range a
little past its edge (shared/sail_chart.STICK_*). Past the wind's dead limit the wind is null and
the iPad says "No live wind". Everything is on the Pi: it works with no shore link.
"""
import time

from shared import sail_chart as SC
from shared import units

from . import boatlib, datasource, matcher, onboard_conditions

WINDOW_S = 30.0
NO_CHART = "No sail chart aboard."
NO_CALL = "No sail call here."
TWS_PATH = "environment.wind.speedTrue"
TWA_PATH = "environment.wind.angleTrueWater"
MS_TO_KN = 1.943844


def locked_chart():
    """The race-locked chart the Deploy push carried for the boat being sailed, or None."""
    pushed = boatlib._pushed()
    if not pushed:
        return None
    if pushed.get("boat_id") != boatlib.current().get("boat_id"):
        return None
    chart = (pushed.get("profile") or {}).get("sail_chart")
    if not isinstance(chart, dict) or not chart.get("locked") or SC.errors(chart):
        return None
    return chart


def label(chart):
    """'Chart v3 · locked for Race 1'."""
    lk = chart.get("locked") or {}
    return f"Chart v{chart.get('version')} · locked for {lk.get('race_name') or lk.get('race_id')}"


def _recent(path, source, now, window):
    """The last `window` s of `path` from ONE publisher: the one the live value is from (the
    strip's lead). A failover to a backup sensor then averages the backup, never the dropped
    sensor's older samples. Unknown publisher or no read: [] (the caller uses the live value)."""
    if not source:
        return []
    try:
        rows = datasource.active().series_by_source(path, 1) or []
    except Exception:  # noqa: BLE001 — no archive read: fall back to the live value
        return []
    return [v for src, t, v in rows if src == source and v is not None and now - t <= window]


def smooth_wind(now=None, window=WINDOW_S):
    """(tws kn, twa deg folded 0-180, note) averaged over the last `window` s from the publisher
    each live value comes from; (None, None, note) when the live wind is past its dead limit or
    missing. No samples from that publisher: the live value itself."""
    s = onboard_conditions.get_strip() or {}
    if s.get("tws") is None or s.get("twa") is None:
        return None, None, "No live wind"
    now = time.time() if now is None else now
    raw = s.get("raw") or {}
    src = lambda ch: (raw.get(ch) or {}).get("source")  # noqa: E731
    tws = [v * MS_TO_KN for v in _recent(TWS_PATH, src("tws"), now, window)]
    # each sample folded to 0-180 BEFORE averaging: the chart is port/starboard symmetric, and a
    # tack inside the window (+45 then -45) must average to 45, not 0. A run wobbling across
    # +/-180 folds to ~178-180, so a plain mean is right.
    twa = [SC.fold(units.rad_to_signed_twa_deg(v))
           for v in _recent(TWA_PATH, src("twa"), now, window)]
    out_tws = sum(tws) / len(tws) if tws else float(s["tws"])
    out_twa = sum(twa) / len(twa) if twa else SC.fold(float(s["twa"]))
    return out_tws, out_twa, None


def advice_wind(live_twa=None, now=None):
    """(tws kn, twa signed deg) for GET /sail when a chart is aboard (#544): the SAME averaged wind
    /sail/chart shows (`smooth_wind`), on the live wind's tack (the average folds port and
    starboard together). None with no chart aboard, or no live wind: /sail keeps its own read."""
    if locked_chart() is None:
        return None
    tws, twa, _note = smooth_wind(now)
    if tws is None or twa is None:
        return None
    try:
        port = live_twa is not None and units.signed_twa(float(live_twa)) < 0
    except (TypeError, ValueError):
        port = False
    return tws, (-twa if port else twa)


def _flying():
    st = matcher.get_sail_state() or {}
    fly = st.get("flying")
    if isinstance(fly, list):
        return [f for f in fly if isinstance(f, str)]
    return [st["hoisted"]] if isinstance(st.get("hoisted"), str) and st["hoisted"] else []


def get(now=None):
    chart = locked_chart()
    if chart is None:
        return {"available": False, "note": NO_CHART}
    tws, twa, note = smooth_wind(now)
    flying = _flying()
    wind = {"tws": None if tws is None else round(tws, 1),
            "twa": None if twa is None else round(SC.fold(twa), 1),
            "live": tws is not None, "window_s": WINDOW_S}
    if note:
        wind["note"] = note
    return {"available": True,
            "chart": {"version": chart.get("version"), "sails": chart.get("sails"),
                      "locked": chart.get("locked")},
            "label": label(chart), "wind": wind, "flying": flying,
            "advice": _advice(chart, tws, twa, flying)}


def _advice(chart, tws, twa, flying):
    """The chart view's advice, on the SAME decision as GET /sail (#544, Codex on #550): sails
    out of service are left out, and the call, the change and the line for the sail up are
    /sail's (the router's speed + hold rule), so the tile and the chart view never disagree.
    A second set sail the chart puts out of range (A3 up with a jib out of range) keeps the
    chart's own amber line. Without a /sail answer: the chart's own advice."""
    from . import sails
    gone = sails._out_of_service()
    view = dict(chart, sails=[s for s in chart.get("sails") or []
                              if str(s.get("name")).upper() not in gone])
    adv = SC.advice(view, tws, twa, [f for f in flying if f.upper() not in gone])
    if adv is None:
        # every charted sail is out of service: nothing to call (Codex on #550)
        adv = {"line": NO_CALL, "level": "none", "allowed": [], "lit": [], "set": None,
               "out": [], "in_range": None, "overlap": False, "up": None, "down": None}
    if tws is None or twa is None:
        return adv
    hoisted = (matcher.get_sail_state() or {}).get("hoisted") or (flying[0] if flying else None)
    try:
        from . import deviation
        bm = (deviation._load_playbook() or {}).get("boat_model")
        v = sails.get_sail_advice(tws, twa, hoisted, boat_model=bm)
        # #557: mid-peel, the sail the change calls for is already up (as GET /sail)
        v = sails.settle_peel(v, flying, lambda s: sails.get_sail_advice(tws, twa, s, boat_model=bm),
                              src=sails.vocab(bm), out_of_service=gone)
    except Exception:  # noqa: BLE001 — no /sail answer: the chart's own words
        return adv
    if not v.get("available") or v.get("source") != "chart":
        return adv
    crew = (v.get("crew_sail") or "").upper()
    # mid-peel (#557) the sail coming down is not "another sail out of range"
    down = (v.get("peel_from") or "").upper()
    others_out = [n for n in adv.get("out") or [] if n.upper() not in (crew, down)]
    if others_out and not v.get("change_to"):
        return adv
    to = v.get("change_to")
    adv = dict(adv, line=v.get("recommendation") or adv["line"], call=v.get("optimal_sail"),
               change_to=to)
    if to:
        adv.update(level="warn", in_range=False)
    elif crew and v.get("fit") == "in_range":
        adv.update(level="ok", in_range=True)
    else:
        # no change call: never amber (/sail says nothing to change)
        adv.update(level="ok" if v.get("optimal_sail") else "none", in_range=None)
    return adv

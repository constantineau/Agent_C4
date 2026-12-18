"""Debrief — ACTUAL boat-track ingestion + helm-vs-optimal scoring (Lab-4 enrichment).

The judge loop (`judge.py`) re-routes the course on the wind that actually blew (the ORACLE) and
measures plan-vs-foresight regret. This module adds the missing half: the boat's REAL sailed track,
scored against that oracle-optimal route — how the HELM executed vs the perfect line. Two inputs
(per the perflab §5 fuzzy-adherence baseline, which is the metric set here):

  - **GPX upload** — the certain, offline path: the crew exports a track from Expedition / a Vakaros /
    the boat instruments / a phone after the race. Deterministic, no network.
  - **YB our-boat** — auto-fetch our boat's full sailed track from the permitted public YB tracker
    (`cf.yb.tl` AllPositions3 binary). The JSON GetPositions feed carries only the LATEST fix; the
    full track is in the delta-encoded binary (format reverse-engineered + verified 2026-06-30 — see
    `_decode_allpositions3`). Shore-side debrief use of a public tracker is always fine (the in-race
    onboard-use gate `rules_profile.tracker_permitted` is a separate concern).

Scoring (`score_track`) yields the perflab §5 metrics — time behind optimal, sailed-distance excess
(XTE / oversail), the first-beat side the boat actually WORKED, and %-of-achievable polar from the
realized wind — geometry the Opus critique then interprets (helm vs conditions vs tactical). The
boat NEVER follows the optimal line exactly, so these are coaching deltas, never pass/fail.
"""
import json
import math
import os
import re
import struct
import urllib.request
import xml.etree.ElementTree as ET

from shared import polar as SPOL
from shared import race_def

from . import atomicio, optimizer

_R_NM = 3440.065
TRACK_DIR = os.environ.get("INGESTED_DIR", "/srv/ingested")
_YB_TIMEOUT = float(os.environ.get("TRACK_YB_TIMEOUT_S", "40"))
_YB_HOSTS = {"yb", "bycmack", "ybtracking", "yellowbrick"}


# ---- geometry (equirectangular at these scales; reuse the optimizer's haversine/bearing) ----------
def _hav_nm(a, b):
    return optimizer._hav_nm(a[0], a[1], b[0], b[1])


def _pt_seg_nm(p, a, b):
    """Distance (nm) from point p to segment a-b, equirectangular, lat-scaled longitude."""
    latr = math.radians((a[0] + b[0]) / 2)
    k = math.cos(latr)
    ax, ay = (a[1] - p[1]) * k, a[0] - p[0]
    bx, by = (b[1] - p[1]) * k, b[0] - p[0]
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    if seg2 <= 1e-12:
        d = math.hypot(ax, ay)
    else:
        t = max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
        d = math.hypot(ax + t * dx, ay + t * dy)
    return math.radians(d) * _R_NM


def _xte_to_path(p, path):
    """Min cross-track distance (nm) from p to the optimal-route polyline `path` [(lat,lon),...]."""
    if len(path) < 2:
        return None
    return min(_pt_seg_nm(p, path[i], path[i + 1]) for i in range(len(path) - 1))


def _path_len_nm(pts):
    return sum(_hav_nm(pts[i - 1], pts[i]) for i in range(1, len(pts)))


# A fix time above this is a wall clock (epoch seconds; 1e9 = 2001-09-09), below it a
# race-relative offset (the YB feed counts seconds from its own start).
_EPOCH_FLOOR = 1e9


def absolute_clock(t):
    return t is not None and t > _EPOCH_FLOOR


def _nearest_idx(fixes, target):
    return min(range(len(fixes)),
               key=lambda i: _hav_nm((fixes[i]["lat"], fixes[i]["lon"]), target))


def _water_velocity(sog, cog, cset, cdrift):
    """Boat velocity THROUGH THE WATER = the SOG vector minus the current vector → (stw, water_course).

    The optimizer advances by water-velocity + current to get SOG, so to recover speed-through-water
    (what the polar actually rates) we subtract the modelled set/drift back out. Removing the current
    is what makes a measured >100% of polar trustworthy as real boat speed, not a fair tide. Headings
    are compass degrees (0=N, CW); returns (stw_kn, course_deg)."""
    cr, sr = math.radians(cog), math.radians(cset)
    n = sog * math.cos(cr) - cdrift * math.cos(sr)
    e = sog * math.sin(cr) - cdrift * math.sin(sr)
    stw = math.hypot(n, e)
    course = (math.degrees(math.atan2(e, n)) + 360) % 360
    return stw, course


# ---- GPX --------------------------------------------------------------------------------------
GPX_NO_ZONE = "GPX times have no zone. Set the race's time zone."


def gpx_time(text, tz_name=""):
    """A GPX <time> as epoch seconds. GPX times are UTC ('Z') by spec; one with no zone is read in
    the race's time zone, never the server's. With no race zone it raises ValueError(GPX_NO_ZONE)
    rather than guess. Unreadable text is None (the fix has no time). Shared by the debrief's
    single-boat upload and the fleet file (`trackers`)."""
    s = (text or "").strip()
    if not s:
        return None
    import datetime
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.timestamp()
    t = race_def._gun_epoch(s, tz_name)
    if t is None:
        raise ValueError(GPX_NO_ZONE)
    return t


def parse_gpx(data: bytes, tz_name: str = ""):
    """Parse GPX <trkpt lat lon><time>…</time></trkpt> into chronological fixes [{lat,lon,t,sog,cog}].

    Namespace-agnostic (matches any `*}trkpt`). `t` is epoch seconds when <time> is present, else None
    (then scoring anchors relative time on the race start). A time with no zone is read in the race's
    time zone `tz_name`; with none, ValueError. sog/cog are derived between fixes.
    """
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"not valid GPX/XML: {e}")
    pts = []
    for el in root.iter():
        if not el.tag.endswith("}trkpt") and el.tag != "trkpt":
            continue
        try:
            lat = float(el.get("lat")); lon = float(el.get("lon"))
        except (TypeError, ValueError):
            continue
        t = None
        for child in el:
            if child.tag.endswith("}time") or child.tag == "time":
                t = gpx_time(child.text, tz_name)
        pts.append({"lat": lat, "lon": lon, "t": t, "sog": None, "cog": None})
    if not pts:
        raise ValueError("no <trkpt> points found in the GPX")
    if any(p["t"] is not None for p in pts):
        pts = [p for p in pts if p["t"] is not None]
        pts.sort(key=lambda p: p["t"])
    _derive_sog_cog(pts)
    return {"source": "gpx", "fixes": pts, "n": len(pts)}


def _derive_sog_cog(pts):
    for i in range(1, len(pts)):
        a, b = pts[i - 1], pts[i]
        d = _hav_nm((a["lat"], a["lon"]), (b["lat"], b["lon"]))
        if a["t"] is not None and b["t"] is not None and b["t"] > a["t"]:
            pts[i]["sog"] = round(d / ((b["t"] - a["t"]) / 3600.0), 2)
        pts[i]["cog"] = round(optimizer._bearing(a["lat"], a["lon"], b["lat"], b["lon"]), 1)
    if len(pts) > 1:
        pts[0]["sog"] = pts[1]["sog"]
        pts[0]["cog"] = pts[1]["cog"]


# ---- YB AllPositions3 binary (delta-encoded full track) ---------------------------------------
def _decode_allpositions3(b, nteams):
    """Decode the YB AllPositions3 binary into per-team tracks (RaceSetup teams[] order, but DNS/
    sparse blocks may be skipped — match identity by position, see fetch_yb_track).

    Format (big-endian, reverse-engineered + verified — see the YB-format reference memory): a per-team
    block = [i32 lat][i32 lon][u32 sep=0] then 8-byte delta records [u16 tag][i16 dlat][i16 dlon]
    [u16 extra]; lat/lon are deg*1e5, dt = tag & 0x7fff seconds, the tag high bit (0x8000) marks a
    delta record. A block ends at the first 8-byte-aligned u16 with the high bit CLEAR (the next team's
    inter-team header). Records are stored newest-first (base = latest fix), so each decoded track is
    REVERSED to chronological order here. Self-resyncs to each independent base signature so one bad
    block can't corrupt the rest.
    """
    N = len(b)
    u16 = lambda o: struct.unpack(">H", b[o:o + 2])[0]
    i16 = lambda o: struct.unpack(">h", b[o:o + 2])[0]
    i32 = lambda o: struct.unpack(">i", b[o:o + 4])[0]
    u32 = lambda o: struct.unpack(">I", b[o:o + 4])[0]

    def is_base(o):
        if o + 12 > N:
            return False
        la, lo = i32(o), i32(o + 4)
        return (-9000000 <= la <= 9000000 and -18000000 <= lo <= 18000000
                and u32(o + 8) == 0 and not (la == 0 and lo == 0)
                and (o + 14 > N or (u16(o + 12) & 0x8000)))

    blocks, o = [], 4
    while len(blocks) < nteams:
        while o <= N - 14 and not is_base(o):
            o += 1
        if o > N - 14:
            break
        lat, lon, t = i32(o) / 1e5, i32(o + 4) / 1e5, 0
        rev = [(lat, lon, 0)]
        o += 12
        while o <= N - 8 and (u16(o) & 0x8000):
            t += u16(o) & 0x7fff
            lat += i16(o + 2) / 1e5
            lon += i16(o + 4) / 1e5
            rev.append((lat, lon, t))
            o += 8
        total = rev[-1][2]                       # base = newest; rev[-1] = oldest (the start)
        fixes = [{"lat": la, "lon": lo, "t": total - ts, "sog": None, "cog": None}
                 for (la, lo, ts) in reversed(rev)]
        blocks.append(fixes)
    return blocks


def _yb_get(url, raw=False):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=_YB_TIMEOUT) as r:
        d = r.read()
    return d if raw else json.loads(d.decode("utf-8", "replace"))


def _yb_base(cfg):
    race = (cfg.get("race") or "").strip()
    host = (cfg.get("host") or "cf.yb.tl").strip()
    return (f"https://{host}", race) if race else (None, None)


def fetch_yb_track(definition, boat_name=None):
    """Fetch + decode OUR boat's full sailed track from the permitted YB tracker.

    Identity: decode every block, then pick the one whose latest fix matches our boat's GetPositions
    latest (lat,lon) — which also self-validates the decode. Falls back to the RaceSetup team-index of
    the named boat when GetPositions has no live fix for us (faded/archived feed)."""
    cfg = (definition or {}).get("tracker") or {}
    prov = (cfg.get("provider") or "").lower()
    if prov not in _YB_HOSTS:
        return {"ok": False, "note": "No YB tracker set for this race. Set the tracker site in Fleet."}
    base, race = _yb_base(cfg)
    if not race:
        return {"ok": False, "note": "tracker has no race id (tracker.race)"}
    want = (boat_name or cfg.get("boat") or (definition.get("boat") or {}).get("name") or "").strip()
    try:
        setup = _yb_get(f"{base}/JSON/{race}/RaceSetup")
        teams = setup.get("teams") or []
        binb = _yb_get(f"{base}/BIN/{race}/AllPositions3", raw=True)
    except Exception as e:
        return {"ok": False, "note": f"YB fetch failed: {type(e).__name__}"}
    if not teams:
        return {"ok": False, "note": "YB race not published yet. Try nearer race time."}
    blocks = _decode_allpositions3(binb, len(teams))
    if not blocks:
        return {"ok": False, "note": "YB tracks not available yet."}

    # identity by latest-fix match against GetPositions (the reliable, self-validating link)
    latest = {}
    try:
        gp = _yb_get(f"{base}/API3/Race/{race}/GetPositions?t=0")
        for tm in gp.get("teams") or []:
            ps = tm.get("positions") or []
            if ps:
                p = max(ps, key=lambda x: x.get("gpsAtMillis") or 0)
                latest[(tm.get("name") or "").lower()] = (p["latitude"], p["longitude"])
    except Exception:
        pass

    chosen, matched_by = None, None
    tgt = latest.get(want.lower()) if want else None
    if tgt:
        chosen = min(blocks, key=lambda fx: _hav_nm((fx[-1]["lat"], fx[-1]["lon"]), tgt))
        if _hav_nm((chosen[-1]["lat"], chosen[-1]["lon"]), tgt) < 1.0:
            matched_by = "gps_latest_fix"
        else:
            chosen = None
    if chosen is None and want:                  # fall back to team-order index
        idx = next((i for i, t in enumerate(teams) if (t.get("name") or "").lower() == want.lower()), None)
        if idx is not None and idx < len(blocks):
            chosen, matched_by = blocks[idx], "team_index"
    if chosen is None:
        return {"ok": False, "note": f"could not match boat {want!r} in the YB feed",
                "boats": [t.get("name") for t in teams][:60]}
    _derive_sog_cog(chosen)
    return {"ok": True, "source": "yb", "boat": want, "matched_by": matched_by,
            "race": race, "fixes": chosen, "n": len(chosen)}


# ---- scoring: actual track vs the oracle-optimal route -----------------------------------------
def score_track(track, oracle, marks, start_epoch, wf=None, polars=None, cur=None,
                wave=None, wave_coeffs=None):
    """The actual_track block: helm execution vs the oracle line (perflab §5 metrics).

    `oracle` is the judge's oracle result (path + total_hours/total_nm); `marks` flattened course
    waypoints [(name,type,lat,lon),...]; `wf` the actual-wind field (for %-of-polar). The track is
    clipped to the racing portion (nearest fix to start mark → nearest to finish mark) so pre-start /
    post-finish wandering doesn't pollute the numbers. Times are anchored on `start_epoch` when the
    track carries no absolute clock (YB / a GPX with no <time>).

    `wave` (the actual sea-state field) SEPARATES the helm number from the conditions: the raw
    `polar_pct` compares achieved speed to the FLAT-WATER polar (so it's depressed by the seaway — the
    honest gap-to-theoretical coaching number), while `helm_pct` divides the sea-state loss back out
    (achieved / (polar × wave_factor)) so it's a FLAT-WATER-EQUIVALENT helm efficiency — that's the
    number the learning loop refines `helm_factor` from, keeping helm flat-water so waves aren't
    double-counted. `wave_coeffs` is the active boat's calibrated degradation overlay (else env priors)."""
    fixes = (track or {}).get("fixes") or []
    if len(fixes) < 2:
        return {"available": False, "note": "track too short to score"}
    path = oracle.get("path") or []
    opt_pts = [(p["lat"], p["lon"]) for p in path]
    start_pt = (marks[0][2], marks[0][3]) if marks else (fixes[0]["lat"], fixes[0]["lon"])
    finish_pt = (marks[-1][2], marks[-1][3]) if marks else (fixes[-1]["lat"], fixes[-1]["lon"])

    # clip to the racing window
    if (track or {}).get("window"):
        # A boat-log track was already cut to its race window (derived, or the ⏺ LOG marker) and
        # that IS the racing portion. Nearest-mark clipping is the heuristic for tracks with no
        # bounds of their own (GPX/YB); on a recording that never reached the finish mark — a
        # practice sail, a retirement — it cuts the tail at whichever fix happened to lie closest.
        i0, i1 = 0, len(fixes) - 1
    else:
        i0 = _nearest_idx(fixes, start_pt)
        i1 = _nearest_idx(fixes, finish_pt)
        if i1 <= i0:
            i0, i1 = 0, len(fixes) - 1
    seg = fixes[i0:i1 + 1]
    pts = [(f["lat"], f["lon"]) for f in seg]

    # time: a wall clock is used AS IS; only race-relative offsets (YB) are anchored on the gun.
    # Until 2026-09-15 every track was re-anchored, so a boat-log fix at 17:03:31Z scored as
    # 17:00:00Z (the playbook's gun) — 211 s off on Jul 18, which slid the trust sweep's danger
    # windows by that much, and 2.8 DAYS off for the Jul 15 recording judged against the Jul 18
    # gun, which put every sail-log entry in the past and credited the LAST sail of that day
    # with every bin — the stale-config phantom again, by a different road.
    if seg[0]["t"] is not None and seg[-1]["t"] is not None:
        if absolute_clock(seg[0]["t"]):
            epochs = [f["t"] for f in seg]
        else:
            rel0 = seg[0]["t"]
            epochs = [(f["t"] - rel0) + (start_epoch or 0) for f in seg]
        elapsed_h = (seg[-1]["t"] - seg[0]["t"]) / 3600.0
    else:
        elapsed_h = None
        epochs = [None] * len(seg)

    sailed_nm = _path_len_nm(pts)
    opt_nm = oracle.get("total_sailed_nm") or (_path_len_nm(opt_pts) if opt_pts else None)
    rhumb_nm = _hav_nm(start_pt, finish_pt)
    xtes = [x for x in (_xte_to_path(p, opt_pts) for p in pts) if x is not None]
    side = optimizer_first_beat_side(pts, start_pt, (marks[1][2], marks[1][3]) if len(marks) > 1 else None)

    oracle_h = oracle.get("total_hours")
    out = {
        "available": True, "source": track.get("source"), "boat": track.get("boat"),
        "fixes_scored": len(seg), "fixes_total": len(fixes),
        "elapsed_hours": round(elapsed_h, 2) if elapsed_h is not None else None,
        "oracle_hours": oracle_h,
        "time_behind_optimal_min": (round((elapsed_h - oracle_h) * 60) if (elapsed_h and oracle_h) else None),
        "sailed_nm": round(sailed_nm, 1),
        "optimal_nm": round(opt_nm, 1) if opt_nm else None,
        "rhumb_nm": round(rhumb_nm, 1),
        "extra_distance_pct": (round((sailed_nm / opt_nm - 1) * 100) if (opt_nm and opt_nm > 0) else None),
        "xte_mean_nm": round(sum(xtes) / len(xtes), 2) if xtes else None,
        "xte_p90_nm": round(sorted(xtes)[int(0.9 * (len(xtes) - 1))], 2) if xtes else None,
        "xte_max_nm": round(max(xtes), 2) if xtes else None,
        "side_worked": side,
    }
    cc = cur if (cur is not None and getattr(cur, "loaded", False)) else None
    wv = wave if (wave is not None and getattr(wave, "loaded", False)) else None
    # TRUST GATE (item A; rule per Cole 2026-09-09: refuse, per-channel, print what was refused).
    # Samples inside a channel's DANGER windows are excluded from everything that feeds the
    # learning loop (polar %, helm %, perf_bins) — a (TWS,TWA) coordinate derived from a broken
    # compass files data in the wrong bin, which no weight can fix. Track-shape metrics above
    # (XTE, side, time-behind) stay on the full track: they read GPS geometry, not the compass.
    # `unknown` is honest silence and is never refused. Refusals are counted and REPORTED —
    # measured on Jul 18, this excludes the ~23 min of steady −98° compass fault inside the race
    # window; on the healthy Jul 15 control it excludes nothing (0 danger segments).
    trust = (track or {}).get("trust") or {}
    dz = [(a, b, ch) for ch, iv in (trust.get("danger") or {}).items() for a, b in (iv or ())]
    lseg, leps = seg, epochs
    if dz:
        kept = [(f, ep) for f, ep in zip(seg, epochs)
                if ep is None or not any(a <= ep <= b for a, b, _ in dz)]
        lseg = [f for f, _ in kept]
        leps = [ep for _, ep in kept]
    out["trust"] = {
        "available": bool(trust.get("available")),
        "refused_samples": len(seg) - len(lseg),
        "refused_channels": sorted({ch for _, _, ch in dz}),
        "danger_s": (trust.get("summary") or {}).get("danger_s"),
        "line": ((trust.get("summary") or {}).get("line")
                 if trust.get("available") else trust.get("note")),
    }
    pol = _polar_pct(lseg, leps, wf, polars, cc, wv, wave_coeffs)
    if pol:
        out.update(pol)
    bins = _performance_bins(lseg, leps, wf, polars, cc, wv, wave_coeffs,
                             sail_log=(track or {}).get("sail_log"))
    if bins:
        out["perf_bins"] = bins                # observed-vs-polar by (TWS,TWA) cell — Lab-4 mining input
    if cc is not None and epochs and epochs[0] is not None:
        drifts = []
        for f, ep in zip(seg, epochs):
            if ep is None:
                continue
            try:
                drifts.append(cc.current_at(f["lat"], f["lon"], ep)[1])
            except Exception:
                pass
        if drifts:
            out["current_corrected"] = True
            out["current_mean_kn"] = round(sum(drifts) / len(drifts), 2)
            out["current_max_kn"] = round(max(drifts), 2)
    else:
        out["current_corrected"] = False
    # honest self-checks (matches the project's degraded-signal ethos): flag non-physical readings
    # that usually mean favorable current / a soft rating / an oracle-window mismatch, not real perf.
    cav = []
    tb = out["time_behind_optimal_min"]
    if tb is not None and tb < -20:
        cav.append("boat faster than the oracle line — check the oracle wind window matches the "
                   "actual race (forecast-grade or wrong-day GRIB inflates this).")
    if out.get("polar_pct") and out["polar_pct"] > 108:
        if out.get("current_corrected"):
            cav.append(f">100% of polar after removing the modelled current (mean "
                       f"{out.get('current_mean_kn', 0)} kn) — likely a soft ORC rating / sailing above "
                       "the cert. Confirm the current model is trustworthy before refining the polar up.")
        else:
            cav.append(">100% of polar with NO current correction — usually a favorable current rather "
                       "than real overspeed; a current field would disambiguate.")
    if out.get("wave_corrected") and out.get("helm_pct") is not None and out.get("polar_pct") is not None \
            and (out["helm_pct"] - out["polar_pct"]) >= 3:
        cav.append(f"Helm (flat-water-equivalent) {out['helm_pct']}% vs {out['polar_pct']}% of the flat "
                   f"polar — the ~{out['helm_pct'] - out['polar_pct']}-pt gap is the sea state "
                   f"(~{out.get('sea_state_hs_mean', 0)} m mean Hs) excused, not the crew; the learning "
                   "loop refines helm_factor off the flat-water-equivalent so waves aren't double-counted.")
    if cav:
        out["caveats"] = cav
    return out


def optimizer_first_beat_side(pts, start, first_mark, band_nm=0.4):
    """Which side of the first-beat rhumb the boat worked (mirrors judge._first_beat_side, on (lat,lon))."""
    if not pts or not first_mark:
        return "middle"
    beat = []
    for p in pts:
        beat.append(p)
        if _hav_nm(p, first_mark) < 0.5:
            break
    if len(beat) < 2:
        return "middle"
    xs = [optimizer._xtrack_nm(start[0], start[1], first_mark[0], first_mark[1], p[0], p[1]) for p in beat]
    ext = max(xs, key=abs)
    if abs(ext) < band_nm:
        return "middle"
    return "right" if ext > 0 else "left"


def _speed_angle(f, ep, twd, cur):
    """The fix's speed + true-wind-angle to compare against the polar. With a current field, this is
    speed THROUGH THE WATER + the through-water course (the polar's actual basis); else raw SOG/COG."""
    sog, cog = f["sog"], f["cog"]
    if cur is not None:
        try:
            cset, cdrift = cur.current_at(f["lat"], f["lon"], ep)
            if cdrift and cdrift > 0.02:
                sog, cog = _water_velocity(sog, cog, cset, cdrift)
        except Exception:
            pass
    return sog, (None if twd is None else abs(optimizer._wrap180(cog - twd)))


def fold_twa(twa):
    """A true wind angle as the polar knows it: 0–180°, tack dropped. The instruments publish a
    SIGNED angle and the record carries it wrapped to 0–360, so a port-tack beat arrives as
    ~300°. Until 2026-09-15 the debrief took abs() only: on Jul 18 2026 every port-tack fix
    (5,800 of 8,000) fell off the cert grid — ZERO bins from the race with the heavy-air beat —
    and the %-of-polar figure scored them against the 180° cell. Same rule as `obspolar`."""
    if twa is None:
        return None
    twa = abs(float(twa)) % 360.0
    return 360.0 - twa if twa > 180.0 else twa


def _fix_wind(f, ep, wf, cur):
    """(tws_kn, twa_deg, stw_kn) for one fix — MEASURED where the fix carries it, GRIB else.

    Item C: boat-log fixes carry the instruments' own TWS/TWA/STW (5–28 Hz aboard, ranked per
    second), which is what the polar comparison is actually about. The GRIB path stays for
    GPX/YB tracks, which carry position only — a forecast's idea of the hour is better than
    nothing, and it is labelled (`wind_source` on the score). Returns None when neither knows."""
    if f.get("tws") is not None and f.get("twa") is not None and f["tws"] > 0:
        stw = f.get("stw")
        if stw is None:
            # The paddlewheel dropped out. SOG (current-corrected only when a current field
            # exists) stands in, but it is GPS speed with the tide in it: label it INFERRED,
            # never "measured", so `propose()` and the wave fit leave it out (#49, #240).
            stw, _ = _speed_angle(f, ep, None, cur)
            return f["tws"], fold_twa(f["twa"]), stw, "inferred"
        return f["tws"], fold_twa(f["twa"]), stw, "measured"
    if wf is None or not getattr(wf, "loaded", False):
        return None
    try:
        tws, twd = wf.wind_at(f["lat"], f["lon"], ep)
    except Exception:
        return None
    if not tws or tws <= 0:
        return None
    stw, twa = _speed_angle(f, ep, twd, cur)
    return tws, fold_twa(twa), stw, "grib"


# A3/S2 below ~55° TWA sustained is not a sail plan, it is a stale log entry: the crew doused
# without tapping (measured on Jul 15 2026 — the last entry says S2 at 00:00:46Z, the boat rounds
# up at 00:02 and beats home, and every second of the beat was credited to the spinnaker as
# "S2 at 30° TWA, 29.9% of polar"). The gate is PHYSICS, not the crossover chart — crew combos
# the certificate can't rate (A3+SS, S2+SS) are real data and must never be gated on rating.
# Codes (C0) point higher than kites and are deliberately not gated.
_KITE = re.compile(r"^[AS]\d+$")
KITE_MIN_TWA_DEG = float(os.environ.get("KITE_MIN_TWA_DEG", "55"))


def _config_plausible(cfg, twa):
    if cfg is None or twa is None:
        return True
    return not (twa < KITE_MIN_TWA_DEG and any(_KITE.match(t) for t in cfg.split("+")))


def _polar_pct(seg, epochs, wf, polars, cur=None, wave=None, wave_coeffs=None):
    """% of the flat-water polar the boat ACHIEVED — speed-through-water (current-corrected when a
    current field is given) vs the polar target at the realized wind, per fix. Returns BOTH:
      - `polar_pct` — raw, vs the FLAT-WATER polar (depressed by the seaway → the honest coaching gap);
      - `helm_pct` — the sea-state loss divided back out (achieved / (polar × wave_factor)) → a
        FLAT-WATER-EQUIVALENT helm efficiency (waves excused). With no wave field, helm_pct == polar_pct.
    Both can exceed 100% (a soft ORC rating / sailing above the cert). Needs windfield + polars, else None."""
    has_measured = any(f.get("tws") is not None for f in seg)
    if polars is None or (not has_measured and (wf is None or not getattr(wf, "loaded", False))):
        return None
    P = polars
    ratios, helm_ratios, hss, srcs = [], [], [], set()
    for f, ep in zip(seg, epochs):
        if ep is None or f.get("sog") is None or f.get("cog") is None:
            continue
        w = _fix_wind(f, ep, wf, cur)
        if w is None:
            continue
        tws, twa, stw, src = w
        target = SPOL.target(P, tws, twa)      # interpolated; pinching graded vs beat speed
        if target and target > 0.5 and stw > 0.3:
            srcs.add(src)
            ratios.append(min(2.0, stw / target))
            hs = wave.wave_at(f["lat"], f["lon"], ep) if wave is not None else 0.0
            wfac = optimizer._wave_factor(hs, twa, wave_coeffs) if wave is not None else 1.0
            helm_ratios.append(min(2.0, stw / (target * wfac)) if wfac > 0 else min(2.0, stw / target))
            hss.append(hs)
    if len(ratios) < 5:
        return None
    out = {"polar_pct": round(100 * sum(ratios) / len(ratios)),
           "helm_pct": round(100 * sum(helm_ratios) / len(helm_ratios)),
           "polar_samples": len(ratios), "wave_corrected": wave is not None,
           # "measured" only when every scored fix had measured wind AND measured STW (#49)
           "wind_source": _source_label(srcs)}
    if wave is not None and hss:
        out["sea_state_hs_mean"] = round(sum(hss) / len(hss), 2)
    return out


def _source_label(srcs):
    """One label for a set of per-sample sources: the source when they all agree, else "mixed"."""
    srcs = set(srcs)
    return next(iter(srcs)) if len(srcs) == 1 else "mixed"


def _nearest_cell(polars, tws, twa):
    """The cert cell a sample belongs to: the nearest TWS ROW first, then the nearest TWA in that
    row. Adding |ΔTWS kn| to |ΔTWA °| (the rule here until #63, removed from the optimizer by #30)
    mixes units, so a sample could land in a cell a whole wind row away."""
    rows = sorted({p[0] for p in polars})
    if not rows:
        return None
    row = min(rows, key=lambda r: abs(r - tws))
    return min((p for p in polars if p[0] == row), key=lambda p: abs(p[1] - twa))


_BIN_MIN_SAMPLES, _BIN_PCTILE = 4, 80.0       # min slices to trust a cell; "best achievable" percentile


def _point_of_sail(twa):
    return "upwind" if twa <= 70 else ("reaching" if twa <= 120 else "downwind")


def _pctile(xs, q):
    s = sorted(xs)
    if not s:
        return None
    i = (q / 100.0) * (len(s) - 1)
    lo = int(i)
    return s[lo] if lo + 1 >= len(s) else s[lo] + (s[lo + 1] - s[lo]) * (i - lo)


def config_at(sail_log, epoch):
    """The crew sail CONFIGURATION active at `epoch`, from the timestamped sail log the boat
    keeps (the sails bar): 'C0+J2', 'A3+SS+R1', … None before the first entry / no log. This is
    what lets per-config observed polars accumulate for combinations the crossover chart doesn't
    rate — the crew innovates, the data follows."""
    if not sail_log or epoch is None:
        return None
    cfg = None
    for e in sail_log:
        ts = e.get("ts") if e.get("ts") is not None else e.get("t")
        if ts is None or ts > epoch:
            break
        fly = sorted(x for x in (e.get("flying") or []) if x)
        cfg = ("+".join(fly) + (("+" + str(e["reef"]).upper()) if e.get("reef") else "")) if fly else None
    return cfg


def _performance_bins(seg, epochs, wf, polars, cur=None, wave=None, wave_coeffs=None, sail_log=None):
    """Speed-through-water (current-corrected when a current field is given) vs the polar target,
    snapped to the ORC cert's OWN (TWS,TWA) grid cells — the Lab-4 refined-polar input. Snapping to the
    cert grid (not arbitrary bins) is what lets an approved adjustment line up 1:1 with the cell the
    optimizer reads (the overlay multiplies those cells), so the overlay actually bites. A high
    percentile (80th) per cell = 'best achievable' (rejects lulls/steering scatter); can exceed the
    cert (soft rating). Needs the actual-wind field + ≥ a few samples/cell, else [].

    Each cell also carries `hs_mean` (mean sea state) and `pct_flat` (the raw `pct` with the sea-state
    loss divided out) — `pct` (raw vs flat polar) + `hs_mean` are the WAVE-CALIBRATION input (fit the
    Hs slope), while `pct_flat` is the FLAT-WATER shape the polar-overlay refinement uses (so a cell
    sailed in a big head sea isn't mistaken for a weak polar angle)."""
    has_measured = any(f.get("tws") is not None for f in seg)
    if polars is None or (not has_measured and (wf is None or not getattr(wf, "loaded", False))):
        return []
    cells = {}            # (cert_tws, cert_twa, target, cfg) -> [(stw / own target, hs, src)]
    for f, ep in zip(seg, epochs):
        if ep is None or f.get("sog") is None or f.get("cog") is None or f["sog"] <= 0.3:
            continue
        w = _fix_wind(f, ep, wf, cur)
        if w is None:
            continue
        tws, twa, stw, wsrc = w
        if twa is None or twa < 30 or stw is None or stw <= 0.3:
            continue
        cell = _nearest_cell(polars, tws, twa)
        if cell is None or abs(cell[0] - tws) > 3.0 or abs(cell[1] - twa) > 18.0:   # off-grid, skip
            continue
        # Each sample is graded against the polar at ITS OWN wind, not its cell's corner (#63):
        # the 80th percentile of raw speeds in a cell picks the windier side of it, so a boat
        # sailing exactly on the polar read 112% at 4 kn.
        own = SPOL.target(polars, tws, twa)
        if not own or own <= 0.5:
            continue
        hs = wave.wave_at(f["lat"], f["lon"], ep) if wave is not None else 0.0
        cfg = config_at(sail_log, ep)
        if not _config_plausible(cfg, twa):
            # the log says spinnaker, the wind angle says impossible — a douse nobody tapped.
            # UNATTRIBUTED, per Cole 2026-09-09: never credited to the wrong sail, never dropped.
            cfg = None
        cells.setdefault((cell[0], cell[1], cell[2], cfg), []).append((stw / own, hs, wsrc))
    out = []
    for (tws_c, twa_c, target, cfg), samples in sorted(
            cells.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][3] or "")):
        if len(samples) < _BIN_MIN_SAMPLES or not target or target <= 0.5:
            continue
        ratio = _pctile([r for r, _h, _w in samples], _BIN_PCTILE)
        hs_mean = round(sum(h for _r, h, _w in samples) / len(samples), 2)
        pct = round(100 * ratio)
        row = {"tws": tws_c, "twa": twa_c, "point_of_sail": _point_of_sail(twa_c),
               # best_stw is that ratio at the cell's own wind, so best/target == pct
               "samples": len(samples), "best_stw": round(ratio * target, 2),
               "target_stw": round(target, 2), "pct": pct,
               "config": cfg,      # the crew sail configuration this cell was sailed under
               # a cell is only "measured" when EVERY sample's TWS, TWA and STW came off the boat
               # (Cole 2026-09-09: actual polars, off measured angles and measured wind speed —
               # one forecast-derived or SOG-inferred sample disqualifies the cell for refinement)
               "wind_source": _source_label(w for _r, _h, w in samples)}
        if wave is not None:
            wfac = optimizer._wave_factor(hs_mean, twa_c, wave_coeffs)
            row["hs_mean"] = hs_mean
            row["pct_flat"] = round(pct / wfac) if wfac > 0 else pct
        out.append(row)
    return out


# ---- persistence (one stored track per RECORDING; '_'-prefixed so the race library skips it) ---
# A race definition holds as many recordings as the boat made under it — Bayview 2026 carries the
# Jul 15 practice sail and the Jul 18 race — so the stored track is keyed on (race, window start),
# not on the race alone. Before 2026-09-15 loading one replaced the other and the debrief silently
# judged whichever was last fetched. A GPX/YB track has no window and keeps the bare race path,
# which is also the pre-2026-09-15 file, so existing tracks load unchanged.
# A practice sail with no race (#322) files its tracks under this key. '@' never survives the
# race-id sanitizing below, so no race can collide with it.
NO_RACE = "@norace"


def _rid(race_id):
    if race_id is None:
        return NO_RACE
    return "".join(c for c in str(race_id).lower() if c.isalnum() or c in "_-")


def _path(race_id, recording=None):
    rid = _rid(race_id)
    if recording is None:
        return os.path.join(TRACK_DIR, f"_track_{rid}.json")
    return os.path.join(TRACK_DIR, f"_track_{rid}__{int(float(recording))}.json")


def recording_of(track):
    """The recording a stored track belongs to — its window start, or None for GPX/YB."""
    return ((track or {}).get("window") or {}).get("start_ts")


def save_track(race_id, track):
    os.makedirs(TRACK_DIR, exist_ok=True)
    meta = {"race_id": race_id, "source": track.get("source"), "boat": track.get("boat"),
            "n": track.get("n") or len(track.get("fixes") or []),
            "matched_by": track.get("matched_by"),
            # boat-log tracks carry the race window they were cut to (derived vs the ⏺ LOG
            # marker, with its provenance) — a track is only as trustworthy as its bounds
            "window": track.get("window"),
            # ...and the trust sweep over that window (item A): per-channel segments + the
            # danger intervals score_track refuses bins from
            "trust": track.get("trust"),
            "sail_changes": len(track.get("sail_log") or [])}
    with atomicio.atomic_open(_path(race_id, recording_of(track)), "w") as fh:
        # sail_log = the crew's timestamped CONFIGURATION history (boat-log tracks) — the
        # per-config polar-development input; GPX/YB tracks simply don't carry one
        json.dump({**meta, "fixes": track.get("fixes") or [],
                   "sail_log": track.get("sail_log") or []}, fh)
    return meta


def load_track(race_id, recording=None):
    t = _read(_path(race_id, recording))
    if t is None and recording is not None:
        # The track stored before 2026-09-15 sits at the bare race path and carries a window all
        # the same — it IS a recording, just filed under the old one-per-race scheme. Serve it
        # when its window is the one asked for, so an existing debrief keeps working.
        legacy = _read(_path(race_id))
        if legacy is not None and _near(recording_of(legacy), recording):
            return legacy
    return t


def _read(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _near(a, b, tol=1.0):
    return a is not None and b is not None and abs(float(a) - float(b)) < tol


def list_tracks(race_id):
    """Every stored track for this race (None: the practice sails with no race, #322), newest
    recording first — meta only, no fixes."""
    rid = _rid(race_id)
    out = []
    for name in sorted(os.listdir(TRACK_DIR) if os.path.isdir(TRACK_DIR) else []):
        if not (name == f"_track_{rid}.json" or name.startswith(f"_track_{rid}__")):
            continue
        try:
            with open(os.path.join(TRACK_DIR, name)) as fh:
                t = json.load(fh)
        except (OSError, ValueError):
            continue
        out.append({"race_id": race_id, "recording": recording_of(t), "source": t.get("source"),
                    "legacy_path": name == f"_track_{rid}.json" and recording_of(t) is not None,
                    "boat": t.get("boat"), "n": len(t.get("fixes") or []), "window": t.get("window"),
                    "trust": t.get("trust"), "sail_changes": len(t.get("sail_log") or [])})
    return sorted(out, key=lambda x: x["recording"] or 0, reverse=True)


def clear_track(race_id, recording=None):
    try:
        os.remove(_path(race_id, recording))
        return True
    except OSError:
        return False

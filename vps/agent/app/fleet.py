"""Handicap-aware FLEET tactics — classify AIS targets against the pre-loaded race roster and turn
the matched competitors into tactical intelligence: course progress, leverage, and the ORC
**corrected-time delta** (who I actually need to beat, and by how much — NOT raw on-water position).

Compliance (RRS 41): this is CLEAN in-race. The targets arrive on the boat's OWN AIS receiver
(other-vessel Signal K contexts); the roster + ORC handicaps are PRE-LOADED public homework, frozen
at the gun; the geometry + handicap math run on the boat's OWN computer. The engine COMPUTES; the LLM
interprets and may recommend (pressure, cover/split), grounded in that data. No mid-race cloud call.

Built source-agnostic on the Phase-9.0 seam (`datasource.active()` + the `ais` helpers), so the same
code runs in the cloud (`CloudSource`: `ais_targets`+`telemetry_raw`+`app_state`) and onboard the Pi
(`OnboardSource`: other-vessel SK contexts + the engine SQLite). It extends the collision-only AIS
layer to TACTICAL: FLEET (matched to the roster) vs TRAFFIC (the always-on collision guard).

FUZZY by construction (perflab item-5): AIS coverage is partial (not every boat transmits; Class B is
laggy), name/MMSI matching is imperfect, and corrected-time is a projection — so every competitor row
carries a confidence and the gaps are stated honestly. Treat as soft signals, never gospel.
"""
import math
import time
import os
import re

from shared import race_def

from . import datasource, ais, navigator, tracker

# corrected-time tags
_RIVAL_BAND_S = 180.0       # within ±3 min corrected → "the boat you're racing"
_TOT_K = 600.0              # ToT ≈ K/GPH; K cancels in any ratio, so its exact value only scales the
                            # constant — we use the conventional 600 so a lone displayed coeff is sane.

# tracker fusion
_TRACKER_MATCH_NM = float(os.environ.get("TRACKER_MATCH_NM", "0.5"))  # AIS↔tracker-fix proximity match
_SRC_RANK = {"ais": 0, "tracker": 1}     # live own-receiver AIS outranks the delayed tracker for the face


# --- name / roster matching --------------------------------------------------
def _norm(s):
    """Normalize a vessel name for fuzzy matching: lowercase, drop non-alphanumerics."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _match(target, roster):
    """Match a raw AIS target to a roster entry. MMSI first (exact → high confidence), then a
    normalized-name containment test (medium). Returns (entry, matched_by, confidence) or
    (None, None, 0.0)."""
    tm = str(target.get("mmsi") or "").strip()
    if tm:
        for e in roster:
            if str(e.get("mmsi") or "").strip() and str(e["mmsi"]).strip() == tm:
                return e, "mmsi", 0.95
    tn = _norm(target.get("name"))
    if tn:
        for e in roster:
            en = _norm(e.get("boat"))
            if en and (en == tn or en in tn or tn in en):
                return e, "name", 0.6 if en == tn else 0.45
    return None, None, 0.0


# --- ORC corrected-time model ------------------------------------------------
def _as_float(v):
    """Parse a handicap value tolerantly: numbers pass through; a string like '1.050' or '1.05 GPH'
    yields its leading number; junk ('DNC', 'n/a', '') → None. Extracted/pasted rosters carry messy
    ratings, and one bad value must NOT crash the fleet + strategy read (it would 500 both endpoints)."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"\s*([-+]?\d*\.?\d+)", str(v))
    return float(m.group(1)) if m else None


def _tot_coeff(entry, scoring_method):
    """ORC Time-on-Time coefficient for an entry: corrected = elapsed × ToT. Prefer the published
    single-number `rating` (already a ToT coeff); else derive from GPH (ToT ≈ K/GPH — a faster boat
    has a lower GPH and a higher coefficient). Returns None if neither is known/parseable."""
    r = _as_float(entry.get("rating"))
    if r:
        return r
    if entry.get("_strict_tot"):        # the race names its column: no number = no rating (#311)
        return None
    g = _as_float(entry.get("orc_gph") or entry.get("gph"))
    return _TOT_K / g if g else None


def _no_rating(entry, is_tod):
    """True when the boat has no number the race can be scored on."""
    return (_allowance_s_per_nm(entry) if is_tod else _tot_coeff(entry, None)) is None


def _allowance_s_per_nm(entry):
    """ORC Time-on-Distance allowance (s/nm): the race's own ToD column when the Lab imported one
    (`tod_allowance`, #311), else GPH. Returns None if unknown/unparseable."""
    a = _as_float(entry.get("tod_allowance"))
    if a:
        return a
    if entry.get("_strict_tod"):        # the race names its ToD column: no allowance = no rating
        return None
    g = _as_float(entry.get("orc_gph") or entry.get("gph"))
    return g if g else None


_TOD_RE = re.compile(r"time[- ]on[- ]distance|\btod\b")
_TOT_RE = re.compile(r"time[- ]on[- ]time|\btot\b")


def _scoring_kind(method):
    """'tot' | 'tod' | None (unsupported) from the race's scoring text. Empty text keeps the old
    default (ToT, with a gap note). Anything else must name ToT or ToD, and only one of them:
    an unknown method (performance curve, PHRF, one-design) used to be scored as ToT silently."""
    m = (method or "").strip().lower()
    if not m:
        return "tot"
    tod, tot = bool(_TOD_RE.search(m)), bool(_TOT_RE.search(m))
    if tod == tot:
        return None
    return "tod" if tod else "tot"


# --- course geometry (flat-plane nm; matches ais.py / navigator scale) -------
def _nm(lat0, lon0, lat, lon):
    """(east, north) of (lat,lon) relative to (lat0,lon0), in nm. `lon` is taken on lon0's axis, so
    a course across 180° stays one flat frame (#442)."""
    de = (navigator.near_lon(lon, lon0) - lon0) * 60.0 * math.cos(math.radians(lat0))
    dn = (lat - lat0) * 60.0
    return de, dn


def _course_progress(pe, pn, pts):
    """pts = [(e,n)] course marks in nm (start..finish). Project (pe,pn) onto the polyline.
    Returns (dtf_nm, leverage_nm, leg_index). dtf = remaining distance along the course to the
    finish; leverage = signed offset from the nearest leg's line (+ = right of the course heading)."""
    best = None
    for i in range(len(pts) - 1):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        vx, vy = bx - ax, by - ay
        seg2 = vx * vx + vy * vy
        if seg2 < 1e-9:
            continue
        t = ((pe - ax) * vx + (pn - ay) * vy) / seg2          # projection fraction onto the leg
        tc = max(0.0, min(1.0, t))
        projx, projy = ax + tc * vx, ay + tc * vy
        perp = math.hypot(pe - projx, pn - projy)
        # signed cross-track from the leg's LINE (not the clamped point, which past an endpoint is
        # the distance to the mark and makes two boats' offsets incomparable). + = right.
        xte = -(vx * (pn - ay) - vy * (pe - ax)) / math.sqrt(seg2)
        if best is None or perp < best[0]:
            # remaining distance: rest of this leg + all later legs
            rem = math.hypot(bx - projx, by - projy)
            for j in range(i + 1, len(pts) - 1):
                rem += math.hypot(pts[j + 1][0] - pts[j][0], pts[j + 1][1] - pts[j][1])
            best = (perp, rem, xte, i)
    if best is None:
        return None, None, None
    return best[1], best[2], best[3]


# --- main --------------------------------------------------------------------
def _active_route():
    try:
        from . import navigator
        return navigator._active or "race"
    except Exception:
        return "race"


def _fleet_row(entry, obj, matched_by, mconf, source, pts, origin, own, own_dtf,
               method, is_tod, own_tot, own_alw, age_s=None, corr=None):
    """Build one matched-competitor row from a position-bearing object `obj` (lat/lon/sog/cog/mmsi).
    Shared by the live-AIS and the delayed-tracker paths so the geometry + corrected-time + confidence
    math is identical. `source` = 'ais' (own receiver, real-time) | 'tracker' (delayed, aged); a tracker
    fix carries `obj['_posconf']` (age decay) and `age_s`. Returns (row, dtf_nm)."""
    row = {"boat": entry.get("boat"), "division": entry.get("division", ""),
           "mmsi": obj.get("mmsi"), "matched_by": matched_by, "source": source,
           "sog": round(obj["sog"], 1) if obj.get("sog") is not None else None,
           "cog": round(obj["cog"]) if obj.get("cog") is not None else None}
    if age_s is not None:
        row["age_s"] = age_s
    if own.get("lat") is not None and obj.get("lat") is not None:
        de, dn = ais._enu_nm(own["lat"], own["lon"], obj["lat"], obj["lon"])
        row["range_nm"] = round(math.hypot(de, dn), 2)
        row["bearing"] = round((math.degrees(math.atan2(de, dn)) + 360) % 360)
    dtf = None
    if pts and obj.get("lat") is not None:
        te, tn = _nm(origin[0], origin[1], obj["lat"], obj["lon"])
        dtf, lev, leg = _course_progress(te, tn, pts)
        row["dtf_nm"] = round(dtf, 2) if dtf is not None else None
        row["leverage_nm"] = round(lev, 2) if lev is not None else None
        row["leg_index"] = leg   # which leg leverage_nm is measured against
        if own_dtf is not None and dtf is not None:
            row["on_water_lead_nm"] = round(own_dtf - dtf, 2)   # + = they're ahead on the water
    c = corr or {}
    gun = c.get("gun_for", lambda d: None)(entry.get("division"))
    e_them = (c["now"] - gun) if (gun and c.get("now")) else None
    cdelta, basis, _ = _corrected_delta(entry, method, is_tod, dtf, own_dtf,
                                        obj.get("sog"), own.get("sog"), own_tot, own_alw,
                                        e_them=e_them, e_us=c.get("e_us"),
                                        course_nm=c.get("course_nm"))
    if cdelta is not None:
        row["corrected_delta_s"] = round(cdelta)
        row["corrected_basis"] = basis
    # confidence = match × handicap-known × course-known × position-freshness (age decay; 1.0 for live)
    hconf = 0.4 if _no_rating(entry, is_tod) else 1.0
    if _no_rating(entry, is_tod):
        row["no_rating"] = True
    cconf = 1.0 if dtf is not None else 0.5
    posconf = obj.get("_posconf", 1.0)
    row["confidence"] = round(mconf * hconf * cconf * posconf, 2)
    row["tag"] = _tag(row)
    return row, dtf


def get_fleet(max_range_nm: float = 40.0):
    """Fleet tactical view: matched competitors with course progress + corrected-time delta, plus
    the unmatched AIS traffic (the collision layer is unchanged). Folds in a permitted public race
    tracker as a second, DELAYED source — identity-resolving unmatched AIS targets by proximity and
    adding over-the-horizon roster boats not on our AIS at all (every tracker row aged +
    confidence-reduced). Sorted rivals-first (smallest absolute corrected delta; live AIS outranks the
    delayed tracker). Returns a dict ready for the tool / endpoint / dashboard tile."""
    blob = datasource.active().get_fleet() or {}
    roster = blob.get("fleet") or []
    own_cfg = blob.get("own") or {}
    scoring = blob.get("scoring") or {}
    method = (scoring.get("method") or "").lower()
    if not method.strip() and _scoring_kind(scoring.get("system")) in ("tot", "tod"):
        method = (scoring.get("system") or "").lower()     # a system field that names the method
    kind = _scoring_kind(method)
    # which rating the race scores on (#311): the same race-definition field the Lab import reads
    spec = race_def.rating_spec({"rules_profile": {"scoring": scoring}, "own": own_cfg})
    system = spec["system"]
    if system and system != "ORC":
        kind = None                         # only ORC math here; PHRF/IRC/one-design say so below
    is_tod = kind == "tod"

    gaps = []
    if not roster:
        return {"available": False, "note": "No fleet list loaded.", "fleet": [], "traffic": []}
    if kind is None and system and system != "ORC":
        gaps.append(f"{system} scoring not supported, no corrected gaps")
    elif kind is None:
        # an unsupported method (performance curve, one-design, PHRF ToD+ToT mix, ...) must not
        # be scored as ToT behind the crew's back: no corrected gaps at all, and say so.
        gaps.append(f"scoring '{scoring.get('method')}' not supported, no corrected gaps")
    elif not method.strip():
        gaps.append("no scoring set, using Time-on-Time")
    rows = [r for r in scoring.get("course_columns") or [] if isinstance(r, dict)]
    has_col = spec["column"] or any(r.get("column") for r in rows)
    has_tod = (spec["column_tod"] or scoring.get("rating_column_tod")
               or any(r.get("column_tod") for r in rows))
    # the column the race scores on: ToD allowance for a ToD race, else the ToT coefficient
    if kind is not None and system == "ORC" and not (has_tod if is_tod else has_col):
        gaps.append("rating column unknown, gaps may be off")
    # #311: where the boat's course names a column, a boat without that number (e.g. cleared after
    # a column switch) gets no corrected time — never a coefficient made up from GPH. The blob
    # carries each boat's columns (race_def.fleet_blob → rating_col / tod_col); an older blob
    # without them falls back to "any column named anywhere".
    def _strict(e):
        return {"_strict_tot": bool(e["rating_col"]) if "rating_col" in e else bool(has_col),
                "_strict_tod": bool(e["tod_col"]) if "tod_col" in e else bool(has_tod)}
    roster = [dict(e, **_strict(e)) for e in roster if isinstance(e, dict)]
    own_cfg = dict(own_cfg, **_strict(own_cfg))
    if kind is not None:
        key = "_strict_tod" if is_tod else "_strict_tot"
        n = sum(1 for e in roster if e[key] and _no_rating(e, is_tod))
        if n:
            gaps.append(f"{n} boat{'s' if n != 1 else ''} with no rating for the race's column, "
                        "no corrected time for them")

    own = ais._own_ship()
    raw = datasource.active().ais_targets(ais.AIS_WINDOW_MIN)

    # course marks (the loaded homework) → flat-plane nm polyline about own position (or first mark)
    route = _active_route()
    marks = datasource.active().marks(route)
    pts = None
    origin = None
    if len(marks) >= 2:
        origin = (marks[0]["lat"], marks[0]["lon"])
        pts = [_nm(origin[0], origin[1], m["lat"], m["lon"]) for m in marks]
    else:
        gaps.append("no course loaded, no distance to finish")

    # own progress
    own_dtf = own_lev = own_leg = None
    # No own rating = no corrected gaps (#240). Assuming 1.0 made every delta wrong by the
    # rating ratio and nothing said so. None flows through _corrected_delta, which withholds.
    own_tot = _tot_coeff(own_cfg, method)
    own_alw = _allowance_s_per_nm(own_cfg)
    corrected_withheld = True
    if kind is None:
        own_tot = own_alw = None
    elif is_tod and own_alw is None:
        gaps.append("own GPH missing, no corrected gaps")
    elif not is_tod and own_tot is None:
        gaps.append("own rating missing, no corrected gaps")
    else:
        corrected_withheld = False
    if pts and own.get("lat") is not None:
        oe, on = _nm(origin[0], origin[1], own["lat"], own["lon"])
        own_dtf, own_lev, own_leg = _course_progress(oe, on, pts)

    # elapsed-time context: division guns (SIs) / the race-log session → FULL-race corrected
    # (the best estimate); no gun anywhere → remaining-race basis, flagged
    gun_for, gun_source, gun_approx = _gun_resolver(blob)
    now = time.time()
    own_gun = gun_for(own_cfg.get("division"))
    course_nm = sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
                    for i in range(len(pts) - 1)) if pts else None
    corr = {"now": now, "gun_for": gun_for,
            "e_us": (now - own_gun) if own_gun else None, "course_nm": course_nm}
    if corr["e_us"] is None:
        gaps.append("no start time known, gaps cover the rest of the race only")
    elif gun_source == "session" and gun_approx:
        gaps.append("one start time used for all divisions, rough if starts were staggered")

    fleet, unmatched = [], []
    for r in raw:
        entry, matched_by, mconf = _match(r, roster)
        if entry is None:
            unmatched.append(r)                  # keep the full target for tracker identity-resolution
            continue
        row, _ = _fleet_row(entry, {**r, "_posconf": 1.0}, matched_by, mconf, "ais",
                            pts, origin, own, own_dtf, method, is_tod, own_tot, own_alw,
                            corr=corr)
        fleet.append(row)

    # --- public race tracker: a permitted, DELAYED, over-the-horizon source ----------------------
    tk_status = _merge_tracker(blob, roster, fleet, unmatched, pts, origin, own, own_dtf,
                               method, is_tod, own_tot, own_alw, gaps, corr=corr)

    # unmatched targets that the tracker couldn't identify stay in the collision layer (a light passthrough)
    traffic = [{"mmsi": r.get("mmsi"), "name": r.get("name"),
                "sog": round(r["sog"], 1) if r.get("sog") is not None else None} for r in unmatched]

    # rivals first: smallest |corrected delta|, then live AIS over the delayed tracker, then nearest
    fleet.sort(key=lambda x: (abs(x.get("corrected_delta_s", 1e9)),
                              _SRC_RANK.get(x.get("source"), 9), x.get("range_nm", 1e9)))
    standings, own_rank = _standings(roster, fleet, own_cfg, own_dtf, own.get("sog"),
                                     method, is_tod, own_tot, own_alw, corr=corr,
                                     withheld=corrected_withheld)
    return {
        "available": True,
        "scoring_method": scoring.get("method") or ("Time-on-Distance" if is_tod else "Time-on-Time"),
        "roster_size": len(roster),
        "standings": standings, "own_rank": own_rank,
        "corrected_basis": "full" if corr.get("e_us") is not None else "remaining",
        "gun_source": gun_source,
        "own_division": (own_cfg.get("division") or "").strip() or None,
        "own": {"dtf_nm": round(own_dtf, 2) if own_dtf is not None else None,
                "leverage_nm": round(own_lev, 2) if own_lev is not None else None,
                "leg_index": own_leg,
                "fix": own.get("lat") is not None},
        "count_matched": len(fleet), "count_traffic": len(traffic),
        "count_ais": sum(1 for f in fleet if f.get("source") == "ais"),
        "count_tracker": sum(1 for f in fleet if f.get("source") == "tracker"),
        "tracker": tk_status,
        "fleet": fleet, "traffic": traffic,
        "gaps": gaps or None,
        "note": "Corrected times are estimates. AIS is patchy, tracker is delayed.",
    }


def _standings(roster, fleet_rows, own_cfg, own_dtf, own_sog, method, is_tod,
               own_tot, own_alw, corr=None, withheld=False):
    """WHOLE-FLEET ranked standings estimate (the FLEET tile's view). Every roster boat gets its
    best-available position (own AIS live · public-tracker fix aged · DEAD-RECKONED forward from
    that fix at its observed pace, falling back to our pace scaled by the handicap ratio) and a
    remaining-race corrected-time delta vs us → ranked. Our division is MARKED, not filtered
    (crew decision 2026-07-08: whole fleet ranked, markers for our division). Ranks are the
    REMAINING race on corrected time (start-time-free — the same honest metric as the rival
    deltas); full-race standings would need per-division gun times. Everything confidence-flagged.
    Returns (standings, own_rank)."""
    own_div = (own_cfg.get("division") or "").strip()
    own_gph = _num_or_none(own_cfg.get("orc_gph"))
    by_boat = {}
    for r in fleet_rows:
        k = (r.get("boat") or "").strip().lower()
        if k and (k not in by_boat or _SRC_RANK.get(r.get("source"), 9)
                  < _SRC_RANK.get(by_boat[k].get("source"), 9)):
            by_boat[k] = r
    out = []
    for e in roster:
        boat = (e.get("boat") or "").strip()
        div = (e.get("division") or "").strip()
        r = by_boat.get(boat.lower())
        row = {"boat": boat, "division": div,
               "our_division": bool(own_div) and div.lower() == own_div.lower()}
        if _no_rating(e, is_tod):
            row["no_rating"] = True
        if r:
            row.update({"source": r.get("source"), "age_s": r.get("age_s"),
                        "confidence": r.get("confidence"),
                        "dtf_nm": r.get("dtf_nm"),
                        "on_water_lead_nm": r.get("on_water_lead_nm"),
                        "corrected_delta_s": r.get("corrected_delta_s")})
            # DEAD RECKONING: advance an AGED tracker fix along the course at the boat's pace
            # (its own SOG at the fix; else our pace scaled by the GPH ratio — what the rating
            # says its relative speed should be). Re-project the corrected delta off the DR'd
            # position. Live AIS (no age) skips this.
            age = r.get("age_s")
            if (age or 0) > 120 and r.get("dtf_nm") is not None:
                pace = r.get("sog")
                if not pace or pace <= 0.5:
                    gph = _num_or_none(e.get("orc_gph"))
                    if own_sog and own_gph and gph and gph > 0:
                        pace = own_sog * (own_gph / gph)
                if pace and pace > 0.5:
                    adv = age / 3600.0 * pace
                    est = max(0.0, r["dtf_nm"] - adv)
                    row["dtf_nm"] = round(est, 2)
                    row["dr_nm"] = round(adv, 2)
                    if own_dtf is not None:
                        row["on_water_lead_nm"] = round(own_dtf - est, 2)
                    c = corr or {}
                    gun = c.get("gun_for", lambda d: None)(e.get("division"))
                    e_them = (c["now"] - gun) if (gun and c.get("now")) else None
                    cd, basis, _ = _corrected_delta(e, method, is_tod, est, own_dtf,
                                                    pace, own_sog, own_tot, own_alw,
                                                    e_them=e_them, e_us=c.get("e_us"),
                                                    course_nm=c.get("course_nm"))
                    if cd is not None:
                        row["corrected_delta_s"] = round(cd)
        else:
            row.update({"source": None, "confidence": 0.0,
                        "note": "not seen on AIS or tracker yet"})
        out.append(row)
    # our own boat rides in the ranking at delta 0
    # with corrected time withheld (no own rating / unsupported scoring) we are not ranked
    # either: "1st of 1" would read as leading.
    own_row = {"boat": own_cfg.get("boat") or "US", "division": own_div, "our_division": True,
               "source": "own", "corrected_delta_s": None if withheld else 0, "dtf_nm":
               round(own_dtf, 2) if own_dtf is not None else None, "confidence": 1.0}
    ranked = sorted([r for r in out + [own_row] if r.get("corrected_delta_s") is not None],
                    key=lambda r: r["corrected_delta_s"])
    unranked = [r for r in out if r.get("corrected_delta_s") is None]
    for i, r in enumerate(ranked):
        r["rank"] = i + 1
    div_rows = [r for r in ranked if r.get("our_division")]
    for i, r in enumerate(div_rows):
        r["division_rank"] = i + 1
    own_rank = {"overall": own_row.get("rank"), "of": len(ranked),
                "division": own_row.get("division_rank"), "division_of": len(div_rows),
                "unranked": len(unranked)}
    return ranked + unranked + ([own_row] if withheld else []), own_rank


def _session_gun():
    """The active race-log session's start (kind=race) — the onboard fallback gun when the SIs'
    division starts haven't been loaded. Cloud datasource has no sessions → None."""
    try:
        src = datasource.active()
        if hasattr(src, "session_current"):
            cur = src.session_current()
            if cur and cur.get("kind") == "race":
                return cur.get("start_ts")
    except Exception:
        pass
    return None


def _gun_resolver(blob):
    """(gun_for(division) → epoch|None, own_gun, approx: bool, source: str|None). Priority:
    the blob's division_starts (SIs, exact per division) → the race-log session start applied to
    EVERY division (approximate for staggered guns — flagged)."""
    ds = {str(k).strip().lower(): v for k, v in (blob.get("division_starts") or {}).items()}
    session = _session_gun()
    if ds:
        def gun_for(div):
            g = ds.get((div or "").strip().lower())
            return g if g is not None else session
        return gun_for, "division_starts", bool(session)
    if session:
        return (lambda div: session), "session", True
    return (lambda div: None), None, False


def _num_or_none(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _merge_tracker(blob, roster, fleet, unmatched, pts, origin, own, own_dtf,
                   method, is_tod, own_tot, own_alw, gaps, corr=None):
    """Fold a permitted public race tracker into the fleet view. Two uses (perflab item-6): (a) IDENTITY
    — resolve an unmatched AIS target to a roster boat by proximity to that boat's tracker fix (fills the
    AIS↔roster MMSI-match gap); (b) OVER-THE-HORIZON — add roster boats seen on the tracker but not on
    our AIS at all, as aged + confidence-reduced rows (`source='tracker'`). Mutates `fleet`/`unmatched`
    in place. Returns the tracker status dict (or None if no tracker is configured)."""
    tcfg = blob.get("tracker") or {}
    if not tcfg:
        return None
    if not tcfg.get("permitted"):
        gaps.append("tracker not allowed this race, distant boats hidden")
        return {"permitted": False, "available": False,
                "note": "Tracker not allowed this race. Check the SIs."}
    tk = tracker.positions(tcfg, centre=origin)   # origin = the course's first mark (sample feed)
    status = {"permitted": True, "available": tk["available"], "count": len(tk["positions"]),
              "fetched_at": tk["fetched_at"], "error": tk["error"], "delay_min": tk["delay_min"],
              "note": tk["note"]}
    if tk["error"]:
        gaps.append(f"tracker problem: {tk['error']}")
    # match each tracker fix to a roster entry by NAME (the tracker's value-add is identity)
    tk_matched = []
    for fx in tk["positions"]:
        e, _, _ = _match({"name": fx.get("name")}, roster)
        if e is not None:
            tk_matched.append((e, fx))
    have = {_norm(row["boat"]) for row in fleet}     # roster boats already represented by live AIS

    # (a) identity-resolve unmatched AIS targets via proximity to a roster boat's tracker fix
    still_unmatched = []
    for r in unmatched:
        resolved = None
        if r.get("lat") is not None:
            for e, fx in tk_matched:
                if _norm(e["boat"]) in have or fx.get("age_unknown"):
                    continue          # a fix of unknown age can't vouch for a live position
                de, dn = ais._enu_nm(r["lat"], r["lon"], fx["lat"], fx["lon"])
                if math.hypot(de, dn) <= _TRACKER_MATCH_NM:
                    resolved = e
                    break
        if resolved is not None:
            # a LIVE AIS position with an identity borrowed from the tracker → source stays 'ais',
            # confidence reduced for the fuzzy position match
            row, _ = _fleet_row(resolved, {**r, "_posconf": 0.6}, "tracker_position", 0.5, "ais",
                                pts, origin, own, own_dtf, method, is_tod, own_tot, own_alw,
                                corr=corr)
            row["note"] = "named from tracker position"
            fleet.append(row)
            have.add(_norm(resolved["boat"]))
        else:
            still_unmatched.append(r)
    unmatched[:] = still_unmatched

    # (b) over-the-horizon: roster boats on the tracker but not on our AIS at all
    for e, fx in tk_matched:
        if _norm(e["boat"]) in have:
            continue
        obj = {"lat": fx["lat"], "lon": fx["lon"], "sog": fx.get("sog"), "cog": fx.get("cog"),
               "mmsi": None, "_posconf": fx["confidence"]}
        row, _ = _fleet_row(e, obj, "tracker_name", 0.7, "tracker", pts, origin, own, own_dtf,
                            method, is_tod, own_tot, own_alw, age_s=fx["age_s"], corr=corr)
        if fx.get("age_unknown"):
            # position of unknown age: show it, but don't score or rank off it
            row.pop("corrected_delta_s", None)
            row.pop("corrected_basis", None)
            row["tag"] = _tag(row)
            row["age_unknown"] = True
            row["note"] = "tracker fix time unknown"
        fleet.append(row)
        have.add(_norm(e["boat"]))
    return status


def _corrected_delta(entry, method, is_tod, dtf, own_dtf, sog, own_sog, own_tot, own_alw,
                     e_them=None, e_us=None, course_nm=None):
    """Projected corrected-time delta of `entry` vs own boat, in seconds. Negative = the competitor
    is projected to BEAT us (less corrected time); positive = we beat them.

    Basis **'full'** (the BEST ESTIMATE of finish corrected time — used whenever elapsed times are
    known from the division gun times / the race-log session): corrected = (elapsed + projected
    time-to-finish) × ToT, or elapsed + ttf − allowance × the FULL course length for ToD. The
    elapsed term matters: over a long race, E × (their ToT − ours) is hours of corrected time.

    Basis 'remaining' (fallback, no gun known) = only the race still in play.
    Returns (delta_s, basis, confidence) or (None, None, 0)."""
    if dtf is None or own_dtf is None:
        return None, None, 0.0
    # project time-to-finish from each boat's speed made good toward the finish (fuzzy: use SOG)
    v_them = sog if (sog and sog > 0.5) else None
    v_us = own_sog if (own_sog and own_sog > 0.5) else None
    if v_them is None or v_us is None:
        return None, None, 0.0
    ttf_them = dtf / v_them * 3600.0          # s
    ttf_us = own_dtf / v_us * 3600.0
    full = e_them is not None and e_us is not None
    if is_tod:
        alw = _allowance_s_per_nm(entry)
        if alw is None or own_alw is None:
            return None, None, 0.0
        if full and course_nm:
            # ToD full: corrected = (elapsed + ttf) − allowance × the whole course
            corr_them = (e_them + ttf_them) - alw * course_nm
            corr_us = (e_us + ttf_us) - own_alw * course_nm
            return corr_them - corr_us, "full", 0.65
        # remaining: allowance over ONE common distance (ours). Charging each boat over its own
        # remaining miles cancels a real lead at equal GPH (#161): 1 nm ahead scored as a tie.
        return (ttf_them - ttf_us) - (alw - own_alw) * own_dtf, "remaining", 0.6
    tot_them = _tot_coeff(entry, method)
    if tot_them is None or own_tot is None:
        return None, None, 0.0
    if full:
        return (e_them + ttf_them) * tot_them - (e_us + ttf_us) * own_tot, "full", 0.65
    return ttf_them * tot_them - ttf_us * own_tot, "remaining", 0.6


def _tag(row):
    """Deterministic tactical tag the LLM can elaborate and recommend from (grounded in this data)."""
    cd = row.get("corrected_delta_s")
    if cd is None:
        lead = row.get("on_water_lead_nm")
        if lead is None:
            return "fleet"
        return "ahead_on_water" if lead > 0 else "behind_on_water"
    if abs(cd) <= _RIVAL_BAND_S:
        return "rival"                      # the boat you're actually racing on corrected time
    # tag is the COMPETITOR's standing vs us: cd<0 = they're projected to beat us → ahead.
    return "ahead_corrected" if cd < 0 else "behind_corrected"

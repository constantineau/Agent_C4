"""Tier-1 PLAY MATCHER — Playbook v2 Phase D (docs/PLAYBOOK_V2.md §6).

The v2 bundle carries PLAYS: named scenarios with machine-checkable detection predicates and a
pre-authored response. This module evaluates every play's predicates against the boat's LIVE
signals — deterministic, on the Pi engine, no LLM/Orin required, legal in-race (own instruments +
pre-loaded homework + common public data). A play whose predicates ALL hold is ARMING; hold them
for the play's sustain window and it is ARMED (raise slow); any predicate going false clears it
immediately (clear fast) — the same Schmitt discipline as the deviation/drift triggers.

Signals resolved (all existing Tier-1 reads; a signal with no live value simply doesn't arm):
  time_behind_min · xte_nm          — deviation.get_deviation (vs the frozen recommended track)
  drift_twd_deg · drift_twd_signed_deg · drift_tws_kn — drift.get_drift (vs the frozen forecast)
  shift_persistent                  — tactics.get_tactics (the engine's persistence hysteresis)
  tws_kn                            — the boat's own true wind
  fatigue_index                     — fatigue.get_fatigue
  hoisted_sail · reef · sail_out_of_service — the crew-set SAIL STATE (the dashboard's sail
                                       chips; a SET — the boat flies combinations like C0+J2 or
                                       kite+staysail; `==` predicates match membership; there is
                                       no instrument for a blown kite — the crew declares it)
  polar_pct                         — live % of the rated polar, WINDOWED (mean over the last
                                       ~10 min of STW vs the polar target at each sample's own
                                       TWS/TWA) so a tack's momentary dip can't reset a play's
                                       30-min sustain; None on a dead STW/TWS/TWA or a window
                                       less than half filled (#291)
  current_leg                       — the leg the boat is on, from the navigator's next mark:
                                       leg N is the leg ARRIVING at the loaded course's marks[N]
                                       (1-based == the next mark's index in the ordered marks).
                                       None when no course/fix — leg gating FAILS OPEN.
  tws_trend_kn_per_hr · twd_trend_deg_per_hr — trend.get_trend (1 h build/walk rate, own archive)
  plangap_twd_deg · plangap_twd_signed_deg · plangap_tws_kn — plangap.get_plangap (own OBSERVED
                                       wind vs the bundle's frozen promise for here/now)

Every predicate also reports a DISTANCE-TO-TRIGGER `closeness` (0..1, normalized gap to its
threshold); a quiet play's weakest predicate is the play's closeness, and the closest quiet plays
ride the payload as the `watchlist` ("what flips the plan", with live numbers).

LEG GATING: a play whose `applicability.legs` is a list and whose gate is HARD (bundle
`applicability.gate == "hard"`, or kind == "pace" for pre-gate bundles — a pace play's response
is a re-route FROM its specific mark, wrong anywhere else) only arms while `current_leg` is in
that list; the gate participates in the Schmitt discipline (off-leg clears fast). Advisory
applicability (sail-guidance plays authored for a forecast leg but condition-driven) never gates.

The recommendation stays the deterministic selector's; the matcher ARMS plays — the Tier-2 LLM (and
the crew) read the armed set. The auto-coach volunteers a callout when a play newly arms.
"""
from __future__ import annotations

import bisect
import os
import time

from shared import polar as SPOL
from shared import staleness

from . import buoys
from . import datasource
from . import deviation
from . import drift as drift_mod
from . import fatigue
from . import navigator
from . import plangap as plangap_mod
from . import tactics
from . import trend as trend_mod

# sustain windows come from each play's predicates (minutes). Scale for bench/tests (0 = instant).
SUSTAIN_SCALE = float(os.environ.get("MATCHER_SUSTAIN_SCALE", "1.0"))

# polar_pct window: long enough to ride through a tack, short enough to track a real slowdown
POLAR_PCT_WINDOW_MIN = float(os.environ.get("MATCHER_POLAR_WINDOW_MIN", "10"))
POLAR_PCT_MIN_SAMPLES = int(os.environ.get("MATCHER_POLAR_MIN_SAMPLES", "6"))
# ...and the window must be live and filled (#291): the newest STW, TWS and TWA each within their
# channel's dead limit (`shared/staleness.py`: 15 s aboard, 120 s in the cloud), and at least half
# of the window holding all three (30 s buckets, as tactics). Before, 6 samples anywhere in the
# 10 min were enough, so a dead wind sensor kept a play armed for up to 10 min.
_POLAR_PATHS = ("navigation.speedThroughWater", "environment.wind.speedTrue",
                "environment.wind.angleTrueWater")

# watchlist: quiet plays at least this close to arming are worth the crew's attention
WATCHLIST_CLOSENESS = float(os.environ.get("MATCHER_WATCHLIST_CLOSENESS", "0.5"))
WATCHLIST_MAX = int(os.environ.get("MATCHER_WATCHLIST_MAX", "3"))
_MS_TO_KN = 1.943844
_RAD_TO_DEG = 57.29577951308232

# per-play Schmitt state: {play_id: {"since": epoch|None, "armed_at": epoch|None}}
_ST: dict = {}


def clear_state():
    """Forget arm/sustain memory — called when a new playbook is loaded aboard."""
    _ST.clear()


# ---------------------------------------------------------------------------- crew sail state

def get_sail_state():
    """The crew-set sail state: {'hoisted': <sail>|None, 'out_of_service': [<sail>, ...], 'ts': epoch}.
    Persisted in the engine kv (onboard) / app_state (cloud) so the matcher + copilot read one
    truth. Empty dict when never set."""
    try:
        return datasource.active().get_sail_state() or {}
    except Exception:
        return {}


def _boat_sails():
    """The boat's sail names + families (`sail_inventory`, `sail_families`): the frozen playbook's
    boat model when it lists them, else the current boat's profile. {} when neither is known."""
    try:
        from . import boatinfo
        # only the boat being sailed's model: another boat's playbook may still be loaded
        bm = boatinfo.frozen_for_current((deviation._load_playbook() or {}).get("boat_model")) or {}
        if bm.get("sail_inventory") or bm.get("sail_families"):
            return bm
    except Exception:
        pass
    try:
        from . import boatinfo
        return boatinfo.profile() or {}
    except Exception:
        return {}


def _primary(flying, boat=None):
    """The driving sail of the flying set — the legacy single-sail mirror: by family, the kite
    over the Code 0 over the headsail over the staysail (#305: the boat's own names, and its own
    `sail_families` for a name the shorthand doesn't say)."""
    from shared import sail_vocab
    if not flying:
        return None
    src = _boat_sails() if boat is None else boat
    return min(flying, key=lambda s: sail_vocab.drive_rank(s, src))


def set_sail_state(hoisted=None, flying=None, reef=None, out_of_service=None):
    """Update the crew sail state. The configuration is a SET — the boat flies combinations
    (C0 alone · C0+J2 · kite+staysail …): flying=['C0','J2'] replaces the set; reef='R1' (or ''
    to shake it out); out_of_service=['S1'] replaces the gear-out list (a sail present = crew
    declared it unusable — the gear-loss plays' arming signal). hoisted='A3' is the legacy
    single-sail setter (→ flying=['A3']); the stored `hoisted` mirrors the primary driver so
    older consumers keep working. Returns the stored state."""
    st = get_sail_state()
    if flying is not None:
        st["flying"] = sorted({str(s).upper() for s in flying if s})
    elif hoisted is not None:
        st["flying"] = [str(hoisted).upper()] if hoisted != "" else []
    if reef is not None:
        st["reef"] = (str(reef).upper() or None) if reef != "" else None
    if out_of_service is not None:
        st["out_of_service"] = sorted({str(s).upper() for s in out_of_service if s})
    st.setdefault("flying", [st["hoisted"]] if st.get("hoisted") else [])
    st["hoisted"] = _primary(st["flying"])
    st["ts"] = round(time.time())
    datasource.active().save_sail_state(st)
    return st


# ---------------------------------------------------------------------------- polar % (live)

_POLAR_TABLE = None      # [(tws_kn, twa_deg, target_stw_kn)] — last good read (None = never read)
_POLAR_AT = 0.0          # monotonic time of the last read attempt
POLAR_TTL_S = 300.0      # re-read a good table this often, so an applied polar reaches the matcher
POLAR_RETRY_S = 30.0     # an empty/failed read retries sooner (was cached as [] for the process)


_POLAR_GEN = None         # the Deploy push generation the table was read under (#304)


def _deploy_generation():
    """Changes when a Deploy push replaces the boat's polar (aboard); None on the shore."""
    try:
        from . import orinassets
        return orinassets.generation()
    except Exception:
        return None


def _polar_table():
    """The polar table, re-read every POLAR_TTL_S (POLAR_RETRY_S while empty). A FAILED read keeps
    the last good table rather than wiping it; a clean empty read (the deployed boat has no polar,
    #304) empties it, so plays are never priced on the previous boat's polar."""
    global _POLAR_TABLE, _POLAR_AT, _POLAR_GEN
    now = time.monotonic()
    ttl = POLAR_TTL_S if _POLAR_TABLE else POLAR_RETRY_S
    gen = _deploy_generation()
    if _POLAR_TABLE is None or now - _POLAR_AT >= ttl or gen != _POLAR_GEN:
        try:
            fresh = [(t, a, s) for (t, a, s) in datasource.active().polars_stw() if s is not None]
            failed = False
        except Exception:
            fresh, failed = [], True
        if _deploy_generation() != gen:
            # a Deploy push landed during the read: this table may be the previous boat's.
            # Cache nothing from it; read again for the new boat (pushes are rare, pre-race)
            return _polar_table()
        if not failed or not _POLAR_TABLE:
            _POLAR_TABLE, _POLAR_AT, _POLAR_GEN = fresh, now, gen
        else:
            _POLAR_AT, _POLAR_GEN = now, gen
    return _POLAR_TABLE


def _target_stw(pol, tws_kn, twa_deg):
    """Polar target at (tws, twa), interpolated on the cached table (`shared.polar.target`: pinching
    above the beat angle grades against beat speed) — no per-sample DB round-trips. None when there
    is no table or no target there (inside 30°)."""
    if not pol:
        return None
    return SPOL.target(pol, tws_kn, twa_deg) or None


def _nearest_in(times, values, epoch, tol_s=20.0):
    """Value at the timestamp nearest `epoch` within tol; series is time-ordered."""
    if not times:
        return None
    i = bisect.bisect_left(times, epoch)
    best = None
    for j in (i - 1, i):
        if 0 <= j < len(times) and abs(times[j] - epoch) <= tol_s:
            if best is None or abs(times[j] - epoch) < abs(times[best] - epoch):
                best = j
    return values[best] if best is not None else None


def _polar_pct(now=None):
    """Live % of the rated polar: mean over the window of STW / target(tws, twa) per sample —
    windowed so a tack's dip doesn't reset a 30-min sustain. None when it can't be known: no
    polar, a dead STW/TWS/TWA, or less than half the window filled (fresh boot, a sensor just
    back). There is no one-sample fallback any more: it is exactly the thin window this rule
    refuses (#291)."""
    pol = _polar_table()
    if not pol:
        return None
    src = datasource.active()
    try:
        stw, tws, twa = (src.series(p, POLAR_PCT_WINDOW_MIN) or [] for p in _POLAR_PATHS)
    except Exception:
        return None
    now = time.time() if now is None else now
    for path, rows in zip(_POLAR_PATHS, (stw, tws, twa)):
        if not rows or staleness.is_dead(path, now - max(t for t, _ in rows)):
            return None
    pcts, joined = [], []
    if stw and tws and twa:
        tws_t, tws_v = [t for t, _ in tws], [v for _, v in tws]
        twa_t, twa_v = [t for t, _ in twa], [v for _, v in twa]
        step = max(1, len(stw) // 120)          # cap the per-poll work
        for e, v in stw[::step]:
            w, a = _nearest_in(tws_t, tws_v, e), _nearest_in(twa_t, twa_v, e)
            if v is None or w is None or a is None:
                continue
            joined.append(e)
            w_kn = w * _MS_TO_KN
            if w_kn < 3.5:
                continue                        # drifting air — the polar isn't meaningful
            tgt = _target_stw(pol, w_kn, a * _RAD_TO_DEG)
            if tgt and tgt > 0.5:
                pcts.append(v * _MS_TO_KN / tgt * 100.0)
    if staleness.coverage(joined, POLAR_PCT_WINDOW_MIN * 60, now) < staleness.MIN_WINDOW_COVERAGE:
        return None
    if len(pcts) >= POLAR_PCT_MIN_SAMPLES:
        return round(sum(pcts) / len(pcts), 1)
    return None


# ---------------------------------------------------------------------------- current leg

def _current_leg(route=None):
    """1-based number of the leg the boat is on = the next mark's index in the loaded course's
    ordered marks (leg N arrives at marks[N] — the same convention the Lab's synthesis writes
    into `applicability.legs`, both sides flatten the course with race_def.course_to_marks).
    None when unknown (no course / no fix) — leg gating fails open."""
    try:
        nav = navigator.get_navigator(route)
        if not nav.get("available"):
            return None
        idx = (nav.get("next_mark") or {}).get("index")
        return idx if isinstance(idx, int) and idx >= 1 else None
    except Exception:
        return None


# ---------------------------------------------------------------------------- signal gather

def _live_tws_kn():
    # latest_value returns the raw SI scalar (see navigator._latest) — tolerate a (value, ts) tuple
    # defensively since both shapes exist in test stubs
    try:
        v = datasource.active().latest_value("environment.wind.speedTrue")
        if isinstance(v, (tuple, list)):
            v = v[0] if v else None
        if v is not None:
            return round(float(v) * 1.943844, 1)
    except Exception:
        pass
    return None


def gather(route=None):
    """One read of every signal the play predicates reference. Each source module is fuzzy /
    hysteretic already and idempotent per poll; a source that's unavailable contributes None (its
    predicates simply can't hold)."""
    dev = deviation.get_deviation(route)
    dft = drift_mod.get_drift(route)
    tac = tactics.get_tactics(route)
    try:
        fat = fatigue.get_fatigue()
    except Exception:
        fat = {}
    st = get_sail_state()
    try:
        buo = buoys.get_buoys(route)
    except Exception:
        buo = {}
    upc = (buo.get("upcourse") or {}) if buo.get("available") else {}
    try:
        tr = trend_mod.get_trend()
        tr = tr if tr.get("available") else {}
    except Exception:
        tr = {}
    try:
        pg = plangap_mod.get_plangap(route)
        pg_ok = bool(pg.get("available"))
    except Exception:
        pg, pg_ok = {}, False
    dev_ok, dft_ok = dev.get("available"), dft.get("available")
    deg = dft.get("drift_twd_deg") if dft_ok else None
    signed = dft.get("drift_twd_signed_deg") if dft_ok else None
    wind = (tac.get("wind") or {}) if tac.get("available") else {}
    tb = dev.get("time_behind_s") if dev_ok else None
    return {
        "time_behind_min": round(tb / 60.0, 1) if isinstance(tb, (int, float)) else None,
        "xte_nm": abs(dev.get("xte_nm")) if (dev_ok and dev.get("xte_nm") is not None) else None,
        "drift_twd_deg": deg,
        # drift's own mean SIGNED shift. It was rebuilt as sign(drift_dir) × mean |shift|, which
        # overstated a mixed (left-then-right) drift and went None inside drift's ±tol "steady"
        "drift_twd_signed_deg": signed if isinstance(signed, (int, float)) else None,
        "drift_tws_kn": dft.get("drift_tws_kn") if dft_ok else None,
        "shift_persistent": bool(wind.get("persistent")) if wind else None,
        "tws_kn": _live_tws_kn(),
        "fatigue_index": fat.get("index") if isinstance(fat, dict) else None,
        # the flying SET — `==` predicates use membership on a list actual, so a play authored
        # "hoisted_sail == C0" arms whenever the C0 is among the flying combination
        "hoisted_sail": (st.get("flying") if st.get("flying") is not None
                         else ([st["hoisted"]] if st.get("hoisted") else [])),
        "reef": st.get("reef"),
        "sail_out_of_service": st.get("out_of_service") or [],
        # the up-course leading indicator (live NDBC buoy vs own wind; common public data)
        "upcourse_tws_delta_kn": upc.get("tws_delta_kn"),
        "upcourse_twd_shift_deg": upc.get("twd_shift_deg"),
        "_upcourse_name": upc.get("name") or upc.get("station"),   # crew-facing corroborator label
        "polar_pct": _polar_pct(),
        "current_leg": _current_leg(route),
        # observed wind TREND (own archive) — sail-window / pressure plays key off the build rate
        "tws_trend_kn_per_hr": tr.get("tws_trend_kn_per_hr"),
        "twd_trend_deg_per_hr": tr.get("twd_trend_deg_per_hr"),
        # PLAN GAP (own wind vs the frozen promise) — the honest "the promised breeze isn't here"
        "plangap_twd_deg": pg.get("gap_twd_deg") if pg_ok else None,
        "plangap_twd_signed_deg": pg.get("gap_twd_signed_deg") if pg_ok else None,
        "plangap_tws_kn": pg.get("gap_tws_kn") if pg_ok else None,
    }


# ---------------------------------------------------------------------------- predicate evaluation

def _pred_ok(op, actual, value):
    if actual is None:
        return False
    try:
        if op == ">=":
            return float(actual) >= float(value)
        if op == "<=":
            return float(actual) <= float(value)
        if op == "==":
            if isinstance(actual, list):            # sail_out_of_service is a set of sails
                return str(value).upper() in [str(a).upper() for a in actual]
            if isinstance(actual, bool) or isinstance(value, bool):
                return bool(actual) == bool(value)
            return str(actual).upper() == str(value).upper()
    except (TypeError, ValueError):
        return False
    return False


def _pred_closeness(op, actual, value, ok):
    """DISTANCE-TO-TRIGGER: how close a predicate is to holding, 0..1 (1 = at/past the threshold).
    Numeric gaps are normalized by the threshold's own magnitude — "14° of a 15° predicate" reads
    0.93 whatever the unit. Discrete (==) predicates are 1/0 — the crew flips a switch, there is
    no 'almost'. None when the signal has no live value (unknowable is not 'far')."""
    if actual is None:
        return None
    if ok:
        return 1.0
    try:
        if op in (">=", "<="):
            a, v = float(actual), float(value)
            gap = (v - a) if op == ">=" else (a - v)
            scale = max(abs(v), 1e-9)
            return round(max(0.0, min(1.0, 1.0 - gap / scale)), 2)
    except (TypeError, ValueError):
        return None
    return 0.0


def _evaluate(play, signals, now):
    """One play against the live signals with the sustain/clear-fast discipline. Returns the
    crew/Tier-2-facing record (no heavy route payload — the bundle aboard has it)."""
    preds = ((play.get("conditions") or {}).get("predicates")) or []
    rows, all_ok = [], bool(preds)
    # LEG GATE — a hard-gated play (pace: the response is a re-route FROM its mark) only arms on
    # its applicable leg(s). Participates in the Schmitt like a predicate (off-leg clears fast);
    # fails OPEN when the current leg is unknown or the applicability is advisory / "all".
    applic = play.get("applicability") or {}
    legs = applic.get("legs")
    hard = (applic.get("gate") == "hard"
            or (applic.get("gate") is None and (play.get("scenario") or {}).get("kind") == "pace"))
    applicable = True
    if hard and isinstance(legs, list) and legs:
        cur = signals.get("current_leg")
        if cur is not None:
            applicable = cur in legs
    all_ok = all_ok and applicable
    sustain_min = 0.0
    for p in preds:
        actual = signals.get(p.get("signal"))
        ok = _pred_ok(p.get("op"), actual, p.get("value"))
        all_ok = all_ok and ok
        sustain_min = max(sustain_min, float(p.get("sustain_min") or 0))
        rows.append({"signal": p.get("signal"), "op": p.get("op"), "value": p.get("value"),
                     "actual": actual, "ok": ok,
                     "closeness": _pred_closeness(p.get("op"), actual, p.get("value"), ok)})
    # play-level DISTANCE-TO-TRIGGER: the weakest predicate is the distance (min over the set);
    # a play with any unknowable signal — or held off its leg — can't honestly be called "close".
    closeness = None
    nearest = None
    if rows and applicable and all(r["closeness"] is not None for r in rows):
        weakest = min(rows, key=lambda r: r["closeness"])
        closeness = weakest["closeness"]
        if not weakest["ok"]:
            nearest = {k: weakest[k] for k in ("signal", "op", "value", "actual")}
    st = _ST.setdefault(str(play.get("id")), {})
    if all_ok:
        st.setdefault("since", now)
        held_s = now - st["since"]
        armed = held_s >= sustain_min * 60.0 * SUSTAIN_SCALE
        if armed and not st.get("armed_at"):
            st["armed_at"] = now
        status = "armed" if armed else "arming"
    else:                                            # clear fast
        st.pop("since", None)
        st.pop("armed_at", None)
        status = "quiet"
        held_s = 0.0
    # CORROBORATORS (2026-07-08): confidence-raising signals that never gate — e.g. the up-course
    # buoy already reading the play's breeze. Evaluated like predicates but with NO effect on the
    # armed status (AND semantics would let a dark buoy block a real play).
    corr_rows, corroborated = [], False
    for c in ((play.get("conditions") or {}).get("corroborators")) or []:
        actual = signals.get(c.get("signal"))
        cok = _pred_ok(c.get("op"), actual, c.get("value"))
        corroborated = corroborated or cok
        corr_rows.append({"signal": c.get("signal"), "op": c.get("op"), "value": c.get("value"),
                          "actual": actual, "ok": cok, "why": c.get("why")})
    corroborated_by = None
    if corroborated:
        src = next((r for r in corr_rows if r["ok"]), {})
        upname = signals.get("_upcourse_name")
        if str(src.get("signal", "")).startswith("upcourse") and upname:
            corroborated_by = f"up-course buoy {upname}"
        else:
            corroborated_by = src.get("signal")
    resp = play.get("response") or {}
    sustain_s = sustain_min * 60.0 * SUSTAIN_SCALE
    return {
        "id": play.get("id"), "name": play.get("name"), "category": play.get("category"),
        "kind": (play.get("scenario") or {}).get("kind"),
        "status": status, "held_s": round(held_s),
        "sustain_min": sustain_min,
        "sustain_pct": (100 if status == "armed" else
                        round(min(100.0, held_s / sustain_s * 100)) if (status == "arming" and sustain_s > 0)
                        else None),
        "closeness": closeness,
        "nearest_gap": nearest,
        "predicates": rows,
        **({"corroborators": corr_rows} if corr_rows else {}),
        "corroborated": corroborated,
        "corroborated_by": corroborated_by,
        "summary": play.get("summary") or "",
        "guidance": resp.get("guidance"),
        "response_type": resp.get("type"),
        "stakes_min": play.get("stakes_min"),
        "applicability": play.get("applicability"),
        "applicable": applicable,       # False = held quiet by the leg gate (off its leg)
        "what_flips_it": play.get("what_flips_it") or "",
    }


_ORDER = {"armed": 0, "arming": 1, "quiet": 2}


def get_plays(route=None):
    """The matcher read: every play in the frozen v2 bundle evaluated against the live signals,
    armed first. `na` with no v2 playbook aboard, and off (`plays_off`) while another boat is
    being sailed (#335). Deterministic — works with no Orin."""
    bundle = deviation._load_playbook()
    if not bundle:
        return {"available": False, "note": "No gameplan loaded."}
    # another boat is being sailed (a practice LOG on Bravo with sr33's playbook loaded, #335):
    # its plays are tuned to the playbook's boat, so none of them runs, said plainly
    try:
        from . import boatinfo
        off = boatinfo.plays_off_note(bundle.get("boat_model"))
    except Exception:
        off = None
    if off:
        clear_state()                   # nothing half-sustained carries over when the boat comes back
        # sail state still flows: the copilot brief reads what is flying from here (ceilings)
        return {"available": False, "plays_off": True, "note": off, "sail_state": get_sail_state()}
    plays = bundle.get("plays") or []
    if not plays:
        return {"available": False,
                "note": "Gameplan has no what-ifs. Rebuild it in the Lab."}
    now = time.time()
    signals = gather(route)
    out = [_evaluate(p, signals, now) for p in plays]
    out.sort(key=lambda r: (_ORDER.get(r["status"], 3), -(r.get("stakes_min") or 0)))
    armed = [r["id"] for r in out if r["status"] == "armed"]
    arming = [r["id"] for r in out if r["status"] == "arming"]
    # WATCHLIST — quiet plays measurably close to arming (distance-to-trigger), closest first.
    # "What flips the plan" made concrete: the crew sees the trigger nearest to being met, with
    # the live number against the threshold, instead of eyeballing narratives.
    watchlist = sorted((r for r in out if r["status"] == "quiet"
                        and (r.get("closeness") or 0) >= WATCHLIST_CLOSENESS),
                       key=lambda r: -r["closeness"])[:WATCHLIST_MAX]
    return {"available": True, "plays": out, "armed": armed, "arming": arming,
            "watchlist": [{k: r.get(k) for k in ("id", "name", "closeness", "nearest_gap",
                                                 "what_flips_it", "stakes_min")}
                          for r in watchlist],
            "n_plays": len(out), "signals": signals, "sail_state": get_sail_state(),
            "based": ["get_deviation", "get_drift", "get_tactics", "get_fatigue", "sail_state",
                      "get_buoys"],
            "conf": "engine",
            "disclaimer": "A ready what-if is a pointer, not an order. The crew decides."}

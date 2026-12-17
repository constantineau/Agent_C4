"""Proactive crew callouts — the copilot surfaces callouts.

The brief / dashboard / detail surfaces are all PULL: the crew asks, or the dashboard polls for
commentary. This module is PUSH — a deterministic callout engine watches the gathered engine
facts + the frozen playbook and surfaces the few things worth SHOWING right now: a CLOSING-TRAFFIC
collision warning (safety — top priority, always legal in-race), a mark rounding coming up (timed
~15 / 10 / 5-min prep, escalating), a playbook branch trigger firing, a handicap RIVAL going ahead on
corrected time, an upcoming sail change-down, a helm rotation, stale instruments.

Every callout is GROUNDED in an engine fact and/or a playbook variant exactly like a brief item
— the engine does the math, the callout reports it. The LLM only PHRASES the top callouts into a
calm coach line, and the deterministic callout text is the always-on fallback. It never originates
strategy (descope 2026-07-06, docs/PLAYBOOK_V2.md §7) — it reports the engine's reads and the
playbook's own pre-authored plays, grounded in the homework + the engine's numbers.

State: a tiny in-process dedup store (per route) gives "raise slow, clear fast" + show-once. A
callout that just (and persistently) appeared is `new` — worth showing; once shown it stays in
`active` but isn't re-surfaced until it clears and returns. Single-boat, single-process service, so
holding module state is fine (the same shape as the cloud alerting loop).
"""
import os

from . import adherence as adherence_mod
from . import boatname
from . import brief as brief_mod
from . import ground

_num = brief_mod._num

# Nothing heard on AIS for this long while under way → the engine sets feed_silent (ais.py); the
# number is only used for the hint's words when the engine didn't send last_heard_s.
AIS_SILENT_MIN = float(os.environ.get("AIS_SILENT_MIN", "15"))
# Collision-watch guard (mirrors the dashboard AIS tile): a CLOSING contact inside ACT → show now
# ("collision risk"), inside the looser WATCH → show soon ("traffic closing"). env-tunable.
AIS_ACT_CPA_NM = float(os.environ.get("COPILOT_AIS_ACT_CPA_NM", "0.5"))
AIS_ACT_TCPA_MIN = float(os.environ.get("COPILOT_AIS_ACT_TCPA_MIN", "12"))
AIS_WATCH_CPA_NM = float(os.environ.get("COPILOT_AIS_WATCH_CPA_NM", "1.5"))
AIS_WATCH_TCPA_MIN = float(os.environ.get("COPILOT_AIS_WATCH_TCPA_MIN", "30"))
# Fleet/rival callout: only show a roster competitor whose corrected-time match is at least this
# confident (match × handicap-known × course-known × position-freshness), so a fuzzy/aged guess stays quiet.
FLEET_MIN_CONF = float(os.environ.get("COPILOT_FLEET_MIN_CONF", "0.4"))

# ETA thresholds (minutes-to-mark) for the staged rounding prep. Tightest matching stage wins, so
# as the mark approaches the callout id changes (…:15 → …:10 → …:5) and each stage shows once.
ROUNDING_STAGES = [(15, "heads-up"), (10, "stage"), (5, "final")]
# Watch-change prep stages: T-15 = the wake-the-next-team signal (the dashboard's audio tone
# keys on the category), T-5 = the handover itself. Same show-once-per-stage shape as rounding.
WATCH_STAGES = [(15, "wake"), (5, "change")]

URGENCY_RANK = {"now": 0, "soon": 1, "monitor": 2}
# Lower = more important; the coach line leads with the top of this order.
CATEGORY_PRIORITY = {"safety": 0, "fatigue": 1, "rounding": 2, "watch": 2, "checklist": 2,
                     "sail": 3, "playbook": 4, "strategy": 5, "deviation": 6, "fleet": 7,
                     "shift": 8, "drift": 9, "layline": 10, "data": 11, "plays": 6}
# How many consecutive evaluations a callout must persist before it's "confirmed" and shown —
# the fuzzy-adherence hysteresis. Time-critical things fire at once; noisier reads wait one poll
# so a single-sample blip never barks. (The engine already debounces tactical persistence — the
# deviation/drift triggers carry their OWN Schmitt consider/commit bands, so 1 round is enough.)
CONFIRM_ROUNDS = {"safety": 1, "fatigue": 1, "rounding": 1, "watch": 1, "checklist": 1,
                  "sail": 1, "playbook": 2, "strategy": 2, "deviation": 1, "fleet": 2,
                  "shift": 2, "drift": 1, "layline": 1, "data": 2, "plays": 1}


def _callout(cid, category, urgency, headline, detail, grounded_in, confidence="med"):
    return {"id": cid, "category": category, "urgency": urgency, "headline": headline,
            "detail": detail, "grounded_in": list(grounded_in), "confidence": confidence}


def _ais_level(t):
    """The guard level a contact sits in: 'act', 'watch', or None (opening / clear / no geometry)."""
    if not t.get("closing"):
        return None
    cpa, tcpa = _num(t.get("cpa_nm")), _num(t.get("tcpa_min"))
    if cpa is None or tcpa is None or tcpa < 0:
        return None
    if cpa <= AIS_ACT_CPA_NM and tcpa <= AIS_ACT_TCPA_MIN:
        return "act"
    if cpa <= AIS_WATCH_CPA_NM and tcpa <= AIS_WATCH_TCPA_MIN:
        return "watch"
    return None


def _contact_name(t):
    return t.get("name") or f"MMSI {t.get('mmsi', '?')}"


def _safety_callouts(ais):
    """Collision watch — the ONE thing the copilot interrupts for. EVERY contact inside the guard
    gets its own top-priority safety callout, grounded in the boat's own AIS receiver + own
    CPA/TCPA math (always legal in-race, never RRS-41 'outside help'). The level is in the id, so an
    escalation watch→act re-surfaces, exactly like the staged rounding prep. Numbers are live: the
    callout is rebuilt every tick, so `active` always carries the current CPA/TCPA.

    Every closing contact is tested against the limits (one contact must never hide another), and
    the list comes back act before watch, then soonest TCPA, then smallest CPA.

    Two kinds of contact are handled apart (2026-11-02 review, item 1 + 5):
      * a POSSIBLE OWN ECHO (`possible_echo` from the engine: within ~50 m, moving with us) is
        checked like any contact and alarms like one (a boat 40 m astern overtaking is real). It
        also gets a quiet hint to set the boat's MMSI; only a configured MMSI is ever dropped,
        and the engine does that;
      * a contact with UNKNOWN MOTION (no SOG/COG yet) has no CPA. It is not "stopped": inside the
        watch range it is a safety callout on range alone, and the line says the motion is unknown
        (only while we're under way, or the engine can't say: a marina would bark all day)."""
    if not ais.get("own_fix"):
        return []                         # no own fix → CPA/TCPA meaningless (the blind callout says so)
    hits, echoes = [], []
    for t in ais.get("targets") or []:
        if t.get("possible_echo"):
            echoes.append(t)              # a hint below — and the full check here, like any contact
        brg = _num(t.get("bearing"))
        brg_s = f" · brg {brg}°" if brg is not None else ""
        age = _num(t.get("age_s"))
        age_s = f" · {round(age / 60)} min old" if age is not None and age >= 120 else ""
        name = _contact_name(t)
        key = t.get("mmsi") or name
        if t.get("motion") == "unknown":
            rng = _num(t.get("range_nm"))
            # the stopped-boat gate (a marina full of boats with no SOG would bark all day) applies
            # ONLY to a target whose own motion is unknown while we are MEASURED stopped. When it's
            # OUR motion that's unknown, the target may be moving fast at us: never suppressed.
            if rng is None or rng > AIS_WATCH_CPA_NM or (
                    t.get("unknown_motion", "target") == "target" and ais.get("underway") is False):
                continue
            act = rng <= AIS_ACT_CPA_NM
            c = _callout(f"ais:{key}:unk-{'act' if act else 'watch'}", "safety", "now" if act else "soon",
                         f"Contact, motion unknown: {name}",
                         f"{rng} nm{brg_s} · "
                         + ("our speed/course unknown" if t.get("unknown_motion") == "own"
                            else "no speed/course") + age_s,
                         ["get_ais"], "high" if act else "med")
            c["tcpa_min"] = None
            hits.append((0 if act else 1, -1.0, rng, c))
            continue
        level = _ais_level(t)
        if ais.get("own_motion_approx"):
            # our own velocity is approximate (heading for course, or derived from fixes): the CPA
            # can't be trusted to SUPPRESS a warning. Keep the range warning too; the more urgent wins.
            rng = _num(t.get("range_nm"))
            rlevel = (None if rng is None else "act" if rng <= AIS_ACT_CPA_NM
                      else "watch" if rng <= AIS_WATCH_CPA_NM else None)
            rank = {"act": 0, "watch": 1, None: 2}
            if rank[rlevel] < rank[level]:
                ract = rlevel == "act"
                c = _callout(f"ais:{key}:rng-{rlevel}", "safety", "now" if ract else "soon",
                             f"Contact close: {name}",
                             f"{rng} nm{brg_s} · our course approximate{age_s}", ["get_ais"],
                             "high" if ract else "med")
                c["tcpa_min"] = None
                hits.append((0 if ract else 1, -1.0, rng, c))
                continue
        if not level:
            continue
        act = level == "act"
        cpa, tcpa = _num(t.get("cpa_nm")), _num(t.get("tcpa_min"))
        # compact — this rides the dashboard's coach strip (crew request 2026-07-08)
        c = _callout(f"ais:{key}:{level}", "safety", "now" if act else "soon",
                     f"Collision risk: {name}" if act else f"Traffic closing: {name}",
                     f"CPA {cpa} nm / {tcpa} min{brg_s}{age_s}", ["get_ais"], "high" if act else "med")
        c["tcpa_min"] = tcpa
        hits.append((0 if act else 1, tcpa, cpa, c))
    hits.sort(key=lambda h: h[:3])
    out = [h[3] for h in hits]
    for t in echoes:
        out.append(_callout(f"ais:{t.get('mmsi') or _contact_name(t)}:echo?", "data", "monitor",
                            f"Possible own-ship echo: {_contact_name(t)}",
                            "Set own MMSI if it's us.", ["get_ais"], "med"))
    if ais.get("feed_silent"):            # open water can be empty: a quiet hint, not "watch OFF"
        heard = _num(ais.get("last_heard_s"))
        mins = round(heard / 60) if heard is not None else round(AIS_SILENT_MIN)
        out.append(_callout("ais:silent", "data", "soon", f"No AIS heard for {mins} min",
                            "Check the AIS.", ["get_ais"], "med"))
    return out


def _safety_callout(ais):
    """The single most urgent collision callout, or None (kept for callers that want just one)."""
    out = [c for c in _safety_callouts(ais) if c["category"] == "safety"]
    return out[0] if out else None


def _blind_callout(ais, cond):
    """The collision watch can't see — say so instead of reading as all-clear. Engine unreachable,
    the AIS read failing, no own-ship fix (or one too old to trust), the engine's AIS input link down,
    or the boat's AIS transceiver gone from the bus all leave the guard above with nothing to check, so the callout list would
    otherwise be empty. (Hearing no traffic for a while is not blind — open water can be empty —
    so that is a quiet "No AIS heard" hint from `_safety_callouts`.) Deterministic, safety category (it outranks everything and never goes
    through the LLM); confirmed over two reads so one dropped request doesn't bark."""
    look = "Keep a lookout."
    if ais.get("available", True) is False:
        if ais.get("error") and cond.get("error"):     # transport errors on both → engine gone
            cid, headline, detail = ("blind:engine", "Collision watch OFF: engine lost",
                                     "No engine reads. " + look)
        else:
            cid, headline, detail = ("blind:ais", "Collision watch OFF: AIS read failing",
                                     look)
    elif not ais.get("own_fix"):
        age = _num(ais.get("own_fix_age_s"))
        if ais.get("own_fix_reason") == "GPS fix stale":
            cid, headline, detail = ("blind:fix", "Collision watch OFF: GPS fix stale",
                                     (f"Last fix {round(age)} s ago. " if age is not None else "") + look)
        else:
            cid, headline, detail = ("blind:fix", "Collision watch OFF: no GPS fix",
                                     look)
    elif ais.get("ais_link_down"):
        cid, headline, detail = ("blind:link", "Collision watch OFF: AIS link down",
                                 "No targets coming in. " + look)
    elif ais.get("receiver_missing"):
        cid, headline, detail = ("blind:rx", "Collision watch OFF: AIS receiver missing",
                                 "Not on the bus. " + look)
    else:
        return None
    c = _callout(cid, "safety", "now", headline, detail, ["get_ais"], "high")
    c["confirm_rounds"] = 2
    return c


def blind_now(reason, detail="Keep a lookout."):
    """A blind callout for a copilot-side failure (the coach tick itself threw). Shown at once."""
    return _callout("blind:copilot", "safety", "now", f"Collision watch OFF: {reason}", detail,
                    ["get_ais"], "high")


def _corr_str(cd):
    """A corrected-time delta (seconds) as 'm:ss ahead/back'. cd < 0 = the COMPETITOR is projected
    ahead of us (beating us on handicap)."""
    s = abs(int(round(cd)))
    mmss = f"{s // 60}:{s % 60:02d}"
    return f"{mmss} ahead" if cd < 0 else (f"{mmss} back" if cd > 0 else "even")


def _fleet_callout(fleet):
    """Handicap-rival watch: the top roster competitor we're actually racing — a RIVAL (within the
    corrected-time band) or one projected AHEAD of us on corrected. The rows are already rivals-first
    sorted; we show the first confident one. Grounded in get_fleet (onboard: own AIS + frozen roster +
    own corrected-time math — the in-race-legal tactical layer). Strategic, so it stays 'monitor' and
    sits below safety/rounding/sail; show-once dedup keeps it from nagging as the delta wiggles."""
    rows = fleet.get("fleet") or []
    method = fleet.get("scoring_method", "corrected")
    for r in rows:
        tag = r.get("tag")
        cd = _num(r.get("corrected_delta_s"))
        conf = _num(r.get("confidence")) or 0.0
        if tag not in ("rival", "ahead_corrected") or cd is None or conf < FLEET_MIN_CONF:
            continue
        boat = r.get("boat") or f"MMSI {r.get('mmsi', '?')}"
        aged = (f" (tracker, ~{round(r['age_s'] / 60)} min old)"
                if r.get("source") == "tracker" and _num(r.get("age_s")) else "")
        if tag == "rival":
            headline = f"Rival on corrected: {boat}"
            detail = (f"Δ {_corr_str(cd)} on {method}{aged} — the boat you're racing; "
                      "sail your race, stay between them and the next shift")
        else:                                    # ahead_corrected
            headline = f"{boat} ahead on corrected"
            detail = f"projected to beat us by {_corr_str(cd)} on {method}{aged} — consider covering"
        return _callout(f"fleet:{r.get('mmsi') or boat}:{tag}", "fleet", "monitor", headline, detail,
                        ["get_fleet"], "med" if conf >= 0.6 else "low")
    return None


def _rounding_callout(nav, snapshot, engine):
    """Timed next-mark prep: the staged 15/10/5-min rounding heads-up + the leg-after homework."""
    nm = nav.get("next_mark") or {}
    eta = _num(nm.get("eta_min"))
    if eta is None:
        return None
    # tightest matching stage wins (min, NOT first-match — first-match pinned every approach
    # at the :15 heads-up and the :10/:5 escalations never fired)
    stage = min(((m, lbl) for m, lbl in ROUNDING_STAGES if eta <= m), default=None)
    if stage is None:
        return None                      # mark is still far off — nothing to show yet
    mins, _label = stage
    mark = nm.get("name", "the mark")
    urgency = "now" if mins <= 5 else "soon" if mins <= 10 else "monitor"
    leg_type = (nav.get("leg") or {}).get("type")
    headline = f"{mark} in ~{round(eta)} min"

    bits, grounded = [], ["get_navigator"]
    if leg_type:
        bits.append(f"on a {leg_type}")
    call = nav.get("layline_call")
    if call and mins <= 10:
        bits.append(call.rstrip("."))

    nr = nav.get("next_rounding")
    if nr:
        exit_twa = _num(nr.get("exit_twa_deg"))
        man = nr.get("maneuver", "round")
        exit_type = nr.get("exit_leg_type", "")
        bits.append(f"after rounding: {man} to ~{exit_twa}° TWA ({exit_type} leg to "
                    f"{nr.get('exit_mark', 'next mark')})")
        # The sail for the leg AFTER the mark — the engine decides, we relay (only when close
        # enough that staging it matters, and only if we can ask the engine for a TWS-resolved sail).
        if mins <= 10 and engine is not None and exit_twa is not None:
            cond = snapshot.get("get_conditions") or {}
            tws = _num(cond.get("tws"))
            adv = engine.sail(tws=tws, twa=exit_twa) if tws is not None else {}
            if isinstance(adv, dict) and adv.get("available", True) is not False:
                exit_sail = adv.get("optimal_sail")
                hoisted = snapshot.get("_hoisted") or (snapshot.get("get_sail_advice") or {}).get("hoisted_sail")
                if exit_sail:
                    grounded.append("get_sail_advice")
                    if hoisted and hoisted != exit_sail:
                        bits.append(f"stage the {exit_sail} (you have the {hoisted} up)")
                    else:
                        bits.append(f"{exit_sail} on the next leg")

    # Advisory watch coupling: a rounding landing near a watch boundary changes who does the
    # work — say so (brief the incoming watch / call hands up early), never re-time the maneuver.
    wat = snapshot.get("get_watch") or {}
    chg = _num(wat.get("mins_to_change"))
    if wat.get("active") and chg is not None and abs(chg - eta) <= 20:
        bits.append("watch change ~" + str(round(chg)) + " min out — " +
                    ("the incoming watch takes this rounding; brief them at the handover"
                     if chg <= eta else "call the next watch up early if the rounding needs hands"))
        grounded.append("get_watch")

    return _callout(f"rounding:{mark}:{mins}", "rounding", urgency, headline,
                    "; ".join(bits) if bits else "prepare to round",
                    grounded, "high" if mins <= 10 else "med")


def _layline_callout(nav):
    call = nav.get("layline_call") or ""
    if not call.startswith("On the"):
        return None
    nm = (nav.get("next_mark") or {}).get("name", "the mark")
    return _callout(f"layline:{nm}", "layline", "soon", "On the layline", call.rstrip("."),
                    ["get_navigator"], "high")


def _sail_callouts(sail):
    out = []
    optimal = sail.get("optimal_sail")
    if sail.get("wrong_sail") and optimal:
        hoisted = sail.get("hoisted_sail")
        out.append(_callout(f"sail_change:{optimal}", "sail", "soon",
                            f"Sail change: {optimal}",
                            (f"sail chart says {optimal} is optimal now"
                             if sail.get("source") == "chart" else
                             f"engine crossover says {optimal} is optimal now")
                            + (f" — {hoisted} is up" if hoisted else ""),
                            ["get_sail_advice"], "med"))
    nx = sail.get("next_crossover")
    if isinstance(nx, dict) and nx.get("sail"):
        twa = _num(nx.get("twa"))
        out.append(_callout(f"sail_next:{nx['sail']}", "sail", "monitor",
                            f"Next change-down: {nx['sail']}",
                            f"approaching the {nx['sail']} crossover"
                            + (f" near TWA {twa}°" if twa is not None else ""),
                            ["get_sail_advice"], "low"))
    return out


def _variant_for_side(playbook, side):
    """The pre-authored variant for a favored side: an EXACT id match (variant ids are the side —
    left|middle|right), the same lookup the adherence tile uses. Never a text search: every
    variant's what_flips_it names the OTHER side ("left" flips on "a persistent right shift"), so a
    substring match sent a right shift to the left variant."""
    if side not in ("left", "right") or playbook is None or not getattr(playbook, "loaded", False):
        return None
    return adherence_mod._variant_for_side(playbook, side)


def _tactics_callouts(tac, playbook):
    """A persistent shift is the on-the-water trigger the playbook branches on. If a variant
    matches the favored side, voice that branch (grounded in BOTH the tactic and the variant);
    otherwise voice the engine's tactical read alone (grounded only in get_tactics)."""
    wind = tac.get("wind") or {}
    if not wind.get("persistent"):
        return []
    side = tac.get("favored_side")
    now_t, mean_t = _num(wind.get("now")), _num(wind.get("mean_12min"))
    # racer-native: state the baseline→now degrees (no veer/back). The favoured side is already
    # point-of-sail aware from the engine (a right shift favours the right of a beat, left of a run).
    fromto = f", from {round(mean_t) % 360}° to {round(now_t) % 360}°" if (
        now_t is not None and mean_t is not None) else ""
    base = f"persistent shift{fromto}"
    side_txt = f" — {side} side favored" if side and side != "either" else ""
    v = _variant_for_side(playbook, side)
    if v:
        vid = str(v.get("id") or v.get("name") or "?")
        summary = v.get("summary") or v.get("rationale") or ""
        flips = v.get("what_flips_it") or ""
        detail = f"{base}{side_txt}. Playbook variant {vid}: {summary}".strip()
        if flips:
            detail += f" (flips when: {flips})"
        return [_callout(f"playbook:{vid}", "playbook", "soon",
                        f"Consider playbook variant {vid}", detail,
                        ["get_tactics", f"playbook:{vid}"], "med")]
    return [_callout(f"shift:{side or 'persistent'}", "shift", "soon",
                    "Persistent shift", f"{base}{side_txt}"
                    + (tac.get("recommendation") and f" — {tac['recommendation']}" or ""),
                    ["get_tactics"], "med")]


def _deviation_callout(dev):
    """Route-deviation branch trigger (Lab-3 a): are we sailing the frozen variant's optimal track?
    Shown only when the engine's fuzzy status is watch/act (ok → nothing). The engine already applied
    the Schmitt consider/commit bands, so this doesn't re-debounce. Grounded in get_deviation + the
    active variant — grounded in the pre-loaded plan + the engine's own numbers (onboard is legal in-race).
    The status is in the id so a watch→act escalation re-surfaces (like the staged rounding prep)."""
    status = dev.get("status")
    if status not in ("watch", "act"):
        return None
    vid = dev.get("variant") or "the plan"
    xte, side = _num(dev.get("xte_nm")), dev.get("xte_side")
    behind = _num(dev.get("time_behind_s"))
    if xte is not None and xte >= 0.4:                 # off the line (XTE dominates)
        head = "Off the playbook line" if status == "act" else "Drifting off the line"
        det = f"{xte} nm {side} of variant {vid}'s optimal track"
        if dev.get("xte_trend") == "diverging":
            det += ", still opening"
    else:                                              # on the line but behind the plan's pace
        head = "Behind the plan's pace"
        mmss = f"{int(behind) // 60}:{int(behind) % 60:02d}" if (behind and behind > 0) else None
        det = f"{mmss} behind variant {vid}'s optimal pace" if mmss else f"off variant {vid}'s pace"
        vdef = _num(dev.get("vmc_deficit_kn"))
        if vdef and vdef > 0:
            det += f" (−{vdef} kts VMC)"
    return _callout(f"deviation:{vid}:{status}", "deviation", "soon" if status == "act" else "monitor",
                    head, det, ["get_deviation", f"playbook:{vid}"],
                    "high" if status == "act" else "med")


def _drift_callout(dft):
    """Forecast-drift branch trigger (Lab-3 b): has the common forecast the plan rests on moved since
    it was frozen? Shown at watch/act. Grounded in get_drift + the frozen forecast reference — a
    common-public-data reading compared to pre-loaded homework, never fresh outside advice."""
    status = dft.get("status")
    if status not in ("watch", "act"):
        return None
    deg = _num(dft.get("drift_twd_deg"))
    direction = dft.get("drift_dir") or "steady"
    dir_txt = f"shifted {direction}" if direction in ("right", "left") else "moved"
    ref, now = dft.get("ref_twd"), dft.get("now_twd")
    fromto = f" (was {ref}° now {now}°)" if (ref is not None and now is not None) else ""
    tws = _num(dft.get("drift_tws_kn"))
    head = "Forecast has moved" if status == "act" else "Forecast drifting"
    det = f"the breeze the plan assumed has {dir_txt} ~{round(deg)}°{fromto} since it was frozen"
    if tws is not None and abs(tws) >= 2:
        det += f" and changed {'+' if tws >= 0 else '−'}{abs(round(tws))} kts"
    if status == "act":
        det += " — the recommended variant may no longer pay"
    return _callout(f"drift:{status}", "drift", "soon" if status == "act" else "monitor",
                    head, det, ["get_drift", "playbook:forecast_fingerprint"],
                    "high" if status == "act" else "med")


def _plays_callout(plays):
    """Playbook v2 Phase D: a pre-authored PLAY newly ARMS — its detection conditions have held
    through the engine's sustain window, so the situation it was authored for looks real. The play
    was written ashore + frozen at the gun; the matcher is deterministic (Tier-1) — this callout
    POINTS to it in the play's own words (the copilot never originates). One callout for the
    top-stakes armed play; the play id + status ride in the callout id so a new arm re-surfaces
    (the engine's sustain already de-noises → 1 confirm round)."""
    if not plays.get("available") or not plays.get("armed"):
        return None
    armed = [x for x in (plays.get("plays") or []) if x.get("status") == "armed"]
    if not armed:
        return None
    top = armed[0]                       # matcher sorts armed-first by stakes
    call = (top.get("guidance") or top.get("summary") or "").strip()
    stakes = top.get("stakes_min")
    head = f"Play armed: {top.get('name')}"
    det = call
    if top.get("corroborated") and top.get("corroborated_by"):
        det += f" Corroborated by {top['corroborated_by']}."
    if len(armed) > 1:
        det += f" (+{len(armed) - 1} more armed play(s) on the strategy card)"
    if stakes:
        det += f" — ~{stakes} min at stake if the scenario is real."
    urgency = "now" if (top.get("response_type") == "guidance" or (stakes or 0) >= 120) else "soon"
    return _callout("plays:" + ":".join(sorted(x["id"] for x in armed)), "plays", urgency,
                    head, det, ["get_plays", f"play:{top.get('id')}"],
                    "high" if (stakes or 0) >= 120 else "med")


def _strategy_callout(strat):
    """In-race STRATEGY SYNTHESIS callout (docs/STRATEGY_SYNTHESIS.md Phase 2). The higher-order
    cross-signal read the individual triggers don't give: the moment the signals CONVERGE
    (consolidate — a moment to press) or CONFLICT (split — hold and watch, one read is about to be
    wrong), or when the DETERMINISTIC synthesis verdict departs the frozen playbook (the selector's
    off_script — the engine's call, never the LLM's). A plain hold-and-monitor stays quiet: the
    per-signal triggers + the playbook tile already cover it, so this only fires when the SYNTHESIS
    adds something. Grounded in get_strategy + the tools that fed the recommendation (all engine
    facts). The concordance verdict + the recommendation are in the id so a genuine change re-surfaces."""
    if not strat.get("available"):
        return None
    rec = strat.get("recommendation") or {}
    conc = strat.get("concordance") or {}
    strength = conc.get("strength")
    off_book = (rec.get("vs_playbook") in ("departs", "off-book"))
    if strength not in ("strong", "split") and not off_book:
        return None
    action = (rec.get("action") or "").strip()
    head = (strat.get("assessment") or action or "Reassess the plan").strip()
    detail = (rec.get("rationale") or conc.get("note") or "").strip()
    # RE-ROUTE SUGGESTION (#125): a departure SUGGESTS a re-route; nothing is computed until a
    # crew member presses Re-route now on the iPad. Say so, so "go off-book" isn't left hanging.
    if off_book and strat.get("reroute_suggest") and "re-route" not in detail.lower():
        detail = (detail + " Re-route suggested. Press Re-route now.").strip()
    urg = rec.get("urgency")
    urgency = "now" if urg == "now" else ("soon" if (urg == "soon" or strength == "split" or off_book)
                                          else "monitor")
    verdict = "split" if strength == "split" else "converge" if strength == "strong" else "offbook"
    sig = "".join(ch for ch in action.lower() if ch.isalnum())[:20]   # change-sensitive id tail
    grounded = [g for g in (rec.get("grounded_in") or []) if g] + ["get_strategy"]
    conf = rec.get("confidence") or strat.get("confidence") or "med"
    return _callout(f"strategy:{verdict}:{sig}", "strategy", urgency, head, detail, grounded, conf)


def _watch_callout(watch, sail=None):
    """Timed watch-change prep: T-15 'wake the next team' → T-5 'handover now' (the same staged
    show-once shape as the rounding prep; the id carries the boundary epoch so a HOLD edit that
    moves the change re-arms the callout). Advisory maneuver coupling: a pending sail change is
    pointed at the boundary — full hands on deck at the change (glass-box: we phrase, the crew
    decides)."""
    if not watch.get("plan_set") or not watch.get("active"):
        return None
    mins = _num(watch.get("mins_to_change"))
    if mins is None or mins < 0:
        return None
    stage = min((m for m, _lbl in WATCH_STAGES if mins <= m), default=None)
    if stage is None:
        return None
    nxt = watch.get("next_on_label") or watch.get("next_on")
    team = (watch.get("teams") or {}).get(watch.get("next_on") or "") or {}
    members = ", ".join(team.get("members") or [])
    urgency = "now" if stage <= 5 else "soon"
    headline = f"Watch change in ~{round(mins)} min" + (f" — {nxt} up" if nxt else "")
    bits, grounded = [], ["get_watch"]
    if nxt and stage > 5:
        bits.append(f"wake {nxt}" + (f" ({members})" if members else ""))
    elif nxt:
        bits.append(f"{nxt} on deck — hand over course, sail plan and traffic")
    if watch.get("all_hands"):
        bits.append("all-hands period ends at the change")
    if sail:
        to = sail.get("change_to") or (sail.get("optimal_sail") if sail.get("wrong_sail") else None)
        if to:
            bits.append(f"pending sail change (→ {to}) — full hands at the change")
            grounded.append("get_sail_advice")
    return _callout(f"watch:{int(watch.get('next_change') or 0)}:{stage}", "watch", urgency,
                    headline, "; ".join(bits) if bits else "prep the handover", grounded, "high")


def _checklist_callouts(chk):
    """One callout per ACTIVE race-requirement item (the SI/NOR `deliver_to_ipad` homework the
    engine's /checklist triggers evaluated): nav lights at sunset, the Cove Island gate photo on
    the approach, the finish procedure/photo/numbers on the finish approach. The id carries the
    arming epoch, so a sunset item that re-arms the next night fires again; the item rides
    `active` (persistent) until the crew acks it on the iPad checklist card, which drops it from
    the engine read and clear-fasts the callout. Compliance items are DSQ-risk → critical ones
    voice as `now`."""
    out = []
    for it in (chk.get("active") or [])[:4]:            # cap a burst (e.g. finish arms 3 at once)
        crit = bool(it.get("critical"))
        text = (it.get("text") or "").strip()
        head = text if len(text) <= 90 else text[:87] + "…"
        bits = [b for b in (it.get("measure"), it.get("source")) if b]
        bits.append("ack on the checklist when done")
        out.append(_callout(f"checklist:{it.get('id')}:{int(_num(it.get('armed_at')) or 0)}",
                            "checklist", "now" if crit else "soon",
                            f"Race requirement — {head}", "; ".join(bits),
                            ["get_checklist"], "high" if crit else "med"))
    return out


def _fatigue_callout(fat):
    level = fat.get("level")
    if level not in ("rotate_soon", "rotate_now"):
        return None
    idx = _num(fat.get("index"))
    now = level == "rotate_now"
    return _callout(f"fatigue:{level}", "fatigue", "now" if now else "soon",
                    "Rotate the helm now" if now else "Plan a helm rotation",
                    f"fatigue index {idx} ({level}) — the driver is degrading vs their own baseline",
                    ["get_fatigue"], "high" if now else "med")


def _data_callout(cond):
    if not cond.get("stale"):
        return None
    age = _num(cond.get("data_age_seconds"))
    return _callout("data_stale", "data", "monitor", "Instruments stale",
                    f"live data is ~{age} s old — treat readings with caution",
                    ["get_conditions"], "high")


def evaluate(snapshot, playbook=None, engine=None):
    """The deterministic callout set for the current situation (unsorted, no dedup). `snapshot` is
    a `copilot.gather()` dict keyed by tool name; `engine` (optional) is only used for the targeted
    exit-leg sail lookup. Every returned callout is grounded in a real engine source / playbook
    variant — `_validate` downstream re-checks that, same guarantee as a brief."""
    nav = snapshot.get("get_navigator") or {}
    tac = snapshot.get("get_tactics") or {}
    sail = snapshot.get("get_sail_advice") or {}
    fat = snapshot.get("get_fatigue") or {}
    cond = snapshot.get("get_conditions") or {}
    ais = snapshot.get("get_ais") or {}
    fleet = snapshot.get("get_fleet") or {}
    dev = snapshot.get("get_deviation") or {}
    dft = snapshot.get("get_drift") or {}
    strat = snapshot.get("get_strategy") or {}

    out = []
    if ais.get("available", True) is not False:    # SAFETY first — collision watch (always legal)
        out += _safety_callouts(ais)               # every contact inside the guard, not just the worst
    if "get_ais" in snapshot:                      # …and say so when the watch can't see
        c = _blind_callout(ais, cond)
        if c:
            out.append(c)
    if strat.get("available"):                     # in-race synthesis — the higher-order cross-signal read
        c = _strategy_callout(strat)
        if c:
            out.append(c)
    pl = snapshot.get("get_plays") or {}
    if pl.get("available"):                        # Phase D: a pre-authored play newly armed
        c = _plays_callout(pl)
        if c:
            out.append(c)
    if fleet.get("available"):                     # handicap-rival watch (corrected-time tactical)
        c = _fleet_callout(fleet)
        if c:
            out.append(c)
    if nav.get("available"):
        for c in (_rounding_callout(nav, snapshot, engine), _layline_callout(nav)):
            if c:
                out.append(c)
    if sail.get("available"):
        out += _sail_callouts(sail)
    if tac.get("available"):
        out += _tactics_callouts(tac, playbook)
    if dev.get("available"):                       # Lab-3 (a): off the frozen playbook line?
        c = _deviation_callout(dev)
        if c:
            out.append(c)
    if dft.get("available"):                       # Lab-3 (b): forecast moved since freeze?
        c = _drift_callout(dft)
        if c:
            out.append(c)
    wat = snapshot.get("get_watch") or {}
    if wat.get("plan_set"):                        # watch-change prep (T-15 wake / T-5 handover)
        c = _watch_callout(wat, sail if sail.get("available") else None)
        if c:
            out.append(c)
    chk = snapshot.get("get_checklist") or {}
    if chk.get("plan_set"):                        # SI/NOR requirement reminders at their trigger
        out += _checklist_callouts(chk)
    if fat.get("available"):
        c = _fatigue_callout(fat)
        if c:
            out.append(c)
    if cond.get("available"):
        c = _data_callout(cond)
        if c:
            out.append(c)
    # Drop anything that lost all grounding (defensive — every builder grounds, but keep the
    # invariant explicit so a future builder can't sneak an ungrounded callout through).
    return [c for c in out if c.get("grounded_in")]


def _sort_key(c):
    # Safety first, whatever its urgency: the coach line keeps only the top 2-3, and a watch-level
    # "Traffic closing" must not drop out behind a "now" rounding or helm rotation.
    # Among collision contacts of one urgency: soonest TCPA first (a blind or unknown-motion
    # callout has none and leads).
    tcpa = _num(c.get("tcpa_min")) if c["category"] == "safety" else None
    return (c["category"] != "safety", URGENCY_RANK.get(c["urgency"], 9),
            CATEGORY_PRIORITY.get(c["category"], 9), tcpa if tcpa is not None else -1.0)


# Per-route dedup state: {route: {callout_id: consecutive_seen_count}}. Module-level — one boat,
# one process. Reset between races by restarting the service (the playbook is frozen per race).
_STATE: dict[str, dict[str, int]] = {}


def reset(route=None):
    """Clear dedup state (a race/course change). No arg → clear all."""
    if route is None:
        _STATE.clear()
    else:
        _STATE.pop(route, None)


def step(route, snapshot, playbook=None, engine=None):
    """Evaluate + apply raise-slow / clear-fast dedup. Returns {active, new}:
      - active: every confirmed callout right now, priority-sorted (what the banner shows);
      - new:    the callouts confirmed THIS step (first reached their persistence threshold) —
                what's worth voicing. Re-appearing-after-clear counts as new again.
    """
    route = route or "default"
    found = {c["id"]: c for c in evaluate(snapshot, playbook, engine)}
    prev = _STATE.get(route, {})
    counts, active, new = {}, [], []
    for cid, c in found.items():
        n = prev.get(cid, 0) + 1
        counts[cid] = n
        need = c.get("confirm_rounds") or CONFIRM_ROUNDS.get(c["category"], 1)
        if n >= need:
            active.append(c)
            if n == need:               # crossed the threshold this very step → voice once
                new.append(c)
    _STATE[route] = counts              # clear-fast: ids not in `found` simply drop out
    active.sort(key=_sort_key)
    new.sort(key=_sort_key)
    return {"active": active, "new": new}


# ---------------------------------------------------------------------------------------------
# Narration — the LLM phrases the callouts; the deterministic text is the fallback.
# ---------------------------------------------------------------------------------------------
_NARR_SYSTEM = (
    "You are the onboard tactical copilot for {boat}, speaking to the crew. "
    "You are given one or more CALLOUTS the engine has already computed and grounded. Restate the "
    "most important one or two as a single short coach line — calm and practical like a good "
    "navigator, most urgent first, at most two short sentences (about 12 words each), leading with "
    "what to do, plain prose (no JSON, no lists, no jargon). Say the wind shifted right or left, never "
    "veer/veered/back/backed. Use ONLY "
    "the facts in the callouts; invent no numbers, marks, or advice not present. If nothing is "
    "worth showing, reply with an empty line."
)


def _deterministic_spoken(callouts):
    """The grounded fallback line: the top callouts' own text, no model needed."""
    parts = []
    for c in callouts[:2]:
        parts.append(c["headline"] + (f" — {c['detail']}" if c.get("detail") else ""))
    more = sum(c.get("category") == "safety" for c in callouts[2:])
    if more:                            # never let the line stop at two contacts silently
        parts.append(f"+{more} more contact{'s' if more > 1 else ''}")
    return ". ".join(parts)


def narrate(callouts, llm=None):
    """Phrase the (already-sorted) callouts into a coach line. Returns (text, mode). With no
    callouts → ("", "none"). The LLM only rephrases grounded text; any failure falls back to the
    deterministic line so a call is always available.

    The engine's own words, no model in the way, when any callout shown is SAFETY or urgency
    "now". Otherwise the LLM line is used only when every number in it came from the callouts it
    was given and it still carries every number of the top callout (a CPA, a distance, a time);
    anything else is the deterministic line."""
    if not callouts:
        return "", "none"
    fallback = _deterministic_spoken(callouts)
    shown = callouts[:3]
    if llm is None or any(c.get("category") == "safety" or c.get("urgency") == "now" for c in callouts):
        return fallback, "deterministic"
    payload = [{"headline": c["headline"], "detail": c.get("detail", ""),
                "urgency": c["urgency"]} for c in shown]
    import json
    from .llm import LLMUnavailable
    try:
        msg = llm.chat([{"role": "system",
                          "content": _NARR_SYSTEM.replace("{boat}", boatname.describe())},
                        {"role": "user", "content": "Callouts:\n" + json.dumps(payload, ensure_ascii=False)}])
        text = (msg.get("content") or "").strip()
    except LLMUnavailable:
        return fallback, "deterministic"
    top = shown[0]["headline"] + " " + (shown[0].get("detail") or "")
    if text and ground.grounded(text, payload) and ground.keeps_numbers(text, top):
        return text, "llm"
    return fallback, "deterministic"

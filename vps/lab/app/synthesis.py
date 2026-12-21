"""Lab-2b — Opus synthesis → the signed, onboard-loadable PLAYBOOK BUNDLE.

Lab-2a (`playbook.build_playbook`) clusters the forecast fan-out into a small set of strategic
VARIANTS (which side of the first beat each model favors, with the agreement distribution and the
time stakes). That's the raw material. Lab-2b turns it into the artifact the crew actually carries:

  - per-variant crew-facing **summary / rationale / tradeoffs**, and crucially the **what-flips-it**
    — the OBSERVABLE on-the-water trigger (a wind shift past a bearing, a pressure line) that says
    "abandon this variant, the other side is now favored". That trigger is what makes the playbook
    *branching* rather than a single frozen route.
  - a **decision tree** the crew follows from the gun: the default variant at the start, then the
    observe→switch branches.
  - a **signature** (sha256 over the canonical content) so the bundle is tamper-evident — "frozen
    at the gun". The onboard copilot verifies it on load.

The bundle schema is `c4.playbook/v1` and is deliberately a superset of what the onboard copilot's
`playbook.Playbook` reads (`race_id`, `variants[].id/summary/what_flips_it`) — so freezing a bundle
and posting it to the Pi engine's `/playbook/load` (which passes it to the copilot and approves it)
is the whole onboard wiring. The frontier model
(Opus) writes the narrative; a deterministic fallback always produces a valid bundle with no key, so
the Lab never depends on the model being reachable. RRS 41: all pre-race cloud homework, frozen at
the gun — the strategy library the onboard copilot matches conditions against in-race (the LLM never
originates strategy; only the deterministic engine may flag an off-book departure — descope 2026-07-06).
"""
from __future__ import annotations

import bisect
import datetime
import hashlib
import json
import math
import os
import time

from shared import boat_polar as BPm
from shared import sail_vocab
from shared import chart_route as CR
from shared import sail_chart as SC
from shared import race_def
from shared.windphrase import agree_word

# What the model writes is read by the crew (jargon pass): the Lab's own plain words, in its text too.
PLAIN_WORDS_PROMPT = ("PLAIN WORDS: the crew reads this. Say 'race plan', not 'playbook'; 'what-if', not "
               "'play'; 'locked', not 'frozen'; 'forecasts agree' (high / some / low), not "
               "'confidence' or a 0-1 number; 'forecast', not 'scenario' or 'model'. Never print a "
               "field name.")
from . import forecast_ref
from . import jobs
from . import llm as lab_llm
from . import playbook as pb
from . import sailplan

SCHEMA = "c4.playbook/v1"
SCHEMA_V2 = "c4.playbook/v2"          # v1 superset: + plays[]/nominal/corridor/venue_stats
API_KEY = os.environ.get("ANTHROPIC_API_KEY")
SIGNED_BY = os.environ.get("PLAYBOOK_SIGNED_BY", "C4 Performance Lab")


def _bearing(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def first_beat_rhumb(definition, course_id):
    """Bearing from the start to the first mark — the reference the favored-side / what-flips-it
    triggers are expressed against (left/right OF the rhumb). None if the course lacks geometry."""
    try:
        marks, _s, _c = race_def.course_to_marks(definition, course_id)
    except Exception:
        return None
    if len(marks) < 2:
        return None
    return round(_bearing(marks[0][2], marks[0][3], marks[1][2], marks[1][3]), 0)


# ---------------------------------------------------------------------------- canonical signing

def canonical_bytes(bundle: dict) -> bytes:
    """The exact bytes the signature covers: the bundle minus its `signature` field, serialized
    deterministically (sorted keys, no spaces). Lab signs over this; the copilot verifies over the
    identical function, so a bundle that loads byte-for-byte verifies."""
    content = {k: v for k, v in bundle.items() if k != "signature"}
    return json.dumps(content, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sign_bundle(bundle: dict, signed_by: str = SIGNED_BY) -> dict:
    """Attach a sha256 signature over the canonical content. Frozen-at-the-gun integrity."""
    digest = hashlib.sha256(canonical_bytes(bundle)).hexdigest()
    bundle["signature"] = {"alg": "sha256", "value": digest,
                           "signed_at": round(time.time()), "signed_by": signed_by}
    return bundle


def verify_bundle(bundle: dict) -> bool:
    sig = bundle.get("signature") if isinstance(bundle, dict) else None
    if not isinstance(sig, dict):        # a damaged file: a failed check, never a crash
        return False
    if sig.get("alg") != "sha256" or not sig.get("value"):
        return False
    return hashlib.sha256(canonical_bytes(bundle)).hexdigest() == sig["value"]


# ---------------------------------------------------------------------------- deterministic synthesis

_OPP = {"left": "right", "right": "left", "middle": "either side"}


def _trigger_text(side, rhumb):
    """The observable wind-direction trigger for a side, expressed against the first-beat rhumb.
    Racer-native: 'shifted right/left' + the degree threshold (never veer/back); a right shift heads
    port tack, a left shift heads starboard."""
    if rhumb is None:
        if side == "left":
            return "the breeze shifts left early (heads starboard) — if it shifts right instead, the right side pays"
        if side == "right":
            return "the breeze shifts right early (heads port) — if it shifts left instead, the left side pays"
        return "the breeze stays steady near the rhumb — a persistent shift either way favors that side"
    left_b = int((rhumb - 10) % 360)
    right_b = int((rhumb + 10) % 360)
    if side == "left":
        return (f"the breeze sits left of the rhumb ({int(rhumb)}°) / shifts left in the first hour — but if "
                f"it shifts right past ~{right_b}° and holds, switch to the right variant")
    if side == "right":
        return (f"the breeze sits right of the rhumb ({int(rhumb)}°) / shifts right in the first hour — but if "
                f"it shifts left past ~{left_b}° and holds, switch to the left variant")
    return (f"the breeze holds within ~10° of the rhumb ({int(rhumb)}°) — if a persistent shift sets "
            "in either way, follow it to that side's variant")


def _deterministic_synthesis(playbook: dict, definition, course_id):
    """Build summary/rationale/tradeoffs/what_flips_it + headline + decision_tree from the 2a numbers
    alone. Always available (no API key), and the floor the Opus path improves on."""
    variants = playbook["variants"]
    rhumb = first_beat_rhumb(definition, course_id)
    spread = playbook.get("decision_spread_min") or 0.0
    best_h = min((v["total_hours"] for v in variants if v.get("total_hours") is not None),
                 default=None)
    syn = {}
    for v in variants:
        side, label = v["side"], v["label"]
        models = ", ".join(m.upper() for m in v.get("supported_by", [])) or "the mixed forecast"
        share = int(round((v.get("share") or 0) * 100))
        hrs = v.get("total_hours")
        rng = v.get("hours_range")
        cost = None
        if best_h is not None and hrs is not None:
            cost = round((hrs - best_h) * 60)
        syn[side] = {
            "summary": f"{label}: {models} back it ({share}% of forecasts), ~{hrs} h.",
            "rationale": (f"{models} favor committing {side} off the line. Typical route "
                          f"~{hrs} h" + (f" (forecasts range {rng[0]}–{rng[1]} h)" if rng else "")
                          + f", forecasts agree: {agree_word(v.get('route_confidence'))}."),
            "tradeoffs": (f"If you commit {side} and the wind ends up favoring the {_OPP[side]}, you "
                          f"give up roughly {round(spread)} min, the gap between the side "
                          "options." if spread else
                          f"Low stakes here — the side options finish within a few minutes; commit "
                          f"{side} for the cleaner lane."),
            "what_flips_it": _trigger_text(side, rhumb),
        }
    # recommended = highest-share variant (variants already sorted by -share in 2a)
    rec = variants[0]["side"] if variants else None
    rec_label = variants[0]["label"] if variants else "—"
    agree = int(round((playbook.get("agreement") or 0) * 100))
    headline = (f"Start {rec_label.lower()} ({agree}% of forecasts). The side is worth about "
                f"{round(spread)} min. Watch the first-beat wind and be ready to switch." if rec
                else "No clear gameplan. Not enough route data.")
    # decision tree: default at the gun, then one observe→switch branch per other variant
    tree = []
    if rec:
        tree.append({"node": "start", "observe": "at the gun, before the first shift commits",
                     "action": f"start on the {rec_label.lower()} — the consensus default",
                     "variant": rec})
        for v in variants:
            if v["side"] == rec:
                continue
            tree.append({"node": "branch", "observe": syn[v["side"]]["what_flips_it"],
                         "action": f"switch to {v['label']}", "variant": v["side"]})
    return {"headline": headline, "recommended": rec, "variants": syn,
            "decision_tree": tree, "synth_model": "deterministic"}


# ---------------------------------------------------------------------------- Opus synthesis

def _opus_synthesis(playbook: dict, definition, course_id, race_name):
    """Have Opus write the crew-facing narrative + decision tree over the 2a variants. The routes
    are ALREADY computed — Opus narrates and structures, it never invents a route. Returns the same
    shape as `_deterministic_synthesis` or None on any failure (caller falls back)."""
    if not API_KEY:
        return None
    rhumb = first_beat_rhumb(definition, course_id)
    facts = {
        "race": race_name, "first_beat_rhumb_deg": rhumb,
        "agreement": playbook.get("agreement"),
        "decision_spread_min": playbook.get("decision_spread_min"),
        "n_scenarios": playbook.get("n_scenarios"),
        "consensus": {k: playbook["consensus"].get(k) for k in
                      ("favored_side", "total_hours", "route_confidence")},
        "variants": [{"id": v["side"], "label": v["label"], "supported_by": v.get("supported_by"),
                      "share": v.get("share"), "total_hours": v.get("total_hours"),
                      "hours_range": v.get("hours_range"), "first_heading": v.get("first_heading"),
                      "route_confidence": v.get("route_confidence")}
                     for v in playbook["variants"]],
    }
    ids = [v["side"] for v in playbook["variants"]]
    system = (
        "You are an expert yacht-racing navigator writing the PRE-RACE branching PLAYBOOK the crew "
        "will carry aboard. You are given strategic route VARIANTS that an optimizer ALREADY computed "
        "by fanning the forecast across weather models and clustering by which side of the first beat "
        "each favors — with the model agreement and the time stakes. DO NOT invent routes or numbers; "
        "narrate and structure what's given.\n"
        "For each variant write, for the crew: a one-line `summary`; a `rationale` (which models back "
        "it and why that side); the `tradeoffs` (what you give up / the time cost if you commit there "
        "and the wind favors the other side); and — most important — `what_flips_it`: the concrete, "
        "OBSERVABLE on-the-water trigger (a wind shift past a specific bearing relative to the rhumb, "
        "a pressure line, a persistent vs oscillating shift) that tells the crew to abandon this "
        "variant for another. Express bearings against the first-beat rhumb when given.\n"
        "WIND LANGUAGE: never say 'veer' or 'back' — say the wind shifted RIGHT or LEFT. Whenever you "
        "state a wind-direction change, give the baseline and the new bearing in degrees (e.g. 'shifts "
        "right past ~265°' / 'from the rhumb 250° to 265°'), never a bare delta. A right shift heads "
        "port tack, a left shift heads starboard.\n"
        "Then pick `recommended` (the default to start on — normally the highest-agreement variant) "
        "and build a `decision_tree`: an ordered list the crew follows from the gun — the start "
        "default, then observe→switch branches. Be specific, concise, no preamble.\n"
        + PLAIN_WORDS_PROMPT + "\n"
        f"Return STRICT JSON only, no markdown, with keys: headline (str), recommended (one of "
        f"{ids}), variants (object keyed by the variant id, each {{summary,rationale,tradeoffs,"
        "what_flips_it}}), decision_tree (list of {observe,action,variant}). variant ids in "
        f"`recommended`/`decision_tree[].variant` MUST be from {ids}.")
    try:
        txt, used_model = lab_llm.complete(
            system, "Variants:\n" + json.dumps(facts, indent=2), max_tokens=4000)
        if txt.startswith("```"):
            txt = txt.split("```", 2)[1].lstrip("json").strip() if "```" in txt[3:] else txt.strip("`")
        data = json.loads(txt)
    except Exception:
        return None
    # validate / coerce against the variant ids — drop anything ungrounded
    vars_in = data.get("variants") or {}
    syn = {}
    for vid in ids:
        d = vars_in.get(vid) or {}
        syn[vid] = {k: str(d.get(k) or "").strip() for k in
                    ("summary", "rationale", "tradeoffs", "what_flips_it")}
        if not syn[vid]["what_flips_it"]:           # never ship a variant with no trigger
            syn[vid]["what_flips_it"] = _trigger_text(vid, rhumb)
    rec = data.get("recommended")
    if rec not in ids:
        rec = ids[0] if ids else None
    tree = [n for n in (data.get("decision_tree") or [])
            if isinstance(n, dict) and n.get("variant") in ids]
    if not tree:                                    # fall back to a deterministic tree
        tree = _deterministic_synthesis(playbook, definition, course_id)["decision_tree"]
    return {"headline": str(data.get("headline") or "").strip(),
            "recommended": rec, "variants": syn, "decision_tree": tree, "synth_model": used_model}


# ---------------------------------------------------------------------------- bundle assembly

def _sail_cfg(b, code0=None):
    """Boat `b`'s sail config for the sail plan: Code 0 band (`code0`: the sail chart's, #544),
    reefs, its sail words (#305)."""
    from . import boats
    return dict({"code0": code0 or {}, "main_reefs": b.get("main_reefs") or {}},
                **{k: v for k, v in (boats.sail_config(b) or {}).items()
                   if k in ("sail_families", "code0_sail")})


def _boat_model(boat=None, boat_polar=None, sail_chart=None):
    """The reviewed boat sail/draft model frozen into the bundle — so the polars + sail crossovers
    the homework assumes travel onboard (the copilot/engine can surface the per-leg sail plan and the
    crew can review what was loaded). Boat-scoped: the boat's profile and ITS polar block (#303);
    a boat with no crossover table freezes no sail zones, never another boat's.
    With a `sail_chart` (the one the playbook routed on, #501) the sail zones and overlaps are the
    chart's (shared/sail_chart.to_crossovers, on the polar's TWS rows), not the old crossover
    table's, and `sail_zones_from` names the chart.
    The jib change-downs and the Code 0 band are the chart's too (#544, boats.chart_sail_settings:
    the same keys and shape the boat reads, filled from the chart); a boat with no chart freezes
    the values on its profile."""
    from . import boats
    b = boat or {}
    xo = sailplan.of(boat_polar)
    ss = boats.chart_sail_settings(b, sail_chart)
    jibs, cfg = ss["jib_crossovers"], _sail_cfg(b, ss["code0"])
    sm = sailplan.model(xo)
    draft_m = b.get("draft_m")
    out = {
        "boat_id": b.get("boat_id"),
        "name": b.get("name"),
        "draft_m": draft_m,
        "draft_ft": round(draft_m / 0.3048, 1) if draft_m is not None else None,
        "polars_source": sm.get("source"),
        "polar": BPm.summary(boat_polar),          # which polar the homework was routed on
        # the boat's own inventory (incl. J2/J3) wins over the cert's single-headsail list
        "sail_inventory": b.get("sail_inventory") or sm.get("inventory", []),
        "sail_families": b.get("sail_families") or {},   # names whose shorthand doesn't say (#305)
        "sail_names": sm.get("sail_names", {}),
        # per-TWS×TWA zones with the upwind jib specialised to J1/J2/J3 by this boat's change-downs
        "crossovers": sailplan.crossovers_specialized(jibs, cfg, xo=xo),
        # per-TWS toss-up bands (two sails within ~2% of target — the near-ties the zones can't show)
        "overlaps": sailplan.overlaps_specialized(jibs, xo=xo, sail_config=cfg),
        "jib_crossovers": jibs,         # J1/J2/J3 by TWS: each jib shape's TWS range on the chart
        # Code 0 band (the chart's Code 0 shape) + main reef points (crew thresholds, no chart
        # equivalent); frozen so the boat's sail fit and calls read the model the plan used
        "code0": ss["code0"],
        "main_reefs": b.get("main_reefs") or {},
    }
    if ss["from"]:
        out["sail_settings_from"] = ss["from"]       # which chart the bands were read off
    chart = CR.routable(sail_chart, b.get("boat_id"))
    if chart:
        cx = SC.to_crossovers(chart, tws_buckets=(xo or {}).get("tws_buckets") or None)
        out.update(crossovers=cx["crossovers"], overlaps=cx["overlaps"],
                   sail_zones_from=SC.chart_label(chart))
    return out


_PROBE_FRESH_H = 3.0        # a candidate must have reported wind this recently to be frozen


def _probe_ndbc(station_id, timeout=8):
    """True if the NDBC realtime feed has a fresh wind obs for this station (lake buoys are
    seasonal and lists rot — 45003/45008 were both dark for the 2026 Mackinac)."""
    import urllib.request
    url = f"https://www.ndbc.noaa.gov/data/realtime2/{station_id.upper()}.txt"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            text = r.read(4096).decode("utf-8", "replace")
        for line in text.splitlines():
            if line.startswith("#") or not line.strip():
                continue
            c = line.split()
            if len(c) < 7 or c[5] in ("MM", "999") or c[6] in ("MM", "99.0"):
                return False
            ep = datetime.datetime(*(int(c[i]) for i in range(5)),
                                   tzinfo=datetime.timezone.utc).timestamp()
            return (time.time() - ep) <= _PROBE_FRESH_H * 3600
    except Exception:
        return False
    return False


def _probe_metars(ids, timeout=12):
    """The subset of `ids` with a fresh METAR wind report (one batched aviationweather call)."""
    import json as _json
    import urllib.request
    if not ids:
        return set()
    url = ("https://aviationweather.gov/api/data/metar?format=json&ids=" + ",".join(ids))
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, headers={"User-Agent": "Agent_C4-C4PerformanceLab/1.0"}), timeout=timeout) as r:
            reports = _json.loads(r.read().decode())
        ok = set()
        for m in reports or []:
            if m.get("wspd") is None:
                continue
            ep = (m.get("obsTime") or 0)
            if ep and (time.time() - float(ep)) <= _PROBE_FRESH_H * 3600:
                ok.add(m.get("icaoId"))
        return ok
    except Exception:
        return set()


def _erddap_src_id(kind, sid):
    """A station id as its ERDDAP server spells it (the Lab upper-cases ids)."""
    from . import obsarea
    try:
        return obsarea.source_for_kind(kind).server_id(sid) or sid
    except Exception:          # noqa: BLE001 — no such source, or its list won't load
        return sid


def _probe_erddap(kind, ids, timeout=12):
    """The subset of `ids` (one ERDDAP network, `kind`) with a fresh wind report: one call, the
    same query the boat makes (shared.erddap)."""
    from shared import erddap
    from . import obsarea
    net = erddap.network(kind)
    if net is None or not ids:
        return set()
    url = net.recent_url([_erddap_src_id(kind, sid) for sid in ids],
                         time.time() - _PROBE_FRESH_H * 3600)
    if url is None:
        return set()
    try:
        by_id = net.parse_recent(obsarea._get(url, timeout=timeout))
    except Exception:          # noqa: BLE001 — no report in the window (ERDDAP 404) or down
        return set()
    return {sid for sid in ids if by_id.get(str(sid).upper())}


def probe_live(stations, workers=6):
    """{id: True/False}: has each station reported wind in the last few hours? METARs in one
    batched call, NDBC feeds in parallel, one call per ERDDAP buoy network. Used by the freeze
    and the Lab's "Check live". A kind the boat can't read is not live."""
    from concurrent.futures import ThreadPoolExecutor
    from shared import erddap
    metars = [st["id"] for st in stations if st.get("kind") == "metar"]
    ndbc = [st["id"] for st in stations if st.get("kind") == "ndbc"]
    live_metars = _probe_metars(metars) if metars else set()
    out = {sid: sid in live_metars for sid in metars}
    if ndbc:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(ndbc)))) as ex:
            out.update(zip(ndbc, ex.map(_probe_ndbc, ndbc)))
    for kind in {st.get("kind") for st in stations} - {"metar", "ndbc"}:
        ids = [st["id"] for st in stations if st.get("kind") == kind]
        live = _probe_erddap(kind, ids) if erddap.network(kind) else set()
        out.update({sid: sid in live for sid in ids})
    return out


def _buoy_stations(definition, course_id, promises=None, pad_deg=0.6):
    """Freeze the race's observed-wind station list into the bundle (the homework pattern):
    every station the area lookup finds — NDBC-feed buoys/lights AND shore METARs — within the
    course bbox (+ a pad) that a LIVE PROBE confirms is actually reporting (seasonal buoys and
    rotting lists otherwise ship dark stations). The lookup (obsarea, #309) keeps the curated
    Great Lakes set where it has stations and finds them from the public lists elsewhere, so the
    boat needs no network to know its stations. Each frozen station carries `kind`, a `shore` flag (METAR
    anemometers under-read the over-water gradient — direction/trend indicators, not pressure)
    and, when the playbook sampled them, the blended field's `promise` series so the boat can
    compare actuals against the forecast the plan routed on. A race with stations picked in the
    Lab freezes those instead (still live-probed). Best-effort — omitted when none."""
    try:
        from . import optimizer as _opt
        from . import obsarea
        bbox = _opt.course_bbox(definition, course_id)
        if not bbox:
            return None
        # the race's own picks (Lab > Races > Weather stations) when it has them, else the lookup
        cands = [st for st in obsarea.race_stations(definition, bbox, pad_deg)["stations"]
                 if st.get("kind") in obsarea.READABLE_KINDS]
        live = probe_live(cands)
        out = []
        for st in cands:
            if not live.get(st["id"]):
                continue
            row = {"id": st["id"], "lat": st["lat"], "lon": st["lon"], "name": st.get("name"),
                   "kind": st["kind"], "shore": st["kind"] == "metar"}
            if st["kind"] not in ("metar", "ndbc"):
                src_id = _erddap_src_id(st["kind"], st["id"])
                if src_id != st["id"]:
                    row["src_id"] = src_id      # the id as the buoy network's server spells it
            p = (promises or {}).get(st["id"])
            if p:
                row["promise"] = p
            out.append(row)
        return out or None
    except Exception:
        return None


def _station_notes(definition, course_id):
    """Plain sentences for observation stations the area has no source for (#309), e.g.
    "NDBC buoys: not here (US and Caribbean only)." Best-effort: [] on any failure."""
    try:
        from . import optimizer as _opt
        from . import obsarea
        # picked stations are the user's choice: no notes about the automatic search
        return obsarea.race_stations(definition, _opt.course_bbox(definition, course_id))["notes"]
    except Exception:
        return []


def _with_station_notes(data, definition, course_id):
    """The playbook's `data` (#308 current/wave notes) plus the station notes, shown in the Lab."""
    notes = _station_notes(definition, course_id)
    if not notes:
        return data
    data = dict(data or {})
    data["stations"] = " ".join(notes)
    data["notes"] = list(data.get("notes") or []) + notes
    return data


def _fingerprint(variants, recommended):
    """Freeze the common forecast the playbook was built on (sampled along the recommended variant's
    route) so the onboard executor can measure FORECAST-DRIFT. Best-effort — None if the route is
    empty or Open-Meteo is unreachable (the bundle simply omits it)."""
    try:
        v = next((x for x in variants if x.get("id") == recommended), None) or \
            (variants[0] if variants else None)
        path = ((v or {}).get("route") or {}).get("path")
        return forecast_ref.build_fingerprint(path)
    except Exception:
        return None


# ---- background synthesis job: the v2 scenario fan makes a full synthesize ~10 min — far past
# the gateway's 300 s — so the UI starts a job and polls (shared machinery in jobs.py).

def start_job(definition, course_id, start_epoch, models, ensemble_members=0, **kw) -> dict:
    return jobs.start(
        "synthesis",
        lambda progress: synthesize(definition, course_id, start_epoch, models,
                                    ensemble_members=ensemble_members, **kw),
        meta={"race_id": definition.get("race_id")}, result_key="bundle")


def job_status() -> dict:
    return jobs.status("synthesis")


def _venue_stats():
    """Fleet-normal stats + side history from the retro archive (locked Phase-B input #3/#7) —
    frozen into the bundle so the onboard matcher phrases against the venue's empirical
    distribution instead of guesses. Best-effort: no archive → omitted."""
    try:
        from . import retro
        return retro.venue_stats()
    except Exception:
        return None


def _mean_tws(consensus):
    ws = [(l.get("wind") or {}).get("tws") for l in (consensus or {}).get("legs") or []]
    ws = [w for w in ws if isinstance(w, (int, float))]
    return round(sum(ws) / len(ws), 1) if ws else None


CORNER_KEEP = 8      # path vertices kept before each mark vertex: the inbound standoff + the corner


def _downsample_idx(path, max_pts=200, legs=None, obstacles=None, leg_end_idx=None,
                    leg_obstacles=None):
    """Indices of the vertices a play's route keeps in the bundle. Keeps the endpoints and every MARK
    vertex — the router's own `leg_end_idx` when the route carries it, else the path point at each
    leg's `eta_epoch` — fills the budget on a uniform stride, then splits any shortcut between kept
    points that `obstacles.crosses` says cuts land / an island / a zone back toward the router's own
    (checked) vertices (#31). May exceed `max_pts` only to stay clear.

    `leg_obstacles` (one field per leg of this route, with `leg_end_idx`) checks each shortcut on
    the mask its own leg was routed on, rounding barrier included (#141); `obstacles` otherwise."""
    n = len(path or [])
    if n <= max_pts:
        return list(range(n))
    if leg_end_idx:
        marks = {i for i in leg_end_idx if isinstance(i, int) and 0 <= i < n}
    else:
        etas = {round(float(l["eta_epoch"])) for l in (legs or []) if l.get("eta_epoch") is not None}
        marks = {i for i, p in enumerate(path)
                 if p.get("t") is not None and round(float(p["t"])) in etas}
    # the way round each mark too: the router's rounding corner (inbound standoff, up to 3 steps
    # on the standoff circle, each maybe two boards) ends the leg. Thinning it away can leave the
    # mark on the wrong side, while the play keeps the verdict of the whole route (Codex on #287)
    keep = {0, n - 1} | marks | {i - k for i in marks for k in range(1, CORNER_KEEP + 1) if i - k > 0}
    room = max(2, max_pts - len(keep) + 2)
    stride = (n - 1) / (room - 1)
    idx = sorted(keep | {round(i * stride) for i in range(room)})
    ends = sorted(i for i in (leg_end_idx or []) if isinstance(i, int)) if leg_obstacles else []

    def _mask(j):
        # mark vertices are always kept, so a shortcut i → j never spans two legs: j's leg
        if ends:
            k = bisect.bisect_left(ends, j)
            if k < len(leg_obstacles) and leg_obstacles[k] is not None:
                return leg_obstacles[k]
        return obstacles

    out, stack = [idx[0]], list(reversed(idx[1:]))
    while stack:
        j = stack.pop()
        i = out[-1]
        obs = _mask(j)
        if (obs is not None and j - i > 1 and
                obs.crosses(path[i]["lat"], path[i]["lon"], path[j]["lat"], path[j]["lon"])):
            stack += [j, (i + j) // 2]
            continue
        out.append(j)
    return out


def _downsample(path, max_pts=200, legs=None, obstacles=None, leg_end_idx=None):
    if not path or len(path) <= max_pts:
        return path
    return [path[k] for k in _downsample_idx(path, max_pts, legs, obstacles, leg_end_idx)]


def _thin_route(route, obstacles=None, max_pts=200, leg_obstacles=None):
    """Thin a play route in place-copy: path downsampled, `leg_end_idx` remapped onto the thinned
    path so the mark vertices stay addressable aboard."""
    path = route.get("path") or []
    if len(path) <= max_pts:
        return route
    idx = _downsample_idx(path, max_pts, route.get("legs"), obstacles, route.get("leg_end_idx"),
                          leg_obstacles=leg_obstacles)
    where = {i: j for j, i in enumerate(idx)}
    out = dict(route, path=[path[k] for k in idx])
    if route.get("leg_end_idx"):
        out["leg_end_idx"] = [where[i] for i in route["leg_end_idx"] if i in where]
    return out


def _play_obstacles(definition, course_id, chart=None):
    """The same (cached) per-leg obstacle fields the playbook routes were built through (same
    chart and depth, #149) — for the downsample's shortcut check → (base, [field per course leg]).
    (None, []) on any failure: the play route is then kept whole, never thinned unchecked."""
    try:
        from . import optimizer
        from .geo import build_leg_fields
        bbox = optimizer.course_bbox(definition, course_id)
        return (build_leg_fields(definition, course_id, bbox, **(chart or {})) if bbox
                else (None, []))
    except Exception:
        return None, []


def _play_synthesis(plays_in, corridor, profile, race_name):
    """Fable writes each play's crew-facing text (summary/rationale/tradeoffs/what_flips_it +
    the condition NARRATIVE the onboard matcher pattern-matches). Deterministic fallback = the
    registry seeds, so a play always ships with valid conditions."""
    if not plays_in or not API_KEY:
        return {}, None
    facts = [{"id": p["id"], "name": p["name"], "scenario_params": p["params"],
              "divergence_min": p["divergence"]["delta_eta_min"],
              "divergence_nm": p["divergence"]["xte_mean_nm"],
              "favored_side": p.get("favored_side"), "seed": p["narrative_seed"]} for p in plays_in]
    system = (
        "You are the pre-race strategist for a yacht race, writing the PLAYS of a playbook the "
        "crew carries frozen from the gun. Each play is a pre-computed alternate routing for a "
        "SCENARIO (the wind departing from the forecast in a specific way). For each play write, "
        "for the crew: `summary` (one line); `narrative` — the CONDITION in a tactician's words: "
        "what you would actually OBSERVE on the water when this scenario is real (grounded in the "
        "scenario params — a 20° right rotation, +25% pressure, the system running 3h early), so "
        "an onboard assistant can MATCH the live situation against it; `rationale` (why the "
        "alternate route pays then); `tradeoffs`; `what_flips_it` (the observable that says the "
        "scenario has passed / reversed — hand back to the nominal). WIND LANGUAGE: never "
        "'veer'/'back' — say RIGHT/LEFT with degrees (baseline → new). Do NOT invent numbers "
        "beyond the provided params/divergences.\n"
        + PLAIN_WORDS_PROMPT + "\n"
        f"Course context: corridor verdict = {corridor.get('verdict')} ({corridor.get('note')}); "
        f"point-of-sail profile = {profile}.\n"
        "Return STRICT JSON only: an object keyed by play id, each value "
        "{summary, narrative, rationale, tradeoffs, what_flips_it}."
    )
    last = None
    for attempt in range(2):        # the variant-synthesis call runs just before this one — a
        try:                        # transient rate-limit here must not silently gut the plays
            txt, used_model = lab_llm.complete(system, f"Race: {race_name}\nPlays:\n" +
                                               json.dumps(facts, indent=1), max_tokens=12000)
            if txt.startswith("```"):
                txt = txt.split("```", 2)[1].lstrip("json").strip() if "```" in txt[3:] else txt.strip("`")
            data = json.loads(txt)
            if isinstance(data, dict):
                return data, None
            last = "non-object JSON"
        except Exception as exc:
            last = f"{type(exc).__name__}: {str(exc)[:120]}"
            time.sleep(4)
    return {}, f"play narratives fell back to registry seeds ({last})"


def _sail_speed(SP, sail, tws, twa, sail_config=None):
    """Per-sail-polar speed for `sail` at (tws, twa), interpolated on its curve (`shared.polar`), or
    None when it has no curve or can't be flown there (jib change-downs and the Code 0 read the
    rated headsail's curve, #305)."""
    from shared import polar as SPOL
    from . import optimizer
    pts = SP.get(optimizer._sail_polar_key(sail, list(SP), sail_config)) or []
    v = SPOL.lookup(pts, tws, twa) if pts else 0.0
    return v or None


# legs carry beat/reach/run (optimizer._point_of_sail); the older upwind/reaching/downwind
# aliases are kept so nothing regresses if a caller uses the other vocabulary
_POS_TWA = {"beat": 45.0, "upwind": 45.0, "reach": 100.0, "reaching": 100.0,
            "run": 150.0, "downwind": 150.0}


def _sailable_twa(SP, twa):
    """`twa` (folded 0-180) held inside the span the boat's sail curves are rated for (a leg
    whose rhumb line is a dead beat is sailed at the beat angle). As is with no curves."""
    a = SC.fold(twa)
    if not SP:
        return a
    from . import optimizer
    dom = optimizer._sail_domains(SP)
    return min(max(a, min(d[0] for d in dom.values())), max(d[1] for d in dom.values()))


def _chart_call(chart, SP, tws, twa, sail_config=None):
    """The sail chart's call at (tws, twa), by the router's rule (shared/chart_route.choose,
    #501): the fastest charted sail by the polar, chart order on a tie; where no shape covers,
    the polar's fastest sail. None when neither names one. Speeds are the router's
    (optimizer._sail_speed): a sail outside its rated TWA span can't be sailed there."""
    from . import optimizer
    dom = optimizer._sail_domains(SP) if SP else {}

    def speed(s):           # the router's own pricing: 0 outside a sail's rated TWA (Codex #540)
        return optimizer._sail_speed(SP, dom, s, tws, twa, sail_config) if SP else None
    pbest = CR.fastest(SP, speed)[0] if SP else None
    return CR.choose(SC.sails_at(chart, tws, twa), pbest, speed, prefer_polar=False)[0]


def _sail_guidance_plays(consensus, jib_crossovers, sail_config=None, boat_polar=None,
                         sail_chart=None):
    """Phase-C SAIL GUIDANCE plays (no route — a pre-authored call): for each nominal leg's sail,
    where is the crossover if the breeze runs above/below forecast, and what does the change buy?
    Grounded in the frozen boat model (crossovers + per-sail polars) — never invented.
    With a `sail_chart` (the one the playbook routed on, #501) the calls are the chart's, by the
    router's rule, never the old crossover table's."""
    from . import polars as POLm
    from . import sailplan
    SP = POLm.sail_polars(boat_polar)           # the boat's own curves (#303); none → no gains
    xo = sailplan.of(boat_polar)
    chart = CR.routable(sail_chart)
    if not xo and not chart:
        return []                               # no crossover table → no sail calls to author

    def call(tws, twa):
        if chart:
            return _chart_call(chart, SP, tws, twa, sail_config)
        return sailplan.optimal_sail(tws, twa, jib_crossovers, sail_config, xo=xo)
    source = (f"From the sail chart ({SC.chart_label(chart)})" if chart
              else "From the frozen boat model")
    seen, out = set(), []
    for i, leg in enumerate((consensus or {}).get("legs") or []):
        sail = leg.get("sail")
        w = ((leg.get("wind") or {}).get("tws"))
        if not sail or not isinstance(w, (int, float)):
            continue
        twa = _POS_TWA.get(leg.get("point_of_sail") or "reaching", 100.0)
        if chart and isinstance(leg.get("twa"), (int, float)):
            # #540: the leg's own angle, not a representative one (a 95° leg isn't a 100° one),
            # held inside the sails' rated span as the router's leg sail is (a dead beat or run)
            twa = _sailable_twa(SP, leg["twa"])
        # #544 (Codex on #562): the leg's `sail` is the one the route flies (a held J2 can sit
        # where the chart calls J1); it stays the play's hoisted sail and its words. Boundaries
        # are scanned from the CHART's call at the forecast wind (`base`): a crossover is where
        # that call changes to a sail other than the one flown, never "the held sail differs
        # from the chart 1 kn away". An older leg with no angle of its own scans from its sail.
        base = sail
        if chart and isinstance(leg.get("twa"), (int, float)):
            base = call(w, twa) or sail
        for step, direction in ((1, "over"), (-1, "under")):
            s2, thr = None, None
            for dw in range(1, 8):          # scan for the crossover boundary from the leg's TWS
                w2 = w + step * dw
                if w2 < 3:
                    break
                cand = call(w2, twa)
                if cand and cand != base and cand != sail:
                    s2, thr = cand, round(w2, 1)
                    break
            if not s2:
                continue
            key = (sail, s2, direction)
            if key in seen:
                continue
            seen.add(key)
            v_new = _sail_speed(SP, s2, thr + 1, twa, sail_config)
            v_old = _sail_speed(SP, sail, thr + 1, twa, sail_config)
            rec = round(v_new - v_old, 2) if (v_new and v_old) else None
            gain = (f" — worth ~{rec} kn while it lasts" if rec and rec > 0.05 else "")
            verb = "builds" if direction == "over" else "drops"
            out.append({
                "id": f"sail_{direction}_{sail.lower()}_{s2.lower()}",
                "name": f"{sail} past its crossover → {s2}",
                "kind": "sail_guidance", "category": "internal",
                "params": {"hoisted": sail, "change_to": s2, "tws_threshold": thr,
                           "direction": direction, "leg": i},
                "narrative_seed": (f"Flying the {sail} while the breeze {verb} through ~{thr} kn — "
                                   f"past the frozen crossover, the {s2} is the faster sail"
                                   + (" and holding on means giving speed away" if direction == "over"
                                      else "")),
                "divergence": {"delta_eta_min": 0, "xte_mean_nm": None},
                "guidance": (f"Change to the {s2} once ~{thr} kn is sustained{gain}. "
                             f"{source} — confirm against the crew's own bands."),
                "favored_side": None,
            })
    return out


def _reef_guidance_plays(consensus, sail_config):
    """Phase-C-style GUIDANCE plays for the MAIN REEF points (crew thresholds, not in the cert):
    when a nominal leg's forecast TWS sits within scan range of a reef threshold, pre-author the
    call — 'tuck in reef 1 through ~N kn' (depower) and, running the A3, the lower-threshold
    'reef 1 to open the slot between the A3 and the main'. No route — the reef changes the CALL,
    never the rated speed."""
    from . import sailplan
    mr = (sail_config or {}).get("main_reefs") or {}
    if not mr:
        return []
    out, seen = [], set()
    for i, leg in enumerate((consensus or {}).get("legs") or []):
        w = (leg.get("wind") or {}).get("tws")
        sail = leg.get("sail")
        if not isinstance(w, (int, float)):
            continue
        for kind, thr, cond in (
                ("depower", mr.get("r1_tws_kn"), True),
                ("a3_slot", mr.get("r1_a3_slot_tws_kn"),
                 sail_vocab.family(sail, sail_config) == "asym")):
            if thr is None or not cond or kind in seen:
                continue
            if not (w - 2 <= float(thr) <= w + 8):     # threshold within reach of this leg's breeze
                continue
            seen.add(kind)
            if kind == "depower":
                gid, name = "reef_r1_depower", "Reef 1 — depower in the breeze"
                narrative = (f"The breeze builds through ~{thr:g} kn and the boat is overpowered — "
                             "heel climbing, helm loading up, main traveller buried.")
                guidance = (f"Tuck in reef 1 once ~{thr:g} kn is sustained — depower before the "
                            "helm does it for you. Shake it out when the breeze drops back below. "
                            "From the boat's own reef points — confirm against the crew's feel.")
            else:
                # the boat's own asym, by name (#305); the id stays for the copilot's records
                gid, name = "reef_r1_a3_slot", f"Reef 1 with the {sail} — open the slot"
                narrative = (f"Running the {sail} in ~{thr:g}+ kn — the main is blanketing the kite "
                             "and the slot between them has closed.")
                guidance = (f"With the {sail} up and ~{thr:g}+ kn, tuck in reef 1 to OPEN the slot "
                            f"between the kite and the main — the {sail} breathes and the boat "
                            "stands up. From the boat's own reef points.")
            out.append({
                "id": gid, "name": name, "kind": "sail_guidance", "category": "internal",
                "params": {"reef": "R1", "tws_threshold": float(thr), "direction": "over",
                           "context": kind, "leg": i,
                           **({"hoisted": sail} if kind == "a3_slot" else {})},
                "narrative_seed": narrative,
                "divergence": {"delta_eta_min": 0, "xte_mean_nm": None},
                "guidance": guidance, "favored_side": None,
            })
    return out


def _build_plays(playbook, definition, course_id, venue_stats=None, jib_crossovers=None,
                 sail_config=None, chart=None, boat_polar=None):
    """The v2 plays: the external scenario fan + the internal fan (pace/gear-loss routes) + the
    sail GUIDANCE plays; registry predicates resolved against the route context + the venue's
    fleet-normal stats (percentile-framed, locked input #3); frontier narratives with the
    registry seeds as fallback."""
    from . import scenarios as scen
    v2 = playbook.get("v2") or {}
    entries = list(v2.get("scenario_routes") or [])
    entries += _sail_guidance_plays(playbook.get("consensus"), jib_crossovers, sail_config,
                                    boat_polar, sail_chart=_frozen_sail_chart())
    entries += _reef_guidance_plays(playbook.get("consensus"), sail_config)
    if not entries:
        return [], v2, None
    ctx = {"mean_tws": _mean_tws(playbook.get("consensus")), "venue_stats": venue_stats}
    reg = {s["id"]: s for s in scen.EXTERNAL}
    texts, synth_note = _play_synthesis(entries, v2.get("corridor") or {},
                                        v2.get("pos_profile") or {}, definition.get("name", ""))
    plays = []
    _obs = []                      # built lazily — only a path long enough to thin needs it
    for p in entries:
        t = texts.get(p["id"]) or {}
        stakes = abs((p.get("divergence") or {}).get("delta_eta_min") or 0)
        category = p.get("category") or "external"
        if category == "external":
            s = reg.get(p["id"]) or {}
            # boundary bisection: a located flip threshold replaces the generic grid param, so the
            # play ARMS at the value where the answer actually changes
            param = (p.get("boundary") or {}).get("refined_param",
                                                  next(iter(p["params"].values())))
            preds = (s.get("detect")(param, ctx) if s.get("detect") else [])
            corr = scen.corroborators(p.get("kind"), param, ctx)
        else:
            fn = scen.INTERNAL_DETECT.get(p.get("kind"))
            preds = fn(p.get("params") or {}, ctx) if fn else []
            corr = []
        route = dict(p.get("route") or {}) or None
        if route:
            if len(route.get("path") or []) > 200 and not _obs:
                _obs.append(_play_obstacles(definition, course_id, chart))
            base, leg_fields = _obs[0] if _obs else (None, [])
            # a pace play routes the rest of the course from its mark: its leg 0 is that course leg
            first = int((p.get("params") or {}).get("mark") or 0) if p.get("kind") == "pace" else 0
            # no obstacle field (the build failed) → nothing can check a shortcut for land, so the
            # route ships whole rather than thinned blind (#182-2); the boat thins it on its own
            if base is not None:
                route = _thin_route(route, base, leg_obstacles=leg_fields[first:])
        guidance = p.get("guidance")
        # Leg convention (matcher-enforced): leg N is the leg ARRIVING at course marks[N] — the
        # navigator's next-mark index onboard. Pace plays are HARD-gated (the response is a
        # re-route FROM mark k, wrong on any other leg — legs [k] = the leg toward mark k);
        # sail-guidance plays are ADVISORY (authored for the leg whose forecast breeze sits near
        # the threshold, but the predicates are condition-driven — never gate them). params.leg
        # stays the 0-based consensus-legs index; legs[i] arrives at marks[i+1].
        applic = ({"legs": [p["params"]["mark"]], "phase": "any", "gate": "hard"}
                  if p.get("kind") == "pace"
                  else {"legs": [p["params"]["leg"] + 1], "phase": "any", "gate": "advisory"}
                  if p.get("kind") == "sail_guidance" and "leg" in (p.get("params") or {})
                  else {"legs": "all", "phase": "any"})
        plays.append({
            "id": p["id"], "name": p["name"], "category": category,
            "scenario": {"kind": p["kind"], "params": p["params"],
                         "source": "synthetic" if category == "external" else "internal"},
            "conditions": {
                "predicates": preds,
                "narrative": (t.get("narrative") or p.get("narrative_seed") or "").strip(),
                **({"corroborators": corr} if corr else {}),
            },
            "applicability": applic,
            "response": {"type": "route" if route else "guidance", "route": route,
                         "guidance": guidance,
                         "sail_plan": (route or {}).get("sail_plan")},
            "summary": (t.get("summary")
                        or (guidance if guidance else f"{p['name']} — the pre-routed answer.")).strip(),
            "rationale": (t.get("rationale") or "").strip(),
            "tradeoffs": (t.get("tradeoffs") or "").strip(),
            "what_flips_it": (t.get("what_flips_it")
                              or "the departure reverses / settles back to the frozen forecast").strip(),
            "stakes_min": stakes,
            "favored_side": p.get("favored_side"),
            "degraded": bool(p.get("degraded")), "warnings": list(p.get("warnings") or []),
            "safety": p.get("safety"),
            **({"table": p["table"]} if p.get("table") else {}),   # rejoin-vs-continue rows
            **({"boundary": p["boundary"]} if p.get("boundary") else {}),   # located flip threshold
        })
    plays.sort(key=lambda x: (0 if x["category"] == "internal" else 1, -(x["stakes_min"] or 0)))
    return plays, v2, synth_note


def synthesize(definition, course_id, start_epoch, models, ensemble_members=0, time_budget_s=200,
               jib_crossovers=None, sail_config=None, helm_factor=1.0, use_waves=True,
               polar_adjustments=None, wave_coeffs=None, fan_depth="standard", chart=None,
               boat_polar=None, boat=None):
    """Lab-2a fan-out → Lab-2b synthesized bundle (UNSIGNED draft). Freeze (`sign_bundle`) before
    it's relied on / deployed onboard. Passes through the not-available case from 2a unchanged.
    `chart` = {"source", "safety_depth"} snapshot when the job starts (#149): every route uses it,
    and the bundle records it."""
    routed_on = race_def.course_hash(definition, course_id)    # before routing touches anything
    # the boat the job STARTED on (#182-8): switching the Lab's active boat mid-run must not relabel
    # the bundle or change the boat profile Deploy sends with it
    # `boat` + `boat_polar` are snapshot together by the caller when the job is asked for, so
    # the bundle's boat and the polar its routes used are always the same boat (Codex on #319)
    if boat is None:
        try:
            from . import boats
            boat = boats.active_boat() or {}
        except Exception:
            boat = {}
    if boat_polar is None:              # the boat's OWN polar (#303), never a default
        from . import boats
        boat_polar = boats.polar_for(boat)
    from . import boats as _boats, optimizer as _optm
    # the boat's own tack cost (#305) and sail-change cost (#483)
    # ...and its wind + wave limits (#474; the race's override is laid on per route)
    # ...and the sail chart (#501): the race's lock, else the boat's current chart, read ONCE so
    # the routes and the copy the bundle freezes are the same chart
    sail_chart = _playbook_sail_chart(definition, boat)
    boat_model = _boat_model(boat, boat_polar, sail_chart)
    # #544: the jib change-downs and Code 0 band every route below labels with are that chart's
    # (the same ones the bundle freezes), not whatever the caller read off the boat
    if sail_chart is not None:
        ss = _boats.chart_sail_settings(boat, sail_chart)
        jib_crossovers = ss["jib_crossovers"]
        sail_config = dict(sail_config or {}, code0=ss["code0"])
    with _optm.boat_costs(_boats.tack_cost_s(boat), _boats.peel_cost_s(boat),
                          _boats.peel_hold_tol(boat)), \
            _optm.boat_limits(_boats.route_limits(boat)), \
            _optm.route_chart(sail_chart):
        return _synthesize(definition, course_id, start_epoch, models, ensemble_members,
                           time_budget_s, jib_crossovers, sail_config, helm_factor, use_waves,
                           polar_adjustments, wave_coeffs, fan_depth, chart, boat_polar, boat,
                           boat_model, routed_on)


def _maneuver_costs():
    """The tack and sail-change costs in effect for this run (set by `synthesize`)."""
    from . import optimizer as _optm
    return {"tack_cost_s": _optm.tack_cost_s(), "peel_cost_s": _optm.peel_cost_s(),
            "peel_hold_tol": _optm.peel_hold_tol()}


def _playbook_sail_chart(definition, boat):
    """The chart the playbook routes on and freezes (#501): the race's lock for `boat`, else the
    boat's current chart stamped as frozen with this playbook (sailchart.playbook_chart), else
    None."""
    from . import sailchart
    return sailchart.playbook_chart(definition, boat)


def _frozen_sail_chart():
    """The chart this run routes on (set by `synthesize`), as the bundle freezes it."""
    from . import optimizer as _optm
    rule = _optm.run_chart()
    return rule.chart if rule is not None else None


def _route_limits(definition):
    """The wind + wave limits these routes kept to (#474): the boat's (set by `synthesize`) with the
    race's override on top, as optimize_course applies them. {} = none."""
    from . import optimizer as _optm
    from shared import route_limits as RL
    return RL.merge(_optm._BOAT_LIMITS.get(), (definition or {}).get("route_limits"))[0]


def _synthesize(definition, course_id, start_epoch, models, ensemble_members, time_budget_s,
                jib_crossovers, sail_config, helm_factor, use_waves, polar_adjustments,
                wave_coeffs, fan_depth, chart, boat_polar, boat, boat_model, routed_on):
    from .geo import obstacles as _obs_mod
    chart = dict(chart or {})          # unset → the defaults the obstacle builder would use
    chart = {"source": (chart.get("source") or _obs_mod.COASTLINE_SOURCE).strip().lower(),
             "safety_depth": (chart["safety_depth"] if chart.get("safety_depth") is not None
                              else _obs_mod.safety_depth_m())}
    playbook = pb.build_playbook(definition, course_id, start_epoch, models,
                                 ensemble_members=ensemble_members, time_budget_s=time_budget_s,
                                 jib_crossovers=jib_crossovers, sail_config=sail_config,
                                 helm_factor=helm_factor, use_waves=use_waves,
                                 polar_adjustments=polar_adjustments, wave_coeffs=wave_coeffs,
                                 fan_depth=fan_depth, chart=chart, boat_polar=boat_polar)
    if not playbook.get("available"):
        return playbook

    syn = _opus_synthesis(playbook, definition, course_id, definition.get("name", "")) \
        or _deterministic_synthesis(playbook, definition, course_id)

    # merge the narrative onto each 2a variant, in copilot-loadable shape
    variants = []
    for v in playbook["variants"]:
        s = syn["variants"].get(v["side"], {})
        variants.append({
            "id": v["side"], "name": v["label"],
            "summary": s.get("summary", ""), "rationale": s.get("rationale", ""),
            "tradeoffs": s.get("tradeoffs", ""), "what_flips_it": s.get("what_flips_it", ""),
            "supported_by": v.get("supported_by"), "share": v.get("share"),
            "total_hours": v.get("total_hours"), "hours_range": v.get("hours_range"),
            "first_heading": v.get("first_heading"), "route_confidence": v.get("route_confidence"),
            "sail_plan": (v.get("route") or {}).get("sail_plan"),
            "route": v.get("route"),
            "degraded": bool(v.get("degraded")), "warnings": list(v.get("warnings") or []),
            "safety": v.get("safety"),
            "data": v.get("data"),         # #308: the current and wave sources, or "none: why"
        })

    # ---- Playbook v2: the play library from the scenario fan (docs/PLAYBOOK_V2.md) --------------
    venue_stats = _venue_stats()
    plays, v2meta, play_note = _build_plays(playbook, definition, course_id,
                                            venue_stats=venue_stats, jib_crossovers=jib_crossovers,
                                            sail_config=sail_config, chart=chart,
                                            boat_polar=boat_polar)
    corridor = (v2meta.get("corridor") or {}) if v2meta else {}
    headline = syn.get("headline", "")
    if corridor.get("note"):
        headline = (headline + " — " if headline else "") + corridor["note"].capitalize() + "."

    bundle = {
        "schema": SCHEMA_V2 if plays or v2meta else SCHEMA,
        "race_id": definition.get("race_id"),
        "race_name": definition.get("name"),
        "course_id": playbook.get("course_id") or course_id,
        "course_hash": routed_on,      # the course + zones this was routed on; Deploy checks it (#150)
        "start_epoch": playbook.get("start_epoch"),
        "generated_at": round(time.time()),
        "headline": headline,
        "nominal": {
            "favored_side": (playbook.get("consensus") or {}).get("favored_side"),
            "total_hours": (playbook.get("consensus") or {}).get("total_hours"),
            "robustness": (v2meta or {}).get("robustness") or [],
        },
        "plays": plays,
        "corridor": corridor or None,
        "pos_profile": (v2meta or {}).get("pos_profile"),
        "venue_stats": venue_stats,
        # up-course leading-indicator stations — live-probed, with the blend's promised wind
        "buoys": _buoy_stations(definition, course_id, promises=playbook.get("buoy_promises")),
        "recommended": syn.get("recommended"),
        "agreement": playbook.get("agreement"),
        "decision_spread_min": playbook.get("decision_spread_min"),
        "first_beat_rhumb_deg": first_beat_rhumb(definition, course_id),
        "consensus": playbook.get("consensus"),
        # the routes' own warnings (forecast ended, shoreline, …): the Lab shows them before Deploy
        "degraded": bool(playbook.get("degraded")),
        "warnings": list(playbook.get("warnings") or []),
        # #308: the current and wave sources every route above used, or "none: why", in words
        "data": _with_station_notes(playbook.get("data"), definition, course_id),
        "boat_model": boat_model,      # polars/sail crossovers + draft frozen into the homework
        # the sail chart every route above followed (#501): the race's lock, else the boat's
        # current chart frozen with this playbook; Deploy carries it aboard
        "sail_chart": _frozen_sail_chart(),
        # the speed-model inputs every route above was built with, so the debrief's best route can
        # be sailed by the same boat (#244) even after the boat's settings change
        "routing": {"helm_factor": helm_factor, "polar_adjustments": polar_adjustments or [],
                    "wave_coeffs": wave_coeffs, "jib_crossovers": jib_crossovers or [],
                    "sail_config": sail_config, "use_waves": bool(use_waves),
                    "polar": BPm.summary(boat_polar),
                    # the maneuver costs in effect for these routes (the boat's, else the
                    # router's): the debrief's best route pays the same (#305, #483)
                    **_maneuver_costs(), "route_limits": _route_limits(definition)},
        # the chart and no-go depth every route above was built on (#149); Deploy sends this chart
        "chart": {"source": chart["source"], "safety_depth_m": chart["safety_depth"]},
        # the common forecast the plan was built on → the onboard forecast-drift branch trigger
        "forecast_fingerprint": _fingerprint(variants, syn.get("recommended")),
        # compact race obstacles (island disks + zones) → the onboard re-optimizer avoids land
        "obstacles": race_def.course_obstacles(definition, playbook.get("course_id") or course_id),
        "variants": variants,
        "decision_tree": syn.get("decision_tree", []),
        "provenance": {
            "models": [m["model"] for m in playbook.get("windfield", {}).get("models", [])],
            "n_scenarios": playbook.get("n_scenarios"),
            "n_variants": playbook.get("n_variants"),
            "synth_model": syn.get("synth_model"),
            "play_synthesis_note": play_note,     # non-None = narratives fell back to seeds
            "scenarios": playbook.get("scenarios"),
        },
        "windfield": playbook.get("windfield"),
        "skipped_marks": playbook.get("skipped_marks", []),
        "signature": None,            # unsigned draft until frozen
    }
    # #242: one verdict over every route above, and the reviewed chart overrides they were routed
    # with (who, when, why), signed with the rest. Freeze, Deploy and GPX refuse unless it's ok.
    from . import routesafety
    bundle["safety"] = routesafety.bundle_verdict(
        bundle, [dict(o, mark=n) for n, o in
                 _obs_mod.chart_overrides(definition, playbook.get("course_id") or course_id).items()])
    return bundle

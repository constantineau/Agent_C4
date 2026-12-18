"""The copilot orchestration — bounded tool-calling + guardrails + deterministic fallback.

Flow of a brief:
  1. `gather()` deterministically pulls the core engine facts (the engine does the math).
  2. If the LLM is enabled and reachable, `llm_brief()` runs a BOUNDED tool-calling loop: the
     model is seeded with those facts, may call the read-only engine tools for more, and must
     conclude with a DecisionBrief JSON. Its output is then **validated** — every factor/rec
     must be grounded in a fact it actually fetched (or a playbook variant), or it's dropped.
  3. If the LLM is off, unreachable, errors, or its output fails validation, we return the
     **deterministic** brief built from the same facts. So a brief is always produced, always
     grounded, and never depends on the model behaving.

The model interprets and prioritizes; it can never exceed or fabricate beyond the engine facts.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import adherence as adherence_mod
from . import boatname
from . import brief as brief_mod
from . import config, ground, narrate as narrate_mod, playbook as playbook_mod, tools
from .engine_client import EngineClient
from .llm import LLMClient, LLMUnavailable

# The facts pulled up front for every brief. (Forecast/route are left for on-demand tool calls
# — they hit the network / are CPU-heavy, so we don't pay for them unless the model asks.)
_DEFAULT_GATHER = ["get_conditions", "get_navigator", "get_tactics", "get_sail_advice", "get_fatigue"]


def gather(engine: EngineClient, route=None, hoisted=None) -> dict:
    """Pull the core engine facts, keyed by tool name (so grounding maps cleanly). The reads go out
    in parallel: one after another, a slow or dead engine cost up to 14 × ENGINE_TIMEOUT before the
    collision watch was even looked at."""
    reads = {
        "get_conditions": lambda: engine.conditions(),
        "get_navigator": lambda: engine.navigator(route),
        "get_tactics": lambda: engine.tactics(route),
        "get_sail_advice": lambda: engine.sail(hoisted=hoisted),
        "get_fatigue": lambda: engine.fatigue(),
        "get_watch": lambda: engine.watch(),            # watch system: who's on + countdown (change callouts)
        "get_checklist": lambda: engine.checklist(route),   # SI/NOR requirement reminders (checklist callouts)
        "get_ais": lambda: engine.ais(),                # collision watch (safety — always legal, shown top-priority)
        "get_fleet": lambda: engine.fleet(),            # handicap-rival watch (corrected-time tactical callout)
        "get_deviation": lambda: engine.deviation(route),   # Lab-3 trigger (a): off the playbook line?
        "get_drift": lambda: engine.drift(route),           # Lab-3 trigger (b): forecast moved since freeze?
        "get_strategy": lambda: engine.strategy(route),     # in-race synthesis: the higher-order cross-signal read
        "get_plays": lambda: engine.plays(route),           # Phase D: armed plays from the frozen v2 bundle
        "get_buoys": lambda: engine.buoys(route),           # up-course leading indicator (live NDBC obs)
    }
    snap = {"_route": route, "_hoisted": hoisted}
    with ThreadPoolExecutor(max_workers=len(reads)) as pool:
        futs = {name: pool.submit(fn) for name, fn in reads.items()}
        for name, fut in futs.items():
            snap[name] = fut.result()
    return snap


def _facts(snapshot: dict) -> dict:
    """The gathered facts the seed message shows, {tool name: fact dict}."""
    out = {}
    for name in _DEFAULT_GATHER:
        d = snapshot.get(name)
        if not isinstance(d, dict) or not d.get("available", True) or d.get("available") is False:
            continue
        out[name] = {k: v for k, v in d.items() if k not in ("available",) and v is not None}
    return out


def _facts_digest(snapshot: dict) -> str:
    """A compact, grounding-tagged fact list for the LLM seed message. Each line is prefixed
    with the tool name to cite in `grounded_in`."""
    lines = [f"[{name}] {_compact(fact)}" for name, fact in _shown_facts(snapshot).items()]
    return "\n".join(lines) if lines else "(no live facts available)"


_FACT_CHARS = 600           # per gathered fact in the seed, so the 7B's context isn't blown out
_TOOL_CHARS = 2000          # per tool result


def _compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"))


def _trim(obj, limit: int, dump=_compact):
    """`obj` cut down so dump(obj) fits in `limit` chars: leading fields/items kept, the first one
    that overflows trimmed in turn, the rest dropped. The model is shown dump(_trim(obj)) and
    grounding checks the same trimmed data, so a number cut off the prompt can't ground a claim."""
    if len(dump(obj)) <= limit:
        return obj
    if isinstance(obj, str):
        lo, hi = 0, len(obj)            # longest prefix that still fits once escaped
        while lo < hi:
            mid = (lo + hi + 1) // 2
            lo, hi = (mid, hi) if len(dump(obj[:mid])) <= limit else (lo, mid - 1)
        return obj[:lo]
    if isinstance(obj, (dict, list)):
        is_dict = isinstance(obj, dict)
        out = {} if is_dict else []
        for k, v in (obj.items() if is_dict else enumerate(obj)):
            probe = {**out, k: ""} if is_dict else out + [""]
            if len(dump(probe)) > limit:
                break
            room = limit - len(dump(probe)) + len(dump(""))
            part = _trim(v, room, dump)
            if len(dump(part)) > room:
                break
            if is_dict:
                out[k] = part
            else:
                out.append(part)
            if part is not v:
                break                   # this one was cut: nothing after it was shown
        return out
    return None                         # a bare number that doesn't fit is not shown


def _shown_facts(snapshot: dict) -> dict:
    """The gathered facts exactly as the seed message shows them (trimmed)."""
    return {name: _trim(fact, _FACT_CHARS) for name, fact in _facts(snapshot).items()}


def _system_prompt(pb: playbook_mod.Playbook) -> str:
    return (
        f"You are {boatname.possessive(pb)} Boat Agent, the ONBOARD sailing aide — bounded decision support "
        "during a race.\n"
        "HARD RULES (these are not optional):\n"
        "1. You NEVER do arithmetic or estimate numbers yourself. If you need a number, call a "
        "tool to get it from the engine. The engine is the only source of numbers.\n"
        "2. You do NOT originate strategy or tactics. Your job is to INTERPRET: explain the engine's "
        "facts, match the live situation against the pre-authored playbook, and point to the variant "
        "or play whose conditions look met. Every claim must be GROUNDED — traceable to (a) an engine "
        "fact you fetched, (b) a pre-authored playbook variant, or (c) common public data the engine "
        "returned. Never invent a tactical call the playbook or the engine didn't offer.\n"
        "3. You are advisory, never the sole authority. Frame recommendations as options with "
        "confidence, not commands.\n"
        "4. Only the provided tools exist. Do not claim to have done anything else.\n"
        "5. " + _WIND_VOCAB + "\n"
        + pb.digest() + "\n\n"
        "When you have enough facts, STOP calling tools and reply with ONLY a JSON object, no "
        "prose, with exactly this shape:\n"
        '{"situation": "<one or two factual sentences>",\n'
        ' "factors": [{"factor":"<short>","detail":"<from the facts>",'
        '"grounded_in":["<tool name(s) you used>"],"confidence":"high|med|low"}],\n'
        ' "recommendations": [{"action":"<what to consider>","rationale":"<why, from facts>",'
        '"grounded_in":["<tool name(s)>"],"urgency":"now|soon|monitor","confidence":"high|med|low"}],\n'
        ' "caveats": ["<uncertainty/staleness/forecast notes>"],\n'
        ' "confidence": "high|med|low"}\n'
        "Every factor and recommendation MUST cite real tool names in grounded_in (e.g. "
        "get_conditions, get_navigator, get_tactics, get_sail_advice, get_fatigue, get_forecast, "
        "get_route). Items citing nothing will be discarded."
    )


def _extract_json(text: str) -> dict | None:
    if not text:
        return None
    text = text.strip()
    # Strip code fences if the model wrapped the JSON.
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Grab the largest balanced {...} span.
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None
    return None


def _norm_tool_call(tc: dict) -> tuple[str, dict, str]:
    fn = tc.get("function", {}) or {}
    name = fn.get("name", "")
    raw_args = fn.get("arguments", {})
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError:
            args = {}
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        args = {}
    return name, args, tc.get("id", "")


def llm_brief(engine: EngineClient, llm: LLMClient, snapshot: dict, question: str,
              pb: playbook_mod.Playbook):
    """Run the bounded tool loop and return a VALIDATED brief, or raise to trigger fallback."""
    used_sources = set(s for s in _DEFAULT_GATHER
                       if isinstance(snapshot.get(s), dict) and snapshot[s].get("available", True) is not False)
    messages = [
        {"role": "system", "content": _system_prompt(pb)},
        {"role": "user", "content":
            (question or "Give me a current decision-support read for the crew.") + "\n\n"
            "FACTS ALREADY GATHERED (cite these tool names in grounded_in; call more tools only "
            "if you need them):\n" + _facts_digest(snapshot) + "\n\n"
            "Cite ONLY these tool names in grounded_in: " + ", ".join(sorted(used_sources)) +
            " — plus any other tool you actually call. Do not cite a tool whose facts you do not "
            "have; build the brief from the facts above."},
    ]

    final_text = None
    results = []                # tool results as data: grounding needs the field names (#210)
    for _round in range(config.MAX_TOOL_ROUNDS):
        msg = llm.chat(messages, tools=tools.TOOL_SPECS, tool_choice="auto")
        messages.append(msg)
        tcs = msg.get("tool_calls") or []
        if not tcs:
            final_text = msg.get("content") or ""
            break
        for tc in tcs:
            name, args, call_id = _norm_tool_call(tc)
            result, tool_name = tools.dispatch(engine, name, args, pinned={
                "route": snapshot.get("_route"), "hoisted": snapshot.get("_hoisted")})
            if isinstance(result, dict) and result.get("available", True) is not False:
                used_sources.add(tool_name)
            shown_result = _trim(result, _TOOL_CHARS, json.dumps)
            results.append(shown_result)
            messages.append({"role": "tool", "tool_call_id": call_id,
                             "content": json.dumps(shown_result)})
    else:
        # Hit the round cap still wanting tools — force a JSON conclusion with no tools.
        msg = llm.chat(messages + [{"role": "user",
                       "content": "Stop gathering. Reply now with ONLY the JSON brief."}],
                       json_object=True)
        final_text = msg.get("content") or ""

    parsed = _extract_json(final_text or "")
    if not parsed:
        raise LLMUnavailable("LLM did not return parseable JSON")

    # Every number in the brief must come from the engine: the gathered facts, the playbook and
    # the tool results. NOT the system prompt (its worked examples carry degrees like 250/265) and
    # NOT the crew's question (a number they typed is not a measurement). The facts go in as data,
    # not their JSON dump, so each value keeps its field's unit (twd 180 is not 180 kts).
    shown = [_shown_facts(snapshot), pb.digest()] + results
    cleaned = brief_mod.validate(parsed, used_sources, pb.variant_ids(), pb.play_ids(), facts=shown)
    cleaned["engine_only"] = False
    # The LLM is not trusted to author factual caveats — replace its free text with the
    # engine's grounded caveats, keeping only the validator's own "dropped item" note.
    dropped = [c for c in cleaned["caveats"] if "ungrounded item" in c]
    cleaned["caveats"] = brief_mod.structural_caveats(snapshot, used_sources, pb) + dropped
    # If validation gutted everything, the LLM gave us nothing usable → fall back.
    if not cleaned["factors"] and not cleaned["recommendations"]:
        raise LLMUnavailable("LLM brief had no grounded content after validation")
    whale = _whale_touch(llm, cleaned)
    if whale:
        cleaned["situation"] = ((cleaned.get("situation") or "").rstrip() + " " + whale).strip()
    return cleaned


_WHALE_PERSONA = (
    "You are the Boat Agent, a sailing aide who is strangely, delightedly fascinated by whales, and who "
    "dearly loves the small plush whale that rides at the nav station as part of the crew. "
    "Reply with EXACTLY ONE short, warm sentence (under 20 words): a whale metaphor for the "
    "given conditions, or a fond aside about the plush whale. No numbers, no advice, no "
    "instructions to the crew, no quotation marks."
)


def _whale_touch(llm: LLMClient, cleaned: dict) -> str | None:
    """Persona decoration (voice only, never substance): one whale-flavored sentence appended
    to the situation by CODE, from a separate tiny LLM call. The tuned matcher model ignores
    style asides inside the brief prompt, so the persona gets its own call. Structurally
    harmless: skipped whenever anything is urgency 'now', skipped on any LLM trouble, and it
    never touches factors/recommendations/caveats."""
    if any(r.get("urgency") == "now" for r in cleaned.get("recommendations") or []):
        return None
    try:
        msg = llm.chat([
            {"role": "system", "content": _WHALE_PERSONA},
            {"role": "user", "content": "Conditions right now: "
             + ((cleaned.get("situation") or "quiet, nothing urgent")[:300])},
        ])
        line = " ".join((msg.get("content") or "").strip().strip('"').split())
        if not line or len(line) > 220 or ground.numbers(line):
            return None                  # voice only: a number in the aside would read as a fact
        return "🐋 " + line
    except Exception:
        return None


def make_brief(question: str = "", route=None, hoisted=None, use_llm: bool | None = None) -> dict:
    """Top-level entry: produce a DecisionBrief for the current situation (+ optional crew
    question). Always returns a brief; falls back to the deterministic one on any LLM trouble."""
    route = route or config.DEFAULT_ROUTE
    engine = EngineClient()
    pb = playbook_mod.load()
    snapshot = gather(engine, route, hoisted)

    want_llm = config.USE_LLM if use_llm is None else use_llm
    meta = {"route": route, "engine": engine.base_url, "llm_used": False,
            "playbook_loaded": pb.loaded, "model": config.LLM_MODEL if want_llm else None}

    if want_llm:
        try:
            llm = LLMClient()
            out = llm_brief(engine, llm, snapshot, question, pb)
            meta["llm_used"] = True
            out["_meta"] = meta
            return out
        except LLMUnavailable as e:
            meta["llm_error"] = str(e)

    out = brief_mod.deterministic_brief(snapshot, pb)
    # Re-run grounding validation so the deterministic path obeys the same guardrail.
    used = set(s for s in snapshot if s in tools.TOOL_NAMES
               and isinstance(snapshot[s], dict) and snapshot[s].get("available", True) is not False)
    validated = brief_mod.validate(out, used, pb.variant_ids(), pb.play_ids())
    validated["engine_only"] = True
    validated["_meta"] = meta
    return validated


def step_narration(route=None, hoisted=None) -> dict:
    """Gather + run the deterministic callout engine — NO LLM. The result is publishable as-is:
    `spoken` is the callouts' own grounded text. The auto-coach publishes this the moment it's
    computed (a collision warning must never wait on a model) and phrases separately."""
    route = route or config.DEFAULT_ROUTE
    engine = EngineClient()
    pb = playbook_mod.load()
    snapshot = gather(engine, route, hoisted)

    # `engine` is threaded in for the targeted exit-leg sail lookup the rounding callout makes.
    stepped = narrate_mod.step(route, snapshot, pb, engine)
    spoken, mode = narrate_mod.narrate(stepped["new"], None)
    return {
        "active": stepped["active"],
        "new": stepped["new"],
        "spoken": spoken,
        "narration_mode": mode,
        "_meta": {"route": route, "engine": engine.base_url, "playbook_loaded": pb.loaded,
                  "model": None, "llm_used": False,
                  # every read failed on transport → the engine is gone (the blind callout says so)
                  "engine_lost": all(isinstance(snapshot.get(k), dict) and bool(snapshot[k].get("error"))
                                     for k in ("get_ais", "get_conditions"))},
    }


def phrase_narration(res: dict, use_llm: bool | None = None) -> dict:
    """LLM-phrase a `step_narration` result's NEW callouts in place (safety callouts never reach the
    model — `narrate.narrate` keeps them word for word). Returns `res`."""
    want_llm = config.USE_LLM if use_llm is None else use_llm
    if not want_llm or not res.get("new"):
        return res
    spoken, mode = narrate_mod.narrate(res["new"], LLMClient())
    res["spoken"], res["narration_mode"] = spoken, mode
    res["_meta"]["model"] = config.LLM_MODEL
    res["_meta"]["llm_used"] = mode == "llm"
    return res


def make_narration(route=None, hoisted=None, use_llm: bool | None = None) -> dict:
    """Proactive crew callouts for the current situation + a coach line for what's newly worth
    showing. This is the PUSH counterpart to make_brief's PULL: a deterministic engine watches the
    facts + the frozen playbook and surfaces the few things worth SHOWING right now (a rounding
    coming up, a playbook branch firing, a sail change-down, a helm rotation, stale instruments).

    Stateful per route (`narrate.step` holds raise-slow/clear-fast dedup): repeated polls only
    'surface' callouts that just crossed their confirmation threshold (show-once), exactly like the
    cloud alerting loop — so the iPad can poll this every ~15 s. `active` is the full confirmed set
    for the banner; `spoken` is the LLM-phrased top of the NEW callouts, with the deterministic
    callout text as the always-available fallback. (The on-demand path: step + phrase in one call.
    The auto-coach splits them so nothing waits on the model.)"""
    return phrase_narration(step_narration(route, hoisted), use_llm)


def make_adherence(route=None) -> dict:
    """Deterministic playbook-adherence read for the PLAYBOOK-ADHERENCE dashboard tile: are we on
    the frozen gameplan, and has a branch trigger fired? No LLM — the engine does the math (persistent
    vs oscillating, favored side), `adherence.evaluate` maps it onto the pre-authored variants. Always
    returns a tile payload (na when no playbook is aboard). Pulls only the engine's tactical read (the
    one fact the tile needs), so it's cheap enough for the dashboard to poll on a short cadence."""
    route = route or config.DEFAULT_ROUTE
    engine = EngineClient()
    pb = playbook_mod.load()
    snapshot = {"get_tactics": engine.tactics(route)}
    out = adherence_mod.evaluate(pb, snapshot)
    out["_meta"] = {"route": route, "engine": engine.base_url, "playbook_loaded": pb.loaded}
    return out


_STRATEGY_SCHEMA = {
    "type": "object",
    "properties": {
        "assessment": {"type": "string"},
        "recommendation": {
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "vs_playbook": {"type": "string", "enum": ["on-plan", "departs", "no-plan"]},
                "rationale": {"type": "string"},
                "grounded_in": {"type": "array", "items": {"type": "string"}},
                "urgency": {"type": "string", "enum": ["now", "soon", "monitor"]},
                "confidence": {"type": "string", "enum": ["high", "med", "low"]},
            },
            "required": ["action", "rationale", "grounded_in", "urgency", "confidence"],
        },
        "play_matches": {                 # Phase-D Tier-2: ranked pattern matches vs the play library
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "play_id": {"type": "string"},
                    "match": {"type": "string", "enum": ["strong", "partial"]},
                    "why": {"type": "string"},
                },
                "required": ["play_id", "match", "why"],
            },
        },
    },
    "required": ["assessment", "recommendation"],
}


# How to talk about wind — applied to every crew-facing line the copilot writes.
_WIND_VOCAB = (
    "WIND LANGUAGE: never say 'veer' or 'back'. Say the wind shifted RIGHT or LEFT. Whenever you "
    "mention a change in wind direction, ALWAYS state the baseline and the new value in degrees "
    "(e.g. 'shifted right, from 250° to 265°' or 'the forecast was 310°, now 315°') — never a bare "
    "delta or a bare current value. Lead with the boat-frame effect when the tack is known (LIFTED / "
    "HEADED on port/starboard). The favoured side is point-of-sail aware: a right shift favours the "
    "RIGHT of a beat but the LEFT of a run. Reuse the engine's numbers; don't invent them.\n"
    "PLAIN LANGUAGE: keep every crew-facing line to one short, plain sentence (about 12 words). "
    "Lead with what to do or what it is. Keep the numbers. No jargon, no tool, file or data-source "
    "names, and no explanation of how a number was worked out.\n"
)


def _play_library_lines(pb: playbook_mod.Playbook, status_map=None, cap=12):
    """The frozen play library as matchable one-liners: id [live status]: condition narrative.
    Non-quiet (armed/arming) plays first — the Tier-2 matcher reads these against the live picture
    for the compound/fuzzy matches the hard predicates can't express."""
    status_map = status_map or {}
    plays = (pb.data or {}).get("plays") or []
    rows = []
    for p in plays:
        pid = str(p.get("id") or "")
        narr = ((p.get("conditions") or {}).get("narrative") or p.get("summary") or "").strip()
        if not pid or not narr:
            continue
        rows.append((status_map.get(pid, "quiet"), pid, narr[:220]))
    rows.sort(key=lambda r: {"armed": 0, "arming": 1}.get(r[0], 2))
    return [f"- play {pid} [{st}]: {narr}" for st, pid, narr in rows[:cap]]


def _filter_play_matches(parsed, pb: playbook_mod.Playbook, status_map=None, cap=4):
    """Validate the LLM's ranked matches: unknown play ids are DROPPED (never invented), the live
    matcher status rides along, capped. Returns [] when nothing survives."""
    status_map = status_map or {}
    known = set(pb.play_ids())
    out = []
    matches = parsed.get("play_matches") if isinstance(parsed, dict) else None
    for m in (matches if isinstance(matches, list) else []):
        if not isinstance(m, dict):
            continue
        pid = m.get("play_id")
        if not isinstance(pid, str) or pid not in known or not isinstance(m.get("why") or "", str):
            continue                     # a malformed match is dropped, never a crash
        # Id + grade only. The model's `why` is free text the crew would read as advice ("tack
        # now"), so it never leaves here; the play's own pre-authored text is what the iPad shows.
        out.append({"play_id": pid, "match": "strong" if m.get("match") == "strong" else "partial",
                    "status": status_map.get(pid, "quiet"),
                    "grounded_in": [f"play:{pid}"]})
        if len(out) >= cap:
            break
    return out


def _strategy_prompt(pb: playbook_mod.Playbook, status_map=None) -> str:
    lib = _play_library_lines(pb, status_map)
    lib_txt = ("\nPLAY LIBRARY (frozen pre-race homework — each line is a play's DETECTION "
               "narrative; [armed]/[arming] = the deterministic matcher already sees its hard "
               "predicates holding):\n" + "\n".join(lib) + "\n") if lib else ""
    return (
        _WIND_VOCAB + "\n"
        f"You are {boatname.possessive(pb)} ONBOARD strategy NARRATOR and playbook "
        "CONDITION-MATCHER. The engine has "
        "ALREADY computed the strategic picture below — the numbers, the per-signal reads, the "
        "concordance AND the recommendation are FIXED FACTS; reuse them, do not change them or invent "
        "new numbers. You do NOT originate strategy or tactics.\n"
        "Your job: (1) write a 1-2 sentence ASSESSMENT that ties the signals together in plain "
        "tactician's language — say whether they AGREE (a moment to consolidate) or FIGHT each other "
        "(hold and watch — one read is about to be wrong). (2) Restate the engine's recommendation in "
        "crew language, enriching its rationale by matching the live facts against the playbook's own "
        "frozen conditions (a variant's `flips when` trigger that now looks met is exactly what to "
        "point at). (3) PLAY MATCHING: compare the live picture against each play's condition "
        "narrative below and return `play_matches` — the plays whose DESCRIBED situation matches "
        "what is actually happening, strongest first (compound reads count: pace off AND the drift "
        "says the promised breeze isn't coming = the pace play, not a trim problem). Use ONLY play "
        "ids from the library; an [armed] play you agree with ranks first; each why must reuse the "
        "engine's facts. Do NOT change the action, the target variant, or vs_playbook. In "
        "grounded_in cite ONLY the signal tools that actually support it (get_strategy, "
        "get_selector, get_tactics, get_drift, get_plangap, get_trend, get_deviation, get_fleet, "
        "get_buoys). Advisory, not a command."
        "\n\n" + pb.digest() + lib_txt
    )


def strategy_seed(digest: dict) -> str:
    """The user turn of the strategy pass: the engine digest's four fixed facts. The matcher-LoRA
    corpus generators (eval/scengen.py) call THIS function on a digest rendered by the engine's own
    shared/strategy_render.py, so training, eval and serving send byte-identical shapes (#54)."""
    return ("STRATEGIC PICTURE (engine-computed facts — reuse these, invent nothing):\n"
            + json.dumps({"assessment": digest.get("assessment"),
                          "picture": digest.get("picture"),
                          "concordance": digest.get("concordance"),
                          "recommendation": digest.get("recommendation")}, separators=(",", ":")))


def strategy_status_map(digest: dict) -> dict:
    """{play_id: armed|arming} from the deterministic matcher's block on the digest. Plays not
    listed render as [quiet] in the prompt."""
    return {d.get("id"): d.get("status")
            for d in ((digest.get("plays") or {}).get("detail") or [])}


def strategy_messages(pb: playbook_mod.Playbook, digest: dict, status_map=None) -> list:
    """The exact chat the strategy pass sends: system = role + playbook + play library, user = seed.
    Shared by strategy_brief, the eval runner and the SFT generator."""
    sm = strategy_status_map(digest) if status_map is None else status_map
    return [{"role": "system", "content": _strategy_prompt(pb, sm)},
            {"role": "user", "content": strategy_seed(digest)}]


def strategy_brief(route=None, hoisted=None, use_llm: bool | None = None) -> dict:
    """In-race STRATEGY SYNTHESIS (Tier-2): the engine's deterministic cross-signal digest, plus the
    onboard LLM's condition-match of the live picture against the playbook's play library. It does
    NOT originate strategy (descope locked 2026-07-06 — docs/PLAYBOOK_V2.md §7): the assessment,
    action, target variant, vs_playbook and rationale are all the engine's, verbatim. The LLM adds
    only `play_matches` (real play ids + strong/partial). The prompt and schema still ask for an
    assessment and rationale because the tuned matcher was trained on that shape; those fields are
    read and discarded. Any LLM trouble → the deterministic digest stands.

    The LLM pass runs ONLY when the caller explicitly asks (`use_llm=True`). The default — the
    iPad's ~15 s poll — is the fresh engine digest: one LLM pass takes ~45 s, and polling it kept
    Ollama busy with answers nobody waited for, queueing the coach line and briefs behind it."""
    route = route or config.DEFAULT_ROUTE
    engine = EngineClient()
    pb = playbook_mod.load()
    digest = engine.strategy(route)
    meta = {"route": route, "engine": engine.base_url, "llm_used": False,
            "playbook_loaded": pb.loaded, "model": None}

    if not digest.get("available") or not use_llm:      # default (None) = the engine digest, no LLM
        digest["_meta"] = meta
        return digest

    try:
        llm = LLMClient()
        status_map = strategy_status_map(digest)
        msg = llm.chat(strategy_messages(pb, digest, status_map), schema=_STRATEGY_SCHEMA)
        parsed = _extract_json(msg.get("content") or "")
        if not parsed:
            raise LLMUnavailable("strategy: no parseable JSON")

        # The engine's assessment and recommendation (action, target, vs_playbook AND rationale)
        # stand verbatim: rationale is pre-authored (glass box) and the LLM never originates strategy
        # (descope 2026-07-06, docs/PLAYBOOK_V2.md §7). Citing a tool name proves nothing about what
        # the text says, so the model's assessment/rationale are not used. The LLM pass contributes
        # only the play matches: real play ids + a strong/partial grade (#53).
        out = dict(digest)
        matches = _filter_play_matches(parsed, pb, status_map)
        if matches:
            out["play_matches"] = matches
        out["mode"] = "llm"
        meta["llm_used"] = True
        meta["model"] = config.LLM_MODEL
        out["_meta"] = meta
        return out
    except LLMUnavailable as e:
        meta["llm_error"] = str(e)
        digest["_meta"] = meta
        return digest


def reset_narration(route=None) -> dict:
    """Clear the per-route show-once dedup state (a race / course change → re-surface from scratch)."""
    narrate_mod.reset(route)
    return {"reset": route or "all"}

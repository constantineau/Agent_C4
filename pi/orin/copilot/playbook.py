"""The frozen playbook — pre-race homework loaded onboard and never re-derived mid-race.

Lab-2 (the branching playbook bundle) is what *produces* this artifact: N pre-optimized
routing variants + a branching decision tree + per-variant rationale/tradeoffs, signed and
frozen at the gun. In-race the copilot MATCHES the live situation against these pre-authored
variants and points to the one whose conditions look met — it does not originate strategy of its
own (descope locked 2026-07-06, docs/PLAYBOOK_V2.md §7) — and it must ground every claim in the
playbook, the engine, or common public data, never fabricating the facts it reasons from.

Lab-2b (`vps/lab/app/synthesis.py`) now EMITS that bundle — the `c4.playbook/v1` schema, signed
(sha256 over its canonical content). This module loads it if `PLAYBOOK_PATH` points at one, exposes
a compact text digest for the LLM system prompt, and otherwise reports "no playbook loaded" so the
copilot honestly restricts itself to interpreting live engine facts. `verify_signature()` recomputes
the SAME canonical bytes the Lab signed (bundle minus `signature`, sorted-key/no-space JSON), so a
bundle that arrives byte-for-byte verifies — surfaced (non-fatal) as `signed`/`signature_ok` so the
crew sees a tampered or unsigned playbook. A bundle reaches `PLAYBOOK_PATH` only through the Pi
engine's `/playbook/load` (stage + commit, app.py), and `load()` uses it only if the Pi approved its
hash; a file dropped in by hand is never used.
"""
import hashlib
import json
import os

from . import config


def _canonical_bytes(data: dict) -> bytes:
    """MUST match the Lab signer (`vps/lab/app/synthesis.canonical_bytes`): the bundle minus its
    `signature` field, JSON with sorted keys and no spaces. A bundle that arrives byte-for-byte from
    the Lab re-serializes identically here, so a valid signature verifies."""
    content = {k: v for k, v in data.items() if k != "signature"}
    return json.dumps(content, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def verify_signature(data: dict) -> bool:
    """True iff the bundle carries a sha256 signature matching its canonical content. Frozen-at-the-
    gun integrity — a tampered or truncated playbook fails this."""
    sig = (data or {}).get("signature") or {}
    if sig.get("alg") != "sha256" or not sig.get("value"):
        return False
    return hashlib.sha256(_canonical_bytes(data)).hexdigest() == sig["value"]


def _jib_band_text(j) -> str:
    """'J2 14–20 kn' from a {sail, tws_min?, tws_max?} band."""
    sail = j.get("sail", "?")
    lo, hi = j.get("tws_min"), j.get("tws_max")
    if lo is None and hi is not None:
        return f"{sail} <{hi}"
    if lo is not None and hi is None:
        return f"{sail} {lo}+"
    if lo is not None and hi is not None:
        return f"{sail} {lo}–{hi}"
    return sail


CHART_MAX_CHARS = 700        # the chart's line in the system prompt (the GPU's context is 6144)
_CHART_MEMO = {}


def _sail_chart_mod():
    try:
        from shared import sail_chart
    except ImportError:              # systemd runs `python -m copilot.serve` from pi/orin
        import sys
        sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
        from shared import sail_chart
    return sail_chart


def _rng(lo, hi):
    """'12–20' (whole kn / degrees: the line stays short, the engine has the exact shapes)."""
    return f"{round(lo):d}–{round(hi):d}"


def chart_text(chart, max_chars=CHART_MAX_CHARS) -> str | None:
    """The playbook's frozen sail chart (#501, #544) in one compact line for the prompt, or None
    when there is none (a bundle from before the chart, or a broken one):

        Sail chart (Locked for Race 1 (v5)), TWS kn / TWA°: J1 0–14/30–100; J2 12–20/30–100.
        Overlaps (the fastest on its own polar wins): J1+J2.

    Each sail's range is its shape's bounding box, in whole numbers. Cut at `max_chars` (the
    GPU's context)."""
    if not isinstance(chart, dict) or not chart.get("sails"):
        return None
    SC = _sail_chart_mod()
    if SC.errors(chart):
        return None
    key = json.dumps(chart, sort_keys=True, separators=(",", ":"))
    if key in _CHART_MEMO:
        return _CHART_MEMO[key]
    parts = []
    for sl in chart["sails"]:
        r = SC.ranges(sl)
        parts.append(f"{sl['name']} {_rng(r['tws_min'], r['tws_max'])}/"
                     f"{_rng(r['twa_min'], r['twa_max'])}")
    pairs = []
    names = [sl["name"] for sl in chart["sails"]]
    for i, n in enumerate(names):
        for o in SC.overlaps(chart, n, twa_step=5.0, tws_step=1.0):
            if names.index(o) > i:
                pairs.append(f"{n}+{o}")
    text = (f"Sail chart ({SC.chart_label(chart)}), TWS kn / TWA°: " + "; ".join(parts) + ".")
    if pairs:
        text += " Overlaps (the fastest on its own polar wins): " + "; ".join(pairs) + "."
    if len(text) > max_chars:
        text = text[:max_chars - 1].rstrip() + "…"
    if len(_CHART_MEMO) > 8:
        _CHART_MEMO.clear()
    _CHART_MEMO[key] = text
    return text


class Playbook:
    """A loaded (or empty) playbook bundle. `loaded` is False when no homework is aboard."""

    def __init__(self, data: dict | None):
        self.data = data or {}
        self.loaded = bool(data)
        self.note = None                 # set when a file is aboard but not confirmed
        # Signature is informational, not a gate: a valid bundle with no signature (a draft) still
        # loads, but `signature_ok` is surfaced in /health so the crew sees an unsigned/tampered one.
        self.signed = bool((self.data.get("signature") or {}).get("value"))
        self.signature_ok = verify_signature(self.data) if self.signed else None

    @property
    def race_id(self) -> str | None:
        return self.data.get("race_id")

    @property
    def variants(self) -> list[dict]:
        return self.data.get("variants", []) or []

    @property
    def boat_model(self) -> dict:
        """The reviewed boat sail/draft model the Lab froze in (polars source + per-TWS sail
        crossovers + draft) — the per-leg sail plans rest on this."""
        return self.data.get("boat_model", {}) or {}

    def sail_chart_text(self) -> str | None:
        """The frozen sail chart the playbook routed on, in one compact line, or None (a bundle
        from before #501 carries none: the old crossover text stays)."""
        try:
            return chart_text(self.data.get("sail_chart"))
        except Exception:  # noqa: BLE001 — a chart we can't read is no chart: the old text
            return None

    @staticmethod
    def _sail_plan_text(v) -> str:
        seq = v.get("sail_plan") or [{"sail": s} for s in
                                     [l.get("sail") for l in (v.get("route") or {}).get("legs", [])]
                                     if s]
        sails = [s.get("sail") for s in seq if s.get("sail")] if seq and isinstance(seq[0], dict) else []
        # de-dupe consecutive
        out = []
        for s in sails:
            if not out or out[-1] != s:
                out.append(s)
        return " → ".join(out)

    def digest(self, max_variants: int = 6) -> str:
        """A compact text summary for the LLM system prompt. Kept short — the 7B's context is
        the constraint, and the copilot works at the variant level, so it doesn't need every leg detail."""
        if not self.loaded:
            return (
                "NO PLAYBOOK LOADED. There is no pre-authored strategy aboard, so there is nothing to "
                "match the situation against — describe ONLY the live engine facts (own instruments + "
                "common public forecast), keep the narrative cautious and clearly hedged, and flag "
                "that there is no gameplan aboard. Do not invent a strategy to fill the gap."
            )
        lines = [f"PLAYBOOK loaded for race '{self.race_id or 'unknown'}'. "
                 f"{len(self.variants)} pre-authored variant(s) — the ONLY strategies you may point "
                 "to. Match the live facts against each variant's conditions (its 'flips when' "
                 "trigger); name the variant whose conditions look met. Never author a new one."]
        bm = self.boat_model
        chart = self.sail_chart_text()
        if bm.get("sail_inventory") and chart:
            # #544: the chart the playbook routed on calls the sails, not the old crossover table
            lines.append(f"Boat sail model: inventory {', '.join(bm['sail_inventory'])}, draft "
                         f"{bm.get('draft_ft', '?')} ft — sail calls come from this frozen sail "
                         "chart + the engine's live TWS/TWA, not invented. " + chart)
        elif bm.get("sail_inventory"):
            jib = "; ".join(_jib_band_text(j) for j in bm.get("jib_crossovers", []))
            lines.append(f"Boat sail model: inventory {', '.join(bm['sail_inventory'])}, draft "
                         f"{bm.get('draft_ft', '?')} ft — sail calls come from this frozen crossover "
                         "table + the engine's live TWS/TWA, not invented."
                         + (f" Upwind jib by wind: {jib}." if jib else ""))
        if bm.get("sail_inventory"):
            c0 = bm.get("code0") or {}
            if not chart and c0 and c0.get("enabled", True) and c0.get("tws_max") is not None:
                lines.append(f"Code 0 (light-air reacher): fly it under ~{c0['tws_max']:g} kn at "
                             f"TWA {c0.get('twa_min', '?'):g}–{c0.get('twa_max', '?'):g}° — it takes "
                             "the jib's slot in that band (crew band, not from the cert).")
            mr = bm.get("main_reefs") or {}
            if mr.get("r1_tws_kn") is not None or mr.get("r1_a3_slot_tws_kn") is not None:
                parts = []
                if mr.get("r1_tws_kn") is not None:
                    parts.append(f"reef 1 at ~{mr['r1_tws_kn']:g}+ kn to depower")
                if mr.get("r1_a3_slot_tws_kn") is not None:
                    parts.append(f"with the A3 up, reef 1 from ~{mr['r1_a3_slot_tws_kn']:g} kn to "
                                 "open the slot between the kite and the main")
                lines.append("Mainsail reef points: " + "; ".join(parts) +
                             " (crew thresholds — remind the team when the breeze crosses them).")
        for v in self.variants[:max_variants]:
            vid = v.get("id") or v.get("name") or "?"
            summary = v.get("summary") or v.get("rationale") or ""
            flips = v.get("what_flips_it") or v.get("triggers") or ""
            plan = self._sail_plan_text(v)
            line = f"- variant {vid}: {summary}"
            if plan:
                line += f" | sails: {plan}"
            if flips:
                line += f" | flips when: {flips}"
            lines.append(line)
        return "\n".join(lines)

    def play_ids(self) -> list[str]:
        """Play ids in a v2 bundle (Phase D) — the Tier-2 grounding allow-list extension: the LLM
        may cite `play:<id>` for anything it matches; an unknown play is dropped by validate()."""
        return [str(p.get("id")) for p in (self.data or {}).get("plays") or [] if p.get("id")]

    def variant_ids(self) -> list[str]:
        return [str(v.get("id") or v.get("name") or i) for i, v in enumerate(self.variants)]


NOT_CONFIRMED = "Playbook not confirmed. Running without it."
OTHER_BOAT = "Playbook is for another boat. Running without it."
PIN_CACHE_S = 5.0
_pin = {"at": None, "hash": None, "boat": None, "off": False, "err": False}


def bundle_hash(data: dict) -> str:
    """sha256 of the whole bundle as canonical JSON. MUST match pi/engine/engine_app.bundle_hash."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def approved_hash():
    """The hash of the playbook the Pi confirmed (GET /playbook/copilot over the cable), cached a
    few seconds (a "none" answer is not cached); None when none is approved or the Pi can't be
    asked. The copilot asks the Pi itself, so nothing on the boat Wi-Fi can hand it a hash."""
    import time
    from .engine_client import EngineClient
    now = time.monotonic()
    # a "none" answer is not cached (a fresh approval shows at once), except while the Pi says
    # another boat is sailed or couldn't be asked: those hold for PIN_CACHE_S, so name lookups
    # don't each wait on the cable (Codex on #342)
    held = _pin["hash"] is not None or _pin.get("off") or _pin.get("err")
    if not held or _pin["at"] is None or now - _pin["at"] > PIN_CACHE_S:
        r = EngineClient()._get("/playbook/copilot")
        r = r if isinstance(r, dict) else {}
        now = time.monotonic()          # stamped when the answer came back: a 12 s timeout
        #                                 mustn't leave the window already spent (Codex on #342)
        h = r.get("hash")
        if r.get("error") and "hash" not in r:
            # the Pi couldn't be asked (timeout, HTTP error): no approval, but the boat being
            # sailed is still the one it last said — one dropped request must not hand the
            # copilot the playbook's boat back (Codex on #342)
            _pin.update(at=now, hash=None, err=True)
            return None
        b = r.get("boat")
        _pin.update(at=now, hash=h if isinstance(h, str) else None,
                    boat=b if isinstance(b, dict) and "boat_id" in b else None,
                    off=r.get("playbook_off") is True, err=False)
    return _pin["hash"]


def session_boat():
    """The boat being sailed, as the Pi said with its approval (#335): {boat_id, name, profile},
    or None when the Pi didn't say (an engine from before #335, nothing aboard says, or the Pi
    can't be asked). None keeps the playbook's boat, as before."""
    approved_hash()
    return _pin.get("boat")


def load(path: str | None = None, confirm: bool = True) -> Playbook:
    """The playbook aboard. With `confirm` (every use), it counts only if its hash is the one the
    Pi approved under its race-log lock (frozen at the gun): a file that went live late, or that
    the Pi never confirmed, is not used, and the copilot runs without a playbook. Nor is one the Pi
    withholds because another boat is being sailed (#335)."""
    path = (path if path is not None else config.PLAYBOOK_PATH) or ""
    if not path or not os.path.exists(path):
        return Playbook(None)
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return Playbook(None)
    if confirm and (not isinstance(data, dict) or bundle_hash(data) != approved_hash()):
        pb = Playbook(None)
        # the Pi withholds it while another boat is sailed (#335); the note never names that boat
        pb.note = OTHER_BOAT if _pin.get("off") else NOT_CONFIRMED
        return pb
    return Playbook(data)

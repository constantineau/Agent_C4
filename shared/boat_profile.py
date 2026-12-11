"""BoatProfile — the per-boat half of a regatta (race x boat = two independent dimensions).

A RaceDefinition describes the *course*; a BoatProfile describes the *boat* sailing it. The Lab keeps
them separate so the same race can be optimized for different boats and the SR33 work generalizes to
other boats. The immediate consumer is the optimizer's obstacle field: a boat's **draft** sets the
ENC depth no-go contour (any charted water shallower than draft + under-keel margin is blocked), so
a deeper boat gets a more conservative route over the very same chart data.

Canonical units are SI (metres) to match the rest of the engine and the raw-SI telemetry convention.
US sailors think in FEET, so the Lab UI displays/enters draft in feet and converts on the boundary
(`ft_to_m`/`m_to_ft`); only metres are stored.

The boat's polar is its own: `polar_files` (or an inline `cert_polar`), resolved by
shared/boat_polar.py — no boat ever routes on another boat's polar. Fields beyond draft (ORC
rating, beam/air-draft/displacement/hull/sail inventory) are carried so the profile can grow into corrected-time scoring and fuller modelling — draft is the one wired into
routing today. SR33 = profile #1 (`vps/lab/boats/sr33.json`, draft 7 ft = 2.1336 m).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional

SCHEMA_VERSION = "0.1"

HULL_TYPES = {"mono", "multi"}
DEFAULT_MARGIN_M = 0.5            # under-keel safety margin added to draft for the no-go depth
M_PER_FT = 0.3048


def ft_to_m(ft: float) -> float:
    return float(ft) * M_PER_FT


def m_to_ft(m: float) -> float:
    return float(m) / M_PER_FT


@dataclass
class Orc:
    """ORC handicap numbers (for corrected-time scoring later; optional)."""
    rating: Optional[float] = None       # ORC single-number (e.g. ToT coefficient)
    gph: Optional[float] = None          # General Purpose Handicap (s/nm)
    scoring: str = ""                    # e.g. "ToT" / "ToD" — usually per-race from the SI


@dataclass
class BoatProfile:
    boat_id: str
    name: str
    draft_m: float                                   # canonical metres (UI enters/shows feet)
    boat_class: str = ""                             # e.g. "SR33"
    sail_number: str = ""
    # Our own AIS MMSI (9 digits). The collision watch drops a target with this MMSI: it is our
    # own transmission coming back. Blank → not set (env OWN_MMSI or the race's own.mmsi may say).
    mmsi: str = ""
    safety_margin_m: float = DEFAULT_MARGIN_M        # under-keel margin → no-go depth = draft + this
    # The boat's OWN speed model files (#303), basenames found in the boat-data dirs (see
    # shared/boat_polar.py): {envelope, sail_polars?, crossovers?, speed_guide?}. Empty → the
    # inline `cert_polar` if any, else the boat has no polar and routing refuses. Never a default.
    polar_files: dict = field(default_factory=dict)
    orc: Optional[dict] = None
    # fuller modelling, optional / future:
    beam_m: Optional[float] = None
    air_draft_m: Optional[float] = None
    displacement_kg: Optional[float] = None
    hull_type: str = "mono"
    # Length overall in metres (#305): "N boatlengths of leverage". None → no boatlengths.
    loa_m: Optional[float] = None
    # Seconds a tack or gybe costs this boat on a route (#305). None → the optimizer's default.
    tack_cost_s: Optional[float] = None
    # Seconds a sail change (peel) costs this boat on a route (#483). None -> the optimizer's
    # default (ROUTE_PEEL_COST_S). `peel_hold_tol`: how far (fraction of speed, 0-0.5) the sail up
    # may fall below the best sail before the route changes it. None -> ROUTE_PEEL_HOLD_TOL.
    peel_cost_s: Optional[float] = None
    peel_hold_tol: Optional[float] = None
    # Router wind + wave limits (#474, shared/route_limits.py): {max_gust_kn, min/max_tws_up_kn,
    # min/max_tws_down_kn, max_hs_m}, each optional. None -> no limits (a race may override).
    route_limits: Optional[dict] = None
    # The sail crossover chart (#501, shared/sail_chart.py): {version, sails: [{name, color,
    # polygon: [[twa, tws]]}]}, drawn in the Lab. On a profile carried aboard it is the copy the
    # race locked (with `locked`), never a later draft. None -> no chart: the crossover table rules.
    sail_chart: Optional[dict] = None
    # The highest version the boat's chart ever had (#501): only goes up, kept when the chart is
    # deleted, so a new chart never reuses an old version number.
    sail_chart_rev: Optional[int] = None
    # Leeway model coefficient (#469): leeway deg = this x heel deg / boat speed kn^2. The engine
    # takes leeway off before it reads the current. None -> a generic keelboat value.
    leeway_coeff: Optional[float] = None
    # The boat's own sail names (#305). Logic keys on each sail's family (shared/sail_vocab.py),
    # read from the usual shorthand (J1 jib, G1 genoa, A3 asym, S2 sym, C0, SS) or set here in
    # `sail_families` {name: jib|genoa|code0|staysail|asym|sym} for a name that doesn't say.
    sail_inventory: list = field(default_factory=list)
    sail_families: dict = field(default_factory=dict)
    # Upwind jib change-downs by TWS (kn). The ORC cert rates only ONE headsail (the speed-optimal
    # J1), so J2/J3 — same upwind slot, smaller jibs for a building breeze — aren't in the polar;
    # these crew/sailmaker thresholds split the upwind jib by wind strength. [{sail, tws_min?, tws_max?}].
    jib_crossovers: list = field(default_factory=list)
    # Code 0 — the light-air reaching sail. NOT in the ORC cert (like J2/J3), so it is a crew-band
    # LABEL overlay: within {tws_max, twa_min, twa_max} the optimal-sail call becomes "C0" (it takes
    # the cert jib's slot in that band; routing SPEED stays the rated envelope — the band sets the
    # CALL, never an invented speed). {enabled, tws_max, twa_min, twa_max}; empty → no Code 0.
    code0: dict = field(default_factory=dict)
    # Mainsail reef points (kn TWS) — crew thresholds, not in the cert. r1_tws_kn = tuck in reef 1
    # to DEPOWER in breeze (any point of sail); r1_a3_slot_tws_kn = reef 1 when running with the A3
    # to OPEN THE SLOT between the kite and the main (fires at a lower TWS than the depower reef).
    # Reefs decorate the sail call ("A3 + R1"), they don't change routing speed. Empty → no reefs.
    main_reefs: dict = field(default_factory=dict)
    # Helm-skill factor (0–1): the fraction of the FLAT-WATER ORC polar this crew actually achieves —
    # the optimizer routes on ACHIEVABLE speed (helm × sea state), and the gap to 1.0 is a coaching
    # number. 1.0 = sails the book; the Lab-4 learning loop can refine it from real tracks. (2d-d)
    helm_factor: float = 1.0
    # Refined-polar overlay from the Lab-4 learning loop: human-APPROVED multiplicative tweaks to the
    # ORC cert per (TWS, TWA) cell — [{tws, twa, mult, basis?}]. The cert stays gospel (untouched);
    # this is an explicit, reviewable overlay applied at optimize time. Empty → routes on the raw cert.
    polar_adjustments: list = field(default_factory=list)
    # Sea-state degradation coefficients (Lab-4 calibration), per-boat overlay on the conservative env
    # priors. {hs_deadband, k_up, k_reach, k_down, floor} — the per-metre speed loss above the deadband,
    # by point of sail. Calibrated from the boat's realized-polar archive (learning.calibrate_waves) and
    # human-APPROVED; empty → the optimizer uses the ROUTE_WAVE_* env defaults. Keeps helm_factor a
    # FLAT-WATER number (the wave model carries the sea-state loss, so the two don't double-count).
    wave_coeffs: dict = field(default_factory=dict)
    # The boat's kit (#313): sensor priority, house bank, Orin yes/no, plotter. See
    # shared/boat_hardware.py; empty → generic defaults that are said, never another boat's kit.
    hardware: dict = field(default_factory=dict)
    note: str = ""
    provenance: dict = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION

    def safety_depth_m(self) -> float:
        """No-go depth: draft + under-keel margin. Charted water shallower than this is blocked."""
        return float(self.draft_m) + float(self.safety_margin_m)


def from_dict(d: dict) -> BoatProfile:
    """Build a BoatProfile from a stored JSON dict, ignoring unknown keys."""
    known = {f for f in BoatProfile.__dataclass_fields__}            # noqa: SIM118
    return BoatProfile(**{k: v for k, v in (d or {}).items() if k in known})


def safety_depth_m(d: dict) -> float:
    """No-go depth for a profile dict: draft + under-keel margin (defaults if absent)."""
    draft = float(d.get("draft_m") or 0.0)
    margin = d.get("safety_margin_m")
    margin = float(margin) if margin is not None else DEFAULT_MARGIN_M
    return draft + margin


def summary(d: dict) -> dict:
    """List/selector view of a profile dict — adds feet conveniences (canonical store stays metres)."""
    draft_m = d.get("draft_m")
    return {
        "boat_id": d.get("boat_id"),
        "name": d.get("name"),
        "boat_class": d.get("boat_class", ""),
        "sail_number": d.get("sail_number", ""),
        "draft_m": draft_m,
        "draft_ft": round(m_to_ft(draft_m), 2) if draft_m is not None else None,
        "safety_margin_m": d.get("safety_margin_m", DEFAULT_MARGIN_M),
        "safety_depth_m": round(safety_depth_m(d), 2) if draft_m is not None else None,
        "hull_type": d.get("hull_type", "mono"),
        "helm_factor": d.get("helm_factor", 1.0),
        "peel_cost_s": d.get("peel_cost_s"),      # None = the router's default (#483)
        "route_limits": d.get("route_limits") or {},   # {} = no limits (#474)
        "sail_chart_version": (d.get("sail_chart") or {}).get("version")  # None = no chart (#501)
        if isinstance(d.get("sail_chart"), dict) else None,
        "air_draft_m": d.get("air_draft_m"),      # masthead height (the debrief's 10 m wind, #434)
        "polar_adjustments": d.get("polar_adjustments", []),
        "wave_coeffs": d.get("wave_coeffs") or {},
    }


def version(d: dict) -> str:
    """A short content hash of profile `d`: any edit (helm factor, an approved polar cell, the
    draft) gives a new version. The boat's re-route names the profile it used by id + this."""
    import hashlib
    import json
    raw = json.dumps(d or {}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _num(x):
    import math
    try:
        return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    except OverflowError:              # an int too large for a float
        return False


def shape_errors(d) -> list:
    """Type errors in the fields a CARRIED profile is routed and reported on (the Pi stores it, the
    Orin routes on it): every one of them either absent/null or of the right shape, numbers finite.
    `validate` checks the values; this checks nothing downstream can trip on a type."""
    if not isinstance(d, dict):
        return ["not an object"]
    errs = []

    def opt(key, ok):
        if d.get(key) is not None and not ok(d[key]):
            errs.append(f"bad {key}")

    if not isinstance(d.get("boat_id"), str) or not d["boat_id"].strip() or len(d["boat_id"]) > 60:
        errs.append("bad boat_id")
    if not _num(d.get("draft_m")):
        errs.append("bad draft_m")
    for k in ("safety_margin_m", "helm_factor", "loa_m", "tack_cost_s", "leeway_coeff",
              "peel_cost_s", "peel_hold_tol"):
        opt(k, _num)
    for k in ("name", "boat_class", "hull_type"):
        opt(k, lambda v: isinstance(v, str))
    opt("polar_adjustments", lambda v: isinstance(v, list) and all(
        isinstance(a, dict) and all(_num(a.get(f)) for f in ("tws", "twa", "mult")) for a in v))
    opt("wave_coeffs", lambda v: isinstance(v, dict) and all(_num(x) for x in v.values()))
    opt("cert_polar", lambda v: isinstance(v, list) and all(
        isinstance(r, (list, tuple)) and len(r) == 3 and all(_num(x) for x in r) for r in v))
    opt("jib_crossovers", lambda v: isinstance(v, list) and all(
        isinstance(j, dict) and isinstance(j.get("sail"), str)
        and all(j.get(f) is None or _num(j[f]) for f in ("tws_min", "tws_max")) for j in v))
    opt("code0", lambda v: isinstance(v, dict) and all(
        v.get(f) is None or _num(v[f]) for f in ("tws_max", "twa_min", "twa_max")))
    opt("main_reefs", lambda v: isinstance(v, dict) and all(
        x is None or _num(x) for x in v.values()))
    opt("sail_inventory", lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v))
    from shared import sail_vocab
    opt("sail_families", lambda v: isinstance(v, dict) and all(
        isinstance(k, str) and x in sail_vocab.FAMILIES for k, x in v.items()))
    from shared import route_limits
    if route_limits.errors(d.get("route_limits")):
        errs.append("bad route_limits")
    from shared import sail_chart
    if sail_chart.errors(d.get("sail_chart")):
        errs.append("bad sail_chart")
    opt("sail_chart_rev", lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0)
    from shared import boat_polar
    errs += boat_polar.files_errors(d.get("polar_files"))
    from shared import boat_hardware
    errs += boat_hardware.errors(d)
    return errs


def validate(d: dict):
    """(errors, warnings). Errors block use; warnings flag review (missing optional modelling)."""
    errors, warnings = [], []
    if not d.get("boat_id"):
        errors.append("missing boat_id")
    if not d.get("name"):
        warnings.append("missing name")
    draft = d.get("draft_m")
    if draft is None:
        errors.append("missing draft_m (required — sets the ENC depth no-go)")
    else:
        try:
            dm = float(draft)
            if dm <= 0:
                errors.append("draft_m must be positive")
            elif dm > 6.0:
                warnings.append(f"draft_m={dm} is unusually deep — confirm (feet entered as metres?)")
        except (TypeError, ValueError):
            errors.append("draft_m is not a number")
    margin = d.get("safety_margin_m")
    if margin is not None:
        try:
            if float(margin) < 0:
                errors.append("safety_margin_m must be >= 0")
        except (TypeError, ValueError):
            errors.append("safety_margin_m is not a number")
    for k, hi in (("loa_m", 100.0), ("tack_cost_s", 600.0), ("leeway_coeff", 50.0)):
        v = d.get(k)
        if v is not None:
            try:
                if not 0 < float(v) <= hi:
                    errors.append(f"{k} must be between 0 and {hi:g}")
            except (TypeError, ValueError):
                errors.append(f"{k} is not a number")
    # zero is a real choice here: a free sail change, or change the moment another sail is faster
    for k, hi in (("peel_cost_s", 600.0), ("peel_hold_tol", 0.5)):
        v = d.get(k)
        if v is not None:
            try:
                fv = float(v)
                if isinstance(v, bool) or not 0 <= fv <= hi:
                    errors.append(f"{k} must be between 0 and {hi:g}")
            except (TypeError, ValueError):
                errors.append(f"{k} is not a number")
    ht = d.get("hull_type", "mono")
    if ht and ht not in HULL_TYPES:
        warnings.append(f"hull_type '{ht}' not in {sorted(HULL_TYPES)}")
    from shared import route_limits
    errors += route_limits.errors(d.get("route_limits"))
    from shared import sail_chart, sail_vocab
    # names from the boat's sail list (#305); a boat that lists none may name any sail
    errors += sail_chart.errors(d.get("sail_chart"), sail_vocab.names(d))
    rev = d.get("sail_chart_rev")
    if rev is not None:
        ver = (d.get("sail_chart") or {}).get("version") if isinstance(d.get("sail_chart"), dict) \
            else None
        if not isinstance(rev, int) or isinstance(rev, bool) or rev < 0 \
                or (isinstance(ver, int) and rev < ver):
            errors.append("sail_chart_rev must be a whole number, at least the chart's version")
    from shared import boat_hardware
    errors += boat_hardware.errors(d)
    return errors, warnings


if __name__ == "__main__":            # validate a profile JSON: python3 -m shared.boat_profile <json>
    import json
    import sys
    if len(sys.argv) == 2:
        with open(sys.argv[1]) as f:
            doc = json.load(f)
        errs, warns = validate(doc)
        print("errors:", errs or "none")
        print("warnings:", warns or "none")
        print("safety_depth_m:", round(safety_depth_m(doc), 3))
    else:
        print("usage: python3 -m shared.boat_profile <profile.json>")

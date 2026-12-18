"""Boat library — load/save BoatProfile instances + track the active boat.

Mirrors `store.py` (the race library): bundled profiles ship in the image (`/srv/boats`); edited /
new ones land on the writable `lab_ingested` volume (`/srv/ingested/boats`) and take PRECEDENCE over a
bundled seed of the same `boat_id`, so draft edits persist. The **active boat** id is held in
`labstate` (Lab-wide). The active boat's draft sets the optimizer's ENC depth no-go.
"""
import glob
import json
import os
import threading

from shared import boat_profile
from . import atomicio, labstate

BUNDLED_DIR = os.environ.get("BOATS_DIR", "/srv/boats")
EDITED_DIR = os.path.join(os.environ.get("INGESTED_DIR", "/srv/ingested"), "boats")
ACTIVE_KEY = "active_boat"
_SAVE_LOCK = threading.RLock()        # one writer at a time; update_fields reads + writes under it
# profile fields added after edited copies existed (#305): a copy without one takes its seed's
# (not peel_cost_s / peel_hold_tol, #483: cleared in the Lab, they mean the router's default, and
# a seed top-up would bring the seed's value back)
SEED_CONSTANTS = ("loa_m", "tack_cost_s", "sail_families", "hardware")  # hardware: #313


def _files():
    out = []
    for d in (EDITED_DIR, BUNDLED_DIR):          # edited first → overrides the bundled seed
        if os.path.isdir(d):
            out += sorted(glob.glob(os.path.join(d, "*.json")))
    return out


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def list_boats():
    """Selector/list summaries (one per boat_id, edited copy winning), with validation counts."""
    out, seen = [], set()
    for f in _files():
        d = _load(f)
        if not d:
            continue
        bid = d.get("boat_id") or os.path.splitext(os.path.basename(f))[0]
        if bid in seen:
            continue
        seen.add(bid)
        errs, warns = boat_profile.validate(d)
        s = boat_profile.summary(d)
        s["errors"] = len(errs)
        s["warnings"] = len(warns)
        out.append(s)
    return out


def _bundled(bid):
    """The bundled seed of boat `bid` (ignores the edited copy), or None."""
    if not os.path.isdir(BUNDLED_DIR):
        return None
    for f in sorted(glob.glob(os.path.join(BUNDLED_DIR, "*.json"))):
        d = _load(f)
        if d and (d.get("boat_id") or os.path.splitext(os.path.basename(f))[0]) == bid:
            return d
    return None


def top_up(d, bid):
    """Edited copy `d` of boat `bid` with what its bundled seed adds (in place, returned): only
    fields the copy lacks, never the copy itself replaced by the seed."""
    # boat constants added to the profile after this copy was saved (#305): its
    # bundled seed's values, until the owner sets their own
    missing = [k for k in SEED_CONSTANTS if k not in d]
    seed = _bundled(bid) if missing else None
    for k in missing:
        if seed and k in seed:
            d[k] = seed[k]
    if "polar_files" not in d and not d.get("cert_polar"):
        # an edited copy saved before the profile named its own polar files (#303): the
        # boat's polar files come from its bundled seed, never from a default. An
        # explicit empty `polar_files` is the owner's word (no polar) and stands.
        seed = _bundled(bid)
        if seed and isinstance(seed.get("polar_files"), dict) and seed["polar_files"]:
            d["polar_files"] = dict(seed["polar_files"])
    return d


def get_boat(bid):
    for f in _files():
        d = _load(f)
        if d and (d.get("boat_id") or os.path.splitext(os.path.basename(f))[0]) == bid:
            return d if os.path.dirname(f) == BUNDLED_DIR else top_up(d, bid)
    return None


def polar_for(b):
    """Boat `b`'s own polar block (shared/boat_polar.py): its `polar_files`, else its inline
    `cert_polar`, else None — the caller refuses with `boat_polar.NO_POLAR`. Never sr33's."""
    from shared import boat_polar
    return boat_polar.resolve(b) if b else None


def active_polar():
    """The active boat's polar block (see `polar_for`), or None."""
    return polar_for(active_boat())


LIBRARY_SCHEMA = "c4.boat-library/v1"


def library(now=None):
    """Every boat the Lab holds, with its polar block (#320): what the Pi keeps aboard so a crew
    can sail any boat with no Lab prep. Each entry is {boat_id, name, profile, boat_version, polar}
    (polar = the same block a Deploy push carries, or null when the boat has none). A profile with
    errors is left out and named under `skipped`, never sent half-checked."""
    import time
    from shared import boat_polar
    out, skipped = [], []
    for s in list_boats():
        bid = s.get("boat_id")
        b = get_boat(bid)
        if not b:
            continue
        errs, _w = boat_profile.validate(b)
        if errs:
            skipped.append({"boat_id": bid, "why": errs[0]})
            continue
        # a sail chart goes aboard only as a race locked it, with the Deploy push (#501): the
        # Lab's working draft stays here
        b = {k: v for k, v in b.items() if k != "sail_chart"}
        out.append({"boat_id": bid, "name": b.get("name") or bid, "profile": b,
                    "boat_version": boat_profile.version(b), "polar": boat_polar.resolve(b)})
    return {"schema": LIBRARY_SCHEMA, "built_at": int(time.time() if now is None else now),
            "boats": out, "skipped": skipped}


# Fields only their own endpoints change (through update_fields): a whole-profile save (POST
# /api/boats, a cert update, an applied learning proposal) keeps the stored ones whatever it sends,
# so a copy read before the chart was drawn or the limits were set can't wipe them (Codex on #505).
OWNED_FIELDS = ("sail_chart", "sail_chart_rev", "route_limits")


def owned_errors(d):
    """The first problem the OWNED_FIELDS have against the rest of profile `d`, in plain words,
    or None."""
    from shared import route_limits as RL, sail_chart as SC, sail_vocab
    chart = d.get("sail_chart")
    if isinstance(chart, dict):
        names = set(sail_vocab.names(d))
        if names:
            gone = [s.get("name") for s in chart.get("sails") or []
                    if isinstance(s, dict) and str(s.get("name") or "").upper() not in names]
            if gone:
                one = len(gone) == 1
                return f"{', '.join(map(str, gone))} {'is' if one else 'are'} on the sail " \
                       f"chart. Remove {'it' if one else 'them'} from the chart first."
        errs = SC.errors(chart, sail_vocab.names(d))
        if errs:
            return f"Sail chart: {errs[0]}"
    errs = RL.errors(d.get("route_limits"))
    if errs:
        return f"Route limits: {errs[0]}"
    return None


def save_boat(d: dict, own=None) -> dict:
    """Persist a (reviewed/edited) profile to the writable volume. Returns the stored dict.
    `own`: the OWNED_FIELDS this save may change (update_fields passes the keys it sets); every
    other owned field is taken from the stored profile, read under the save lock."""
    bid = d.get("boat_id")
    if not bid:
        raise ValueError("boat_id required")
    d.setdefault("schema_version", boat_profile.SCHEMA_VERSION)
    os.makedirs(EDITED_DIR, exist_ok=True)
    path = os.path.join(EDITED_DIR, f"{bid}.json")
    with _SAVE_LOCK:
        cur = get_boat(bid) or {}
        for k in OWNED_FIELDS:
            if k in (own or ()):
                continue
            if cur.get(k) is not None:
                d[k] = cur[k]
            else:
                d.pop(k, None)
        # the restored fields must still fit what this save sends (Codex on #505): a sail the
        # chart uses can't leave the sail list under it
        why = owned_errors(d)
        if why:
            raise ValueError(why)
        atomicio.write_json(path, d, indent=2)
    return d


def update_fields(bid, fields, check=None):
    """Merge `fields` into boat `bid`'s stored profile and save it, read and write under one lock,
    so two quick single-field edits (Draft, then Helm %) both survive (#436). A None value removes
    that key. `fields` may also be a function of the stored profile returning that dict, for an
    edit that depends on what is stored (a Code 0 band adds a C0 to the inventory, #438).
    `check(merged)` → error list; any error and nothing is saved. Returns
    (profile or None, errors); (None, ["unknown boat_id"]) when there is no such boat."""
    with _SAVE_LOCK:
        cur = get_boat(bid)
        if not cur:
            return None, ["unknown boat_id"]
        if callable(fields):
            fields = fields(dict(cur))
        merged = dict(cur)
        for k, v in fields.items():
            if v is None:
                merged.pop(k, None)
            else:
                merged[k] = v
        errs = list(check(merged)) if check else []
        if errs:
            return None, errs
        return save_boat(merged, own=tuple(fields)), []


def active_id():
    """The selected boat id — the stored one if it still exists, else the first available, else None."""
    bid = labstate.get(ACTIVE_KEY)
    if bid and get_boat(bid):
        return bid
    boats = list_boats()
    return boats[0]["boat_id"] if boats else None


def set_active(bid):
    if not get_boat(bid):
        raise ValueError(f"unknown boat_id {bid}")
    labstate.set(ACTIVE_KEY, bid)
    return bid


def active_boat():
    """The active BoatProfile dict (or None)."""
    bid = active_id()
    return get_boat(bid) if bid else None


def safety_depth_m(b, default=None):
    """No-go depth (draft + margin) for boat profile `b`; `default` if no boat/draft is set.
    ONE implementation (shared/chartid.py) for the Lab, the Pi's GPS export and the Orin."""
    from shared import chartid
    return chartid.safety_depth_m(b, default)


def helm_factor(b, default=1.0):
    """Boat `b`'s helm/realization factor — the fraction of the flat-water ORC polar the boat
    achieves; the optimizer routes on achievable speed. MAY exceed 1.0 (the polar is a conservative
    rating, not a ceiling — a soft-rated/well-sailed boat sails above the cert). 1.0 if unset/out of
    range; accepted band [0.3, 1.2]."""
    try:
        hf = float((b or {}).get("helm_factor"))
        if 0.3 <= hf <= 1.2:
            return hf
    except (TypeError, ValueError):
        pass
    return default


def masthead_height_m(b):
    """Boat `b`'s masthead height above the water (its `air_draft_m`), where the wind instruments
    sit, or None when the profile doesn't say. The debrief brings logged wind down to 10 m with it."""
    try:
        v = float((b or {}).get("air_draft_m"))
        return v if 2.0 <= v <= 80.0 else None
    except (TypeError, ValueError):
        return None


def tack_cost_s(b):
    """Boat `b`'s tack/gybe cost in seconds (#305), or None → the optimizer's ROUTE_TACK_COST_S."""
    try:
        v = float((b or {}).get("tack_cost_s"))
        return v if 0 <= v <= 600 else None
    except (TypeError, ValueError):
        return None


def peel_cost_s(b):
    """Boat `b`'s sail-change cost in seconds (#483), or None → the optimizer's ROUTE_PEEL_COST_S."""
    try:
        v = float((b or {}).get("peel_cost_s"))
        return v if 0 <= v <= 600 else None
    except (TypeError, ValueError):
        return None


def peel_hold_tol(b):
    """Boat `b`'s sail-change hysteresis (#483): the fraction of speed the sail up may fall below
    the best sail before the route changes it, or None → the optimizer's ROUTE_PEEL_HOLD_TOL."""
    try:
        v = float((b or {}).get("peel_hold_tol"))
        return v if 0 <= v <= 0.5 else None
    except (TypeError, ValueError):
        return None


def route_limits(b):
    """Boat `b`'s router wind + wave limits (#474) as {key: float}, the bad ones left out; {} = none.
    A race may override them (optimizer.optimize_course lays the race's on top)."""
    from shared import route_limits as RL
    return RL.clean((b or {}).get("route_limits"))


def polar_adjustments(b):
    """Boat `b`'s human-APPROVED refined-polar overlay (Lab-4) — [{tws,twa,mult}], or []."""
    adj = (b or {}).get("polar_adjustments")
    return adj if isinstance(adj, list) else []


def wave_coeffs(b):
    """Boat `b`'s human-APPROVED sea-state degradation coefficients (Lab-4 calibration) —
    {hs_deadband, k_up, k_reach, k_down, floor}, or None → the optimizer uses the ROUTE_WAVE_* env
    priors. Keeps helm a flat-water number: the wave model carries the sea-state loss separately."""
    wc = (b or {}).get("wave_coeffs")
    return wc if isinstance(wc, dict) and wc else None


def chart_sail_settings(b, chart=None):
    """Boat `b`'s jib change-downs and Code 0 band (#544): read off the sail chart, never edited
    on their own. `chart` (a race lock or a playbook's frozen chart) when it is one for this boat,
    else the boat's current chart. → {jib_crossovers: [{sail, tws_min, tws_max}], code0: {enabled,
    tws_max, twa_min, twa_max} | {}, from: "Unlocked chart v3" | None}. A boat with no chart keeps
    the values stored on its profile (from None): the old model, until it has a chart."""
    from shared import chart_route as CR, sail_chart as SC
    b = b or {}
    bid = b.get("boat_id")
    c = (CR.routable(chart, bid) if chart is not None else None) \
        or CR.routable(b.get("sail_chart"), bid)
    if c is None:
        return {"jib_crossovers": list(b.get("jib_crossovers") or []),
                "code0": dict(b.get("code0") or {}), "from": None}
    return {"jib_crossovers": SC.jib_bands(c, b), "code0": SC.code0_band(c, b),
            "from": SC.chart_label(c)}


def jib_crossovers(b, chart=None):
    """Boat `b`'s upwind jib change-downs, from its sail chart (see `chart_sail_settings`)."""
    return chart_sail_settings(b, chart)["jib_crossovers"]


def sail_config(b, chart=None):
    """Boat `b`'s crew sail-config overlay (NOT in the ORC cert): the Code 0 band + the main
    reef points. {'code0': {enabled,tws_max,twa_min,twa_max}, 'main_reefs': {r1_tws_kn,
    r1_a3_slot_tws_kn}} or None when neither is set. Label-layer only — routing speed stays the
    rated envelope; these drive the sail CALLS (legs, sail plan, bundle boat_model, copilot digest,
    sail-guidance plays). The Code 0 band is the sail chart's (#544, `chart_sail_settings`)."""
    b = b or {}
    c0 = chart_sail_settings(b, chart)["code0"]
    mr = b.get("main_reefs")
    cfg = {}
    if isinstance(c0, dict) and c0:
        cfg["code0"] = c0
    if isinstance(mr, dict) and mr:
        cfg["main_reefs"] = mr
    # the boat's own sail words (#305): its family map, and its Code 0's name when it isn't "C0",
    # so the sail plan calls the sail the boat carries
    from shared import sail_vocab
    fams = b.get("sail_families")
    if isinstance(fams, dict) and fams:
        cfg["sail_families"] = fams
    c0_names = sail_vocab.of_family("code0", b)
    if c0_names and c0_names[0] != "C0":
        cfg["code0_sail"] = c0_names[0]
    return cfg or None


def active_safety_depth_m(default=None):
    """No-go depth (draft + margin) for the active boat; `default` if no boat/draft is set."""
    return safety_depth_m(active_boat(), default)


def active_helm_factor(default=1.0):
    """The active boat's helm factor (see `helm_factor`)."""
    return helm_factor(active_boat(), default)


def active_polar_adjustments():
    """The active boat's approved refined-polar overlay (see `polar_adjustments`)."""
    return polar_adjustments(active_boat())


def active_wave_coeffs():
    """The active boat's approved sea-state coefficients (see `wave_coeffs`)."""
    return wave_coeffs(active_boat())


def active_sail_config():
    """The active boat's Code 0 band + reef points (see `sail_config`)."""
    return sail_config(active_boat())

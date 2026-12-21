"""The Orin re-route's pre-race assets, built here and carried by the Deploy push (#139, #140).

The boat's Orin runs the Lab's optimizer for a re-route (pi/orin/reroute). Two things it can't make
itself:

  * the course's LAND chart: the Orin has no GDAL and no shoreline data, so the Lab builds the
    land-only mask (format "land-v2") with a fingerprint of the course, zones and no-go depth;
  * the reviewed BOAT PROFILE (helm factor, approved polar cells, draft) on the Lab's volume;
  * that boat's own POLAR (#304): envelope, per-sail curves, crossover table and speed guide,
    resolved from its profile (shared/boat_polar.py). The Pi engine's % of polar, targets and
    sail dial and the Orin's re-route read this, never polar files in their images.

`build` makes them into one payload (`c4.orin-assets/v1`). The Deploy push posts it to the Pi
engine (`POST /reroute/assets`) right after the course; the Pi keeps it and hands it to the Orin
with each re-route request. Built only when the owner presses Push: nothing here runs on its own.

The chart and the profile go together, so the chart's no-go depth is always the carried boat's.
The boat is the one the locked playbook was built with (its `boat_model.boat_id`), so the playbook
and the re-route sail the same boat. Only when the bundle doesn't say (no playbook locked, an older
bundle) is it `DEPLOY_BOAT_ID`, which has no default (#307): unset, the push says so and sends
nothing. Never whichever boat is active in the Lab now,
and never a different boat's profile when that one is missing.
"""
import os
import time

from shared import boat_profile

from . import boats, labstate, optimizer
from .geo import obstacles as geo

SCHEMA = "c4.orin-assets/v1"
# the chart format the Orin takes: land only, no waypoint pockets (pi/orin/reroute/job.CHART_KIND)
CHART_KIND = "land-v2"
LAND_LAYERS = ("coastline", "shoal", "obstruction")

# Lab-facing reasons (shown on the Deploy step)
NO_MARKS = "Course has no mark positions. No chart built."
NO_LAND = "No land in the chart. The shoreline didn't load."
NO_BOAT = "No boat profile for {boat}. Chart and profile not sent."
NO_POLAR = "No polar for this boat. The boat will show no polar."
BUILD_FAILED = "Chart build failed. Try again."
NO_DEPTHS = "Depth chart didn't load. No chart built. Try again."
DRAFT_CHANGED = "Boat draft changed since this race plan. Build it again."
NO_DEPLOY_BOAT = "DEPLOY_BOAT_ID is not set. Chart and profile not sent."
POLAR_CHANGED = "Boat polar changed since this race plan. Build it again."


def boat_id(bundle=None):
    """The boat to carry: the one the playbook bundle was built with, else DEPLOY_BOAT_ID, else
    None (unknown: nothing is carried, and the push says so)."""
    bid = ((bundle or {}).get("boat_model") or {}).get("boat_id")
    if isinstance(bid, str) and bid.strip():
        return bid.strip()
    return os.environ.get("DEPLOY_BOAT_ID", "").strip() or None


def build_chart(definition, course_id, boat, open_water=False, source=None):
    """The course's land-only mask for the Orin → (chart dict, None) or (None, reason).

    The Lab's own choices (its chart source, or `source`: the one the playbook was routed on,
    #149), the carried boat's draft. LAND ONLY: the race's
    zones, island disks and rounding barriers are rebuilt on the Orin from what's left of the
    course, so the barrier of an island already rounded can't block a later leg. No waypoint
    pockets either: a pocket at a near-shore mark would clear that shore for every later leg; the
    Orin opens the boat's pocket each run, and a mark's only with the chart override signed into
    the frozen playbook (#242)."""
    bbox = optimizer.course_bbox(definition, course_id)
    if not bbox:
        return None, NO_MARKS
    src = (source or labstate.get("coastline_source") or geo.COASTLINE_SOURCE
           or "natural_earth").lower()
    depth = boats.safety_depth_m(boat)
    field = geo.build_for_course(definition, course_id, bbox, source=src, safety_depth=depth,
                                 zones_on=False, islands_on=False, carve_waypoints=False)
    # The builder never fails: if the shoreline couldn't load it returns an EMPTY mask, which the
    # boat would take as "land checked". Refuse that unless the box really is open water.
    land_cells = sum(field.layers.get(k, 0) for k in LAND_LAYERS)
    if getattr(field, "land", None) == "failed":     # #51: some US ENC land is not the whole shore
        return None, NO_LAND
    if getattr(field, "depth", None) == "failed":
        # #242: ENC asked for and not (all) loaded: its shoals and rocks are missing from the mask,
        # which the Orin would take as checked (Codex on #287)
        return None, NO_DEPTHS
    if not land_cells and not open_water:
        return None, NO_LAND
    out = geo.field_to_dict(field)
    out["open_water"] = bool(open_water and not land_cells)
    # what it was built from: the Orin checks this against the course aboard before using it
    out.update(race_id=(definition or {}).get("race_id"), course_id=course_id, kind=CHART_KIND,
               fingerprint=geo.course_fingerprint(definition, course_id, depth))
    return out, None


def _carried_sail_settings(boat, bundle, chart):
    """The jib change-downs and Code 0 band the Deploy push carries (#544) → {jib_crossovers,
    code0}. A chart going aboard: read off it. A frozen playbook that carries none: its own
    frozen `boat_model` values (what its routes used). No playbook: the boat's own chart's
    (boats.chart_sail_settings), else its stored values."""
    if chart is None and isinstance(bundle, dict):
        bm = bundle.get("boat_model")
        if isinstance(bm, dict) and ("jib_crossovers" in bm or "code0" in bm):
            return {"jib_crossovers": list(bm.get("jib_crossovers") or []),
                    "code0": dict(bm.get("code0") or {})}
        b = boat or {}
        return {"jib_crossovers": list(b.get("jib_crossovers") or []),
                "code0": dict(b.get("code0") or {})}
    return boats.chart_sail_settings(boat, chart)


def build(definition, course_id, now=None, bundle=None):
    """The Deploy payload → (payload, problems). `problems` lists what's missing (empty when the
    chart and the profile are both in it). A missing part is sent as null, never left out: the
    boat then drops what it held, so an older chart or profile is never taken for this push's."""
    problems = []
    bid = boat_id(bundle)
    boat = boats.get_boat(bid) if bid else None
    if bid is None:
        problems.append(NO_DEPLOY_BOAT)
    elif boat is None:
        problems.append(NO_BOAT.format(boat=str(bid)[:40]))
    else:
        errs, _warns = boat_profile.validate(boat)
        if errs:
            problems.append(f"Boat profile has errors: {errs[0]}.")
            boat = None
    chart = None
    pb_depth = ((bundle or {}).get("chart") or {}).get("safety_depth_m")
    if boat is not None and pb_depth is not None \
            and abs(float(pb_depth) - boats.safety_depth_m(boat)) > 1e-6:
        # #149: the playbook routed on another no-go depth; a chart at today's draft would let the
        # Orin re-route over water the playbook avoided (or the reverse). Send no chart, say why.
        problems.append(DRAFT_CHANGED)
    elif boat is not None:            # the chart's depth is the carried boat's draft
        try:
            # the chart the playbook was routed on (#149), not whatever the Lab has selected now
            src = ((bundle or {}).get("chart") or {}).get("source")
            chart, why = build_chart(definition, course_id, boat, source=src)
        except Exception as exc:  # noqa: BLE001 — reported on the Deploy step, never half-sent
            print(f"[deploy] chart build failed: {type(exc).__name__}: {exc}", flush=True)
            chart, why = None, BUILD_FAILED
        if why:
            problems.append(why)
    polar = boats.polar_for(boat) if boat is not None else None
    if boat is not None and polar is None:
        problems.append(NO_POLAR)
    pb_polar = (((bundle or {}).get("routing") or {}).get("polar") or {}).get("version")
    if polar is not None and pb_polar and pb_polar != polar.get("version"):
        # the playbook was routed on another polar; the boat's targets and re-route would then
        # disagree with the signed homework. Send no polar, say why (like a changed draft, #149)
        problems.append(POLAR_CHANGED)
        polar = None
    if boat is not None:
        # the sail chart aboard is the one the playbook froze (#501: the race's lock, else the
        # boat's chart as it was then), or without a playbook the race's lock; with neither,
        # the boat's current chart frozen now (sailchart.playbook_chart's rule, #544): the boat
        # then routes and advises on the chart its bands are read off
        from . import sailchart
        locked, why = sailchart.carried_chart(bundle, definition, bid)
        if locked is None and bundle is None:
            from shared import chart_route as CR, sail_chart as SC
            # the chart the boat has saved (never seeded here: a Deploy writes nothing)
            cur = CR.routable(boat.get("sail_chart"), bid)
            if cur is not None:
                # stamped with the chart's own save time, not the push's: Deploying an unchanged
                # chart again sends the same profile (same version)
                d = definition or {}
                locked = SC.frozen_copy(cur, d.get("race_id"), d.get("name"),
                                        int(cur.get("updated_at") or 0), bid)
        # #544: the jib change-downs and Code 0 band aboard, in the same keys the boat reads:
        # read off the chart that goes aboard; a frozen playbook carrying no chart: the ones it
        # froze (the boat re-routes as the plan was built, never on today's chart); no playbook:
        # the boat's own chart's
        ss = _carried_sail_settings(boat, bundle, locked)
        boat = {k: v for k, v in boat.items() if k not in ("sail_chart", "jib_crossovers", "code0")}
        if ss["jib_crossovers"]:
            boat["jib_crossovers"] = ss["jib_crossovers"]
        if ss["code0"]:
            boat["code0"] = ss["code0"]
        if locked:
            boat["sail_chart"] = locked
        if why:
            problems.append(why)
    payload = {"schema": SCHEMA, "boat_id": bid, "race_id": (definition or {}).get("race_id"),
               "course_id": course_id, "built_at": int(time.time() if now is None else now),
               "chart": chart, "boat": boat,
               "boat_version": boat_profile.version(boat) if boat else None,
               # the boat's own polar block (null = none: the boat drops what it held)
               "polar": polar}
    return payload, problems

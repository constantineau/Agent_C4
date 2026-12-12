"""The sail crossover chart in the Lab (#501 part 1): edit, build from the polar, lock per race.

The boat's working chart lives on its profile (`sail_chart`, shared/sail_chart.py). Every save that
changes a shape makes a new version. A race LOCKS one version: the race keeps a frozen copy (its
own `sail_chart`, with `locked`), so editing the boat's chart later never changes it, and locking
again is an explicit step. The playbook freezes the race's locked copy (synthesis), and the Deploy
push carries it aboard inside the boat profile (orinassets.build -> `carried_chart`).

Endpoints:
  GET  /api/boats/{bid}/sail-chart           chart + sail list + target angles + this boat's locks
  POST /api/boats/{bid}/sail-chart           save {chart: {sails, from?}, base_version} (null: none)
  POST /api/boats/{bid}/sail-chart/build     a chart built from the boat's sail polars (not saved)
  POST /api/boats/{bid}/sail-chart/import    an Expedition basic sail chart table, traced (not saved)
  GET  /api/boats/{bid}/sail-chart/export    the chart as that table (?race_id: the race's lock)
  POST /api/races/{rid}/sail-chart-lock      {boat_id, version} locks it; {unlock: true} removes
  POST /api/boats/{bid}/sail-chart/vs-polar  the chart as drawn against the polar (#501 part 3)

The router follows a race's locked copy (optimizer.route_chart, shared/chart_route.py): the Lab's
Gameplan and playbook, the Orin's re-route (the copy the Deploy push carried) and the debrief (the
copy frozen with the playbook).
"""
import re
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from shared import boat_profile, sail_vocab
from shared import chart_route as CR
from shared import sail_chart as SC

from . import boats, store

router = APIRouter()

CHANGED = "The chart changed since you opened it. Reload, then edit again."
NOT_SAVED = "Save the chart first, then lock it."
LOCK_CHANGED = "Sail chart lock changed since this playbook. Build it again."


def race_lock(definition, boat_id=None):
    """The chart race `definition` locked (a frozen copy with `locked`), or None. With `boat_id`,
    only when it was locked for that boat."""
    c = (definition or {}).get("sail_chart")
    if not isinstance(c, dict) or SC.errors(c) or not c.get("locked"):
        return None
    if boat_id is not None and (c.get("locked") or {}).get("boat_id") != boat_id:
        return None
    return c


def locks_for(boat_id):
    """Every race that has locked this boat's chart: [{race_id, race_name, version, at}]."""
    out = []
    for r in store.race_idents():
        c = race_lock(store.get_race(r["race_id"]), boat_id)
        if c:
            lk = c["locked"]
            out.append({"race_id": r["race_id"], "race_name": r.get("name") or lk.get("race_name"),
                        "version": c.get("version"), "at": lk.get("at")})
    return sorted(out, key=lambda x: -(x.get("at") or 0))


def carried_chart(bundle, definition, boat_id):
    """The chart that goes aboard with the Deploy push → (chart|None, problem|None).

    The playbook's frozen chart when the locked playbook carries one (a bundle frozen before
    charts: the race's lock). Without a playbook: the race's lock. A lock changed since the
    playbook was frozen is said (the bundle's still goes: it is what was signed)."""
    lock = race_lock(definition, boat_id)
    if isinstance(bundle, dict) and "sail_chart" in bundle:
        frozen = bundle.get("sail_chart")
        if frozen is not None and (not isinstance(frozen, dict) or SC.errors(frozen)
                                   or (frozen.get("locked") or {}).get("boat_id") != boat_id):
            frozen = None
        problem = None
        if (lock or {}).get("version") != (frozen or {}).get("version") \
                or bool(lock) != bool(frozen):
            problem = LOCK_CHANGED
        return frozen, problem
    return lock, None


def _names(boat):
    return sail_vocab.names(boat)


@router.get("/api/boats/{bid}/sail-chart")
def get_chart(bid: str):
    b = boats.get_boat(bid)
    if not b:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    polar = boats.polar_for(b)
    chart = b.get("sail_chart") if isinstance(b.get("sail_chart"), dict) else None
    names = _names(b)
    if not names and polar:
        names = sorted((polar.get("sail_polars") or {}).keys())
    return {"boat_id": bid, "name": b.get("name"), "chart": chart, "sails": names,
            "palette": list(SC.PALETTE), "targets": SC.targets(polar) if polar else None,
            "has_sail_polars": bool((polar or {}).get("sail_polars")),
            "locks": locks_for(bid),
            "limits": {"max_sails": SC.MAX_SAILS, "max_points": SC.MAX_POINTS,
                       "min_points": SC.MIN_POINTS}}


@router.post("/api/boats/{bid}/sail-chart")
def save_chart(bid: str, body: dict):
    """Save the boat's chart. Body {chart: {sails, from?} | null, base_version: the version the
    edit started from (null for none), add_sails?: [names] to add to the boat's sail list (an
    import's new sails)}. A change of any shape, name or colour makes version + 1;
    the same shapes keep the version. Refused (409) when the stored chart moved on meanwhile."""
    body = body or {}
    incoming = body.get("chart")
    if incoming is not None and not isinstance(incoming, dict):
        return JSONResponse({"detail": "bad chart"}, status_code=400)
    base = body.get("base_version")
    add_sails = body.get("add_sails") or []
    if not isinstance(add_sails, list) or len(add_sails) > SC.MAX_SAILS \
            or not all(isinstance(n, str) for n in add_sails):
        return JSONResponse({"detail": "bad add_sails"}, status_code=400)

    def fields(cur):
        old = cur.get("sail_chart") if isinstance(cur.get("sail_chart"), dict) else None
        if (old or {}).get("version") != base:
            raise _Conflict()
        # the highest version this boat's chart ever had: it only goes up and outlives a deleted
        # chart, so a new chart never reuses an old number (a stale page or an old playbook can't
        # pass for current)
        rev = max(int((old or {}).get("version") or 0), int(cur.get("sail_chart_rev") or 0))
        if incoming is None:
            return {"sail_chart": None, "sail_chart_rev": rev or None}
        extra = {}
        inv = list(cur.get("sail_inventory") or [])
        add = [str(n).strip().upper() for n in add_sails if str(n).strip().upper() not in inv]
        if add:
            # sails an import named that the boat's list lacks, added on the user's say (#501)
            probe = {"version": 1, "sails": [{"name": n, "polygon": [[0, 0], [1, 0], [0, 1]]}
                                             for n in add]}
            bad = SC.errors(probe)
            if bad:
                raise _Bad(bad)
            if inv:                       # a boat with no list names any sail already
                extra["sail_inventory"] = inv + add
        names = _names(dict(cur, **extra))
        new = {"version": 1, "sails": incoming.get("sails"),
               "from": incoming.get("from") or "edit", "updated_at": int(time.time())}
        if new["from"] not in SC.FROM:
            new["from"] = "edit"
        errs = SC.errors(new, names)
        if errs:
            raise _Bad(errs)
        new = SC.clean(new)
        if old and SC.same_shapes(old, new):
            return dict(extra, sail_chart=old)
        new["version"] = rev + 1
        return dict(extra, sail_chart=new, sail_chart_rev=rev + 1)

    try:
        saved, errs = boats.update_fields(bid, fields,
                                          lambda merged: boat_profile.validate(merged)[0])
    except _Conflict:
        return JSONResponse({"detail": CHANGED}, status_code=409)
    except _Bad as exc:
        return JSONResponse({"detail": exc.errs[0], "errors": exc.errs}, status_code=400)
    if errs == ["unknown boat_id"]:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    if errs:
        return JSONResponse({"detail": errs[0], "errors": errs}, status_code=400)
    return {"saved": True, "chart": saved.get("sail_chart"), "summary": boat_profile.summary(saved)}


class _Conflict(Exception):
    pass


class _Bad(Exception):
    def __init__(self, errs):
        super().__init__(errs[0])
        self.errs = errs


@router.post("/api/boats/{bid}/sail-chart/build")
def build_chart(bid: str):
    """A chart built from the boat's sail polars, for a look before saving (nothing is stored)."""
    b = boats.get_boat(bid)
    if not b:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    polar = boats.polar_for(b)
    if not polar:
        return JSONResponse({"detail": "No polar for this boat."}, status_code=400)
    chart, note = SC.build_from_polar(polar, b)
    if not chart:
        return JSONResponse({"detail": note}, status_code=400)
    return {"chart": chart, "note": note}


def vs_polar(boat, chart):
    """The chart against the boat's sail polars, cell by cell (shared/chart_route.vs_polar), or a
    sentence why not. Each sail is priced on its own curve the way the router prices it (a jib
    change-down or a Code 0 on the rated headsail's)."""
    from . import optimizer as OPT, polars as POL
    polar = boats.polar_for(boat)
    sp = POL.sail_polars(polar) if polar else {}
    if not sp:
        return None, "This boat has no sail polars to compare with."
    dom = OPT._sail_domains(sp)
    src = boats.sail_config(boat)

    def speed(s, tws, twa):
        return OPT._sail_speed(sp, dom, s, tws, twa, src)
    return CR.vs_polar(chart, speed, list(sp)), None


@router.post("/api/boats/{bid}/sail-chart/vs-polar")
def chart_vs_polar(bid: str, body: dict):
    """#501 part 3, the side panel's "Chart vs polar" card: where the chart as drawn (body
    {chart: {sails}}, saved or not) picks a slower sail than the polar's fastest, and where it has
    none: {worse: [{sail, polar, tws, twa_min, twa_max, kn, text}], uncovered: [...], cells,
    worse_cells, uncovered_cells}. Nothing is stored."""
    b = boats.get_boat(bid)
    if not b:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    sails = ((body or {}).get("chart") or {}).get("sails")
    chart = {"version": 1, "sails": sails}
    errs = SC.errors(chart)
    if errs:
        return JSONResponse({"detail": errs[0], "errors": errs}, status_code=400)
    out, why = vs_polar(b, chart)
    if why:
        return JSONResponse({"detail": why}, status_code=400)
    return out


@router.post("/api/boats/{bid}/sail-chart/import")
def import_chart(bid: str, body: dict):
    """An Expedition basic sail chart table (text) traced into shapes, for a look before saving
    (nothing is stored). Body {text, mapping?: {name in the file: the boat's sail | new name | ""}}.
    Names not in the boat's sail list come back under `unknown`, with no chart, until mapped."""
    b = boats.get_boat(bid)
    if not b:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    body = body or {}
    text = body.get("text")
    if not isinstance(text, str) or len(text) > 512 * 1024:
        return JSONResponse({"detail": "Send the file's text (under 512 KB)."}, status_code=400)
    r = SC.import_table(text, b, body.get("mapping"))
    if not r["chart"] and not r["unknown"]:
        return JSONResponse({"detail": r["note"]}, status_code=400)
    return dict(r, sails=_names(b))


@router.get("/api/boats/{bid}/sail-chart/export")
def export_chart(bid: str, race_id: str = None):
    """The boat's chart (or, with `race_id`, that race's locked copy) as an Expedition basic sail
    chart table: tab separated, TWA 30-180 by 5 across, TWS 0-40 by 2 down."""
    from fastapi.responses import Response
    b = boats.get_boat(bid)
    if not b:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    chart = race_lock(store.get_race(race_id), bid) if race_id else b.get("sail_chart")
    if not isinstance(chart, dict) or not chart.get("sails"):
        return JSONResponse({"detail": "No sail chart to export."}, status_code=404)
    name = re.sub(r"[^A-Za-z0-9_-]", "", bid) + f"-sailchart-v{chart.get('version')}.txt"
    return Response(SC.to_table(chart), media_type="text/tab-separated-values",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/api/races/{rid}/sail-chart-lock")
def lock_chart(rid: str, body: dict):
    """Lock a boat's chart for this race. Body {boat_id, version}: `version` must be the boat's
    saved version (what the page shows), so an unsaved or stale page can't lock something else.
    {unlock: true} removes the race's lock. Only this route changes it (main._write_race)."""
    from . import main
    body = body or {}
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    if body.get("unlock"):
        d.pop("sail_chart", None)
        main._write_race(d, sail_chart=True)
        return {"saved": True, "race_id": rid, "sail_chart": None}
    bid = body.get("boat_id")
    b = boats.get_boat(bid) if isinstance(bid, str) else None
    if not b:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    chart = b.get("sail_chart") if isinstance(b.get("sail_chart"), dict) else None
    if not chart or SC.errors(chart, _names(b)):
        return JSONResponse({"detail": "This boat has no sail chart to lock."}, status_code=400)
    if body.get("version") != chart.get("version"):
        return JSONResponse({"detail": NOT_SAVED}, status_code=409)
    copy = SC.locked_copy(chart, d.get("race_id") or rid, d.get("name"), int(time.time()), bid)
    d["sail_chart"] = copy
    main._write_race(d, sail_chart=True)
    return {"saved": True, "race_id": rid, "sail_chart": copy, "label": SC.lock_label(copy)}

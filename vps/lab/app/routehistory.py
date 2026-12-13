"""Every Lab route run, kept per race and course, and compared (#478).

Each forecast cycle reruns the route and the old line used to disappear (a finished job lived in
memory an hour, the last 4 only). Now every Gameplan "Find route" that comes back with a route is
saved here: its line, legs, ETA, the model cycles it routed on, the boat and polar version, the
course fingerprint (race_def.course_hash) and the settings. Per race and course the newest
`KEEP` runs stay, plus any a person pinned. The comparison itself is shared/routecompare.py (the
iPad's re-route history, #129, can use it too).

Stored as one JSON file per race under the Lab's ingested volume (`routeruns/<race>.json`),
written atomically (atomicio) under a lock (a thread lock plus a file lock), so two runs
finishing together, or a pin during a save, never lose one another.

Endpoints:
  GET  /api/races/{rid}/route-runs?course_id=      the runs, newest first (no lines)
  GET  /api/races/{rid}/route-runs/compare?a=&b=   how run b differs from run a
  GET  /api/races/{rid}/route-runs/{run_id}        one run, with its line
  POST /api/races/{rid}/route-runs/{run_id}/pin    {pinned: true|false}
"""
import contextlib
import fcntl
import json
import os
import threading
import time
import uuid

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from shared import race_def
from shared import routecompare as RC

from . import atomicio, store

router = APIRouter()

RUNS_DIR = os.path.join(os.environ.get("INGESTED_DIR", "/srv/ingested"), "routeruns")
KEEP = 10                       # newest runs kept per race and course, plus any pinned
NOT_FOUND = "No such route run. It may have been pruned."
COURSE_CHANGED = "course changed"

_LOCK = threading.Lock()


def _rid(race_id):
    return "".join(c for c in str(race_id or "").lower() if c.isalnum() or c in "_-") or "_none"


def _path(race_id):
    return os.path.join(RUNS_DIR, f"{_rid(race_id)}.json")


class Unreadable(Exception):
    """The race's run file is there but can't be read: never written over (it holds pins)."""
    plain = True


UNREADABLE = "Earlier runs for this race can't be read. Nothing was changed."


def _read(race_id, strict=False):
    """The race's runs. Only a missing file is empty. Any other read or parse error: `strict`
    (a writer) raises Unreadable, so a save never replaces runs and pins it couldn't read;
    a reader logs it and sees none."""
    try:
        with open(_path(race_id)) as f:
            d = json.load(f)
        if not (isinstance(d, dict) and isinstance(d.get("runs"), list)):
            raise ValueError("not a run file")
        return d
    except FileNotFoundError:
        return {"runs": []}
    except (OSError, ValueError) as exc:
        print(f"[routehistory] {_path(race_id)} unreadable: {type(exc).__name__}: {exc}",
              flush=True)
        if strict:
            raise Unreadable(UNREADABLE) from exc
        return {"runs": [], "unreadable": True}


@contextlib.contextmanager
def _locked(race_id):
    """One writer per race file: the thread lock for this process, a file lock for any other."""
    os.makedirs(RUNS_DIR, exist_ok=True)
    with _LOCK, open(_path(race_id) + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def prune(runs):
    """Per course: the newest KEEP runs, plus every pinned one. Order kept (newest first)."""
    runs = sorted(runs, key=lambda r: r.get("saved_at") or 0, reverse=True)
    seen, out = {}, []
    for r in runs:
        c = r.get("course_id")
        seen[c] = seen.get(c, 0) + 1
        if r.get("pinned") or seen[c] <= KEEP:
            out.append(r)
    return out


def _cycle(c):
    """'2026-12-13 06Z' -> '06Z'; an Open-Meteo cycle in words -> ''."""
    c = str(c or "")
    return c.split(" ")[-1] if c[:4].isdigit() and c.endswith("Z") else ""


def auto_name(run):
    """A run's name from its model cycles, boat and the settings that differ from the default:
    'GFS 06Z + HRRR 12Z · Boat · no waves'."""
    models = " + ".join(" ".join(x for x in (str(m.get("model") or "").upper(),
                                             _cycle(m.get("cycle"))) if x)
                        for m in run.get("models") or [] if m.get("model"))
    s = run.get("settings") or {}
    extra = []
    if s.get("use_waves") is False:
        extra.append("no waves")
    if s.get("use_current") is False:
        extra.append("no current")
    if s.get("avoid_land") is False:
        extra.append("no land check")
    if s.get("ensemble_members"):
        extra.append(f"ens {s['ensemble_members']}")
    if s.get("resolution") not in (None, "", "auto"):
        extra.append(str(s["resolution"]))
    if s.get("corrections"):
        extra.append("corrected")
    boat = (run.get("boat") or {}).get("name")
    return " · ".join(x for x in [models or "Route", boat] + extra if x)


def _compact_path(path):
    out = []
    for p in path or ():
        if p.get("lat") is None or p.get("lon") is None:
            continue
        out.append([round(float(p["lat"]), 5), round(float(p["lon"]), 5),
                    int(p["t"]) if p.get("t") is not None else None])
    return out


def snapshot(definition, course_id, result, settings=None, now=None):
    """The record kept for one route run (pure: no file)."""
    r = result or {}
    cid = r.get("course_id") or course_id
    b = r.get("boat") or {}
    run = {
        "run_id": f"{int(now or time.time())}-{uuid.uuid4().hex[:6]}",
        "saved_at": round(now or time.time(), 3),
        "race_id": (definition or {}).get("race_id"),
        "course_id": cid,
        "course_hash": race_def.course_hash(definition or {}, cid),
        "start_epoch": r.get("start_epoch"),
        "finish_epoch": r.get("finish_epoch"),
        "total_hours": r.get("total_hours"),
        "total_sailed_nm": r.get("total_sailed_nm"),
        "total_tacks": r.get("total_tacks"),
        "complete": r.get("complete", True),
        "degraded": bool(r.get("degraded")),
        "path": _compact_path(r.get("path")),
        "leg_end_idx": list(r.get("leg_end_idx") or []),
        "legs": [{"to": lg.get("to"), "minutes": lg.get("leg_minutes"),
                  "sailed_nm": lg.get("sailed_nm"), "tacks": lg.get("tacks"),
                  "point_of_sail": lg.get("point_of_sail"), "sail": lg.get("sail"),
                  "eta_epoch": lg.get("eta_epoch")} for lg in r.get("legs") or []],
        "models": [{"model": m.get("model"), "cycle": m.get("cycle")}
                   for m in ((r.get("windfield") or {}).get("models") or [])
                   if isinstance(m, dict) and m.get("model")],
        "boat": {"boat_id": b.get("boat_id"), "name": b.get("name"),
                 # the version read when the run started, if it is the boat the run routed on
                 "version": (settings or {}).get("boat_version")
                 if (settings or {}).get("boat_id") == b.get("boat_id") else None},
        "polar": r.get("polar"),
        "settings": dict(settings or {}),
        "pinned": False,
    }
    run["name"] = auto_name(run)
    return run


def record(definition, course_id, result, settings=None):
    """Save a finished route run; returns its run_id, or None when there is no route to keep.
    Never raises: a failed save must not cost the route."""
    try:
        if not (isinstance(result, dict) and result.get("available") and result.get("path")):
            return None
        run = snapshot(definition, course_id, result, settings)
        rid = run["race_id"]
        with _locked(rid):
            d = _read(rid, strict=True)
            d["race_id"] = rid
            d["runs"] = prune([run] + d["runs"])
            atomicio.write_json(_path(rid), d, separators=(",", ":"))
        return run["run_id"]
    except Exception as exc:  # noqa: BLE001
        print(f"[routehistory] save failed: {type(exc).__name__}: {exc}", flush=True)
        return None


def unreadable(race_id):
    return bool(_read(race_id).get("unreadable"))


def runs(race_id, course_id=None):
    out = _read(race_id)["runs"]
    return [r for r in out if course_id in (None, "") or r.get("course_id") == course_id]


def get(race_id, run_id):
    return next((r for r in _read(race_id)["runs"] if r.get("run_id") == run_id), None)


def set_pinned(race_id, run_id, pinned):
    """Pin or unpin a run; an unpinned run beyond the newest KEEP goes at once. → the run or None."""
    with _locked(race_id):
        d = _read(race_id, strict=True)
        hit = next((r for r in d["runs"] if r.get("run_id") == run_id), None)
        if not hit:
            return None
        hit["pinned"] = bool(pinned)
        d["runs"] = prune(d["runs"])
        atomicio.write_json(_path(race_id), d, separators=(",", ":"))
        return hit


def summary(run, current_hash=None):
    """A run for the list: no line, plus `course_changed` against today's course."""
    out = {k: v for k, v in run.items() if k not in ("path", "leg_end_idx")}
    out["course_changed"] = bool(current_hash and run.get("course_hash")
                                 and run["course_hash"] != current_hash)
    if out["course_changed"]:
        out["label"] = COURSE_CHANGED
    return out


def _current_hash(race_id, course_id):
    d = store.get_race(race_id)
    return race_def.course_hash(d, course_id) if d else None


# ---- endpoints ---------------------------------------------------------------------------------

@router.get("/api/races/{rid}/route-runs")
def list_runs(rid: str, course_id: str = ""):
    rs = runs(rid, course_id or None)
    hashes = {}
    out = []
    for r in rs:
        c = r.get("course_id")
        if c not in hashes:
            hashes[c] = _current_hash(rid, c)
        out.append(summary(r, hashes[c]))
    res = {"race_id": rid, "keep": KEEP, "runs": out}
    if not out and unreadable(rid):
        res["note"] = UNREADABLE
    return res


@router.get("/api/races/{rid}/route-runs/compare")
def compare_runs(rid: str, a: str = "", b: str = ""):
    ra, rb = get(rid, a), get(rid, b)
    if not ra or not rb:
        return JSONResponse({"detail": NOT_FOUND}, status_code=404)
    return dict(RC.compare(ra, rb), a=a, b=b)


@router.get("/api/races/{rid}/route-runs/{run_id}")
def get_run(rid: str, run_id: str):
    r = get(rid, run_id)
    if not r:
        return JSONResponse({"detail": NOT_FOUND}, status_code=404)
    return dict(r, **{k: v for k, v in summary(r, _current_hash(rid, r.get("course_id"))).items()
                      if k in ("course_changed", "label")})


@router.post("/api/races/{rid}/route-runs/{run_id}/pin")
def pin_run(rid: str, run_id: str, body: dict = None):
    try:
        r = set_pinned(rid, run_id, (body or {}).get("pinned", True))
    except Unreadable as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    if not r:
        return JSONResponse({"detail": NOT_FOUND}, status_code=404)
    return summary(r, _current_hash(rid, r.get("course_id")))

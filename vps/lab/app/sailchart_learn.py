"""The sail chart from our own sailing (#501 part 4): sail tests, proposals, Accept / Reject.

Same rule as the learning loop (learning.py): the record PROPOSES, a person decides, and every
decision is kept. The steady stretches come from the boat log through the Polar tab's own reading
of it (obspolar.windows / read_window / sample, so the trust gate, the TWA floor and the kite gate
are one implementation) and app/sailtests.py does the maths. Proposals are rows in the learning
archive (`sail_chart_proposals`):

    proposed -> applied     a person accepted: the edit was saved as a NEW chart version
             -> rejected    a person rejected: the same proposal stays away until it has GROW
                            more stretches behind it
             -> superseded  a newer look at the record replaced it, unseen

Accepting goes through the chart's own save (sailchart.save_chart), so it is a new version with
the stale-page check, and a race's locked copy is never touched (a lock is a frozen copy on the
race). Nothing here writes to the boat any other way.

Endpoints:
  GET  /api/boats/{bid}/sail-chart/learn        the last look: races, stretches, cells, proposals
  POST /api/boats/{bid}/sail-chart/learn        look again {recordings?: [...], refresh?: bool}
  POST /api/sail-chart/proposals/{pid}/accept   {note?}
  POST /api/sail-chart/proposals/{pid}/reject   {note?}
"""
import json
import os
import re
import sqlite3
import threading
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from shared import polar as SPOL

from . import atomicio, boats, learning, obspolar, sailchart, sessionboat
from . import sailtests as ST

router = APIRouter()

NO_CHART = "Save a chart first. Then we can compare it with our sailing."
NO_POLAR = "No polar for this boat, so no % of target and no proposals."
CHANGED = "The chart changed since this proposal. Look again."


# ---------------------------------------------------------------------------------- the store

def _conn():
    os.makedirs(os.path.dirname(learning.LEARNING_DB), exist_ok=True)
    c = sqlite3.connect(learning.LEARNING_DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS sail_chart_proposals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at REAL, boat_id TEXT, status TEXT, kind TEXT, key TEXT, n INTEGER,
        chart_version INTEGER, text TEXT, proposal_json TEXT, recordings_json TEXT,
        decided_at REAL, decided_note TEXT, applied_version INTEGER)""")
    return c


def _row(r):
    d = dict(r)
    d["proposal"] = json.loads(d.pop("proposal_json") or "{}")
    d["recordings"] = json.loads(d.pop("recordings_json") or "null")
    return d


def get_proposal(pid):
    c = _conn()
    try:
        r = c.execute("SELECT * FROM sail_chart_proposals WHERE id=?", (pid,)).fetchone()
        return _row(r) if r else None
    finally:
        c.close()


def list_proposals(boat_id, status=None, limit=50):
    c = _conn()
    try:
        q, args = "SELECT * FROM sail_chart_proposals WHERE boat_id=?", [boat_id]
        if status:
            q += " AND status=?"
            args.append(status)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [_row(r) for r in c.execute(q, args).fetchall()]
    finally:
        c.close()


def _decide(pid, status, note="", applied_version=None, frm="proposed"):
    """Move proposal `pid` from status `frm` to `status` in ONE statement -> True when this call
    made the move. Two decisions at once: only one finds it still `frm`."""
    c = _conn()
    try:
        cur = c.execute("UPDATE sail_chart_proposals SET status=?, decided_at=?, decided_note=?, "
                        "applied_version=? WHERE id=? AND status=?",
                        (status, time.time(), note or "", applied_version, pid, frm))
        c.commit()
        return cur.rowcount == 1
    finally:
        c.close()


# One accept at a time in this process: the claim, the chart save and the result together.
_ACCEPT_LOCK = threading.Lock()
DECIDING = "deciding"


# ------------------------------------------------------------------------ stretches (cached)

def _cache(bid):
    return os.path.join(os.path.dirname(learning.LEARNING_DB),
                        f"sail_stretches.{re.sub(r'[^A-Za-z0-9_-]', '', bid)}.json")


def collect(bid):
    """Every steady stretch in this boat's recordings -> the artifact (slow: reads each race from
    the agent). Windows the Polar tab skips are skipped and said; a window that overlaps one
    already read adds only stretches that don't overlap."""
    races, stretches, seen = [], [], []
    done = set()
    for win in obspolar.windows(bid):
        s, rec = win["session"], win["recording"]
        meta = {"recording": rec, "name": s.get("name"), "race_id": s.get("race_id")}
        if win.get("skipped"):
            races.append(dict(meta, skipped=win["skipped"]))
            continue
        if win["wkey"] in done:
            continue
        done.add(win["wkey"])
        r, _trust, fixes, refused = obspolar.read_window(win["window"])
        found, counts = ST.find_stretches(fixes, r.get("sail_log"), recording=rec,
                                          stride=obspolar._stride_s(r.get("fixes") or []))
        kept = [x for x in found if not any(x["t0"] <= b and a <= x["t1"] for a, b in seen)]
        seen += [(x["t0"], x["t1"]) for x in kept]
        stretches += kept
        races.append(dict(meta, hours=(win["window"] or {}).get("hours"), stretches=len(kept),
                          seconds=round(sum(x["seconds"] for x in kept)),
                          refused_by_trust=refused, sail_taps=len(r.get("sail_log") or []),
                          counts=counts))
    return {"generated_at": time.time(), "version": ST.VERSION, "boat_id": bid,
            "races": races, "stretches": stretches}


def build(bid, force=False):
    """The cached stretches artifact; recomputed when asked, when older code built it, or when
    sessions moved between boats since. A failed refresh keeps the last good one and says so."""
    path = _cache(bid)
    art = None
    try:
        with open(path) as fh:
            art = json.load(fh)
    except (OSError, ValueError):
        pass
    rev = sessionboat.revision()
    if art and not force and art.get("version") == ST.VERSION and art.get("session_rev") == rev:
        return art
    try:
        new = collect(bid)
    except Exception as exc:
        if art:
            return dict(art, refresh_error=f"{type(exc).__name__}: {exc}")
        return {"races": [], "stretches": [], "error": f"Couldn't read the boat log: {exc}"}
    new["session_rev"] = rev
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomicio.write_json(path, new)
    return new


def _cached(bid):
    try:
        with open(_cache(bid)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------------------ the look

def _target_fn(boat):
    from . import polars as POL
    block = boats.polar_for(boat)
    if not block:
        return None
    env = POL.polars_stw(block)
    return (lambda tws, twa: SPOL.target(env, tws, twa)) if env else None


def _chart(boat):
    c = boat.get("sail_chart")
    return c if isinstance(c, dict) and c.get("sails") else None


def _view(boat, art, recordings):
    """Scored stretches, cells and the proposals' maths for `recordings` (None: all)."""
    chart = _chart(boat) or {"sails": []}
    names = [s["name"] for s in chart["sails"]]
    st = [s for s in (art or {}).get("stretches") or ()
          if recordings is None or learning.selects(s.get("recording"), recordings)]
    tf = _target_fn(boat)
    scored = ST.score(st, tf, names, boat)
    return chart, scored, ST.cells(scored)


def refresh_proposals(bid, recordings=None, art=None):
    """Look at the record again against the boat's chart now: the open proposals are superseded
    and the new ones filed, leaving out what a person rejected unless its evidence grew."""
    boat = boats.get_boat(bid)
    art = art if art is not None else (_cached(bid) or {"stretches": []})
    chart, scored, _cells = _view(boat, art, recordings)
    found = ST.propose(scored, chart) if _chart(boat) else []
    rejected = [{"key": r["key"], "n": r["n"]} for r in list_proposals(bid, "rejected", 500)]
    found = [p for p in found if not ST.suppressed(p, rejected)]
    names = sailchart._names(boat)
    for p in found:      # what Accept would do, in full, shown before anyone presses it
        p["preview"] = ST.preview(chart, p, names)
    now = time.time()
    c = _conn()
    try:
        c.execute("UPDATE sail_chart_proposals SET status='superseded', decided_at=? "
                  "WHERE boat_id=? AND status='proposed'", (now, bid))
        for p in found:
            c.execute("""INSERT INTO sail_chart_proposals (created_at, boat_id, status, kind, key,
                n, chart_version, text, proposal_json, recordings_json)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                      (now, bid, "proposed", p["kind"], p["key"], p["n"], chart.get("version"),
                       p["text"], json.dumps(p), json.dumps(recordings)))
        c.commit()
    finally:
        c.close()
    return found


def _out(bid, art, recordings):
    boat = boats.get_boat(bid)
    chart, scored, cells = _view(boat, art, recordings)
    ver = chart.get("version")
    open_ = [dict(r, stale=r["chart_version"] != ver) for r in list_proposals(bid, "proposed")]
    decided = [r for r in list_proposals(bid, limit=40) if r["status"] in ("applied", "rejected")]
    for r in open_ + decided:
        r.pop("recordings", None)
    used = [s for s in scored if s.get("sail") and s.get("cell")]
    notes = []
    if not _chart(boat):
        notes.append(NO_CHART)
    if _target_fn(boat) is None:
        notes.append(NO_POLAR)
    return {"boat_id": bid, "built": art is not None and "generated_at" in art,
            "generated_at": (art or {}).get("generated_at"),
            "error": (art or {}).get("error") or (art or {}).get("refresh_error"),
            "races": (art or {}).get("races") or [], "recordings": recordings,
            "chart_version": ver,
            "stretches": [{k: s.get(k) for k in ("recording", "t0", "seconds", "tws", "twa", "stw",
                                                 "config", "sail", "pct", "cell")} for s in scored],
            "counts": {"stretches": len(scored), "used": len(used),
                       "two_sails_one_slot": sum(1 for s in scored if s.get("config") and not s.get("sail")),
                       "off_grid": sum(1 for s in scored if s.get("sail") and not s.get("cell"))},
            "cells": cells, "proposals": open_, "decided": decided,
            "rules": {"min_seconds": ST.MIN_SECONDS, "max_seconds": ST.MAX_SECONDS,
                      "min_stretches": ST.MIN_STRETCHES, "min_side_s": ST.MIN_SIDE_S,
                      "deadband_pct": ST.DEADBAND_PCT, "grow": ST.GROW},
            "notes": notes}


def _recordings(raw):
    """A recordings list from a request: None (all) or a list of window starts."""
    if raw is None or raw == "" or raw == "all":
        return None
    if isinstance(raw, str):
        raw = raw.split(",")
    out = []
    for x in raw if isinstance(raw, list) else ():
        try:
            out.append(float(x))
        except (TypeError, ValueError):
            continue
    return out


@router.get("/api/boats/{bid}/sail-chart/learn")
def get_learn(bid: str, recordings: str = None):
    if not boats.get_boat(bid):
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    return _out(bid, _cached(bid), _recordings(recordings))


@router.post("/api/boats/{bid}/sail-chart/learn")
def post_learn(bid: str, body: dict = None):
    """Look again: read the record (cached unless `refresh`), score it, file new proposals."""
    if not boats.get_boat(bid):
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    body = body or {}
    recs = _recordings(body.get("recordings"))
    art = build(bid, bool(body.get("refresh")))
    refresh_proposals(bid, recs, art)
    return _out(bid, art, recs)


@router.post("/api/sail-chart/proposals/{pid}/accept")
def accept(pid: int, body: dict = None):
    """A person accepts: the edit is made on the boat's chart as it is now and saved as a new
    version (the chart's own save, with its base-version check: never a race's locked copy).

    The proposal is CLAIMED first (proposed -> deciding, one statement), under a lock held
    through the save, so two clicks can't both save or end it in two states. Refused when the
    chart moved on since the proposal, the redraw differs from what the page showed, or it can't
    be drawn without adding ground nobody proposed; the claim is then let go."""
    note = str((body or {}).get("note") or "")[:500]
    with _ACCEPT_LOCK:
        p = get_proposal(pid)
        if not p:
            return JSONResponse({"detail": "unknown proposal"}, status_code=404)
        if not _decide(pid, DECIDING, note):
            cur = get_proposal(pid) or p
            return JSONResponse({"detail": f"This proposal is already {cur['status']}."},
                                status_code=409)
        done = False
        try:
            r = _accept(p)
            done = not isinstance(r, JSONResponse)
            if done:
                _decide(pid, "applied", note, r["version"], frm=DECIDING)
        finally:
            if not done:
                _decide(pid, "proposed", "", None, frm=DECIDING)
    if done:             # the chart moved on: look again against the new version
        refresh_proposals(p["boat_id"], p.get("recordings"))
    return r


def _accept(p):
    boat = boats.get_boat(p["boat_id"])
    chart = _chart(boat or {})
    if not chart:
        return JSONResponse({"detail": NO_CHART}, status_code=400)
    if chart.get("version") != p["chart_version"]:
        return JSONResponse({"detail": CHANGED}, status_code=409)
    names = sailchart._names(boat)
    pv = ST.preview(chart, p["proposal"], names)
    if pv["problem"]:
        return JSONResponse({"detail": pv["problem"]}, status_code=400)
    if pv != (p["proposal"].get("preview") or pv):
        return JSONResponse({"detail": CHANGED}, status_code=409)
    sails, _problem, _change = ST.apply_edit(chart, p["proposal"].get("edit"), names)
    r = sailchart.save_chart(p["boat_id"], {"chart": {"sails": sails, "from": "edit"},
                                            "base_version": chart.get("version")})
    if isinstance(r, JSONResponse):
        return r
    ver = (r.get("chart") or {}).get("version")
    return {"ok": True, "chart": r.get("chart"), "version": ver, "note": f"Saved as v{ver}."}


@router.post("/api/sail-chart/proposals/{pid}/reject")
def reject(pid: int, body: dict = None):
    """A person rejects: kept as rejected, so the same proposal stays away until GROW more
    stretches stand behind it. One statement claims it: a proposal being accepted or already
    decided is refused."""
    note = str((body or {}).get("note") or "")[:500]
    p = get_proposal(pid)
    if not p:
        return JSONResponse({"detail": "unknown proposal"}, status_code=404)
    if not _decide(pid, "rejected", note):
        cur = get_proposal(pid) or p
        return JSONResponse({"detail": f"This proposal is already {cur['status']}."},
                            status_code=409)
    return {"ok": True}

"""C4 Performance Lab — cloud service (Lab-0).

The browser-based, between-races side of the project: PREP (ingest race docs → RaceDefinition →
review → gameplan → lock-in & deploy) and DEBRIEF (learning loop). Shared team login; the static
shell is public, the /api/* data routes are gated. This service both serves the Lab web app and
exposes the race-library API. The race-day ONBOARD console is a separate, deliberately-simple
surface (pi/console) — not this.

Slice 1: shared-password auth + the race library (list / get / validate) + the web shell. Next:
the dual-input ingestion (auto-find URL / paste-link / upload PDF → Opus extraction → review).
"""
import contextlib
import datetime
import functools
import inspect
import json
import math
import os
import re
import threading
import time

from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from shared import race_def, boat_profile
from . import atomicio, auth, store, extract, boats, labstate, feedback, pbstore, deploy, monitor, judge, track, learning, fleetimport, report, retro, retrostore, trackers, share, racestart, sessionboat, racematch

INGESTED_DIR = os.environ.get("INGESTED_DIR", "/srv/ingested")

app = FastAPI(title="C4 Performance Lab", version="0.1.0")

from . import replay as _replay  # noqa: E402 — debrief replay + strip chart (#373/#374)
app.include_router(_replay.router)
from . import sailchart as _sailchart  # noqa: E402 — the sail crossover chart (#501)
app.include_router(_sailchart.router)
from . import sailchart_learn as _sailchart_learn  # noqa: E402 — the chart from our sailing (#501)
app.include_router(_sailchart_learn.router)
from . import routehistory as _routehistory  # noqa: E402 — every route run, kept + compared (#478)
app.include_router(_routehistory.router)

from .optimizer import CourseTooWide  # noqa: E402


@app.exception_handler(CourseTooWide)
async def _course_too_wide(_request, exc):
    """#444: a course wider than half the globe is refused in plain words, from any endpoint."""
    return JSONResponse({"detail": str(exc)}, status_code=400)

# gzip the static shell + JSON responses (app.js alone is ~175 KB raw / ~49 KB gzipped — the Lab
# is used over hotel Wi-Fi and Starlink; optimize results are large JSON too)
app.add_middleware(GZipMiddleware, minimum_size=1024)

# CORS so the crew dashboard (c4.racertracer.net) can POST feedback to the Lab's issue endpoint
# cross-origin. Other /api routes stay team-token-gated regardless; this only adds the headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("FEEDBACK_ALLOW_ORIGINS",
        "https://c4.racertracer.net,https://lab.racertracer.net,http://localhost:8091").split(","),
    allow_methods=["POST", "OPTIONS"], allow_headers=["*"])


@app.middleware("http")
async def gate(request: Request, call_next):
    """Gate /api/* behind the shared team token; the static shell + non-API paths stay open."""
    p = request.url.path
    if request.method == "OPTIONS" or p in auth.OPEN_PATHS or not p.startswith("/api/"):
        return await call_next(request)
    header = request.headers.get("authorization", "")
    tok = header[7:] if header.lower().startswith("bearer ") else None
    if not (auth.verify_token(tok) or (request.method == "GET" and auth.machine_ok(p, tok))):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)


@app.post("/api/auth")
async def authenticate(body: dict):
    if not auth.check_password((body or {}).get("password")):
        return JSONResponse({"detail": "invalid password"}, status_code=401)
    return {"token": auth.issue_token()}


def web_version(web_dir=None):
    """A short hash of every file in the Lab's web shell (#325). An open Lab tab compares it with
    the one it loaded with and offers a reload after a deploy."""
    import hashlib
    root = web_dir or os.environ.get("WEB_DIR", "/srv/web")
    h = hashlib.sha256()
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            fp = os.path.join(base, name)
            try:
                with open(fp, "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            h.update(os.path.relpath(fp, root).encode() + b"\0" + data + b"\0")
    return h.hexdigest()[:12]


WEB_VERSION = web_version()        # once, at startup: the files don't change under a running Lab


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "c4-performance-lab", "web": WEB_VERSION}


@app.get("/api/feedback")
def feedback_status():
    """Whether the feedback widget can file issues (the GitHub token is set) + the target repo."""
    return {"configured": feedback.configured(), "repo": feedback.REPO}


@app.post("/api/feedback")
async def submit_feedback(body: dict, request: Request):
    """Crew bug report / feature request → a GitHub issue on the monorepo. Open (no team login) so
    the c4 crew dashboard can use it too; validated + rate-limited server-side."""
    body = body or {}
    ctx = dict(body.get("context") or {})
    ctx.setdefault("userAgent", request.headers.get("user-agent", ""))
    ctx.setdefault("reportedAt", datetime.datetime.now(datetime.timezone.utc).isoformat())
    res = await run_in_threadpool(feedback.create_issue, body.get("type"), body.get("title"),
                                  body.get("body"), body.get("source", ""), ctx)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


# One lock per race around every read-edit-write of its file (#551 review). _write_race takes it
# for its own read of the stored copy (to keep the fields other routes own); a route that reads the
# race, edits it and writes it back holds it for the whole stretch (`_race_rmw`), so a course save
# and a waypoint edit (or a stations save, a chart override...) landing together both survive.
# Re-entrant: a route holding it can call _write_race. Never held across an await.
_RACE_LOCKS = {}
_RACE_LOCKS_GUARD = threading.Lock()


def _race_key(rid):
    return re.sub(r"[^a-z0-9_-]", "", str(rid or "").lower())


def race_write_lock(rid):
    with _RACE_LOCKS_GUARD:
        return _RACE_LOCKS.setdefault(_race_key(rid), threading.RLock())


def _race_rmw(fn):
    """Route decorator: the whole route runs under the race's write lock (its first argument is the
    race id). The routes it wraps don't await, so an async one holds it only while it runs."""
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def run_async(rid: str, *a, **k):
            with race_write_lock(rid):
                return await fn(rid, *a, **k)
        return run_async

    @functools.wraps(fn)
    def run(rid: str, *a, **k):
        with race_write_lock(rid):
            return fn(rid, *a, **k)
    return run



@app.get("/api/races")
def races():
    return {"races": store.list_races()}


@app.get("/api/races/{rid}")
def race(rid: str):
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "not found"}, status_code=404)
    # when it was last saved, for the Fleet "saved" pill (#570); read-only, never stored
    return {**d, "saved_at": store.race_saved_at(rid)}


@app.get("/api/races/{rid}/start")
def race_start_default(rid: str):
    """What a blank Gameplan Start routes from for this race, and the plain-words reason (#92)."""
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "not found"}, status_code=404)
    return racestart.resolve(d, None)


@app.get("/api/races/{rid}/validate")
def validate(rid: str):
    from shared.race_def import validate as _validate
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "not found"}, status_code=404)
    errors, warnings = _validate(d)
    return {"errors": errors, "warnings": warnings}


@app.post("/api/watchplan/generate")
def watchplan_generate(body: dict):
    """Emit watch blocks from a pattern (shared/watchplan.py — the SAME generator the tests
    exercise, so the Lab editor and the onboard resolver can't drift). Body: {anchor: epoch,
    total_hours, pattern: name|[hours], first_on?}. The client lays the blocks into
    definition.watch_plan and hand-edits from there."""
    from shared import watchplan
    body = body or {}
    blocks = watchplan.generate(body.get("anchor"), body.get("total_hours"),
                                body.get("pattern"), body.get("first_on") or "A")
    return {"blocks": blocks, "patterns": sorted(watchplan.PATTERNS)}


def _today():
    return datetime.date.today().isoformat()


def _drafted(definition):
    """Validate a draft RaceDefinition and return it with its validation for the review step."""
    errors, warnings = race_def.validate(definition)
    # the saved race this re-read most likely updates (its id may differ): the review offers it
    return {"definition": definition, "errors": errors, "warnings": warnings,
            "match": racematch.find(definition, store.race_idents())}


def _ingest_fail(exc):
    """IngestError messages are already plain; anything else gets a short prefix."""
    msg = str(exc) if isinstance(exc, extract.IngestError) else f"ingest failed: {exc}"
    return JSONResponse({"detail": msg}, status_code=502)


def _build_draft(docs, sources, skipped, progress=None):
    """skipped = plain messages for documents that couldn't be loaded (the rest go ahead)."""
    if not docs:
        raise extract.IngestError(" ".join(skipped) if skipped else "No documents to read.")
    notes = [f"{m} The draft was built WITHOUT it." for m in skipped]
    definition = extract.extract_race_definition(docs, _today(), notes, on_progress=progress)
    prov = definition.setdefault("provenance", {})
    prov["sources"] = sources + (prov.get("sources") or [])
    # what the AI did NOT read travels with the definition (saved with it, listed first by
    # validate until dismissed in the review), not just in this response
    prov["ingest_notes"] = [{"text": n, "acknowledged": False} for n in notes]
    return _drafted(definition)


def _ingest_urls(urls, progress=None):
    """URLs → a draft (the whole ingest, blocking). A link that won't download doesn't sink the
    rest: the draft is built from the others and the review names the one skipped."""
    say = progress or (lambda m: None)
    docs, sources, skipped = [], [], []
    for i, u in enumerate(urls, 1):
        say(f"Reading documents… ({i} of {len(urls)}) {extract.doc_label(u)}")
        try:
            doc = extract.load_url(u)
        except extract.IngestError as exc:
            skipped.append(str(exc))
            continue
        docs.append(doc)
        sources.append({"label": doc["label"], "url": u, "retrieved": _today()})
        sources += [{"label": e["label"], "url": e["url"], "retrieved": _today()}
                    for e in doc.get("embedded") or []]
    return _build_draft(docs, sources, skipped, progress)


def _ingest_files(files, progress=None):
    """[(filename, bytes)] → a draft (blocking)."""
    say = progress or (lambda m: None)
    docs, sources, skipped = [], [], []
    for i, (name, raw) in enumerate(files, 1):
        say(f"Reading documents… ({i} of {len(files)}) {name}")
        try:
            docs.append(extract.load_pdf(name, raw))
        except extract.IngestError as exc:
            skipped.append(str(exc))
            continue
        sources.append({"label": name, "url": "(uploaded)", "retrieved": _today()})
    return _build_draft(docs, sources, skipped, progress)


def _plain_ingest_error(exc) -> str:
    return str(exc) if isinstance(exc, extract.IngestError) else f"ingest failed: {exc}"


@app.post("/api/ingest/discover")
async def ingest_discover(body: dict):
    """Auto-find: scrape a race page for candidate document PDF links."""
    url = (body or {}).get("url", "").strip()
    if not url:
        return JSONResponse({"detail": "url required"}, status_code=400)
    try:
        return {"candidates": await run_in_threadpool(extract.discover_pdfs, url)}
    except extract.IngestError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=502)
    except Exception as exc:
        return JSONResponse({"detail": f"discover failed: {exc}"}, status_code=502)


@app.post("/api/ingest")
async def ingest_urls(body: dict):
    """Ingest from document URLs in ONE request (kept for scripts; the Lab page uses the
    background job below, which can't hit the gateway's ~300 s request cap)."""
    urls = [u.strip() for u in (body or {}).get("urls", []) if u and u.strip()]
    if not urls:
        return JSONResponse({"detail": "urls required"}, status_code=400)
    try:
        return await run_in_threadpool(_ingest_urls, urls)
    except Exception as exc:
        return _ingest_fail(exc)


@app.post("/api/ingest/upload")
async def ingest_upload(files: list[UploadFile] = File(...)):
    """Ingest uploaded PDF(s) in ONE request (kept for scripts; the page uses the job below)."""
    if not files:
        return JSONResponse({"detail": "no files"}, status_code=400)
    try:
        got = [(f.filename, await f.read()) for f in files]
        return await run_in_threadpool(_ingest_files, got)
    except Exception as exc:
        return _ingest_fail(exc)


# ---- Ingest as a background job (same pattern as /api/debrief/run + /run/status) ----------
# A big document set takes minutes (Bayview NOR+SER+SI: 164 s) against the gateway's 300 s cap.
# POST starts the job and returns its job_id; the page polls the status with that id. The jobs
# registry is in memory, so after a Lab restart the id is unknown → "interrupted", not a spinner.
INGEST_INTERRUPTED = "Reading stopped. Run it again."
INGEST_BUSY = "Already reading another race. Wait for it to finish, then try again."
# Finished ingests by job_id, kept apart from the single-flight job slot: starting the next ingest
# clears that slot, and a draft that cost $1-4 must still reach the page that asked for it.
_INGEST_DONE: dict = {}          # job_id -> {"state": "done", "result", "progress", "finished_at"}
_INGEST_DONE_LOCK = threading.Lock()
INGEST_KEEP_S, INGEST_KEEP_N = 3600, 10


def _keep_ingest(job_id, entry):
    now = time.time()
    with _INGEST_DONE_LOCK:
        _INGEST_DONE[job_id] = dict(entry, finished_at=now)
        for k in [k for k, v in _INGEST_DONE.items() if now - v["finished_at"] > INGEST_KEEP_S]:
            del _INGEST_DONE[k]
        while len(_INGEST_DONE) > INGEST_KEEP_N:          # oldest first (insertion order)
            del _INGEST_DONE[next(iter(_INGEST_DONE))]


def _kept_ingest(job_id):
    with _INGEST_DONE_LOCK:
        e = _INGEST_DONE.get(job_id)
        if e and time.time() - e["finished_at"] > INGEST_KEEP_S:
            del _INGEST_DONE[job_id]
            e = None
        return dict(e) if e else None


def _start_ingest(fn, arg, kind):
    import uuid
    from . import jobs
    job_id = uuid.uuid4().hex[:12]

    said = []

    def _work(progress):
        def say(m):
            said.append(str(m))
            progress(m)
        try:
            result = fn(arg, say)
        except Exception as exc:  # noqa: BLE001 — the page shows one plain sentence
            result = {"detail": _plain_ingest_error(exc)}
        _keep_ingest(job_id, {"state": "done", "job_id": job_id, "kind": kind,
                              "result": result, "progress": said[-12:]})
        return result

    started = jobs.start("ingest", _work, result_key="result", meta={"job_id": job_id,
                                                                     "kind": kind})
    if not started.get("ok"):
        return JSONResponse({"ok": False, "detail": INGEST_BUSY}, status_code=409)
    return {"ok": True, "job_id": job_id, "state": "running"}


@app.post("/api/ingest/run")
async def ingest_run(body: dict):
    """Start ingesting document URLs as a background job → {job_id}."""
    urls = [u.strip() for u in (body or {}).get("urls", []) if u and u.strip()]
    if not urls:
        return JSONResponse({"detail": "urls required"}, status_code=400)
    return _start_ingest(_ingest_urls, urls, "urls")


@app.post("/api/ingest/run/upload")
async def ingest_run_upload(files: list[UploadFile] = File(...)):
    """Start ingesting uploaded PDF(s) as a background job → {job_id}."""
    if not files:
        return JSONResponse({"detail": "no files"}, status_code=400)
    got = [(f.filename, await f.read()) for f in files]
    return _start_ingest(_ingest_files, got, "upload")


@app.get("/api/ingest/run/status")
async def ingest_run_status(job_id: str = ""):
    """{state: running|done|error, progress, result?, error?} for the job with this id. The
    result is the same {definition, errors, warnings} the one-request endpoints return, or
    {detail} with the plain failure."""
    from . import jobs
    kept = _kept_ingest(job_id) if job_id else None
    if kept:
        return kept
    st = jobs.status("ingest")
    if job_id and st.get("job_id") != job_id:
        return {"state": "error", "job_id": job_id, "error": INGEST_INTERRUPTED}
    if st.get("state") == "error":
        st["error"] = f"Reading failed ({st.get('error')}). Run it again."
    return st


@app.post("/api/geocode")
async def geocode_ep(body: dict):
    """Place name → candidate coordinates (Nominatim), for the human to confirm during review."""
    q = (body or {}).get("q", "").strip()
    if not q:
        return JSONResponse({"detail": "q required"}, status_code=400)
    try:
        return {"results": await run_in_threadpool(extract.geocode, q)}
    except Exception as exc:
        return JSONResponse({"detail": f"geocode failed: {exc}"}, status_code=502)


@app.get("/api/models")
def models():
    """Available weather models for the optimizer (Lab-1)."""
    from .wind import available_models
    from .wind.models import DEFAULT_MODELS
    return {"models": _with_cycles(available_models()), "default": list(DEFAULT_MODELS)}


def _with_cycles(models):
    """Each model's newest run a route would ask for now ("cycle", UTC), so Find route can show the
    run's age before any route exists (#581). A clock sum (cycle hours + posting lag), no download;
    a route still falls back to the run before when the newest isn't posted yet."""
    from .wind.models import MODELS
    out = {}
    for name, info in models.items():
        info = dict(info)
        if getattr(MODELS.get(name), "OM_MODEL", None):
            # Open-Meteo sources (ICON, GEM, RRFS) take whatever run Open-Meteo has; the clock
            # rule would guess a run we can't confirm, so show no age (Codex #613).
            out[name] = info
            continue
        try:
            info["cycle"] = MODELS[name].pick_cycle().strftime("%Y-%m-%dT%H:%MZ")
        except Exception:   # noqa: BLE001 — a model without a clock rule just shows no age
            pass
        out[name] = info
    return out


def chart_source():
    """The active chart/obstacle source — labstate override, else the COASTLINE_SOURCE env default."""
    from .geo import obstacles
    return (labstate.get("coastline_source") or obstacles.COASTLINE_SOURCE or "natural_earth").lower()


def _playbook_chart():
    """The chart and no-go depth a playbook routes on, snapshot when synthesis starts (#149): the
    Lab's chart source and the active boat's draft + margin, the same two the Gameplan uses and
    Deploy sends to the Orin."""
    return {"source": chart_source(), "safety_depth": boats.safety_depth_m(boats.active_boat())}


def _active_jibs():
    """The active boat's upwind jib change-down bands (J1/J2/J3 by TWS) — drives the per-leg jib
    in the route/playbook. Empty if the boat doesn't carry them (→ the generic J1)."""
    return boats.jib_crossovers(boats.active_boat())     # the sail chart's (#544)


def _boat_snapshot():
    """The active boat and ITS polar, read once together (#303): a playbook job is labelled with,
    and routed on, the same boat even if the selection changes while it runs."""
    b = boats.active_boat() or {}
    return {"boat": b, "boat_polar": boats.polar_for(b)}


def _active_sails():
    """The active boat's Code 0 band + main reef points (crew label overlays, not in the cert)."""
    return boats.active_sail_config()


def _active_adjustments():
    """The active boat's human-APPROVED refined-polar overlay (Lab-4) — applied to the optimizer's
    polars. Empty until a learning proposal is approved (→ routes on the raw ORC cert)."""
    return boats.active_polar_adjustments()


def _active_wave():
    """The active boat's human-APPROVED sea-state degradation coefficients (Lab-4 calibration), or None
    → the optimizer uses the conservative ROUTE_WAVE_* env priors."""
    return boats.active_wave_coeffs()


def _run_optimize(definition, course_id, start_epoch, model_names, ensemble_members, avoid=True,
                  per_model=False, resolution="auto", use_waves=True, use_current=True,
                  on_progress=None, corrections=None, criticality=False):
    """Blocking: build the multi-model wind field, route the course, write the briefing.
    `on_progress(msg)` (optional) mirrors the log lines out live — the background-job status
    endpoint serves them so the UI can show which weather source it's waiting on. The run itself
    is `routerun.run_course`, shared with the boat's onboard re-route (pi/orin/reroute); the Lab
    supplies its active boat and chart source."""
    from . import coursecheck, routerun
    why = coursecheck.refusal(definition, course_id)       # #370: before any weather download
    if why:
        return {"available": False, "note": why,
                "skipped_marks": coursecheck.missing(definition, course_id)}
    from . import sailchart
    boat = boats.active_boat()
    r = routerun.run_course(definition, course_id, start_epoch, model_names,
                            ensemble_members=ensemble_members, avoid=avoid, per_model=per_model,
                            resolution=resolution, use_waves=use_waves, use_current=use_current,
                            on_progress=on_progress, boat=boat,
                            chart_source=chart_source(), corrections=corrections,
                            criticality=criticality,
                            # #501: the race's locked sail chart for this boat, else the boat's
                            # current one, and its cost
                            sail_chart=sailchart.route_chart_for(definition, boat),
                            chart_compare=True)
    return _no_route_if_nothing_routed(r)


# the route stats a run that reached no mark must not show ("0 hours", #370)
_ROUTE_STATS = ("total_minutes", "total_hours", "total_sailed_nm", "total_direct_nm",
                "total_tacks", "total_peels", "finish_epoch", "briefing")


def _no_route_if_nothing_routed(r):
    """A Gameplan run that reached no mark (the start or the first mark blocked on the chart, or
    the first leg stalled) is no route (#370): before, it came back as a route of 0 hours with the
    reason in a banner under it. The reason becomes the note; the route checks stay, so the
    Override button still shows. The Orin's re-route keeps the optimizer's own shape."""
    if not isinstance(r, dict) or not r.get("available"):
        return r
    legs = r.get("legs") or []
    if any(lg.get("reached", True) for lg in legs):
        return r
    from .optimizer import LAND_FAILED
    warns = r.get("warnings") or []
    why = next((w for w in warns if w.startswith(("No route: ", "Route INCOMPLETE"))
                or w == LAND_FAILED), "Nothing could be routed.")
    if why.startswith("No route: "):
        why = why[len("No route: "):]
    out = {k: v for k, v in r.items() if k not in _ROUTE_STATS}
    out.update(available=False, note=why)
    return out


@app.post("/api/optimize")
async def optimize(body: dict):
    """Lab-1: run the multi-model GRIB optimizer over a race course → one route + briefing.

    STARTS a background job and returns immediately; poll `/api/optimize/status` for the result.
    A slow/rate-limited weather source (NOMADS on a busy cycle, the ECMWF open feed) routinely
    pushed the old synchronous request past the nginx ~300 s gateway cap → a 504 with the work
    thrown away. Same job pattern as the synthesis fan; single-flight per Lab."""
    body = body or {}
    rid = body.get("race_id")
    d = store.get_race(rid) if rid else None
    if not d:
        return JSONResponse({"detail": "unknown race_id"}, status_code=404)
    course_id = body.get("course_id")
    start = racestart.resolve(d, body.get("start_epoch"))     # blank Start → the race's gun (#92)
    start_epoch = start["epoch"]
    from .wind.models import DEFAULT_MODELS, MODELS
    models_req = body.get("models") or list(DEFAULT_MODELS)
    model_names = [m for m in models_req if m in MODELS] or list(DEFAULT_MODELS)
    ens = int(body.get("ensemble_members") or 0)
    avoid = body.get("avoid_land", True)
    per_model = bool(body.get("per_model"))
    resolution = body.get("resolution") or "auto"
    use_waves = body.get("use_waves", True)
    use_current = body.get("use_current", True)
    from .wind import corrections as wind_corr
    corrections = wind_corr.normalize(body.get("corrections"))      # #384 manual per-model fix
    criticality = bool(body.get("criticality"))          # #379: time-loss band (opt-in, slower)
    if body.get("reverse_lines"):                         # #479: reverse isochrone lines (opt-in)
        criticality = "both" if criticality else "lines"
    settings = {"models": model_names, "ensemble_members": ens, "avoid_land": avoid,     # #478
                "per_model": per_model, "resolution": resolution, "use_waves": use_waves,
                "use_current": use_current, "corrections": corrections, "criticality": criticality,
                "start_epoch": start_epoch, "start_source": start.get("source")}
    from . import jobs

    boat = boats.active_boat() or {}           # #478: the boat version the run is kept with
    settings.update(boat_id=boat.get("boat_id"),
                    boat_version=boat_profile.version(boat) if boat else None)

    def _work(progress):
        r = _run_optimize(d, course_id, start_epoch, model_names, ens, avoid, per_model,
                          resolution, use_waves, use_current, on_progress=progress,
                          corrections=corrections, criticality=criticality)
        if isinstance(r, dict):
            r["start"] = start                   # which start it routed from, and why (UI says it)
            r["run_id"] = _routehistory.record(d, course_id, r, settings)     # #478: kept
        return r

    return jobs.start("optimize", _work, meta={"race_id": rid})


@app.get("/api/optimize/status")
async def optimize_status(job_id: str = ""):
    """Poll the background optimize job; the route rides on state=done under `result`. Pass the
    job_id the start returned to get that run only, never another user's (#182-9)."""
    from . import jobs
    return jobs.status("optimize", job_id=job_id)


@app.post("/api/study")
async def study_start(body: dict):
    """#378: the Gameplan's Study batch — the same course routed many times, one thing changed at a
    time (study.py). Runs in the optimize job slot (one at a time with Find route); poll
    `/api/optimize/status` with the job_id. Same course/start/model settings as /api/optimize,
    plus `axes` and `cap`."""
    from . import jobs, study
    from .wind.models import DEFAULT_MODELS, MODELS
    body = body or {}
    d = store.get_race(body.get("race_id")) if body.get("race_id") else None
    if not d:
        return JSONResponse({"detail": "unknown race_id"}, status_code=404)
    start = racestart.resolve(d, body.get("start_epoch"))
    names = [m for m in (body.get("models") or []) if m in MODELS] or list(DEFAULT_MODELS)
    axes = study.parse_axes(body.get("axes"))
    try:
        ens = int(body.get("ensemble_members") or 0)
    except (TypeError, ValueError):
        ens = 0
    from .wind import corrections as wind_corr
    kw = {"cap": body.get("cap") or study.DEFAULT_CAP, "ensemble_members": ens,
          "corrections": wind_corr.normalize(body.get("corrections")),      # #384, as Optimize
          "avoid": body.get("avoid_land", True), "resolution": body.get("resolution") or "auto",
          "use_waves": body.get("use_waves", True), "use_current": body.get("use_current", True)}

    def _work(progress):
        from . import sailchart
        boat = boats.active_boat()
        r = study.run(d, body.get("course_id"), start["epoch"], names, axes,
                      boat=boat, chart_source=chart_source(), on_progress=progress,
                      sail_chart=sailchart.route_chart_for(d, boat), **kw)
        r["start"] = start
        r["race_id"] = d.get("race_id")
        return r

    return jobs.start("optimize", _work, meta={"race_id": d.get("race_id"), "kind": "study"})


@app.post("/api/gameplan/pdf")
async def gameplan_pdf(body: dict):
    """Render the current gameplan (the client's optimize result + optional synthesized playbook) into
    a shareable PDF report. The frontend posts what it already has — no re-optimize."""
    body = body or {}
    if not (body.get("result") or {}).get("legs"):
        return JSONResponse({"detail": "no optimized route to report — run the optimizer first"},
                            status_code=400)
    try:
        # The PDF carries a live route-player link + QR; the share is a bonus — never blocks the PDF.
        body["share_url"] = share.create(body)["url"]
    except Exception:
        pass
    try:
        pdf = await run_in_threadpool(report.build_gameplan_pdf, body)
    except Exception as exc:
        return JSONResponse({"detail": f"pdf render failed: {exc}"}, status_code=500)
    name = re.sub(r"[^\w.\-]", "_", f"gameplan_{body.get('race_name') or (body.get('result') or {}).get('race_id') or 'c4'}")
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'})


@app.post("/api/share")
async def create_share(body: dict):
    """Freeze the current gameplan into a public read-only route-player link (app/share.py)."""
    try:
        return await run_in_threadpool(share.create, body or {})
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)


@app.get("/share/{token}")
async def share_page(token: str):
    """The crew-facing route player. No team login — the unguessable token is the access."""
    if not share.load(token):
        return JSONResponse({"detail": "unknown share link"}, status_code=404)
    return FileResponse(os.path.join(os.environ.get("WEB_DIR", "/srv/web"), "player.html"),
                        media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/share/{token}/data")
async def share_data(token: str):
    bundle = share.load(token)
    if not bundle:
        return JSONResponse({"detail": "unknown share link"}, status_code=404)
    return JSONResponse(bundle)


def _skill_venue(body):
    """(definition, venue, race_date) for a model-skill request, or (None, ...) if unresolved."""
    d = store.get_race(body.get("race_id")) if body.get("race_id") else None
    if not d:
        return None, None, None
    from . import venue as venue_mod
    v = venue_mod.resolve(d, body.get("course_id"))
    se = body.get("start_epoch")
    rd = (datetime.datetime.fromtimestamp(float(se), datetime.timezone.utc).date() if se else None)
    return d, v, rd



@app.post("/api/model-skill/backfill")
def model_skill_backfill(body: dict):
    """Start the OFFLINE deep backfill (pre-2021 HRRR + GEFS-reforecast GRIB archives) for a race's
    venue as a BACKGROUND JOB — a full seasonal span is ~an hour of byte-range GRIB gets, far past
    the gateway's ~300 s request cap (the real Mackinac run took 77 min as a blocking request).
    Poll GET /api/model-skill/backfill/status; on `done` the refreshed weights ride in `result`."""
    body = body or {}
    d, v, rd = _skill_venue(body)
    if not d:
        return JSONResponse({"detail": "unknown race_id"}, status_code=404)
    if not v or not v.get("station"):
        return JSONResponse({"detail": "venue has no observation station — can't score skill"},
                            status_code=422)
    from . import jobs, modelskill, venuestudy
    study = venuestudy.load(v["key"]) if v.get("study") else None

    def _work(progress):
        if study:
            # a studied venue deepens its study (same window and stations), so the study page and
            # the route keep showing and using the same numbers
            venuestudy.run(study["name"], study["lat"], study["lon"], study["radius_nm"], study["spec"],
                           study["stations"], include_deep=True, log=progress)
        else:
            modelskill.backfill_deep(v, modelskill.DEFAULT_MODELS, rd, log=progress)
        return modelskill.venue_weights(v, refresh=False)

    return jobs.start("model_skill_backfill", _work, meta={"venue": v.get("tag") or v.get("station")})


@app.get("/api/model-skill/backfill/status")
def model_skill_backfill_status():
    from . import jobs
    return jobs.status("model_skill_backfill")


@app.get("/api/model-skill/own")
def model_skill_own(area: str):
    """Our-log model scores kept for an area (#383, `app/ownskill.py`): the switch, each race's
    scores, and the log of every change."""
    from . import ownskill
    return ownskill.area_state(area)


@app.post("/api/model-skill/own")
def model_skill_own_set(body: dict):
    """{area, enabled}: switch our log on/off for an area's model weights. {run_id, use}: leave one
    race out of them, or put it back. Every change is logged."""
    from . import ownskill
    body = body or {}
    if body.get("run_id") is not None:
        if not ownskill.set_use(body["run_id"], bool(body.get("use"))):
            return JSONResponse({"detail": "unknown run"}, status_code=404)
        return {"ok": True}
    if not body.get("area") or "enabled" not in body:
        return JSONResponse({"detail": "area and enabled, or run_id and use"}, status_code=422)
    ownskill.set_enabled(str(body["area"]), bool(body["enabled"]))
    return ownskill.area_state(str(body["area"]))


# ---------------------------------------------------------------- Venue study (any place, any race)
def _study_point(body):
    """(lat, lon, radius_nm) from a venue-study request, or raises ValueError (plain text)."""
    try:
        lat, lon = float(body.get("lat")), float(body.get("lon"))
    except (TypeError, ValueError):
        raise ValueError("Set the place: tap the map or type lat and lon.")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Lat or lon is out of range.")
    raw = body.get("radius_nm")
    try:
        r = 40.0 if raw is None or raw == "" else float(raw)
    except (TypeError, ValueError):
        raise ValueError("Radius must be 5 to 200 nm.")
    if not 5 <= r <= 200:
        raise ValueError("Radius must be 5 to 200 nm.")
    return lat, lon, r


@app.get("/api/venue-study")
def venue_study_list():
    """Saved venue studies, newest first."""
    from . import venuestudy
    return {"studies": venuestudy.list_all()}


@app.get("/api/venue-study/status")
def venue_study_status(job_id: str = ""):
    """Poll a running study; the saved study rides on state=done under `result`."""
    from . import jobs
    return jobs.status("venue_study", job_id=job_id)


@app.get("/api/venue-study/{key}")
def venue_study_get(key: str):
    from . import venuestudy
    s = venuestudy.load(key)
    if not s:
        return JSONResponse({"detail": "no such study"}, status_code=404)
    return s


@app.delete("/api/venue-study/{key}")
def venue_study_delete(key: str):
    from . import venuestudy
    try:
        return {"deleted": venuestudy.delete(key)}
    except ValueError as exc:          # a run there (page or "Add older years") would undo it
        return JSONResponse({"detail": str(exc)}, status_code=409)


@app.post("/api/venue-study/stations")
def venue_study_stations(body: dict):
    """Observation stations near a place (METAR + NDBC, anywhere), each checked for wind data in the
    most recent past year of the study window. Sync: a few small downloads, well under the gateway
    cap."""
    from . import obsstations, venuestudy
    body = body or {}
    try:
        lat, lon, r = _study_point(body)
        spec = venuestudy.window_spec(body)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    win = venuestudy.probe_window(spec)
    out = obsstations.discover(lat, lon, r, window=win)
    out["key"] = venuestudy.venue_key(lat, lon)
    out["checked_year"] = win[0] if win else None
    return out


@app.post("/api/venue-study/run")
def venue_study_run(body: dict):
    """Start a venue study as a BACKGROUND job (minutes; with older years, up to an hour or more).
    Poll GET /api/venue-study/status?job_id=…; the saved study rides on `result`."""
    from . import jobs, venuestudy
    body = body or {}
    try:
        lat, lon, r = _study_point(body)
        spec = venuestudy.window_spec(body)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    sts = []
    for s in body.get("stations") or []:
        try:
            sts.append({"id": str(s["id"]).upper(), "kind": s["kind"], "lat": float(s["lat"]),
                        "lon": float(s["lon"]), "name": str(s.get("name") or s["id"])[:80],
                        **({"tz": s["tz"]} if s.get("tz") else {})})
        except (KeyError, TypeError, ValueError):
            continue
    from . import obsarea

    def _readable(kind):
        # METAR and NDBC have their own readers; any other kind needs its source's reader (#309)
        src = obsarea.source_for_kind(kind)
        return kind in ("metar", "ndbc") or (src is not None and hasattr(src, "observed"))
    sts = [s for s in sts if _readable(s["kind"])]
    if not sts:
        return JSONResponse({"detail": "Tick at least one station."}, status_code=400)
    if len(sts) > 8:
        return JSONResponse({"detail": "Tick 8 stations or fewer."}, status_code=400)
    from . import venue as venue_mod
    if any(venue_mod._haversine_nm(lat, lon, s["lat"], s["lon"]) > r + 1 for s in sts):
        # stations found for another place (the pin moved after Find stations) would score the
        # wrong water under this place's key
        return JSONResponse({"detail": "Some stations are outside the radius. Find stations again."},
                            status_code=400)
    name = str(body.get("name") or "").strip()[:80] or venuestudy.venue_key(lat, lon)
    deep = bool(body.get("deep"))

    def _work(progress):
        return venuestudy.run(name, lat, lon, r, spec, sts, include_deep=deep, log=progress)

    return jobs.start("venue_study", _work, meta={"key": venuestudy.venue_key(lat, lon), "name": name})




DEPTH_UNITS = ("ft", "m")


def depth_unit():
    """How the Lab shows and takes draft and depths (#312): 'ft' (today's default) or 'm'. Lab-wide."""
    u = str(labstate.get("depth_unit") or "ft").lower()
    return u if u in DEPTH_UNITS else "ft"


@app.get("/api/boats")
def list_boats():
    """All boat profiles (summaries with feet conveniences) + the active boat id + chart settings."""
    return {"boats": boats.list_boats(), "active": boats.active_id(),
            "chart_source": chart_source(), "depth_unit": depth_unit()}


@app.post("/api/boats")
def save_boat(body: dict):
    """Create/update a boat profile. Draft may be sent as `draft_ft` (US convention) — stored as m.

    The optimizer reads the ACTIVE boat's draft as the ENC depth no-go, so editing draft here changes
    the route (deeper boat → shoals block more water)."""
    body = body or {}
    if body.get("draft_ft") is not None and body.get("draft_m") is None:
        body["draft_m"] = round(boat_profile.ft_to_m(body.pop("draft_ft")), 4)
    if body.get("safety_margin_ft") is not None and body.get("safety_margin_m") is None:
        body["safety_margin_m"] = round(boat_profile.ft_to_m(body.pop("safety_margin_ft")), 4)
    errs, warns = boat_profile.validate(body)
    if errs:
        return JSONResponse({"detail": "invalid boat profile", "errors": errs}, status_code=400)
    try:
        saved = boats.save_boat(body)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    return {"boat": saved, "summary": boat_profile.summary(saved), "warnings": warns}


@app.post("/api/boats/from-orc")
async def boat_from_orc(body: dict):
    """A boat from its ORC certificate. Body {cert: link | RefNo | sail number, country?, race_id?,
    save?}. Without `save`: a preview (nothing stored). With `save: true`: a new profile, or the
    profile already carrying this RefNo gets the cert's polar again. A cert link is never fetched
    (sas.orc.org blocks servers); its RefNo is looked up in the public ORC list."""
    from . import certboat
    body = body or {}
    d = store.get_race(body.get("race_id")) if body.get("race_id") else None
    found = await run_in_threadpool(certboat.lookup, body.get("cert"), body.get("country"), d,
                                    boats.active_boat())
    if not found["ok"]:
        return JSONResponse({"detail": found["note"], "searched": found["searched"]},
                            status_code=404)
    out = {"preview": certboat.preview(found["rec"], found["country"]),
           "searched": found["searched"], "country": found["country"]}
    if body.get("save"):
        r = certboat.create(found["rec"], found["country"])
        if not r["ok"]:
            return JSONResponse({"detail": r["note"]}, status_code=400)
        out.update(saved=True, boat_id=r["boat_id"], updated=r["updated"], note=r["note"],
                   summary=boat_profile.summary(r["boat"]))
    return out


@app.get("/api/boats/library")       # declared before /api/boats/{bid} so 'library' isn't an id
def boat_library():
    """Read-only: every boat profile with its polar block (#320). The Pi engine pulls this by
    itself whenever it has internet (its ingest token opens this path alone; see auth.py)."""
    return boats.library()


@app.get("/api/boats/active")        # declared before /api/boats/{bid} so 'active' isn't read as an id
def get_active_boat():
    b = boats.active_boat()
    return {"active": boats.active_id(),
            "summary": boat_profile.summary(b) if b else None,
            "chart_source": chart_source()}


@app.post("/api/boats/active")
def set_active_boat(body: dict):
    """Select the active boat, the chart source (natural_earth | enc) and/or the depth unit
    (ft | m). All Lab-wide."""
    body = body or {}
    out = {}
    bid = body.get("boat_id") or body.get("active")
    if bid:
        try:
            out["active"] = boats.set_active(bid)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
    src = body.get("chart_source")
    if src is not None:
        src = str(src).strip().lower()
        if src not in ("natural_earth", "enc"):
            return JSONResponse({"detail": "chart_source must be natural_earth or enc"},
                                status_code=400)
        out["chart_source"] = labstate.set("coastline_source", src)
    unit = body.get("depth_unit")
    if unit is not None:
        unit = str(unit).strip().lower()
        if unit not in DEPTH_UNITS:
            return JSONResponse({"detail": "depth_unit must be ft or m"}, status_code=400)
        out["depth_unit"] = labstate.set("depth_unit", unit)
    out.setdefault("active", boats.active_id())
    out.setdefault("chart_source", chart_source())
    b = boats.active_boat()
    out["summary"] = boat_profile.summary(b) if b else None
    return out


@app.get("/api/boats/{bid}")
def get_boat(bid: str):
    b = boats.get_boat(bid)
    if not b:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    errs, warns = boat_profile.validate(b)
    return {"boat": b, "summary": boat_profile.summary(b), "errors": errs, "warnings": warns}



# the single fields Gameplan "Boat & charts" edits one at a time (#436)
BOAT_FIELDS = ("draft_m", "helm_factor", "air_draft_m", "safety_margin_m", "peel_cost_s")


@app.post("/api/boats/{bid}/fields")
def update_boat_fields(bid: str, body: dict):
    """Set a few fields of boat `bid` without sending the whole profile back (#436): the merge
    happens here, under the save lock, so quick edits to Draft, Helm % and Mast height can't
    overwrite each other. Body {draft_m|draft_ft?, helm_factor?, air_draft_m?, safety_margin_m|
    safety_margin_ft?, peel_cost_s?}; null clears an optional field. Checked like POST /api/boats."""
    body = dict(body or {})
    for ft, m in (("draft_ft", "draft_m"), ("safety_margin_ft", "safety_margin_m")):
        if body.get(ft) is not None and body.get(m) is None:
            try:
                body[m] = round(boat_profile.ft_to_m(float(body.pop(ft))), 4)
            except (TypeError, ValueError):
                return JSONResponse({"detail": f"{ft} is not a number"}, status_code=400)
        body.pop(ft, None)
    bad = sorted(set(body) - set(BOAT_FIELDS))
    if bad or not body:
        return JSONResponse({"detail": "fields must be some of " + ", ".join(BOAT_FIELDS),
                             "unknown": bad}, status_code=400)
    if body.get("draft_m", 0) is None:
        return JSONResponse({"detail": "draft_m can't be cleared"}, status_code=400)
    for k, val in body.items():
        # real, finite numbers only: "nan" would pass validate() and make depth safety NaN
        # (Codex on #437)
        if val is not None and (isinstance(val, bool) or not isinstance(val, (int, float))
                                or val != val or val in (float("inf"), float("-inf"))):
            return JSONResponse({"detail": f"{k} must be a number"}, status_code=400)
    hf = body.get("helm_factor")
    if hf is not None and not (boat_profile._num(hf) and 0.3 <= hf <= 1.2):
        return JSONResponse({"detail": "helm_factor must be 0.3–1.2"}, status_code=400)
    ad = body.get("air_draft_m")
    if ad is not None and not (boat_profile._num(ad) and 2 <= ad <= 80):
        return JSONResponse({"detail": "air_draft_m must be 2–80 m"}, status_code=400)
    pc = body.get("peel_cost_s")
    if pc is not None and not (boat_profile._num(pc) and 0 <= pc <= 600):
        return JSONResponse({"detail": "peel_cost_s must be 0–600 s"}, status_code=400)
    warns = []

    def check(merged):
        errs, w = boat_profile.validate(merged)
        warns.extend(w)
        return errs

    saved, errs = boats.update_fields(bid, body, check)
    if errs == ["unknown boat_id"]:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    if errs:
        return JSONResponse({"detail": "invalid boat profile", "errors": errs}, status_code=400)
    return {"boat": saved, "summary": boat_profile.summary(saved), "warnings": warns}


@app.post("/api/boats/{bid}/route-limits")
def update_boat_route_limits(bid: str, body: dict):
    """The boat's router wind + wave limits (#474). Body {limits: {max_gust_kn?, min_tws_up_kn?,
    max_tws_up_kn?, min_tws_down_kn?, max_tws_down_kn?, max_hs_m?}} (null values left out), or
    {limits: null} for none. Merged on the server like /fields."""
    from shared import route_limits as RL
    lim = (body or {}).get("limits")
    if isinstance(lim, dict):
        lim = {k: v for k, v in lim.items() if v is not None}
    errs = RL.errors(lim)
    if errs:
        return JSONResponse({"detail": errs[0], "errors": errs}, status_code=400)
    saved, errs = boats.update_fields(bid, {"route_limits": lim or None},
                                      lambda merged: boat_profile.validate(merged)[0])
    if errs == ["unknown boat_id"]:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    if errs:
        return JSONResponse({"detail": "invalid boat profile", "errors": errs}, status_code=400)
    return {"boat": saved, "summary": boat_profile.summary(saved)}



# #544: the sail chart is the only sail chart. The old crossover table and the jib change-down
# editor are retired: their endpoints answer 410 with where to look instead (callers checked: the
# Lab web only, moved to /api/boat-model; nothing on the boat calls them).
CROSSOVERS_GONE = ("Retired: the sail chart is the only sail chart. Read it at "
                   "/api/boats/{boat_id}/sail-chart (the Boat page's Sail chart) or "
                   "/api/boat-model.")
JIBS_GONE = ("Retired: the jib change-downs are read off the sail chart now. Edit the jib "
             "shapes in the Sail chart.")
CODE0_GONE = ("The Code 0 band is read off the sail chart now. Edit the Code 0 shape in the "
              "Sail chart.")


@app.get("/api/crossovers")
async def crossovers():
    """Retired (#544): 410. The Boat page's card reads /api/boat-model."""
    return JSONResponse({"detail": CROSSOVERS_GONE}, status_code=410)


@app.post("/api/boats/jib-crossovers")
async def save_jib_crossovers(body: dict = None):
    """Retired (#544): 410, nothing saved. The jib change-downs are the chart's jib shapes."""
    return JSONResponse({"detail": JIBS_GONE}, status_code=410)


@app.get("/api/boat-model")
async def boat_model():
    """The active boat's sails, as the Boat page's card shows them (#544): its sail list and
    families, the main reef points (the one sail setting edited here), and its sail chart, read
    only: each sail's colour and TWS/TWA ranges in chart order, plus the jib change-downs and
    Code 0 band read off the chart (the same keys the playbook freezes). Edit the chart in the
    Sail chart."""
    from shared import sail_chart as SC, sail_vocab
    from . import sailchart, sailplan
    b = boats.active_boat() or {}
    if not b.get("boat_id"):
        return JSONResponse({"detail": "no active boat"}, status_code=404)
    m = sailplan.model(sailplan.of(boats.polar_for(b)))
    inv = b.get("sail_inventory") or m.get("inventory") or []
    chart = await run_in_threadpool(sailchart.current_chart, b)     # seeds a boat with none
    ss = boats.chart_sail_settings(b, chart)
    sails = []
    for s in (chart or {}).get("sails") or []:
        r = SC.ranges(s)
        sails.append({"name": s["name"], "color": s.get("color"),
                      "family": sail_vocab.family(s["name"], b) or "other",
                      "polygon": s.get("polygon"), **r})
    return {"boat_id": b["boat_id"], "name": b.get("name"), "source": m.get("source"),
            "inventory": inv,
            "sail_families": {e["name"]: e["family"] for e in sail_vocab.inventory(
                dict(b, sail_inventory=inv))},
            "main_reefs": b.get("main_reefs") or {},
            "chart": ({"version": chart.get("version"), "label": SC.chart_label(chart),
                       "sails": sails} if chart else None),
            "note": None if chart else "No sail chart for this boat yet. Draw one in Sail chart.",
            "jib_crossovers": ss["jib_crossovers"], "code0": ss["code0"]}


@app.post("/api/boats/sail-config")
async def save_sail_config(body: dict):
    """Update the active boat's main reef points. Body: {main_reefs: {r1_tws_kn,
    r1_a3_slot_tws_kn}}: crew thresholds the ORC cert can't express; they set the reef calls on
    routing legs, the frozen bundle and the Boat Agent's digest.
    #544: only the reef points are edited here. The Code 0 band is the sail chart's Code 0 shape:
    a body with `code0` is refused (410) and nothing is saved."""
    bid = boats.active_id()
    if not bid:
        return JSONResponse({"detail": "no active boat"}, status_code=404)
    if "code0" in (body or {}):
        return JSONResponse({"detail": CODE0_GONE}, status_code=410)
    mr = (body or {}).get("main_reefs")
    if mr is not None:
        if not isinstance(mr, dict):
            return JSONResponse({"detail": "main_reefs must be an object"}, status_code=400)
        for k in ("r1_tws_kn", "r1_a3_slot_tws_kn"):
            v = mr.get(k)
            if v is not None and not (isinstance(v, (int, float)) and 4 <= v <= 45):
                return JSONResponse({"detail": f"{k} must be 4–45 kn (or null)"}, status_code=400)

    def edit(cur):
        # merged into the stored profile under the save lock: only these keys change (#438)
        out = {}
        if mr is not None:
            out["main_reefs"] = mr
        return out

    b, errs = boats.update_fields(bid, edit)
    if errs:
        return JSONResponse({"detail": errs[0]}, status_code=404)
    return {"saved": True, "boat_id": b.get("boat_id"),
            "code0": boats.chart_sail_settings(b)["code0"],     # read off the chart (#544)
            "main_reefs": b.get("main_reefs") or {}}


@app.get("/api/polars")
async def polars_grid():
    """The boat polar grid (TWS × TWA → target STW) for the Boat-model review panel."""
    from . import polars
    from shared import boat_polar as BP
    # the selected boat's own polar (#303): its polar files, else its ORC cert, else none
    block = boats.active_polar()
    rows = polars.polars_stw(block)
    tws = sorted({r[0] for r in rows})
    twa = sorted({r[1] for r in rows})
    k = lambda x: "%g" % x                 # match JS String() (4.0 -> "4", 45.3 -> "45.3")
    grid = {k(t): {k(a): None for a in twa} for t in tws}
    for t, a, stw in rows:
        grid[k(t)][k(a)] = stw
    return {"tws_buckets": tws, "twa_buckets": twa, "grid": grid, "n_points": len(rows),
            "polar": BP.summary(block), "note": None if rows else BP.NO_POLAR}


def _playbook_params(body):
    """Shared race/course/start/model resolution for the Lab-2b synthesize + freeze routes."""
    body = body or {}
    rid = body.get("race_id")
    d = store.get_race(rid) if rid else None
    if not d:
        return None, None, None, None, None
    course_id = body.get("course_id")
    start_epoch = racestart.resolve(d, body.get("start_epoch"))["epoch"]   # blank → race gun (#92)
    from .wind.models import DEFAULT_MODELS, MODELS
    models_req = body.get("models") or list(DEFAULT_MODELS)
    model_names = [m for m in models_req if m in MODELS] or list(DEFAULT_MODELS)
    ens = int(body.get("ensemble_members") or 0)
    return d, course_id, start_epoch, model_names, ens


@app.post("/api/playbook/synthesize")
async def playbook_synthesize(body: dict):
    """Lab-2b: the 2a fan-out → Opus synthesis (per-variant rationale/tradeoffs/what-flips-it +
    decision tree) → an UNSIGNED draft bundle (the copilot-loadable c4.playbook/v1 schema). Freeze
    it to sign + persist for onboard use."""
    d, course_id, start_epoch, model_names, ens = _playbook_params(body)
    if not d:
        return JSONResponse({"detail": "unknown race_id"}, status_code=404)
    from . import synthesis
    kw = dict(jib_crossovers=_active_jibs(), sail_config=_active_sails(), helm_factor=boats.active_helm_factor(),
              polar_adjustments=_active_adjustments(), wave_coeffs=_active_wave(),
              use_waves=(body or {}).get("use_waves", True),
              fan_depth=(body or {}).get("fan_depth", "standard"), chart=_playbook_chart(),
              **_boat_snapshot())
    if (body or {}).get("sync"):
        # legacy synchronous path (fits the gateway only for small fans) — the UI uses the job
        try:
            return await run_in_threadpool(synthesis.synthesize, d, course_id, start_epoch,
                                           model_names, ens, **kw)
        except Exception as exc:
            return JSONResponse({"detail": f"synthesis failed: {exc}"}, status_code=500)
    return synthesis.start_job(d, course_id, start_epoch, model_names, ens, **kw)


@app.get("/api/playbook/synthesize/status")
async def playbook_synthesize_status(job_id: str = ""):
    """Poll the background synthesis job; `bundle` rides on state=done. Pass the job_id the start
    returned to get that run only, never another user's (#182-9)."""
    from . import jobs
    return jobs.status("synthesis", job_id=job_id)


@app.post("/api/playbook/freeze")
async def playbook_freeze(body: dict):
    """Sign + persist a playbook bundle — the frozen-at-the-gun homework deployed onboard. Pass the
    `job_id` of the synthesis run (the common path: review then freeze; the server freezes its own
    result, never a bundle sent back by the browser, #242), or race params to synthesize and freeze
    in one shot. Returns the id + signature; the file IS the onboard-loadable artifact."""
    from . import synthesis
    body = body or {}
    bundle = None
    if body.get("job_id"):
        # #242: freeze what the server built (the synthesis job's own result), never a bundle the
        # browser sends back: its route verdicts would be the browser's word
        from . import jobs
        st = jobs.status("synthesis", job_id=str(body["job_id"]))
        bundle = st.get("bundle") if st.get("state") == "done" else None
        if not isinstance(bundle, dict) or not bundle.get("variants"):
            return JSONResponse({"detail": "That race plan is gone. Build it again, then lock.",
                                 "frozen": False}, status_code=409)
        import copy
        bundle = copy.deepcopy(bundle)
    elif body.get("bundle"):
        return JSONResponse({"detail": "Lock the race plan you built. Build it again, then lock.",
                             "frozen": False}, status_code=409)
    if not bundle:
        d, course_id, start_epoch, model_names, ens = _playbook_params(body)
        if not d:
            return JSONResponse({"detail": "provide a bundle or a known race_id"}, status_code=404)
        bundle = await run_in_threadpool(synthesis.synthesize, d, course_id, start_epoch,
                                         model_names, ens, jib_crossovers=_active_jibs(), sail_config=_active_sails(),
                                         helm_factor=boats.active_helm_factor(),
                                         polar_adjustments=_active_adjustments(),
                                         wave_coeffs=_active_wave(),
                                         use_waves=body.get("use_waves", True),
                                         fan_depth=body.get("fan_depth", "standard"),
                                         chart=_playbook_chart(),
                                         **_boat_snapshot())
        if not bundle.get("variants"):
            return JSONResponse({"detail": "Nothing to lock: no options.",
                                 "bundle": bundle}, status_code=422)
    from . import routesafety
    why = routesafety.refusal(bundle)          # #242: never freeze a route not proven safe
    if why:
        return JSONResponse({"detail": why, "frozen": False}, status_code=409)
    bundle = synthesis.sign_bundle(bundle)
    pid = pbstore.save(bundle)
    # a new revision (#249), or the same content frozen before: then the first file's bytes stand
    bundle = pbstore.get(pid) or bundle
    return {"frozen": True, "id": pid, "signature": bundle["signature"],
            "verified": synthesis.verify_bundle(bundle), "bundle": bundle}


@app.post("/api/races/{rid}/chart-override")
@_race_rmw
async def chart_override(rid: str, body: dict):
    """#242: record a chart override on one nav mark of a course (a chart artefact: the chart
    puts the mark on land or in shallow water). Body: {course_id, mark, remove?, by?, why?}. One
    click in the Lab (#325): `by` defaults to "Lab", `why` is optional, `remove: true` removes it.
    The mark then gets a pocket of open water in the chart; the route still has to pass every
    check. Route or build the playbook again after."""
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    from . import routesafety
    body = body or {}
    remove = bool(body.get("remove"))
    if "remove" not in body and "why" in body and not str(body.get("why") or "").strip() \
            and not str(body.get("by") or "").strip():
        remove = True          # a Lab page from before #325 removes with an empty who + why
    d, err = routesafety.set_override(d, body.get("course_id"), str(body.get("mark") or ""),
                                      body.get("by"), body.get("why"), remove=remove)
    if err:
        return JSONResponse({"detail": err}, status_code=400)
    _write_race(d, overrides=True)
    # the course's overrides as saved: the Lab merges them into the race it holds in memory, so
    # a later save of another tab can't put the old list back (Codex on #287)
    courses = d.get("courses") or []
    course = next((c for c in courses if c.get("id") == body.get("course_id")), None) or \
        (courses[0] if courses else {})
    return {"saved": True, "race_id": rid, "course_id": course.get("id"),
            "chart_overrides": course.get("chart_overrides") or {}}


def _race_bbox(definition):
    """(n, s, w, e) around every course of the race (each padded as the playbook pads it), or None.
    A course wider than half the globe is left out (#444, Codex on #445): it can't be routed, and
    it shouldn't stop station lookup for the race's other courses."""
    from . import optimizer

    def box(cid):
        try:
            return optimizer.course_bbox(definition, cid)
        except optimizer.CourseTooWide:
            return None
    boxes = [b for b in (box(c.get("id"))
                         for c in definition.get("courses") or [] if isinstance(c, dict)) if b]
    if not boxes:
        return None
    return (max(b[0] for b in boxes), min(b[1] for b in boxes),
            min(b[2] for b in boxes), max(b[3] for b in boxes))


@app.post("/api/races/{rid}/stations/find")
def race_stations_find(rid: str):
    """Weather stations around the race's courses for the Lab to pick from (obsarea.finder):
    {stations: [{id, kind, name, lat, lon, dist_nm, source, auto}], notes, picked}. `picked` is
    the race's saved picks (null = automatic)."""
    from . import obsarea
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    out = obsarea.finder(_race_bbox(d))
    out["picked"] = obsarea.picks(d)
    return out


@app.post("/api/races/{rid}/stations/lookup")
def race_stations_lookup(rid: str, body: dict):
    """One station by id (curated list, then each area source): {station} or 404."""
    from . import obsarea
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    bbox = _race_bbox(d)
    near = ((bbox[0] + bbox[1]) / 2.0, (bbox[2] + bbox[3]) / 2.0) if bbox else None
    st = obsarea.lookup((body or {}).get("id"), near=near)
    if not st:
        return JSONResponse({"detail": "No station with that id."}, status_code=404)
    return {"station": st}


@app.post("/api/races/{rid}/stations/check")
def race_stations_check(rid: str, body: dict):
    """Live check: has each station reported wind in the last few hours (what the playbook freeze
    keeps)? Body {stations: [{id, kind}]}, at most 30. Returns {live: {id: bool}}."""
    from . import synthesis
    rows = (body or {}).get("stations") or []
    if not isinstance(rows, list):
        return JSONResponse({"detail": "stations must be a list."}, status_code=422)
    sts = [{"id": str(s.get("id") or "").upper(), "kind": s.get("kind")}
           for s in rows[:30] if isinstance(s, dict) and s.get("id")]
    return {"live": synthesis.probe_live(sts)}


@app.post("/api/races/{rid}/stations")
@_race_rmw
async def race_stations_save(rid: str, body: dict):
    """Save the race's weather-station picks. Body {picked: [{id, kind, lat, lon, name}]} or
    {picked: null} to go back to automatic. Only this route changes them (see _write_race)."""
    from . import obsarea
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    rows = (body or {}).get("picked")
    if rows is not None and not isinstance(rows, list):
        return JSONResponse({"detail": "picked must be a list, or null for automatic."},
                            status_code=422)
    block = obsarea.clean_picks(rows, limit=None)
    if block and len(block["picked"]) > obsarea.MAX_PICKS:
        # refused, not trimmed: the card keeps the ticks unsaved and says why (Codex on #346)
        return JSONResponse({"detail": f"Pick {obsarea.MAX_PICKS} stations at most."},
                            status_code=422)
    if block is None:
        d.pop("stations", None)
    else:
        d["stations"] = block
    _write_race(d, stations=True)
    return {"saved": True, "race_id": rid, "stations": d.get("stations")}


@app.post("/api/races/{rid}/route-limits")
@_race_rmw
async def race_route_limits_save(rid: str, body: dict):
    """This race's override of the boat's wind + wave limits (#474). Body {limits: {key: number
    (replaces the boat's) | false (off for this race)}} (null values left out), or {limits: null}
    for the boat's own. Only this route changes them (see _write_race)."""
    from shared import route_limits as RL
    d = store.get_race(rid)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    lim = (body or {}).get("limits")
    if isinstance(lim, dict):
        lim = {k: v for k, v in lim.items() if v is not None}
    errs = RL.errors(lim, race=True)
    if errs:
        return JSONResponse({"detail": errs[0], "errors": errs}, status_code=400)
    if lim:
        d["route_limits"] = lim
    else:
        d.pop("route_limits", None)
    _write_race(d, limits=True)
    return {"saved": True, "race_id": rid, "route_limits": d.get("route_limits")}


@app.get("/api/playbooks")
async def playbooks_list():
    return {"playbooks": pbstore.list_bundles()}


@app.get("/api/playbooks/{pid}")
async def playbook_get(pid: str):
    b = pbstore.get(pid)
    if not b:
        return JSONResponse({"detail": "That race plan is gone."}, status_code=404)
    from . import synthesis
    return {"bundle": b, "verified": synthesis.verify_bundle(b)}


@app.get("/api/playbooks/{pid}/gpx")
async def playbook_gpx(pid: str, variants: str = "recommended"):
    """The frozen gameplan as GPX for the boat's CHARTPLOTTER (Garmin GPSMAP 943 imports GPX
    from a memory card / ActiveCaptain and draws it): course marks as waypoints, the recommended
    variant as a navigable route (+ every variant as a drawn track with variants=all)."""
    b = pbstore.get(pid)
    if not b:
        return JSONResponse({"detail": "That race plan is gone."}, status_code=404)
    from . import routesafety
    why = routesafety.refusal(b)               # #242: no GPX of a route not proven safe
    d = store.get_race(b.get("race_id") or "")
    if not why and b.get("course_hash") and \
            b["course_hash"] != race_def.course_hash(d or {}, b.get("course_id")):
        why = deploy.PB_COURSE                 # the course (or a chart override) changed since
    if why:
        return JSONResponse({"detail": why}, status_code=409)
    marks = []
    if d:
        try:
            rows, _sk, _cid = race_def.course_to_marks(d, b.get("course_id"))
            # course_to_marks returns (seq, name, lat, lon) tuples — reshape for the GPX builder
            marks = [{"name": name, "lat": lat, "lon": lon} for (_seq, name, lat, lon) in rows]
        except Exception:
            marks = []
    from . import gpx as gpx_mod
    text = gpx_mod.bundle_gpx(b, marks=marks, variants=variants)
    from fastapi.responses import Response
    return Response(content=text, media_type="application/gpx+xml", headers={
        "Content-Disposition": f'attachment; filename="{pid}.gpx"'})


@app.get("/api/playbooks/{pid}/download")
async def playbook_download(pid: str):
    """The exact signed bytes. To load it by hand, POST it to the Pi engine's /playbook/load (the
    Pi passes it to the Orin copilot and approves it); never copy it to the Orin directly."""
    raw = pbstore.get_raw(pid)
    if raw is None:
        return JSONResponse({"detail": "That race plan is gone."}, status_code=404)
    from fastapi.responses import Response
    return Response(content=raw, media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="{pid}.json"'})


# ---- Debrief (Lab-4 post-race judge loop: oracle re-route → regret → critique → write-back) ---
@app.post("/api/debrief/run")
async def debrief_run(body: dict):
    """Start a debrief of ONE RECORDING, as a background job (poll /api/debrief/run/status).

    A debrief walks a whole race: the Jul 18 2026 recording is ~13 s of boat log plus ~40 s of
    oracle routing with a warm GRIB cache, and a cold archive fetch is minutes — past the gateway's
    request cap and far past a browser's patience. `jobs` already carries the progress + polling
    pattern the retro batch uses.

    Body: {race_id, playbook_id?, recording?, session_id?/start_ts?/use_marker?}. Naming a session
    makes this ONE button: the job fetches that recording off the boat log, then judges it.

    A practice sail (#322) names a session and no race: it is debriefed under the race the boat
    log gives it, and with none, as a practice sail (speed only; nothing that needs a course)."""
    from . import jobs
    b = body or {}
    race_id = b.get("race_id") or None
    named = b.get("session_id") is not None or b.get("start_ts") is not None
    if not race_id and not named:
        return JSONResponse({"detail": "race_id required"}, status_code=400)
    # the boat the session was SAILED on (#320): the Lab's edit, else the session's own pick,
    # read off the boat log here (never from the request); an "Other boat" with no profile can't
    # be scored (no polar) and is refused, plainly. An uploaded track (no session) → active boat.
    rev = sessionboat.revision()           # before the track is fetched (see _guard)
    ses = None
    if named:
        ses = await run_in_threadpool(_log_session, b)
        if ses is None:
            return {"ok": False, "note": "Couldn't find this session on the boat log. Try again."}
        if not race_id:
            race_id = ses.get("race_id") or None       # None: a practice sail, no race

    def _boat_now():
        if ses is None:
            return None, None
        eff = sessionboat.effective(ses)
        return (eff["boat_id"], None) if eff["has_profile"] else (None, sessionboat.OTHER_NO_PROFILE)

    boat_id, why = _boat_now()
    if why:
        return {"ok": False, "note": why}

    def _work(progress):
        rec = b.get("recording")
        if b.get("session_id") is not None or b.get("start_ts") is not None:
            progress("fetching this recording from the boat log…")
            res, code = load_log_track({**b, "race_id": race_id, "no_race": race_id is None})
            if code != 200:
                return {"available": False,
                        "note": res.get("detail") or "the boat log could not be fetched"}
            rec = (res.get("window") or {}).get("start_ts")
            progress(f"{res.get('n')} fixes over {(res.get('window') or {}).get('hours')} h"
                     f" · {res.get('sail_changes')} sail change(s)")
        return judge.run_judge(race_id, b.get("playbook_id") if race_id else None,
                               on_progress=progress, recording=rec, boat_id=boat_id,
                               archive_guard=_guard, name=(ses or {}).get("name"))

    @contextlib.contextmanager
    def _guard():
        # the session's boat, re-read under the lock the boat edit takes: unchanged → file it
        # ...and no session's boat edited since this started: an edit of a session stitched
        # into this window changes what the window holds even if this session's boat didn't
        with sessionboat.ARCHIVE_LOCK:
            now_id, _why = _boat_now()
            same = now_id == boat_id and sessionboat.revision() == rev
            yield (same, None if same else sessionboat.BOAT_CHANGED)

    return jobs.start("debrief", _work, result_key="report",
                      meta={"race_id": race_id, "recording": b.get("recording"),
                            "session_id": b.get("session_id")})


def _log_session(b):
    """The boat-log session a debrief request names (by start_ts, and id when given), or None."""
    try:
        sessions = (monitor.agent_json(sessionboat.sessions_path(), timeout=30) or {}).get(
            "sessions") or []
    except Exception:  # noqa: BLE001
        return None
    for x in sessions:
        if b.get("start_ts") is not None and (x.get("start_ts") is None or
                                              abs(float(x["start_ts"]) - float(b["start_ts"])) > 1e-3):
            continue
        if b.get("session_id") is not None and x.get("id") != b.get("session_id"):
            continue
        return x
    return None


@app.get("/api/debrief/run/status")
async def debrief_run_status():
    from . import jobs
    return jobs.status("debrief")


@app.get("/api/debrief/recordings")
async def debrief_recordings(race_id: str = None, no_race: bool = False):
    """What the boat has recorded, and which of it has been debriefed — the tab's home screen.

    Joins three things the Lab kept separately until 2026-09-15: the boat log's race SESSIONS
    (what was sailed), the TRACKS this Lab has loaded, and the archived DEBRIEFS. Without this a
    crew cannot tell whether last weekend's race has been debriefed without re-running it.

    `no_race=1`: the practice sails (#322) — sessions with no race id, which no race lists."""
    return await run_in_threadpool(_recordings, None if no_race else race_id, bool(no_race))


def _recordings(race_id=None, no_race=False):
    from . import monitor
    bid = (boats.active_boat() or {}).get("boat_id")
    try:
        sessions = (monitor.agent_json(sessionboat.sessions_path(), timeout=30) or {}).get("sessions") or []
        agent = {"available": True}
    except Exception as exc:
        sessions, agent = [], {"available": False, "note": f"The boat is unreachable ({exc}). "
                               "Recordings already in the Lab are still listed."}
    keyed = bool(race_id) or no_race      # a race, or the practice sails (stored with no race)
    tracks = track.list_tracks(race_id) if keyed else []
    nr = {"no_race": True} if no_race else {}
    debriefs = learning.list_debriefs(bid, race_id, **nr) if keyed else []
    # a session is filed under the boat it was SAILED on (#320), not the active boat or the kit
    every = learning.list_debriefs(None, race_id, **nr) if keyed else []

    def near(a, b):
        # two missing keys are the same recording: a GPX/YB track has no window, and neither
        # does its archived debrief (#50)
        if a is None or b is None:
            return a is None and b is None
        return abs(float(a) - float(b)) < 1.0

    def runs(rec, boat=None):
        pool = debriefs if boat is None else [d for d in every if d.get("boat_id") == boat]
        return [d for d in pool if near(d.get("window_start"), rec)]

    def latest_debrief(rec, boat=None):
        hit = runs(rec, boat)
        return max(hit, key=lambda d: d["created_at"]) if hit else None

    out, seen = [], set()
    for ses in sessions:
        if race_id and ses.get("race_id") != race_id:
            continue
        if no_race and ses.get("race_id"):
            continue
        w = ses.get("window") or {}
        marker = ses.get("start_ts")
        # Tracks and the archive key on the DERIVED window start, which is what a debrief of this
        # session stores under (`load_log_track`). Joining on the marker missed the later session
        # of a stitched pair and showed its real track as an orphan row (#50).
        rec = w.get("start_ts") if w.get("start_ts") is not None else marker
        # a session needs an END to be debriefable — the button's, or the one the record derives
        if not (ses.get("end_ts") or w.get("end_ts")):
            continue
        seen.add(round(float(rec), 3) if rec is not None else None)
        trk = next((t for t in tracks if near(t.get("recording"), rec)), None)
        eb = sessionboat.effective(ses)
        # an "Other boat" (no profile) has no debriefs: none can be filed under a name alone
        bkey = eb["boat_id"] if eb["boat_id"] else "\0none"
        if eb["source"] == "active":
            bkey = None                 # an agent from before #320: the active boat's, as before
        out.append({"recording": rec, "session_id": ses.get("id"), "name": ses.get("name"),
                    "kind": ses.get("kind"), "race_id": ses.get("race_id"),
                    "start_ts": marker, "end_ts": ses.get("end_ts"), "window": w,
                    "hours": w.get("hours"), "marker_hours": w.get("marker_hours"),
                    "kit": ses.get("kit"), "boat_id": eb["boat_id"], "boat_name": eb["name"],
                    "boat_source": eb["source"], "boat_has_profile": eb["has_profile"],
                    "track": trk, "debrief": latest_debrief(rec, bkey),
                    "n_debriefs": len(runs(rec, bkey))})
    # tracks the Lab holds that no session explains (a GPX/YB upload, or a session the boat has
    # since dropped) — they are debriefable too, and hiding them would hide a debrief that exists
    for t in tracks:
        rec = t.get("recording")
        if (round(float(rec), 3) if rec is not None else None) in seen:
            continue
        out.append({"recording": rec, "session_id": None,
                    "name": t.get("boat") or ("uploaded " + (t.get("source") or "track")),
                    "kind": t.get("source"), "race_id": race_id,
                    "start_ts": rec, "end_ts": (t.get("window") or {}).get("end_ts"),
                    "window": t.get("window") or {}, "hours": (t.get("window") or {}).get("hours"),
                    "track": t, "debrief": latest_debrief(rec),
                    "n_debriefs": len([d for d in debriefs if near(d.get("window_start"), rec)])})
    out.sort(key=lambda r: r["start_ts"] or 0, reverse=True)
    return {"race_id": race_id, "no_race": no_race, "boat_id": bid, "agent": agent,
            "recordings": out, "debriefs": debriefs}


@app.post("/api/debrief/session-boat")
async def debrief_session_boat(body: dict):
    """Edit the boat a recorded session was sailed on (#320): {kit, start_ts, boat_id | boat_name}.
    The session's recording and race are read from the boat log here, before the edit. A wrong pick on the iPad, or an "Other boat" that has a profile now.
    Debriefs of that recording filed under another boat leave that boat's learning (kept, marked
    withdrawn); debrief it again to count it for this boat."""
    b = body or {}

    def _old_recording():
        """The session's recording key and race as they are NOW (before the edit), from the boat
        log: the debriefs to withdraw are filed under these. Never left to the client."""
        try:
            ses = (monitor.agent_json(sessionboat.sessions_path(), timeout=30) or {}).get(
                "sessions") or []
        except Exception:  # noqa: BLE001
            return None
        try:
            want = sessionboat.key_of(b.get("kit"), b.get("start_ts"))
        except (TypeError, ValueError):
            return None
        for x in ses:
            if x.get("start_ts") is not None and \
                    sessionboat.key_of(x.get("kit"), x["start_ts"]) == want:
                # both keys a debrief of it may be filed under: the derived window's start, and
                # its own marker's (a debrief run with use_marker)
                w = x.get("window") or {}
                keys = {float(x["start_ts"])}
                if w.get("start_ts") is not None:
                    keys.add(float(w["start_ts"]))
                return sorted(keys), x.get("race_id")
        return None

    rev0 = sessionboat.revision()      # windows move with edits: re-checked under the lock
    old = await run_in_threadpool(_old_recording)
    if old is None:
        return JSONResponse({"detail": "Couldn't find this session on the boat log. Try again."},
                            status_code=409)

    def _change():
        # one step under the archive lock: a debrief finishing now either filed before this (and
        # is withdrawn below) or sees the new boat and files nothing
        with sessionboat.ARCHIVE_LOCK:
            if sessionboat.revision() != rev0:
                return False, "Another boat edit landed meanwhile. Try again.", 0
            ok, res = sessionboat.set_boat(b.get("kit"), b.get("start_ts"), b.get("boat_id"),
                                           b.get("boat_name"))
            if not ok:
                return ok, res, 0
            n = sum(learning.withdraw_recording(old[1], k, res.get("boat_id")) for k in old[0])
            return ok, res, n

    ok, res, n = await run_in_threadpool(_change)
    if not ok:
        return JSONResponse({"detail": res}, status_code=400)
    return {"ok": True, "boat": res, "withdrawn": n}


@app.post("/api/debrief/apply")
async def debrief_apply(body: dict):
    race_id = (body or {}).get("race_id")
    if not race_id:
        return JSONResponse({"detail": "race_id required"}, status_code=400)
    return await run_in_threadpool(judge.apply_writeback, race_id, (body or {}).get("learnings"))


# ---- Debrief: FLEET RETRO study (docs/RETRO_STUDY.md) — past-race archive + per-boat runs -------
@app.get("/api/retro/races")
async def retro_races():
    return {"races": retrostore.list_races(), "grib_archive": retrostore.grib_stats()}


@app.get("/api/retro/setup")
async def retro_setup(def_race_id: str):
    """What the retro card fills in from a Lab race: its tracker (YB id, fleet file, or why
    neither), course, countries."""
    d = store.get_race(def_race_id)
    if not d:
        return JSONResponse({"detail": "not found"}, status_code=404)
    return retro.setup_for(d)


@app.post("/api/retro/ingest")
async def retro_ingest(body: dict):
    """Pull a YB race (entries + full-fleet tracks + results) into the persistent retro archive.
    No `race_id` → the YB id named by the picked race definition's tracker (`def_race_id`). A race
    whose tracker is a fleet file uses POST /api/retro/upload instead."""
    b = body or {}
    rid = b.get("race_id")
    if not rid and b.get("def_race_id"):
        d = store.get_race(b["def_race_id"])
        su = retro.setup_for(d) if d else {"note": "That race isn't in the library."}
        rid = su.get("yb_id")
        if not rid:
            return JSONResponse({"detail": su.get("note")}, status_code=400)
    if not rid:
        return JSONResponse({"detail": "Type a YB race id."}, status_code=400)
    try:
        return await run_in_threadpool(retro.ingest_race, rid)
    except Exception as exc:
        return JSONResponse({"detail": f"Couldn't get the race: {exc}"}, status_code=500)


@app.post("/api/retro/upload")
async def retro_upload(def_race_id: str, race_id: str = None,
                       files: list[UploadFile] = File(...)):
    """Store an uploaded fleet file (GPX: a named <trk> per boat, or one file per boat; CSV: boat,
    time, lat, lon rows) in the retro archive, keyed `race_id` (default: the picked race's id).
    For races on a tracker with no public feed (#310)."""
    d = store.get_race(def_race_id)
    if not d:
        return JSONResponse({"detail": "That race isn't in the library."}, status_code=404)
    got, left = [], trackers.MAX_FILE_BYTES
    for f in files:
        raw = await f.read(left + 1)          # never more than the limit + 1 byte into memory
        if len(raw) > left:
            return JSONResponse({"detail": "File too big."}, status_code=413)
        left -= len(raw)
        got.append((f.filename or "track", raw))
    try:
        res = await run_in_threadpool(retro.ingest_file, (race_id or "").strip() or def_race_id,
                                      got, d)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    if not res.get("ok"):
        return JSONResponse({"detail": res.get("note")}, status_code=409 if res.get("busy") else 400)
    return res


@app.post("/api/retro/run")
async def retro_run(body: dict):
    """R4: per-boat gun-forecast optimize + own-track scoring for the archived fleet. A full fleet
    runs 1-2h — far past the gateway timeout — so this STARTS a background job; poll
    GET /api/retro/run/status. Scope a pilot with teams/limit."""
    b = body or {}
    rid = b.get("race_id")
    if not rid:
        return JSONResponse({"detail": "race_id required"}, status_code=400)
    # No race default (#310): the course comes from the race definition the user picked.
    return retro.start_fleet_job(rid, b.get("def_race_id"), b.get("course_id"), b.get("teams"),
                                 b.get("limit"), b.get("resolution") or "auto")


@app.get("/api/retro/run/status")
async def retro_run_status():
    return retro.fleet_job_status()


# ---- Router check (#418): past races routed blind vs the times sailed (app/valsuite.py) ----
@app.get("/api/valsuite")
async def valsuite_get(job_id: str = ""):
    """The router check's last results (or none yet), its short history and its job's state."""
    from . import jobs, valsuite
    last = await run_in_threadpool(valsuite.load)
    return {"last": last, "history": await run_in_threadpool(valsuite.history),
            "job": jobs.status("valsuite", job_id=job_id),
            "note": None if last else valsuite.NO_RESULTS}


@app.post("/api/valsuite/run")
async def valsuite_run(body: dict = None):
    """Start the router check as a background job (re-routing the fleets takes a while). Refused
    while a retro fleet batch or another check (the nightly) holds the shared batch lock; the run
    itself takes that lock, so neither can start under it."""
    from . import jobs, valsuite
    b = body or {}
    if valsuite.running():
        return {"ok": False, "note": valsuite.BUSY}
    refresh = bool(b.get("refresh", True))
    return jobs.start("valsuite",
                      lambda progress: valsuite.run(refresh=refresh, on_progress=progress))


@app.get("/api/retro/report")
async def retro_report(race_id: str):
    """R5: adherence-vs-finish analysis over the archived fleet runs."""
    try:
        return await run_in_threadpool(retro.report, race_id)
    except Exception as exc:
        return JSONResponse({"detail": f"Couldn't make the report: {exc}"}, status_code=500)


@app.post("/api/retro/polars")
async def retro_polars(body: dict):
    """Match every ingested entry to its public ORC cert + store the converted polar. Countries:
    the ones typed, else the picked race's (`def_race_id`), else the entrants' sail prefixes."""
    b = body or {}
    rid = b.get("race_id")
    if not rid:
        return JSONResponse({"detail": "race_id required"}, status_code=400)
    try:
        return await run_in_threadpool(retro.match_polars, rid, b.get("country") or None,
                                       b.get("def_race_id") or None)
    except Exception as exc:
        return JSONResponse({"detail": f"Couldn't find ORC speeds: {exc}"}, status_code=500)


# ---- Debrief: ACTUAL boat-track ingestion (GPX upload / our boat off the race's tracker) → helm-vs-optimal scoring ---
@app.get("/api/debrief/track")
async def debrief_track_get(race_id: str, recording: float = None):
    t = track.load_track(race_id, recording)
    if not t:
        return {"available": False}
    fixes = t.get("fixes") or []
    return {"available": True, "source": t.get("source"), "boat": t.get("boat"),
            "matched_by": t.get("matched_by"), "n": len(fixes), "window": t.get("window"),
            "recording": track.recording_of(t), "trust": t.get("trust"),
            "sail_changes": len(t.get("sail_log") or []),
            "revision": _man_revision(t),    # content hash: the tack/gybe card's cache key (#375)
            "fixes": [[f["lat"], f["lon"]] for f in fixes]}   # lightweight polyline for the map


def _man_revision(t):
    from . import maneuvers
    return maneuvers.track_revision(t)


@app.get("/api/debrief/maneuvers")
async def debrief_maneuvers(race_id: str = None, recording: float = None, no_race: bool = False):
    """Every tack and gybe in a stored track with its loss (#375, `app/maneuvers.py`). The
    replay map and strip chart can mark them from this same answer."""
    from . import maneuvers
    rid = None if no_race else race_id
    if rid is None and not no_race:
        return JSONResponse({"detail": "race_id or no_race required"}, status_code=422)
    t = await run_in_threadpool(track.load_track, rid, recording)
    if not t:
        return {"available": False, "note": "No track for this recording.", "maneuvers": []}
    res = await run_in_threadpool(maneuvers.analyze, t.get("fixes") or [], t.get("sail_log"),
                                  t.get("trust"))
    return {**res, "race_id": rid, "recording": track.recording_of(t), "source": t.get("source"),
            "revision": maneuvers.track_revision(t)}


@app.post("/api/debrief/track/upload")
async def debrief_track_upload(race_id: str, file: UploadFile = File(...)):
    d = store.get_race(race_id)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    raw = await file.read()
    try:
        # times with no zone are read in the race's zone, never the server's (#310)
        trk = await run_in_threadpool(track.parse_gpx, raw, d.get("timezone") or "")
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400)
    meta = await run_in_threadpool(track.save_track, race_id, trk)
    return {"ok": True, **meta}


@app.post("/api/debrief/track/fetch")
async def debrief_track_fetch(body: dict):
    race_id = (body or {}).get("race_id")
    d = store.get_race(race_id) if race_id else None
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    res = await run_in_threadpool(trackers.boat_track, d, (body or {}).get("boat"))
    if not res.get("ok"):
        return JSONResponse(res, status_code=502 if "failed" in (res.get("note") or "") else 200)
    meta = await run_in_threadpool(track.save_track, race_id, res)
    return {"ok": True, **meta}


@app.get("/api/polar/observed")
async def polar_observed(refresh: bool = False):
    """The boat's OBSERVED polar — measured TWS/TWA/STW only, trust-gated, kite-gated, per
    (TWS, TWA, config) cell (the Polar tab's data; `app/obspolar.py`). Cached on the learning
    volume; `?refresh=1` rebuilds from the agent (~30 s over two races)."""
    from . import obspolar
    return await run_in_threadpool(obspolar.build, bool(refresh))


@app.get("/api/racelog/sessions")
def racelog_sessions():
    """Race-session windows backfilled from the boat (the iPad record switch) — the debrief's
    boat-log source list."""
    from . import monitor
    try:
        return monitor.agent_json(sessionboat.sessions_path())
    except Exception as exc:
        return {"sessions": [], "note": f"agent unreachable: {exc}"}


def agent_timeout_for(hours):
    """Seconds to allow the agent for a call that walks `hours` of full-res record."""
    return max(30.0, 30.0 + 10.0 * float(hours or 0))


def resolve_log_window(body, sessions):
    """Which interval of the boat log a from-log debrief track should cover.

    The button is a hint, not the race (`shared/race_window`): on Jul 18 2026 it stopped 4.2 s
    into a kite hoist and the marker claims 1 h 49 m of a 7 h 22 m race. The agent already
    derives a `window` per session and serves the raw marker alongside it, so the debrief reads
    the DERIVED window by default and keeps the marker for display. Pure function of the request
    and the session list so the read path is testable without an agent.

    Returns {start_ts, end_ts, kind, ...} or None when nothing identifies a session."""
    sid, anchor = body.get("session_id"), body.get("start_ts")
    # Session ids are NOT unique across the boat: the engine store has been recreated, so two
    # different races both carry id=1 (Jul 8 and Jul 15 2026 — found by the e2e check, which got
    # Jul 15's track back when it asked for Jul 8). The marker's start_ts is the discriminator:
    # prefer a session matching BOTH keys, then start_ts alone, then id alone.
    def hit_id(s):
        return sid is not None and s.get("id") == sid

    def hit_ts(s):
        return (anchor is not None and s.get("start_ts") is not None
                and abs(float(s["start_ts"]) - float(anchor)) < 1.0)

    ses = (next((s for s in sessions or () if hit_id(s) and hit_ts(s)), None)
           or next((s for s in sessions or () if hit_ts(s)), None)
           or (next((s for s in sessions or () if hit_id(s)), None) if anchor is None else None))
    w = (ses or {}).get("window") or {}
    marker_a = (ses or {}).get("start_ts", anchor)
    marker_b = (ses or {}).get("end_ts", body.get("end_ts"))
    # `use_marker` is the escape hatch for a crew that means the button — a derived window that
    # cannot be refused is as bad as one that cannot be seen.
    if not body.get("use_marker") and w.get("start_ts") is not None and w.get("end_ts") is not None:
        return {"start_ts": float(w["start_ts"]), "end_ts": float(w["end_ts"]), "kind": "derived",
                "marker_start_ts": marker_a, "marker_end_ts": marker_b,
                "hours": w.get("hours"), "marker_hours": w.get("marker_hours"),
                "provenance": w.get("provenance") or [], "motion_source": w.get("motion_source"),
                "motion_device": w.get("motion_device")}
    if marker_a is None or marker_b is None:
        return None
    note = ("the ⏺ LOG marker, as recorded (requested)" if body.get("use_marker")
            else "the ⏺ LOG marker — no derived window was available for this session")
    return {"start_ts": float(marker_a), "end_ts": float(marker_b), "kind": "marker",
            "marker_start_ts": marker_a, "marker_end_ts": marker_b,
            "hours": round((float(marker_b) - float(marker_a)) / 3600.0, 2),
            "marker_hours": round((float(marker_b) - float(marker_a)) / 3600.0, 2),
            "provenance": [note]}


@app.post("/api/debrief/track/from-log")
def debrief_track_from_log(body: dict):
    res, code = load_log_track(body or {})
    return res if code == 200 else JSONResponse(res, status_code=code)


def load_log_track(body):
    """Build the debrief track from the BOAT'S OWN backfilled log (full-res position/SOG —
    far denser than a public tracker) over a race session: {race_id, session_id?, start_ts,
    end_ts?, name?, use_marker?}. The bounds are the session's DERIVED race window, not the
    button (see `resolve_log_window`); the window used is stored with the track and reported
    back. Stores it exactly like a GPX/YB track; the sail log rides along."""
    body = body or {}
    rid = body.get("race_id") or None
    # `no_race`: a practice sail (#322), stored with no race (track.NO_RACE)
    if (not rid and not body.get("no_race")) or \
            (body.get("start_ts") is None and body.get("session_id") is None):
        return {"detail": "race_id and one of session_id / start_ts are required"}, 422
    t, code = fetch_log_track(body)
    if code != 200:
        return t, code
    meta = track.save_track(rid, t)
    return {"ok": True, **meta, "sail_changes": len(t.get("sail_log") or [])}, 200


def fetch_log_track(body, sessions=None):
    """The boat-log track for a session, in memory → (track, 200) or ({"detail"}, code). Saves
    nothing: `load_log_track` stores it for a debrief, the re-score (#245) only scores it."""
    from . import monitor
    if sessions is None:
        try:
            sessions = (monitor.agent_json(sessionboat.sessions_path(), timeout=30) or {}).get("sessions") or []
        except Exception as exc:
            return {"detail": f"agent unreachable: {exc}"}, 502
    win = resolve_log_window(body, sessions)
    if not win:
        return {"detail": "no such race session on the boat log"}, 404
    # Ask for points in proportion to the window. `/racelog/track` thins to `max_points` (default
    # 2000), so a window that grew 4x would have arrived 4x coarser — 13 s between fixes instead
    # of 3 s — and the debrief would have quietly traded resolution for the hours it just gained.
    hours = (win["end_ts"] - win["start_ts"]) / 3600.0
    pts = max(2000, min(8000, int(hours * 1200)))
    # The agent walks the whole window at full resolution: the 7.4 h Jul 18 race takes ~8.4 s for
    # the track and ~4 s for the trust sweep, so `agent_json`'s 8 s default (which grew a per-call
    # override on 2026-09-09 for exactly this fetch) failed it on the first real run — the
    # override existed and this route never passed it. Scale with the window, never below 30 s.
    tmo = agent_timeout_for(hours)
    try:
        r = monitor.agent_json(f"/racelog/track?start={win['start_ts']}&end={win['end_ts']}"
                               f"&max_points={pts}", timeout=tmo)
    except Exception as exc:
        return {"detail": f"agent unreachable: {exc}"}, 502
    fixes = r.get("fixes") or []
    if len(fixes) < 10:
        return {"detail": "the boat log has no track in that window — has the backfill run "
                          "since the session?"}, 404
    # The TRUST sweep rides with the track (item A): per-channel segments + the danger intervals
    # the scorer refuses bins from. A failed sweep is stored as unavailable and SAID — refusing
    # nothing silently would defeat the guardrail's purpose.
    try:
        trust = monitor.agent_json(f"/racelog/trust?start={win['start_ts']}&end={win['end_ts']}",
                                   timeout=tmo)
        trust["available"] = True
    except Exception as exc:
        trust = {"available": False,
                 "note": f"Instrument check didn't run ({exc}). Nothing was left out, so be "
                         f"careful with boat-model changes from this track."}
    return {"source": "boatlog", "boat": body.get("name"), "fixes": fixes, "n": len(fixes),
            "window": win, "trust": trust, "sail_log": r.get("sail_log") or []}, 200


def rescore_fetch(race_id, window_start):
    """A recording the Lab no longer stores, straight from the boat log, in memory (#245)."""
    from . import monitor, rescore
    try:
        sessions = (monitor.agent_json(sessionboat.sessions_path(), timeout=30) or {}).get("sessions") or []
    except Exception as exc:
        return None, f"boat log unreachable: {type(exc).__name__}"
    body = rescore.log_body_for(window_start, sessions)
    if body is None:
        return None, "not on the boat log any more"
    t, code = fetch_log_track({**body, "race_id": race_id}, sessions)
    return (t, None) if code == 200 else (None, t.get("detail"))


@app.post("/api/debrief/track/clear")
async def debrief_track_clear(body: dict):
    race_id = (body or {}).get("race_id")
    if not race_id:
        return JSONResponse({"detail": "race_id required"}, status_code=400)
    return {"ok": await run_in_threadpool(track.clear_track, race_id,
                                          (body or {}).get("recording"))}


# ---- Lab-4 learning loop: ongoing performance archive + HUMAN-APPROVED boat-model refinement ----
@app.get("/api/learning/debriefs")
async def learning_debriefs(boat_id: str = None, race_id: str = None):
    bid = boat_id or (boats.active_boat() or {}).get("boat_id")
    return {"boat_id": bid, "debriefs": await run_in_threadpool(learning.list_debriefs, bid, race_id)}


@app.get("/api/learning/debriefs/{debrief_id}")
async def learning_debrief(debrief_id: int):
    d = await run_in_threadpool(learning.get_debrief, debrief_id)
    return d or JSONResponse({"detail": "not found"}, status_code=404)


@app.get("/api/learning/proposals")
async def learning_proposals(boat_id: str = None):
    bid = boat_id or (boats.active_boat() or {}).get("boat_id")
    return {"boat_id": bid, "proposals": await run_in_threadpool(learning.list_proposals, bid)}


@app.post("/api/learning/propose")
async def learning_propose(body: dict = None):
    """Propose a boat-model refinement from the archived measured bins. `recordings` (a list of
    race-instance window starts) restricts it to the races the human picked; omit it for all."""
    b = body or {}
    bid = b.get("boat_id") or (boats.active_boat() or {}).get("boat_id")
    if not bid:
        return JSONResponse({"detail": "no active boat"}, status_code=400)
    recs = b.get("recordings")
    if recs is not None and not isinstance(recs, list):
        return JSONResponse({"detail": "recordings must be a list of race-instance window starts"},
                            status_code=422)
    return await run_in_threadpool(learning.propose, bid, recs)


@app.get("/api/learning/bin-sources")
async def learning_bin_sources(boat_id: str = None):
    """The race instances that have measured bins for the boat model — the menu behind choosing
    which races teach the optimizer (the Polar tab's Decisions card)."""
    bid = boat_id or (boats.active_boat() or {}).get("boat_id")
    return {"boat_id": bid, "sources": await run_in_threadpool(learning.bin_sources, bid)}


@app.post("/api/learning/calibrate-waves")
async def learning_calibrate_waves(body: dict = None):
    """Fit the sea-state degradation coefficients (ROUTE_WAVE_K_* per point of sail) from the boat's
    realized-polar archive → a PROPOSED wave_coeffs refinement for human review (never auto-applied)."""
    bid = (body or {}).get("boat_id") or (boats.active_boat() or {}).get("boat_id")
    if not bid:
        return JSONResponse({"detail": "no active boat"}, status_code=400)
    return await run_in_threadpool(learning.calibrate_waves, bid)


@app.get("/api/learning/config-polars")
def learning_config_polars(boat_id: str = None):
    """Observed polars BY SAIL CONFIGURATION (the sails-bar log attributed to every fix) —
    curves for combinations the crossover chart doesn't rate accumulate here over time.
    Defaults to the active boat like the other learning routes: the page sends no boat_id, and
    reading `boat_id IS NULL` always came back empty (#49)."""
    return learning.config_polars(boat_id or (boats.active_boat() or {}).get("boat_id"))


@app.get("/api/learning/trend")
async def learning_trend(boat_id: str = None):
    """Per-race performance series (latest debrief per race) + applied-refinement milestones — the
    multi-race trend of helm%/regret/time-behind so you can see the boat model improving."""
    bid = boat_id or (boats.active_boat() or {}).get("boat_id")
    if not bid:
        return JSONResponse({"detail": "no active boat"}, status_code=400)
    return await run_in_threadpool(learning.trend, bid)


@app.post("/api/learning/proposals/{pid}/apply")
async def learning_apply(pid: int, body: dict = None):
    """HUMAN-APPROVED apply — writes the (optionally edited) refinement to the boat: helm_factor + polar
    overlay for a boat_model proposal, or the sea-state coefficients for a wave_coeffs proposal."""
    body = body or {}
    return await run_in_threadpool(learning.apply_proposal, pid, body.get("helm_factor"),
                                   body.get("adjustments"), body.get("note", ""), body.get("wave_coeffs"))


# ---- Re-score (#245): today's evidence code over the archived recordings, as a versioned run ----
@app.post("/api/learning/rescore")
async def learning_rescore(body: dict = None):
    """Start a re-score of every archived recording of the boat. Files a run; changes nothing."""
    from . import jobs, rescore
    bid = (body or {}).get("boat_id") or (boats.active_boat() or {}).get("boat_id")
    if not bid:
        return JSONResponse({"detail": "no active boat"}, status_code=400)
    return jobs.start("rescore", lambda progress: rescore.run(bid, fetch_track=rescore_fetch,
                                                              on_progress=progress),
                      meta={"boat_id": bid})


@app.get("/api/learning/rescore/status")
async def learning_rescore_status(job_id: str = ""):
    from . import jobs
    return jobs.status("rescore", job_id=job_id)


@app.get("/api/learning/rescore/latest")
async def learning_rescore_latest(boat_id: str = None):
    bid = boat_id or (boats.active_boat() or {}).get("boat_id")
    return {"boat_id": bid, "run": await run_in_threadpool(learning.latest_rescore, bid)}


@app.get("/api/learning/rescore/{run_id}")
async def learning_rescore_get(run_id: int):
    r = await run_in_threadpool(learning.get_rescore, run_id)
    return r or JSONResponse({"detail": "not found"}, status_code=404)


@app.post("/api/learning/rescore/{run_id}/propose")
async def learning_rescore_propose(run_id: int, body: dict = None):
    """Approve a re-score → an ordinary proposal, applied (or not) in Learnings (ADR-0003)."""
    return await run_in_threadpool(learning.rescore_propose, run_id, (body or {}).get("note", ""))


@app.post("/api/learning/rescore/{run_id}/reject")
async def learning_rescore_reject(run_id: int, body: dict = None):
    return await run_in_threadpool(learning.rescore_reject, run_id, (body or {}).get("note", ""))


@app.post("/api/learning/proposals/{pid}/reject")
async def learning_reject(pid: int, body: dict = None):
    return await run_in_threadpool(learning.reject_proposal, pid, (body or {}).get("note", ""))


# ---- Fleet roster auto-import (public data: YB entry list + ORC handicaps) → DRAFT for review ----
def _with_draft_fleet(stored, fleet):
    """The stored race with the Fleet tab's draft roster (unsaved edits included) in place of the saved
    one, when the client sends it — so 'orc' enriches what the user is looking at and a re-import
    carries seeded MMSIs over from it. Anything that isn't a list keeps the saved roster."""
    if isinstance(fleet, str):
        try:
            fleet = json.loads(fleet)
        except ValueError:
            fleet = None
    if not isinstance(fleet, list):
        return stored
    return dict(stored, fleet=[e for e in fleet if isinstance(e, dict)])


def _with_draft_rating(stored, scoring=None, own=None):
    """The stored race with the screen's unsaved scoring block and own-boat entry in place (#311):
    a rating column picked but not saved yet must be the one the re-read uses, or Save would store
    the new column next to ratings read off the old one. `own.division` picks the course. JSON
    strings (the upload form) are parsed; anything that isn't a dict keeps the saved value."""
    def _dict(v):
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                return None
        return v if isinstance(v, dict) else None
    scoring, own = _dict(scoring), _dict(own)
    if scoring is None and own is None:
        return stored
    out = dict(stored)
    if scoring is not None:
        rp = dict(out.get("rules_profile") or {})
        rp["scoring"] = scoring
        out["rules_profile"] = rp
    if own is not None:
        out["own"] = own
    return out


@app.post("/api/fleet/import")
async def fleet_import(body: dict):
    """Build a DRAFT fleet roster from public data — the entry list (YB tracker OR a regatta-website
    URL/pasted text) + ORC cert handicaps. Returns the proposed roster (with match stats); the human
    reviews/edits in the Fleet tab and Saves via POST /api/races (nothing auto-committed). Body:
    {race_id, source: yb|both|website|orc, country?, course_id?, url?, text?, fleet?, scoring?, own?}
    — fleet / scoring / own = the unsaved draft on screen (see _with_draft_fleet / _with_draft_rating)."""
    b = body or {}
    d = store.get_race(b.get("race_id")) if b.get("race_id") else None
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    d = _with_draft_rating(_with_draft_fleet(d, b.get("fleet")), b.get("scoring"), b.get("own"))
    return await run_in_threadpool(fleetimport.import_fleet, d, b.get("source", "both"),
                                   b.get("country") or None, b.get("course_id"),
                                   b.get("url"), b.get("text"))


@app.post("/api/fleet/orc-candidates")
def fleet_orc_candidates(body: dict):
    """Rating candidates for ONE unrated roster boat: {race_id, boat, sail?, country?}, from the
    race's rating feed (ORC today). No country → the race definition's list. The human picks a
    candidate in the Fleet tab; nothing auto-applies."""
    body = body or {}
    d = store.get_race(body.get("race_id")) if body.get("race_id") else None
    if d:
        d = _with_draft_rating(d, body.get("scoring"), body.get("own"))
    return fleetimport.candidates(body.get("boat"), sail=body.get("sail"),
                                  country=body.get("country") or None,
                                  definition=d, course_id=body.get("course_id"),
                                  division=body.get("division"))


@app.post("/api/fleet/own-from-boat")
async def fleet_own_from_boat(body: dict):
    """The race's "Our boat" filled from a boat profile: {race_id, boat_id, scoring?, own?} →
    {own, note}. Name and sail from the profile; with an ORC cert, GPH and the ToT (and ToD) for
    the race's columns, read off the cert again. Nothing is saved: the Lab shows it as an unsaved
    race edit. scoring / own = the unsaved draft on screen."""
    from . import certboat
    b = body or {}
    d = store.get_race(b.get("race_id")) if b.get("race_id") else None
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    boat = boats.get_boat(b.get("boat_id")) if b.get("boat_id") else None
    if not boat:
        return JSONResponse({"detail": "unknown boat_id"}, status_code=404)
    d = _with_draft_rating(d, b.get("scoring"), b.get("own"))
    own, note = await run_in_threadpool(certboat.own_from_boat, boat, d)
    return {"own": own, "note": note, "boat_id": boat["boat_id"]}


@app.post("/api/fleet/import/upload")
async def fleet_import_upload(race_id: str, country: str = None, course_id: str = None,
                             file: UploadFile = File(...), fleet: str = Form(None),
                             scoring: str = Form(None), own: str = Form(None)):
    """Extract a fleet roster from an uploaded entry-list PDF → ORC-enrich → DRAFT for review.
    `fleet` (form field, JSON) = the draft roster on screen, for carrying seeded MMSIs over."""
    d = store.get_race(race_id)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    d = _with_draft_rating(_with_draft_fleet(d, fleet), scoring, own)
    raw = await file.read()
    r = await run_in_threadpool(fleetimport.roster_from_pdf, raw)
    if not r.get("ok"):
        return r
    return await run_in_threadpool(fleetimport.pack_with_orc, r["entries"], "website", country,
                                   d, course_id)


# ---- Monitor (shore-side live view: fleet via public tracker + our boat via cloud telemetry) --
@app.get("/api/monitor")
async def monitor_view(race_id: str, demo: bool = False):
    d = store.get_race(race_id)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    return await run_in_threadpool(monitor.snapshot, d, demo)


# ---- Checklist prep progress (team check-off; kept in labstate, not the RaceDefinition) -------
@app.get("/api/checklist")
async def checklist_get(race_id: str):
    return {"checked": labstate.get("checklist:" + race_id) or {}}


@app.post("/api/checklist")
async def checklist_set(body: dict):
    race_id = (body or {}).get("race_id")
    if not race_id:
        return JSONResponse({"detail": "race_id required"}, status_code=400)
    checked = {k: True for k, v in ((body or {}).get("checked") or {}).items() if v}
    labstate.set("checklist:" + race_id, checked)
    return {"saved": True, "checked": checked}


# ---- Forecast plume (every router model along the planned route, run by run) -----------------
@app.on_event("startup")
def _plume_startup():
    """The hourly plume recorder — only when PLUME_RECORDER=1 (see app/plume.py)."""
    from . import plume
    plume.start_recorder()


@app.get("/api/plume")
async def plume_get():
    """The current forecast plume (what the boat gets) + its target and the last push."""
    from . import plume
    v = await run_in_threadpool(plume.view)
    return dict(v, target=plume._labstate_get(plume._KEY_TARGET),
                last_push=plume.last_push(), recorder=plume._THREAD is not None)


@app.post("/api/plume/target")
async def plume_target(body: dict):
    """Pin the plume to a race: {race_id, playbook_id?} (empty race_id → follow the boat's push)."""
    from . import plume
    b = body or {}
    return {"target": plume.set_target(b.get("race_id"), b.get("playbook_id"),
                                       lat=b.get("lat"), lon=b.get("lon"))}


@app.post("/api/plume/refresh")
async def plume_refresh():
    """Run one recorder pass now (background job; poll /api/plume/refresh/status)."""
    from . import jobs, plume
    return jobs.start("plume", lambda progress: plume.run_once(on_progress=progress))


@app.get("/api/plume/refresh/status")
async def plume_refresh_status():
    from . import jobs
    return jobs.status("plume")


# ---- Lock-in & Deploy -------------------------------------------------------------------------
@app.get("/api/deploy")
async def deploy_readiness(race_id: str, course_id: str = None):
    """Per-race deploy readiness (course/fleet/checklists/playbook status) + frozen playbooks + the
    locked-in selection + onboard targets."""
    r = deploy.readiness(race_id, course_id)
    if r is None:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    return r


@app.post("/api/deploy/lock-in")
async def deploy_lock_in(body: dict):
    """Lock a frozen playbook in as the race's deploy homework. Body: {race_id, playbook_id}."""
    race_id = (body or {}).get("race_id")
    playbook_id = (body or {}).get("playbook_id")
    if not race_id or not playbook_id:
        return JSONResponse({"detail": "race_id and playbook_id required"}, status_code=400)
    from . import routesafety
    b = pbstore.get(playbook_id)
    why = routesafety.refusal(b) if b else None    # #242: never lock in a route not proven safe
    if why:
        return JSONResponse({"detail": why}, status_code=409)
    state = deploy.lock_in(race_id, playbook_id)
    if state is None:
        return JSONResponse({"detail": "No race plan for this race."}, status_code=404)
    return {"locked_in": True, "lock_in": state}


@app.post("/api/deploy/push")
async def deploy_push(body: dict):
    """Push the locked homework + playbook straight onto the boat (Pi engine over Tailscale, Orin
    copilot via the console proxy). Overwrites the previous load. Body: {race_id}."""
    race_id = (body or {}).get("race_id")
    if not race_id:
        return JSONResponse({"detail": "race_id required"}, status_code=400)
    res = await run_in_threadpool(deploy.push, race_id)
    if res is None:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    return res


@app.get("/api/deploy/boat")
async def deploy_boat():
    """What is on the boat: the last push the Lab recorded + a live read-only check of what the Pi
    engine and Orin copilot have loaded right now (Tailscale GETs; `reachable: false` when the boat
    is off the line)."""
    live = await run_in_threadpool(deploy.boat_status)
    return {"last_push": deploy.last_push(), "boat": live}


@app.get("/api/deploy/package/{race_id}/download")
async def deploy_package(race_id: str, course_id: str = None):
    """The combined homework package (ready-to-POST course_load + fleet_load + iPad checklists)."""
    pkg = deploy.package(race_id, course_id)
    if pkg is None:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    from fastapi.responses import Response
    return Response(content=json.dumps(pkg, indent=2), media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="homework_{race_id}.json"'})


@app.post("/api/races")
async def save_race(body: dict):
    """Save a (human-reviewed) RaceDefinition to the library. Errors don't block saving a draft —
    they're surfaced so the team finishes review — but a race_id is required. `{"draft": true}` marks
    a freshly extracted (re-)ingest draft: its empty prep fields don't wipe the stored ones."""
    definition = (body or {}).get("definition") or body
    if not definition.get("race_id"):
        return JSONResponse({"detail": "definition.race_id required"}, status_code=400)
    report = {}
    rid = _write_race(definition, draft=bool((body or {}).get("draft")), report=report)
    errors, warnings = race_def.validate(definition)
    out = {"saved": True, "race_id": rid, "errors": errors, "warnings": warnings,
           "reviewed": bool(definition.get("reviewed"))}
    if report.get("rating_fixes"):
        out["rating_fixes"] = report["rating_fixes"]
    return out


# The race's own chart waypoints (#388): [{id, name, lat, lon}], added on the chart. Not course
# marks: the router, the course hash and the boat never read them. Only POST
# /api/races/{rid}/waypoints changes them, one edit at a time (add / rename / delete by id), so two
# people editing at once each keep their change; every other save keeps the stored ones
# (see _write_race).
MAX_WAYPOINTS = 200
WAYPOINT_NAME_MAX = 40


def _wp_name(v):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:WAYPOINT_NAME_MAX]


def _wp_point(lat, lon):
    """(lat, lon) or None. Longitude goes to -180..180 (a chart panned past the dateline)."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)) or abs(lat) > 90:
        return None
    return round(lat, 6), round(((lon + 180.0) % 360.0) - 180.0, 6)


def _wp_new_id(have):
    """A fresh random id, never one used before (#551 review): a reused id would let a stale
    delete from another tab remove the new point. Older wpN ids stay as they are."""
    import secrets
    while True:
        wid = "w" + secrets.token_hex(5)
        if wid not in have:
            return wid


def edit_waypoints(current, body):
    """Apply one edit to a waypoint list. Returns (new list, the waypoint touched, None) or
    (None, None, (status, plain reason))."""
    wps = [dict(w) for w in (current or []) if isinstance(w, dict) and w.get("id")]
    ids = {w["id"] for w in wps}
    op = (body or {}).get("op")
    if op == "add":
        if len(wps) >= MAX_WAYPOINTS:
            return None, None, (422, f"{MAX_WAYPOINTS} waypoints at most.")
        pt = _wp_point(body.get("lat"), body.get("lon"))
        if pt is None:
            return None, None, (422, "The waypoint needs a position on the map.")
        # Undo of a delete puts it back with its old id, at its old place in the list
        wid = re.sub(r"[^A-Za-z0-9_-]", "", str(body.get("id") or ""))[:24]
        if not wid or wid in ids:
            wid = _wp_new_id(ids)
        w = {"id": wid, "name": _wp_name(body.get("name")) or f"WP {len(wps) + 1}", "lat": pt[0], "lon": pt[1]}
        at = body.get("at")
        if isinstance(at, int) and not isinstance(at, bool) and 0 <= at <= len(wps):
            wps.insert(at, w)
        else:
            wps.append(w)
        return wps, w, None
    if op in ("rename", "delete"):
        hit = next((w for w in wps if w["id"] == body.get("id")), None)
        if hit is None:
            return None, None, (404, "That waypoint is gone. Someone may have deleted it.")
        if op == "delete":
            return [w for w in wps if w is not hit], hit, None
        name = _wp_name(body.get("name"))
        if not name:
            return None, None, (422, "Give the waypoint a name.")
        hit["name"] = name
        return wps, hit, None
    return None, None, (422, "op must be add, rename or delete.")


@app.post("/api/races/{rid}/waypoints")
@_race_rmw
def race_waypoints_edit(rid: str, body: dict):
    """One edit to the race's chart waypoints. Body {op: "add", name, lat, lon, id?, at?} |
    {op: "rename", id, name} | {op: "delete", id}. Answers the whole list as stored now."""
    d = store.get_race(rid)                    # under the race's lock (_race_rmw)
    if not d:
        return JSONResponse({"detail": "unknown race"}, status_code=404)
    wps, hit, err = edit_waypoints(d.get("waypoints"), body)
    if err:
        return JSONResponse({"detail": err[1], "waypoints": d.get("waypoints") or []},
                            status_code=err[0])
    if wps:
        d["waypoints"] = wps
    else:
        d.pop("waypoints", None)
    _write_race(d, waypoints=True)
    return {"saved": True, "race_id": rid, "waypoint": hit, "waypoints": wps}


# Fields OWNED by other tabs / built up over prep — a re-ingested draft (e.g. the SIs landing
# ~race week) must not wipe them when the fresh extraction doesn't carry them.
_PRESERVE_ON_SAVE = ("fleet", "own", "division_starts", "tracker", "learnings_notes",
                     "watch_plan")


def _prep_empty(key, value):
    """True when a draft's value for a preserved field carries nothing (the extractor emits `fleet: []`,
    and the review form gives every race an empty two-team watch-plan skeleton)."""
    if not value:
        return True
    if key == "watch_plan" and isinstance(value, dict):
        teams = value.get("teams") or {}
        if not isinstance(teams, dict) or not all(isinstance(t, dict) for t in teams.values()):
            return False   # malformed → treat as real content, never crash the save
        return not value.get("blocks") and not any(t.get("members") for t in teams.values())
    return False


def _rating_fixes(definition):
    """Clear imported ratings that no longer match their boat's column (#311, any save: a column
    picked in Rules, a division moved, a candidate applied). Returns what the screen must take back
    ({fleet, own, boats, note}) or None when nothing changed."""
    hit = race_def.clear_stale_ratings(definition)
    if not hit["boats"] and not hit["own"]:
        return None
    bits = []
    if hit["boats"]:
        n = len(hit["boats"])
        bits.append(f"Old ratings cleared on {n} boat{'s' if n != 1 else ''}. Re-read ratings.")
    if hit["own"]:
        bits.append(fleetimport.OWN_REENTER + ".")
    return {"fleet": definition.get("fleet") or [], "own": definition.get("own") or {},
            "boats": hit["boats"], "own_cleared": hit["own"], "note": " ".join(bits)}


def _keep_rating_config(definition, prior):
    """A re-ingest draft that leaves the rating setup blank keeps the confirmed one (Codex on #333):
    re-reading the NOR/SI must not wipe a column the user picked, then clear every rating against
    the blank setup. What the new extraction does name wins."""
    old_sc = ((prior.get("rules_profile") or {}).get("scoring")) or {}
    if not isinstance(definition.get("rules_profile"), dict):
        definition["rules_profile"] = {}
    rp = definition["rules_profile"]
    if not isinstance(rp.get("scoring"), dict):
        rp["scoring"] = {}
    sc = rp["scoring"]
    # the columns go as one group: a new extraction naming any column replaces the whole old setup
    # (an old per-course column must not outrank a new race-wide one)
    cols = ("rating_column", "rating_column_tod", "course_columns")
    if not any(sc.get(k) for k in cols):
        for k in cols:
            if old_sc.get(k):
                sc[k] = old_sc[k]
    for k in ("rating_system", "rating_countries"):
        if old_sc.get(k) and not sc.get(k):
            sc[k] = old_sc[k]
    if prior.get("venue_country") and not definition.get("venue_country"):
        definition["venue_country"] = prior["venue_country"]


def _write_race(definition, draft=False, overrides=False, report=None, stations=False,
                limits=False, sail_chart=False, waypoints=False):
    """Persist a RaceDefinition. A preserved field is restored from the stored copy when the save
    omits the key, or — for a re-ingest `draft` only — sends it empty. An ordinary save that sends
    an empty value (the user cleared the notes / emptied the roster) is stored as sent.

    A course's chart overrides (#242) are only ever changed by the chart-override route
    (`overrides=True`). Every other save keeps the stored ones, whatever it sends: a tab saving a
    copy of the race from before an override (or a removal) can't undo it (Codex on #287).

    The race's weather-station picks (`stations`) work the same way: only the stations route
    (`stations=True`) changes them, so a re-ingest or another tab's save keeps them. So do the
    race's wind + wave limits (#474, `limits=True`), its locked sail chart (#501,
    `sail_chart=True`) and its chart waypoints (#388, `waypoints=True`)."""
    rid = _race_key(definition.get("race_id", ""))
    with race_write_lock(rid):
        return _write_race_locked(rid, definition, draft, overrides, report, stations, limits,
                                  sail_chart, waypoints)


def _write_race_locked(rid, definition, draft, overrides, report, stations, limits, sail_chart,
                       waypoints):
    prior = store.get_race(rid)
    definition.pop("saved_at", None)          # the GET's file time, not race data (#570)
    for key, mine in (("stations", stations), ("route_limits", limits),
                      ("sail_chart", sail_chart), ("waypoints", waypoints)):
        if not mine:
            if (prior or {}).get(key):
                definition[key] = prior[key]
            else:
                definition.pop(key, None)
    if not overrides:
        kept = {c.get("id"): c.get("chart_overrides") for c in (prior or {}).get("courses") or []
                if isinstance(c, dict) and c.get("chart_overrides")}
        for c in definition.get("courses") or []:
            if not isinstance(c, dict):
                continue
            if kept.get(c.get("id")):
                c["chart_overrides"] = kept[c.get("id")]
            else:
                c.pop("chart_overrides", None)
    if prior:
        for k in _PRESERVE_ON_SAVE:
            if not prior.get(k):
                continue
            if k not in definition or (draft and _prep_empty(k, definition[k])):
                definition[k] = prior[k]
    if prior and draft:
        _keep_rating_config(definition, prior)
    fixes = _rating_fixes(definition)
    if report is not None and fixes:
        report["rating_fixes"] = fixes
    os.makedirs(INGESTED_DIR, exist_ok=True)
    atomicio.write_json(os.path.join(INGESTED_DIR, f"{rid}.json"), definition, indent=2)
    return rid


@app.post("/api/races/{rid}/approve")
@_race_rmw
async def approve_race(rid: str, body: dict):
    """Sign-off: mark a reviewed RaceDefinition approved (persists any edits sent with it). Refuses
    to approve a definition with BLOCKING errors — warnings (needs-review items) don't block sign-off
    but are returned. `{"approved": false}` clears the flag (un-approve)."""
    definition = (body or {}).get("definition") or store.get_race(rid)
    if not definition or not definition.get("race_id"):
        return JSONResponse({"detail": "race not found / missing race_id"}, status_code=404)
    approved = (body or {}).get("approved", True)
    errors, warnings = race_def.validate(definition)
    if approved and errors:
        return JSONResponse({"detail": f"cannot approve — {len(errors)} blocking error(s); "
                                       "fix them first", "errors": errors, "warnings": warnings,
                             "reviewed": False}, status_code=400)
    if approved:
        definition["reviewed"] = True
        definition["reviewed_at"] = _today()
    else:
        definition["reviewed"] = False
        definition.pop("reviewed_at", None)
    report = {}
    saved_rid = _write_race(definition, report=report)
    out = {"saved": True, "race_id": saved_rid, "reviewed": approved,
           "reviewed_at": definition.get("reviewed_at"), "errors": errors, "warnings": warnings}
    if report.get("rating_fixes"):
        out["rating_fixes"] = report["rating_fixes"]
    return out


@app.get("/favicon.ico")
async def favicon():
    """A tiny inline SVG mark so browsers stop logging a 404 for /favicon.ico (and the tab gets an
    icon). Declared before the static mount so it wins."""
    from fastapi.responses import Response
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
           b'<rect width="32" height="32" rx="6" fill="#0e1622"/>'
           b'<path d="M16 5 L25 24 H7 Z" fill="#3aa0ff"/>'
           b'<rect x="6" y="24" width="20" height="3" rx="1.5" fill="#7bc0ff"/></svg>')
    return Response(content=svg, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


class ShellFiles(StaticFiles):
    """The static shell with `Cache-Control: no-cache` (#325): without it Chrome guessed a cache
    life from Last-Modified and kept running an old app.js for hours after a deploy. no-cache
    still caches; the browser asks each time and gets a 304 (ETag) when nothing changed."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


# The Lab web shell (static). Declared last so the /api routes match first; html=True serves
# index.html at "/". Client-side hash routing handles the section tabs.
app.mount("/", ShellFiles(directory=os.environ.get("WEB_DIR", "/srv/web"), html=True), name="web")

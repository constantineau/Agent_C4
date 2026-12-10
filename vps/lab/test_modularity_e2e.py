"""Modularity acceptance test (#315, map #316): a second boat on a race far from Lake Huron.

Agent C4 must work for ANY boat and ANY regatta. This runs Bravo (vps/lab/testdata/boats/bravo.json, its
own ORC cert polar) on a synthetic offshore race in the English Channel — tidal water, outside the
Great Lakes and outside US charts — through the Lab's route, playbook and debrief, and through the
Orin's onboard re-route. (The Pi engine half is vps/agent/test_modularity_e2e_onboard.py.)

What it asserts, for every surface:
  * no sr33 file is ever opened (polar, per-sail polars, crossovers, speed guide, sr33.json) —
    a Python audit hook watches every open() while the run is in progress;
  * no "sr33" or "bayview" default shows up in what the run returns;
  * regional data that doesn't exist here (currents, waves, depth charts) is said plainly in the
    result, never silently dropped.

No network: the forecast is a synthetic two-model wind field, the shoreline is a fixture box for
the Isle of Wight, the current/wave builders run for real (the Channel is open-sea water,
but no forecast reaches a race this far ahead, so they say none without fetching). The US-only
sources are checked to say "outside coverage" offline: LMHOFS and GLWU by their water masks, NOAA
ENC against a stubbed US-only cell catalog, HRRR by its area.

The race: Europe/London time zone, a fleet-file tracker (not YB), no ORC column named. The boat:
Bravo's ORC cert polar; the playbook runs Bravo with a synthetic sail model of its own (G1, A2,
S2) so its sail calls can be checked by name.

The 9 assertions of #315, by test (the Pi engine's are in the onboard file):
  1 route on Bravo's polar, says no current / waves / depth   test_route_*
  2 playbook: every route on Bravo's polar, its sails, its boat model, the data block
                                                              test_playbook_*
  3 debrief scored against Bravo's polar                      test_debrief_*
  4 gun time in the race's zone; none is a review error       test_gun_*
  5 fleet ratings: "rating column unknown"                    test_fleet_ratings_say_which_number
  7 Orin re-route on Bravo's polar and boat id                test_orin_*
  9 Lab prompts never say SR33                                test_lab_prompts_never_say_sr33

Parts that fail on today's dev are strict expected failures, each naming the ticket that fixes it.
When a fix lands, its xfail turns into an unexpected pass and this file FAILS: the fixer removes
the marker (and may adapt the "deploy" step to the real interface, keeping the assertions).

Runs in the Lab image (tools/ci/run.sh):  python3 -m pytest -q /repo/vps/lab/test_modularity_e2e.py
"""
import contextlib
import copy
import importlib
import json
import os
import re
import sys
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
os.environ["PLAYBOOK_DIR"] = os.path.join(_tmp, "playbooks")
os.environ["GRIB_CACHE"] = os.path.join(_tmp, "gribcache")
os.environ["COASTLINE_CACHE"] = os.path.join(_tmp, "coastline")
os.environ["ENC_CACHE"] = os.path.join(_tmp, "enc")
os.environ["REROUTE_DIR"] = os.path.join(_tmp, "reroute")
os.environ["PLUME_DIR"] = os.path.join(_tmp, "plume")
os.environ["GRIB_ISOLATE_PARSE"] = "0"
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("REROUTE_BOAT", None)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

# ---- the sr33 guard: every open() of an sr33 file while a run is watched ------------------------
_SR33_FILE = re.compile(r"sr33", re.I)
_watching = []          # stack of lists; the innermost records


def _audit(event, args):
    if event == "open" and _watching and args:
        path = args[0]
        if isinstance(path, bytes):
            path = path.decode("utf-8", "replace")
        if isinstance(path, str) and _SR33_FILE.search(os.path.basename(path)):
            _watching[-1].append(path)


sys.addaudithook(_audit)


@contextlib.contextmanager
def watch():
    """Record every sr33 file opened inside the block. The Lab parses its polar / sail files once
    and keeps them in module caches, so those are dropped first: data read earlier in the process
    must not slip past the guard as an in-memory copy."""
    for mod, names in (("app.polars", ("_CACHE", "_SAIL_CACHE")), ("app.sailplan", ("_CACHE",))):
        m = sys.modules.get(mod)
        for n in names:
            if m is not None and hasattr(m, n):
                setattr(m, n, None)
    seen = []
    _watching.append(seen)
    try:
        yield seen
    finally:
        _watching.pop()


def no_sr33_text(obj):
    """The words 'sr33' / 'bayview' anywhere in a result (log lines excluded)."""
    if isinstance(obj, dict):
        obj = {k: v for k, v in obj.items() if k != "log"}
    text = json.dumps(obj, default=str).lower()
    return [w for w in ("sr33", "bayview") if w in text]


def says_missing(obj, *topics):
    """A plain sentence in the result (not the log) saying `topic` data is missing here."""
    if isinstance(obj, dict):
        obj = {k: v for k, v in obj.items() if k != "log"}
    text = json.dumps(obj, default=str).lower()
    for t in topics:
        if re.search(r"\b(no|without|missing|not (loaded|available|checked))\b[^\"]{0,60}" + t, text) \
                or re.search(t + r"[^\"]{0,60}\b(missing|not (loaded|available|checked)|none)\b", text):
            return True
    return False


# ---- the race: offshore English Channel, tidal, outside US water ---------------------------------
T0 = 1_811_224_800          # 2027-05-25 06:00Z
RID = "channel-offshore-test"
RACE = {
    "schema_version": "0.1", "race_id": RID, "name": "Channel Offshore Test", "year": 2027,
    "rules_profile": {"rrs_edition": "2025-2028", "tracker_permitted": False},
    "timezone": "Europe/London", "division_starts": {"IRC 2": "2027-05-25T07:00:00"},
    "own": {"division": "IRC 2"},
    # not YB: the fleet's tracks come from a file the user uploads (#310). No ORC column is named.
    "tracker": {"provider": "file"},
    "courses": [{
        "id": "c", "name": "Channel triangle",
        "start": {"type": "point", "lat": 50.30, "lon": -1.30},
        "marks": [{"name": "South", "type": "buoy", "lat": 50.10, "lon": -1.00, "rounding": "port"}],
        "finish": {"points": [{"lat": 50.32, "lon": -0.75}]},
    }],
}
MODELS = ["gfs", "ecmwf"]
# a box of land where the Isle of Wight is (north of the course): the global shoreline, offline
WIGHT = [[(-1.58, 50.57), (-1.07, 50.57), (-1.07, 50.77), (-1.58, 50.77), (-1.58, 50.57)]]


def load_bravo():
    with open(os.path.join(HERE, "testdata", "boats", "bravo.json")) as f:
        return json.load(f)


BRAVO = load_bravo()
assert BRAVO.get("cert_polar"), "bravo.json must carry its own polar"


# ---- the Lab, with no network ----------------------------------------------------------------
from app import boats, judge, synthesis, main, racestart, fleetimport, retro  # noqa: E402
import boat_fixtures  # noqa: E402
boat_fixtures.install()      # bravo is a test-only boat: the shipped library never holds it
from app import wind as WIND  # noqa: E402
from app.geo import coastline  # noqa: E402
from app.wind import grib, windfield  # noqa: E402
from shared import boat_profile, race_def  # noqa: E402


def _frames(model, u0, v0):
    lat = np.arange(49.0, 51.51, 0.25)
    lon = np.arange(-3.0, 1.01, 0.25)
    out = []
    for k in range(0, 52, 3):
        u = np.full((lat.size, lon.size), u0 + 0.03 * k) + np.linspace(0, 1, lon.size)[None, :]
        v = np.full((lat.size, lon.size), v0 - 0.02 * k) + np.linspace(0, 1, lat.size)[:, None]
        out.append(grib.GribFrame(model, "det", float(T0 + k * 3600), lat, lon, u, v, True))
    return out


_SERIES = {("gfs", "det"): _frames("gfs", 4.0, -3.0), ("ecmwf", "det"): _frames("ecmwf", 3.0, -4.0)}


def fake_windfield(bbox, t_start, t_end, models=(), ensemble_members=0, on_progress=None,
                   model_weights=None, model_bias=None, fallback_tries=None):
    meta = [{"model": m, "cycle": "2027-05-25 00Z", "members": 1, "frames": 18,
             "expected_frames": 18, "cycle_fallbacks": 0, "priority": 1.0,
             "kind": "deterministic"} for m in ("gfs", "ecmwf")]
    return windfield.WindField(dict(_SERIES), meta, bbox, t_start, t_end,
                               model_weights=model_weights, model_bias=model_bias)


WIND.build_windfield = fake_windfield
synthesis.pb.build_windfield = fake_windfield          # playbook imported it by name
coastline.ensure_global = lambda cache_dir=None: {}
coastline.layers_in_bbox = lambda bbox, cache_dir=None: {"land": [WIGHT], "lakes": [], "islands": []}
judge._oracle_windfield = lambda bbox, start, t_end, models, race_id, log: (
    fake_windfield(bbox, start, t_end), "forecast")
boats.set_active("bravo")

# ---- Bravo with its own sail model (#315 Setup: "a different sail inventory (G1, A2, S2)") --------
# The cert has no per-sail curves, so the test gives Bravo a synthetic sail model written as its OWN
# polar files (genoa G1 up to 100° TWA, asym A2 to 145°, sym S2 below), in a boat-data dir of
# its own. Same boat id, same envelope (the cert): the playbook routes and calls sails on it.
from shared import boat_polar as BP  # noqa: E402

BRAVO_SAILS_DIR = os.path.join(_tmp, "boatdata")
os.makedirs(BRAVO_SAILS_DIR)
_ZONES = (("G1", "Genoa (G1)", 0.0, 100.0), ("A2", "Asym A2", 100.0, 145.0),
          ("S2", "Symmetric kite (S2)", 145.0, 180.0))


def _write_bravo_sails():
    cert = [list(map(float, r)) for r in BRAVO["cert_polar"]]
    tws = sorted({r[0] for r in cert})
    beat = {t: min(r[1] for r in cert if r[0] == t) for t in tws}
    xo = {"boat_id": "bravo", "source": "test: synthetic sail model",
          "sail_names": {n: label for n, label, _a, _b in _ZONES},
          "inventory": [n for n, *_ in _ZONES], "tws_buckets": [int(t) for t in tws],
          "crossovers": {str(int(t)): [{"sail": n, "short": n, "label": label,
                                        "twa_min": max(lo, beat[t]), "twa_max": hi}
                                       for n, label, lo, hi in _ZONES] for t in tws},
          "overlaps": {}}
    # each sail is the cert inside its zone, 10% off it outside: the envelope stays the cert
    sp = {"boat_id": "bravo", "sails": {n: [[t, a, round(v * (1.0 if lo <= a <= hi else 0.9), 3)]
                                            for t, a, v in cert] for n, _l, lo, hi in _ZONES}}
    for name, obj in (("bravo_test_envelope.json", cert), ("bravo_test_crossovers.json", xo),
                      ("bravo_test_sail_polars.json", sp)):
        with open(os.path.join(BRAVO_SAILS_DIR, name), "w") as f:
            json.dump(obj, f)


_write_bravo_sails()
# the boat-data dirs the Lab already reads stay (so an sr33 lookup would still find, and the guard
# catch, sr33's files); Bravo's own dir comes first
os.environ["BOAT_DATA_DIR"] = os.pathsep.join((BRAVO_SAILS_DIR,) + tuple(BP.data_dirs()))
BRAVO_SAILS = dict(copy.deepcopy(BRAVO), sail_inventory=["G1", "A2", "S2"], loa_m=10.7,
                   polar_files={"envelope": "bravo_test_envelope.json",
                                "sail_polars": "bravo_test_sail_polars.json",
                                "crossovers": "bravo_test_crossovers.json"})
BRAVO_SAILS_POLAR = BP.resolve(BRAVO_SAILS)
assert BRAVO_SAILS_POLAR and BRAVO_SAILS_POLAR["crossovers"] and BRAVO_SAILS_POLAR["sail_polars"]
BRAVO_POLAR = BP.resolve(BRAVO)
BRAVO_SAIL_NAMES = {"G1", "A2", "S2"}


@contextlib.contextmanager
def routes_seen():
    """Every optimizer.optimize_course call inside the block: (boat polar block, wind field)."""
    from app import optimizer
    real, calls = optimizer.optimize_course, []

    def spy(*a, **kw):
        calls.append((kw.get("boat_polar"), a[3] if len(a) > 3 else kw.get("wf")))
        return real(*a, **kw)

    optimizer.optimize_course = spy
    try:
        yield calls
    finally:
        optimizer.optimize_course = real

# observation station lists (#309), offline: a small fake of aviationweather.gov's station list
# (answering for the asked box) and NDBC's active table. The live probes say every station reports.
from app import obsarea  # noqa: E402
_AWC = [("EGHI", 50.95, -1.357, "Southampton"), ("EGHH", 50.78, -1.842, "Bournemouth"),
        ("KFLL", 26.079, -80.162, "Ft Lauderdale-Hollywood Intl"), ("KAPN", 45.07, -83.56, "Alpena")]
_NDBC = ('<stations><station id="LKWF1" lat="26.612" lon="-80.034" name="Lake Worth" met="y"/>'
         '<station id="62103" lat="49.9" lon="-2.9" name="Channel Lightship" met="y"/></stations>')
STATION_FETCHES = []


def _station_list(url, timeout=20):
    STATION_FETCHES.append(url)
    if "aviationweather" in url:
        s, w, n, e = (float(x) for x in re.search(r"bbox=([^&]+)", url).group(1).split(","))
        return json.dumps([{"icaoId": i, "lat": la, "lon": lo, "site": nm, "siteType": ["METAR"]}
                           for i, la, lo, nm in _AWC if s <= la <= n and w <= lo <= e])
    return _NDBC


obsarea._get = _station_list
synthesis._probe_metars = lambda ids, timeout=12: set(ids)
synthesis._probe_ndbc = lambda sid, timeout=8: True


def bravo_track():
    """Bravo's recording of the race: the rhumb line start → South → finish at ~6 kn."""
    pts = [(50.30, -1.30), (50.10, -1.00), (50.32, -0.75)]
    fixes, t = [], T0
    for (a0, o0), (a1, o1) in zip(pts, pts[1:]):
        for i in range(60):
            f = i / 60.0
            fixes.append({"t": t, "lat": a0 + (a1 - a0) * f, "lon": o0 + (o1 - o0) * f,
                          "sog": 6.0, "cog": 140.0, "stw": 6.0, "tws": 11.0, "twa": 60.0,
                          "twd": 230.0})
            t += 120
    return {"source": "boatlog", "fixes": fixes, "window": {"start_ts": T0, "end_ts": t}}


@pytest.fixture(autouse=True)
def _known_fail_line(request):
    """Name each expected failure in run.sh's summary ([KNOWN-FAIL] lines), through pytest's capture.
    A strict xfail that passes fails the file, so these lines only stand on a green run."""
    yield
    m = request.node.get_closest_marker("xfail")
    if m:
        cap = request.config.pluginmanager.getplugin("capturemanager")
        with (cap.global_and_fixture_disabled() if cap else contextlib.nullcontext()):
            print(f"\n[KNOWN-FAIL] {request.node.name}: {m.kwargs.get('reason')}")


def xfail(ticket, why):
    # only a failed assertion is the known gap: any other error (a crash) fails CI
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"{why} ({ticket})")


# ==== 1. Lab route (the Optimize button) =========================================================
@pytest.fixture(scope="module")
def route():
    with watch() as seen, routes_seen() as calls:
        r = main._run_optimize(RACE, "c", T0, MODELS, 0)
    return r, seen, calls


def test_route_runs_for_bravo(route):
    r = route[0]
    assert r.get("available") is not False, r.get("note")
    assert r.get("complete") and r.get("total_hours")
    assert (r.get("boat") or {}).get("boat_id") == "bravo"


def test_route_is_on_bravos_polar(route):
    """#315 (1): the route says, and the optimizer was handed, Bravo's own polar."""
    r, _, calls = route
    assert (r.get("polar") or {}).get("boat_id") == "bravo", r.get("polar")
    assert r["polar"]["version"] == BRAVO_POLAR["version"]
    assert calls and all((bp or {}).get("version") == BRAVO_POLAR["version"] for bp, _wf in calls)


def _seg_speed_ratios(path, wf):
    """For each step of a routed path: speed made good / Bravo's polar speed at the wind there."""
    from shared import polar as SPOL
    from app import optimizer
    pts = [tuple(map(float, p)) for p in BRAVO["cert_polar"]]
    out = []
    for a, b in zip(path, path[1:]):
        dt_h = (b["t"] - a["t"]) / 3600.0
        w = wf.wind_at(a["lat"], a["lon"], a["t"])
        if dt_h <= 0 or not w:
            continue
        hdg = optimizer._bearing(a["lat"], a["lon"], b["lat"], b["lon"])
        twa = abs(((hdg - w[1] + 180.0) % 360.0) - 180.0)
        v = SPOL.lookup(pts, w[0], twa)
        if v > 0.5:
            out.append(optimizer._hav_nm(a["lat"], a["lon"], b["lat"], b["lon"]) / dt_h / v)
    return out


def test_route_leg_speed_is_bravos(route):
    """#315 (1), spot-check: the boat speed along the first leg is Bravo's polar speed at the wind
    the router saw (no current, no waves, helm 1.0), not sr33's or anyone else's."""
    r, _, calls = route
    wf = calls[0][1]
    leg_end = next(i for i, p in enumerate(r["path"]) if p["t"] >= r["legs"][0]["eta_epoch"])
    ratios = sorted(_seg_speed_ratios(r["path"][:leg_end + 1], wf))
    assert len(ratios) >= 5, ratios
    med = ratios[len(ratios) // 2]
    assert 0.95 <= med <= 1.03, (med, ratios)


def test_route_text_has_no_sr33_or_bayview(route):
    assert not no_sr33_text(route[0])


def test_route_says_no_depth_chart(route):
    """Outside US charts: the route says depths weren't checked (G4 — plain today)."""
    probs = [p.get("text") or "" for p in (route[0].get("safety") or {}).get("problems") or []]
    assert any(re.search(r"no depth|depths? not checked", p.lower()) for p in probs), probs


def test_route_opens_no_sr33_file(route):
    assert route[1] == []


def test_route_says_no_current(route):
    assert says_missing(route[0], "current")


def test_route_says_no_waves(route):
    assert says_missing(route[0], "wave", "sea state")


def test_route_warns_tidal_without_current(route):
    """Tidal water and no current: the loud warning comes first in the route's warnings (#308)."""
    from app import seasource
    assert (route[0].get("warnings") or [None])[0] == seasource.TIDAL_WARNING
    assert (route[0].get("data") or {}).get("current", "").startswith("none:")


def test_wind_models_outside_their_area_are_not_asked():
    """#309: the default blend's HRRR and RRFS are US only. On the Channel course neither is downloaded
    (no fetch at all here), and the wind field and the route's data notes say so plainly."""
    import time
    from app import optimizer
    from app.wind import models as M
    asked = []

    def stub_fetch(self, cycle, fhr, member, bbox, timeout=60):
        asked.append(self.name)
        return None

    real = M.ModelSource.fetch
    M.ModelSource.fetch = stub_fetch
    try:
        now = int(time.time()) // 3600 * 3600
        bbox = optimizer.course_bbox(RACE, "c")
        wf = windfield.build_windfield(bbox, now, now + 12 * 3600, fallback_tries=0)
    finally:
        M.ModelSource.fetch = real
    # the default blend's US-only models (HRRR, and RRFS since #360) are never asked off the US
    assert "hrrr" in M.DEFAULT_MODELS and "rrfs" in M.DEFAULT_MODELS, M.DEFAULT_MODELS
    assert "hrrr" not in asked and "rrfs" not in asked and "gfs" in asked, asked
    assert optimizer.wind_notes(wf) == ["HRRR: not here (US only).", "RRFS: not here (US only)."], wf.meta


class _SynthModel:
    """A model source that hands back the synthetic Channel series (the API-grid path, no GRIB)."""
    def __init__(self, name):
        self.name = name

    def load_series(self, bbox, t_start, t_end, on_progress=None):
        return ({(self.name, "det"): _SERIES[(self.name, "det")]},
                {"model": self.name, "cycle": "2027-05-25 00Z", "members": 1, "frames": 18,
                 "expected_frames": 18, "cycle_fallbacks": 0, "priority": 1.0,
                 "kind": "deterministic"})


def test_route_result_says_hrrr_not_here():
    """#309/#341: the note reaches a real route result's `data.notes`, not just the helper. The
    real wind-field build runs with the real HRRR source (skipped: off the US) and synthetic
    GFS/ECMWF in place of the downloads."""
    from app.wind import models as M

    def build(bbox, t_start, t_end, models=(), **kw):
        srcs = [M.MODELS[n] if n == "hrrr" else _SynthModel(n) for n in models]
        return windfield.build_windfield(bbox, t_start, t_end, models=srcs, **kw)

    WIND.build_windfield = build
    try:
        r = main._run_optimize(RACE, "c", T0, ["hrrr", "gfs", "ecmwf"], 0)
    finally:
        WIND.build_windfield = fake_windfield
    assert r.get("available") is not False, r.get("note")
    assert "HRRR: not here (US only)." in ((r.get("data") or {}).get("notes") or []), r.get("data")


def test_lmhofs_and_glwu_say_outside_coverage():
    """#315 Setup / #308: the Great Lakes models (LMHOFS currents, GLWU waves) report "outside
    coverage" on the Channel and are never asked for data, even for a window they would have. The
    global sources are stubbed to have nothing (no network)."""
    import time
    from app import current, optimizer, seasource, wave
    bbox = optimizer.course_bbox(RACE, "c")
    gl = [s for s in current.SOURCES + wave.SOURCES if re.search(r"LMHOFS|GLWU", s.name)]
    assert len(gl) == 2, [s.name for s in gl]
    for src in gl:
        assert seasource.share(src, bbox) < seasource.COVER_MIN, src.name
    assert not set(gl) & set(seasource.pick(current.SOURCES, bbox) + seasource.pick(wave.SOURCES, bbox))
    asked = []
    for src in current.SOURCES + wave.SOURCES:      # an instance attribute shadows the method
        src.fetch = (lambda bb, a, b, log, _n=src.name: asked.append(_n))
    try:
        now = int(time.time())
        cur = current.build_currentfield(bbox, now, now + 6 * 3600)
        wav = wave.build_wavefield(bbox, now, now + 6 * 3600)
    finally:
        for src in current.SOURCES + wave.SOURCES:
            del src.fetch
    assert not [n for n in asked if n in {s.name for s in gl}], asked
    assert not cur.loaded and not wav.loaded
    block = seasource.data_block(cur, wav, RACE, bbox)
    assert block["current"].startswith("none:") and block["waves"].startswith("none:"), block
    assert block["warning"] == seasource.TIDAL_WARNING, block      # tidal water, no current
    # a race that names its water as the Great Lakes models do would get them: the stub is real
    assert seasource.pick(current.SOURCES, (45.9, 45.6, -84.9, -84.3)), "LMHOFS mask not loaded"


# a NOAA ENC catalog with only US cells (Great Lakes and Florida): nothing touches the Channel
_US_ENC = {"US4MI1AM": {"bbox": [46.1, 45.7, -85.0, -84.3], "url": "https://enc.invalid/a.zip",
                        "band": "4"},
           "US4FL1BM": {"bbox": [26.5, 25.9, -80.3, -79.9], "url": "https://enc.invalid/b.zip",
                        "band": "4"}}


def test_route_with_noaa_charts_says_no_depth_data():
    """#315 Setup / #292: the Lab set to NOAA ENC charts. The Channel is outside ENC coverage: no
    cell is downloaded, the route runs on the global shoreline and says depths were not checked."""
    from app import routerun
    from app.geo import enc
    real_index, real_get = enc.cell_index, enc._ensure_cell_s57
    downloads = []
    enc.cell_index = lambda cache_dir=None, refresh=False: dict(_US_ENC)
    enc._ensure_cell_s57 = lambda cell, cache_dir: downloads.append(cell["name"])
    try:
        assert enc.cells_for_bbox((50.6, 49.9, -1.6, -0.5)) == []
        with watch() as seen:
            r = routerun.run_course(RACE, "c", T0, MODELS, boat=load_bravo(), chart_source="enc",
                                    briefing=False, grids=False)
    finally:
        enc.cell_index, enc._ensure_cell_s57 = real_index, real_get
    assert seen == [] and downloads == []
    assert r.get("available") is not False, r.get("note")
    # no chart covers the water: each leg is listed "No depth data: check the paper chart" (#242),
    # never passed as checked, never refused
    notes = {n.get("code"): n for n in (r.get("safety") or {}).get("notes") or []}
    assert "no_depth" in notes and notes["no_depth"]["legs"], r.get("safety")
    assert re.search(r"no depth data", notes["no_depth"]["text"].lower()), notes


def test_boat_without_polar_refuses_plainly():
    """A profile with no polar must not borrow sr33's: the run says there is no polar."""
    from app import routerun
    charlie = dict(copy.deepcopy(BRAVO), boat_id="charlie", name="Charlie", cert_polar=[])
    with watch() as seen:
        r = routerun.run_course(RACE, "c", T0, MODELS, boat=charlie, chart_source="gshhg")
    assert seen == []
    assert r.get("available") is False and "polar" in (r.get("note") or "").lower()


# ==== 2. Lab playbook (Gameplan synthesis, the frozen bundle) ======================================
@pytest.fixture(scope="module")
def bundle():
    """The playbook for Bravo with its own sail model (G1 / A2 / S2), as the Lab's job snapshots
    the boat and its polar together."""
    kw = dict(jib_crossovers=BRAVO_SAILS["jib_crossovers"], sail_config=boats.sail_config(BRAVO_SAILS),
              helm_factor=boats.helm_factor(BRAVO_SAILS), polar_adjustments=main._active_adjustments(),
              wave_coeffs=main._active_wave(), use_waves=True, fan_depth="quick",
              chart=main._playbook_chart(), boat=BRAVO_SAILS, boat_polar=BRAVO_SAILS_POLAR)
    with watch() as seen, routes_seen() as calls:
        b = synthesis.synthesize(RACE, "c", T0, MODELS, 0, time_budget_s=60, **kw)
    return b, seen, calls


def test_playbook_builds_for_bravo(bundle):
    b = bundle[0]
    assert b.get("available", True) is not False, b.get("note")
    assert b.get("variants") and b.get("consensus", {}).get("total_hours")


def test_playbook_bundle_is_bravos(bundle):
    bm = bundle[0].get("boat_model") or {}
    assert bm.get("boat_id") == "bravo" and bm.get("name") == "Bravo"
    assert (bm.get("polar") or {}).get("version") == BRAVO_SAILS_POLAR["version"], bm.get("polar")
    assert set(bm.get("sail_inventory") or []) == BRAVO_SAIL_NAMES, bm.get("sail_inventory")


def test_playbook_every_route_on_bravos_polar(bundle):
    """#315 (2): every route behind the playbook (variants, scenario plays, pace checks) was
    routed on Bravo's polar block, and nothing else."""
    calls = bundle[2]
    assert len(calls) >= 3, len(calls)
    versions = {(bp or {}).get("version") for bp, _wf in calls}
    assert versions == {BRAVO_SAILS_POLAR["version"]}, versions


def _sails_named(b):
    """Every sail name the bundle puts in front of the crew: variant sail plans, legs, plays."""
    names = set()
    for v in b.get("variants") or []:
        names |= {s.get("sail") for s in v.get("sail_plan") or [] if s.get("sail")}
        names |= {l.get("sail") for l in (v.get("route") or {}).get("legs") or [] if l.get("sail")}
    names |= {l.get("sail") for l in (b.get("consensus") or {}).get("legs") or [] if l.get("sail")}
    for p in b.get("plays") or []:
        prm = p.get("params") or {}
        names |= {prm.get(k) for k in ("hoisted", "change_to") if prm.get(k)}
    return names


def test_playbook_sails_are_bravos(bundle):
    """#315 (2): sail plans and sail plays use Bravo's sail names (G1, A2, S2), never sr33's J1/A3/S1."""
    names = _sails_named(bundle[0])
    assert names, "the playbook named no sail at all"
    assert names <= BRAVO_SAIL_NAMES, names


def test_playbook_bundle_carries_data_block(bundle):
    """#315 (2): the bundle and every variant carry the data-source block, in words."""
    b = bundle[0]
    d = b.get("data") or {}
    assert d.get("current", "").startswith("none:") and d.get("waves", "").startswith("none:"), d
    assert isinstance(d.get("notes"), list) and d["notes"], d
    for v in b.get("variants") or []:
        assert (v.get("data") or {}).get("current", "").startswith("none:"), (v["id"], v.get("data"))


def test_playbook_opens_no_sr33_file(bundle):
    assert bundle[1] == []


def test_playbook_text_has_no_sr33_or_bayview(bundle):
    assert not no_sr33_text(bundle[0])


def test_playbook_says_no_current_or_waves(bundle):
    assert says_missing(bundle[0], "current") and says_missing(bundle[0], "wave", "sea state")


def test_playbook_freezes_stations_for_the_channel(bundle):
    """#309: the boat's station list comes from the race's area. On the Channel that is the local
    airports, never a Great Lakes station, and the bundle says plainly there are no buoys."""
    from app import venue
    ids = [s["id"] for s in bundle[0].get("buoys") or []]
    assert ids == ["EGHI", "EGHH"], ids
    assert not set(ids) & {s["id"] for s in venue.STATIONS}
    assert "NDBC buoys: not here (US and Caribbean only)." in (bundle[0].get("data") or {}).get("notes", [])


def test_stations_found_for_fort_lauderdale():
    """#309: a Fort Lauderdale box gets local METARs and NDBC buoys from the public lists."""
    from app import venue
    got = obsarea.find((26.6, 25.6, -80.6, -79.6))
    assert [s["id"] for s in got["stations"]] == ["KFLL", "LKWF1"] and got["notes"] == [], got
    assert [s["id"] for s in venue.stations_for(26.1, -80.1)] == ["KFLL", "LKWF1"]


# ==== 3. Lab debrief (performance half + tactics half) ============================================
@pytest.fixture(scope="module")
def scored():
    with watch() as seen:
        s = judge.score_recording(bravo_track())
    return s, seen


def test_debrief_scores_bravo(scored):
    s = scored[0]
    assert s.get("available", True) is not False, s.get("note")
    assert s.get("perf_bins"), "the speed half scored nothing"


def test_debrief_opens_no_sr33_file(scored):
    assert scored[1] == []


def test_debrief_targets_are_bravos(scored):
    from shared import polar as SPOL
    pts = [tuple(map(float, p)) for p in BRAVO["cert_polar"]]
    bins = scored[0].get("perf_bins") or []
    assert bins
    for b in bins:
        assert abs(b["target_stw"] - SPOL.lookup(pts, b["tws"], b["twa"])) < 0.1, b


@pytest.fixture(scope="module")
def tactics(bundle):
    pb = bundle[0]
    with watch() as seen:
        tac = judge._tactics(RACE, RID, pb, None, lambda *_: None, boat=copy.deepcopy(BRAVO_SAILS))
    return tac, seen


def test_debrief_tactics_run(tactics):
    assert tactics[0].get("available"), tactics[0].get("note")


def test_debrief_tactics_open_no_sr33_file(tactics):
    assert tactics[1] == []


# ==== 4. Orin re-route (the boat's own optimizer) ================================================
def _orin_job(reroute_boat):
    """pi/orin/reroute/job.py, (re)loaded with REROUTE_BOAT set or unset."""
    for p in (os.path.join(REPO, "pi", "orin", "reroute"), os.path.join(REPO, "pi", "orin", "plume")):
        if p not in sys.path:
            sys.path.insert(0, p)
    if reroute_boat is None:
        os.environ.pop("REROUTE_BOAT", None)
    else:
        os.environ["REROUTE_BOAT"] = reroute_boat
    try:
        import job
        return importlib.reload(job)
    finally:
        os.environ.pop("REROUTE_BOAT", None)


def _orin_request():
    b = load_bravo()
    return {"position": {"lat": 50.28, "lon": -1.25}, "definition": copy.deepcopy(RACE),
            "course_id": "c", "next_index": None, "now": T0 + 1800, "device": "test",
            "assets": {"boat": b, "boat_version": boat_profile.version(b), "received_at": T0}}


def _orin_run(job):
    with watch() as seen, routes_seen() as calls:
        out = job.run(_orin_request(), is_online=lambda: False)
    return out, seen, calls


@pytest.fixture(scope="module")
def orin_bravo():
    """The Orin set up for Bravo (REROUTE_BOAT=bravo), Bravo's profile pushed by Deploy."""
    return _orin_run(_orin_job("bravo"))


def test_orin_routes_bravo(orin_bravo):
    out = orin_bravo[0]
    assert out.get("available"), out.get("note")
    assert (out.get("boat") or {}).get("boat_id") == "bravo"
    assert out.get("legs")


def test_orin_routes_on_bravos_polar(orin_bravo):
    """#315 (7): the Orin's optimizer was handed Bravo's polar, and the result says so."""
    out, _, calls = orin_bravo
    assert (out.get("polar") or {}).get("boat_id") == "bravo", out.get("polar")
    assert calls and {(bp or {}).get("version") for bp, _wf in calls} == {BRAVO_POLAR["version"]}


def test_orin_says_no_chart(orin_bravo):
    """No chart aboard → the route says the shore isn't checked (plain today)."""
    assert any("doesn't check the shore" in w.lower() for w in orin_bravo[0].get("warnings") or [])


def test_orin_opens_no_sr33_file(orin_bravo):
    assert orin_bravo[1] == []


def test_orin_says_no_current(orin_bravo):
    assert says_missing(orin_bravo[0], "current")


def test_orin_unconfigured_boat_never_falls_back_to_sr33():
    """No REROUTE_BOAT set: either the job refuses plainly, or it routes Bravo as Bravo."""
    try:
        job = _orin_job(None)
    except (Exception, SystemExit) as exc:   # noqa: BLE001 — refusing to start without the setting is fine,
        if "REROUTE_BOAT" not in str(exc):    # but only a refusal that names it
            raise
        return
    out, seen, _calls = _orin_run(job)
    assert seen == []
    assert not no_sr33_text(out)
    if out.get("available"):
        assert (out.get("boat") or {}).get("boat_id") == "bravo" and out.get("legs"), out
    else:
        assert re.search(r"boat", out.get("note") or "", re.I), out


def test_orin_on_another_boats_kit_routes_the_boat_sailed():
    """#320: a kit set up for sr33 (REROUTE_BOAT=sr33), the crew picks Bravo at LOG with no Lab
    prep. The Pi sends Bravo's profile + polar from its boat library and names the boat; the Orin
    routes Bravo as Bravo and never opens sr33's files."""
    from shared import boat_polar
    job = _orin_job("sr33")
    b = load_bravo()
    req = _orin_request()
    req["assets"] = {"boat": b, "boat_version": boat_profile.version(b), "chart": None,
                     "polar": boat_polar.resolve(b), "received_at": None,
                     "session_boat": {"boat_id": "bravo", "name": b.get("name"),
                                      "from": "library", "at": T0}}
    with watch() as seen:
        out = job.run(req, is_online=lambda: False)
    assert seen == []
    assert out.get("available"), out.get("note")
    assert out["boat"]["boat_id"] == "bravo" and out["polar"]["boat_id"] == "bravo"
    assert out["polar"]["from"] == "library"
    req["assets"].update(boat=None, boat_version=None, polar=None,
                         session_boat={"boat_id": None, "name": "Mystery", "from": None, "at": None})
    # no profile at all for the boat sailed: refused, never the Orin's own files (#483)
    with pytest.raises(job.RunError, match="No boat profile aboard"):
        job.run(req, is_online=lambda: False)


def test_boat_library_carries_bravos_own_polar():
    """#320: the library the Pi keeps aboard serves Bravo with its own cert polar, never sr33's."""
    from shared import boat_polar
    e = next(x for x in boats.library()["boats"] if x["boat_id"] == "bravo")
    assert e["polar"]["boat_id"] == "bravo" and e["polar"]["source"] == "cert"
    assert not boat_polar.check(e["polar"], "bravo")


# ==== 5. Race defaults (wave 2) ==================================================================
def test_retro_has_no_bayview_default():
    import inspect
    p = inspect.signature(retro.run_fleet).parameters
    defaults = [str(p[k].default) for k in ("def_race_id", "course_id")]
    assert not any(re.search(r"bayview|cove_island", d, re.I) for d in defaults), defaults


def test_fleet_ratings_say_which_number():
    """#311: a race that names no ORC column gets no rating and a plain note, not the offshore one."""
    rec = {"YachtName": "Bravo", "SailNo": "USA 5288", "GPH": 659.5, "TMF_Offshore": 0.6721,
           "Class": "C&C 35"}
    idx = {"by_sail": {fleetimport._norm_sail("USA 5288"): rec}, "by_name": {}, "n": 1}
    real = fleetimport._orc_dump
    fleetimport._orc_dump = lambda cc: idx
    try:
        res = fleetimport.enrich_from_orc([{"boat": "Bravo", "sail": "USA 5288"}], country="GBR",
                                          definition=RACE, course_id="c")
    finally:
        fleetimport._orc_dump = real
    assert res.get("ok") and res.get("matched") == 1
    head = {k: v for k, v in res.items() if k != "entries"}
    assert re.search(r"offshore|generic|no (known|race)|column unknown", json.dumps(head).lower()), head
    assert res["note"] == "Rating column unknown: pick one", head
    assert res["entries"][0].get("rating") is None, res["entries"]   # no guessed offshore number


def test_gun_without_timezone_is_flagged():
    """#315 (4): a local gun time with no time zone is a review ERROR and never read as UTC."""
    d = copy.deepcopy(RACE)
    d.pop("timezone")
    r = racestart.resolve(d, None, now=T0 - 86400)
    errs = race_def.validate(d)[0]
    assert any("zone" in str(e).lower() for e in errs), errs
    assert r["source"] != "race_start" and r["race_start"] is None, r
    assert "zone" in (r.get("note") or "").lower(), r
    assert racestart.race_start(d) is None          # not 07:00Z (a UTC guess), not 06:00Z


def test_gun_with_timezone_is_local():
    """Europe/London in May is UTC+1: the 07:00 gun is 06:00Z."""
    assert racestart.resolve(RACE, None, now=T0 - 86400)["epoch"] == T0


# ==== 6. Tracker: not YB (#310) ===================================================================
def test_tracker_is_the_races_own_never_yb():
    """The race names a non-YB tracker (a fleet file). Entries and the boat's track come from it
    and say plainly there is no file yet; YB is never fetched. An unknown tracker is said plainly."""
    from app import track, trackers
    fetched = []
    real = track._yb_get
    track._yb_get = lambda url, raw=False: fetched.append(url)
    try:
        assert trackers.get(RACE) is trackers.File
        e, t = trackers.entries(RACE), trackers.boat_track(RACE, "Bravo")
        other = dict(copy.deepcopy(RACE), tracker={"provider": "tractrac"})
        e2 = trackers.entries(other)
    finally:
        track._yb_get = real
    assert fetched == []
    assert e == {"ok": False, "note": trackers.NO_FILE} and t == {"ok": False, "note": trackers.NO_FILE}
    assert e2 == {"ok": False, "note": trackers.unknown_note("tractrac")}, e2


# ==== 7. Prompts built for Bravo (#306) ===========================================================
def test_lab_prompts_never_say_sr33(route, bundle, scored):
    """#315 (9): every frontier prompt the Lab builds for Bravo's race (variant synthesis, plays,
    route briefing, debrief critique) says nothing of SR33 / C4. The model is stubbed: each call
    is recorded, then fails, so the deterministic fallbacks run."""
    from app import llm, optimizer
    sent = []

    def fake(system, user, max_tokens=4000):
        sent.append(system + "\n" + user)
        raise RuntimeError("no model in this test")

    b = bundle[0]
    real = llm.complete
    keys = {m: m.API_KEY for m in (synthesis, judge, optimizer)}
    llm.complete = fake
    for m in keys:
        m.API_KEY = "test-only"
    try:
        pb2a = {"consensus": b["consensus"], "agreement": b.get("agreement"),
                "decision_spread_min": b.get("decision_spread_min"), "n_scenarios": 1,
                "variants": [{"side": v["id"], "label": v["name"], "total_hours": v.get("total_hours")}
                             for v in b["variants"]]}
        made = {}

        def run(name, fn, *a):
            n0 = len(sent)
            fn(*a)
            made[name] = len(sent) - n0

        run("variants", synthesis._opus_synthesis, pb2a, RACE, "c", RACE["name"])
        plays = [p for p in b.get("plays") or [] if p.get("divergence") and "params" in p]
        # a fixed play if the bundle has none, so the plays prompt is always built and checked
        plays = plays or [{"id": "p1", "name": "Wind shifts right early", "params": {"shift_deg": 10},
                           "divergence": {"delta_eta_min": 6.0, "xte_mean_nm": 1.2},
                           "favored_side": "right"}]
        run("plays", synthesis._play_synthesis,
            [dict(p, narrative_seed=p.get("narrative_seed") or "") for p in plays],
            b.get("corridor") or {}, "reaching", RACE["name"])
        run("briefing", optimizer.briefing, route[0], RACE["name"])
        run("critique", judge._critique, {"race_name": RACE["name"], "tactics_available": False,
                                          "actual_track": scored[0]})
    finally:
        llm.complete = real
        for m, k in keys.items():
            m.API_KEY = k
    assert all(made.get(k) for k in ("variants", "plays", "briefing", "critique")), made
    for text in sent:
        assert not re.search(r"sr33|\bC4\b|bayview", text, re.I), text[:400]

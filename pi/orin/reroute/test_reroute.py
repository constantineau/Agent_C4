"""Onboard re-route (pi/orin/reroute) — weather rules, one run end to end, the job lifecycle.

Pins:
  * weather: the plume's cached files are used first and nothing downloads offline or once the
    budget is spent; offline picks the cached cycle that covers the run best; the run uses a box
    the cache already holds when one covers the course;
  * the remaining course: from the boat, next mark on, islands already passed dropped;
  * one full run, offline, from a small fixture GRIB: the Lab's optimizer routes it, the result
    has the route with ETAs, the gain vs the plan, the models + cycles + weather age, who asked,
    run time, "Off the playbook"; no chart aboard → it says land isn't checked; a chart file → used;
  * the service: one run at a time (busy + progress), done → last result kept, error and
    too-long runs reported in a short sentence, peers outside the allow list refused, and a real
    spawned job.py reporting a run that can't start.

Runs in the Lab image (eccodes/cfgrib): tools/ci/run.sh, or
  PYTHONPATH=vps/lab:. python3 pi/orin/reroute/test_reroute.py
"""
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
_tmp = tempfile.mkdtemp()
os.environ["GRIB_CACHE"] = os.path.join(_tmp, "gribcache")
os.environ["REROUTE_DIR"] = os.path.join(_tmp, "reroute")
os.environ["REROUTE_BOAT"] = "sr33"   # these checks run sr33's repo profile + polar (no default boat, #307)
os.environ["DEPLOY_BOAT_ID"] = "sr33"  # prep_chart builds for the Deploy boat, which has no default either
os.environ["PLUME_DIR"] = os.path.join(_tmp, "plume")
os.environ["GRIB_ISOLATE_PARSE"] = "0"
os.environ["INGESTED_DIR"] = os.path.join(_tmp, "ingested")
for _b in (os.path.join(REPO, "vps", "lab", "boats"), "/srv/boats"):
    if os.path.isdir(_b):
        os.environ["BOATS_DIR"] = _b
        break
# sr33's profile put aboard by hand (the Orin's edited copy): the bundled seed alone is never
# routed on (#483), see 3e5
os.makedirs(os.path.join(_tmp, "ingested", "boats"))
import shutil  # noqa: E402

shutil.copy(os.path.join(os.environ["BOATS_DIR"], "sr33.json"),
            os.path.join(_tmp, "ingested", "boats", "sr33.json"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "plume"))

import eccodes  # noqa: E402
import numpy as np  # noqa: E402

import job  # noqa: E402
import orin_weather as W  # noqa: E402
import service  # noqa: E402
from app import plume as lab_plume  # noqa: E402
from app.geo import obstacles as geo  # noqa: E402
from app.wind import models, windfield  # noqa: E402

ok = True


def check(name, cond):
    global ok
    ok = ok and bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}")


def write_grib(path, u, v):
    """A tiny 10 m wind GRIB2: 0.5° grid 42–47N, 86–80W, uniform (u, v) m/s."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ni, nj = 13, 11
    with open(path, "wb") as f:
        for short, val in (("10u", u), ("10v", v)):
            h = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
            for k, x in (("Ni", ni), ("Nj", nj), ("latitudeOfFirstGridPointInDegrees", 47.0),
                         ("longitudeOfFirstGridPointInDegrees", 274.0),
                         ("latitudeOfLastGridPointInDegrees", 42.0),
                         ("longitudeOfLastGridPointInDegrees", 280.0),
                         ("iDirectionIncrementInDegrees", 0.5), ("jDirectionIncrementInDegrees", 0.5)):
                eccodes.codes_set(h, k, x)
            eccodes.codes_set(h, "shortName", short)
            eccodes.codes_set_values(h, np.full(ni * nj, float(val)))
            eccodes.codes_write(h, f)
            eccodes.codes_release(h)
    return path


NOW = 1_793_552_400                                    # 2026-11-01T17:00Z
CYCLE = dt.datetime(2026, 11, 1, 12, tzinfo=dt.timezone.utc)
OLD = dt.datetime(2026, 11, 1, 6, tzinfo=dt.timezone.utc)
NET = []


class FixtureGFS(models.GFS):
    """GFS whose 'network' writes a fixture file (and is counted): a 6 m/s south-westerly."""

    def fetch(self, cycle, fhr, member, bbox, timeout=60):
        NET.append((cycle, fhr))
        return write_grib(self._cache_path(cycle, fhr, member, bbox), u=4.2, v=4.2)


models.MODELS["gfs"] = FixtureGFS()
GFS = models.MODELS["gfs"]

# ---- 1) weather ---------------------------------------------------------------------------------
print("1) weather: cache first, downloads only when allowed")
BOX = (46.0, 43.0, -84.0, -81.0)
T1 = NOW + 30 * 3600
off = W.GribSource(GFS, W.Budget(False), BOX, NOW, T1)
check("offline + nothing cached → None, no network", off.fetch(CYCLE, 6, "det", BOX) is None and not NET)
on = W.GribSource(GFS, W.Budget(True), BOX, NOW, T1)
p = on.fetch(CYCLE, 6, "det", BOX)
check("online → downloaded once, counted", p and len(NET) == 1 and on._budget.downloads == 1)
check("cached → returned with no network (even offline)", off.fetch(CYCLE, 6, "det", BOX) == p and len(NET) == 1)
spent = W.GribSource(GFS, W.Budget(True, budget_s=0), BOX, NOW, T1)
check("budget spent → no download, flagged", spent.fetch(CYCLE, 9, "det", BOX) is None
      and len(NET) == 1 and spent._budget.exhausted)
# cache: the old cycle complete over the window, the new one with a single frame
for f in windfield._fhrs_for_cycle(GFS, OLD, NOW, T1):
    write_grib(GFS._cache_path(OLD, f, "det", BOX), 4.2, 4.2)
check("offline picks the cycle the cache covers best", off.best_cached_cycle() == OLD
      and off.pick_cycle() == OLD)
for f in windfield._fhrs_for_cycle(GFS, CYCLE, NOW, T1):
    write_grib(GFS._cache_path(CYCLE, f, "det", BOX), 4.2, 4.2)
check("a newer cycle with as many frames wins", off.best_cached_cycle() == CYCLE)
# #401: a +6 h shift reads the model from 6 h before the run. The old cycle is cached over that
# shifted window, the new one over the run only: offline, the shifted model picks the old one.
BOX_S = (46.5, 43.0, -84.0, -81.0)
for f in windfield._fhrs_for_cycle(GFS, OLD, NOW - 6 * 3600, T1):
    write_grib(GFS._cache_path(OLD, f, "det", BOX_S), 4.2, 4.2)
for f in windfield._fhrs_for_cycle(GFS, CYCLE, NOW, T1):
    write_grib(GFS._cache_path(CYCLE, f, "det", BOX_S), 4.2, 4.2)
raw_s = W.sources_for(["gfs"], W.Budget(False), BOX_S, NOW, T1)[0]
shift_s = W.sources_for(["gfs"], W.Budget(False), BOX_S, NOW, T1,
                        corrections={"gfs": {"shift_h": 6}})[0]
check("a time-shifted model counts frames in its shifted window (#401)",
      raw_s.pick_cycle() == CYCLE and shift_s.pick_cycle() == OLD)
faded_s = W.sources_for(["gfs"], W.Budget(False), BOX_S, NOW, T1, corrections={
    "gfs": {"shift_h": 6, "fade_min": 60, "fade_from": NOW - 3 * 3600}})[0]
check("a shift faded out before the run counts the run's own window (#401)",
      faded_s.pick_cycle() == CYCLE)
api = W.ApiSource(models.MODELS["icon"], W.Budget(False))
series, meta = api.load_series(BOX, NOW, T1)
check("ICON/GEM offline → skipped, no call", series == {} and meta["skipped"] == "offline")
need = (45.5, 43.5, -83.5, -81.5)
check("a cached box that holds the course is used", W.choose_bbox(need, [BOX, (50, 40, -90, -75)], False)
      == (BOX, "cache"))
check("none holds it, online → the course box", W.choose_bbox((47, 43, -84, -81), [BOX], True)[0]
      == (47, 43, -84, -81))
check("none holds it, offline → the best overlap", W.choose_bbox((46.5, 43, -84, -81), [BOX], False)[0] == BOX)
W.remember_box(os.environ["REROUTE_DIR"], BOX)
check("boxes remembered for the next run", W.load_boxes(os.environ["REROUTE_DIR"]) == [BOX])

# ---- 2) the remaining course ----------------------------------------------------------------------
print("2) the remaining course")
DEF = {"race_id": "huron", "name": "Huron race", "zones": [], "courses": [{
    "id": "c", "start": {"lat": 43.07, "lon": -82.42},
    "marks": [{"name": "North", "type": "buoy", "lat": 44.0, "lon": -82.1, "rounding": "port"},
              {"name": "Rock", "type": "island", "lat": 44.3, "lon": -82.6, "rounding": "starboard"},
              {"name": "Gate", "type": "gate", "lat": 44.9, "lon": -82.3, "lat2": 44.9,
               "lon2": -82.2, "rounding": "gate"},
              {"name": "Isle", "type": "island", "lat": 45.3, "lon": -82.9, "rounding": "port"}],
    "finish": {"points": [{"lat": 45.3, "lon": -82.4}]}}]}
d, cid, names = job.remaining_definition(DEF, "c", 2, 44.2, -82.2)
check("from the boat, next mark on", d["courses"][0]["start"]["lat"] == 44.2 and names == ["Gate", "Finish"])
check("islands on this leg and ahead kept", [m["name"] for m in d["courses"][0]["marks"]] == ["Rock", "Gate", "Isle"])
d, cid, names = job.remaining_definition(DEF, "c", 3, 45.0, -82.5)
check("last leg: only the finish to route to", names == ["Finish"])
check("…every island still aboard; the rounded one without its side",
      [(m["name"], m["rounding"]) for m in d["courses"][0]["marks"]]
      == [("Rock", "none"), ("Isle", "port")])
# out and back past an island (Codex repro): Start → island → A → Finish, the way home crosses it
BACK = {"race_id": "back", "zones": [{"name": "Old no-go", "type": "exclusion", "geometry": {
    "north": 44.25, "south": 44.15, "west": -82.3, "east": -82.2}}],
    "courses": [{"id": "c", "start": {"lat": 44.0, "lon": -82.0},
                 "marks": [{"name": "Rocky", "type": "island", "lat": 44.5, "lon": -82.0,
                            "rounding": "starboard", "radius_nm": 1.5},
                           {"name": "A", "type": "buoy", "lat": 45.0, "lon": -82.0,
                            "rounding": "port"}],
                 "finish": {"points": [{"lat": 44.0, "lon": -82.02}]}}]}
d6, c6, n6 = job.remaining_definition(BACK, "c", 2, 44.95, -82.0)     # A rounded, heading home
f6, note6 = job.load_obstacles(d6, c6, None, None, job._get_boat())
check("way home: the rounded island is still solid", n6 == ["Finish"] and f6.blocked(44.5, -82.0))
check("…but leaves no rounding barrier", f6.layers["rounding_barrier"] == 0)
check("…and every zone stays, even on a sailed leg", f6.blocked(44.2, -82.25))
d7, c7, _n = job.remaining_definition(BACK, "c", 1, 44.1, -82.0)      # before rounding it
f7, _ = job.load_obstacles(d7, c7, None, None, job._get_boat())
check("before rounding it: disk and barrier both", f7.blocked(44.5, -82.0)
      and f7.layers["rounding_barrier"] > 0)
NOSTART = {"courses": [{"id": "c", "start": {},
                       "marks": [{"name": "Rocky", "type": "island", "lat": 44.5, "lon": -82.0,
                                  "rounding": "port", "radius_nm": 1.5},
                                 {"name": "A", "type": "buoy", "lat": 45.0, "lon": -82.0,
                                  "rounding": "port"}],
                       "finish": {"points": [{"lat": 44.0, "lon": -82.02}]}}]}
d9, _c9, n9 = job.remaining_definition(NOSTART, "c", 1, 44.95, -82.0)   # no start: A is index 0, rounded
r9 = {m["name"]: m["rounding"] for m in d9["courses"][0]["marks"]}
check("no start, island before A: rounded island keeps no barrier", n9 == ["Finish"] and r9.get("Rocky") == "none")
d10, _c10, _n10 = job.remaining_definition(NOSTART, "c", 0, 44.1, -82.0)   # still heading to A
check("no start, before A: island keeps its side",
      {m["name"]: m["rounding"] for m in d10["courses"][0]["marks"]}.get("Rocky") == "port")
# the current leg's island keeps its DEPLOYED rounding side (Codex repro): Start (44,-83) → island
# (44,-82) left to port → Finish (44,-81); the boat south of the island, mid-leg
PORT = {"race_id": "port", "zones": [], "courses": [{"id": "c", "start": {"lat": 44.0, "lon": -83.0},
        "marks": [{"name": "Isl", "type": "island", "lat": 44.0, "lon": -82.0, "rounding": "port"}],
        "finish": {"points": [{"lat": 44.0, "lon": -81.0}]}}]}
deployed = geo.build_for_course(PORT, "c", job.optimizer.course_bbox(PORT, "c"), coastline_on=False,
                                use_cache=False, source="natural_earth")
check("(the deployed barrier blocks 44.1N 82W)", deployed.blocked(44.1, -82.0))
dP, cP, _n = job.remaining_definition(PORT, "c", 1, 43.5, -82.0)
fP, _ = job.load_obstacles(dP, cP, None, None, job._get_boat())
check("after trimming (boat as start) it's still blocked", fP.blocked(44.1, -82.0))
check("…the island carries the deployed leg's bearing (~090)",
      abs(dP["courses"][0]["marks"][0]["transit_brg"] - 90) < 1.5)
_unpinned = json.loads(json.dumps(dP))
_unpinned["courses"][0]["marks"][0].pop("transit_brg")
check("(without the pinned bearing that water would open)", not job.load_obstacles(
    _unpinned, cP, None, None, job._get_boat())[0].blocked(44.1, -82.0))
os.makedirs(job.CHART_DIR, exist_ok=True)
_land = geo.build_for_course(PORT, "c", (44.6, 42.9, -83.6, -80.4), coastline_on=False,
                             use_cache=False, zones_on=False, islands_on=False)
_land._fill_polygon([[(-83.4, 43.1), (-83.3, 43.1), (-83.3, 43.2), (-83.4, 43.2)]], 1, "coastline")
_land.active = True
with open(job.chart_path("port", "c"), "w") as fh:
    json.dump(dict(geo.field_to_dict(_land), kind=job.CHART_KIND,
                   fingerprint=geo.course_fingerprint(PORT, "c", DEPTH_P := job.boats.safety_depth_m(
                       job._get_boat()))), fh)
fC, nC = job.load_obstacles(dP, cP, PORT, "c", job._get_boat())
check("chart path: same, the deployed side holds", nC is None and fC.blocked(44.1, -82.0))
# the same island passed twice, once each way: each occurrence keeps its own deployed bearing
TWICE = {"race_id": "twice", "zones": [], "courses": [{"id": "c", "start": {"lat": 44.0, "lon": -83.0},
         "marks": [{"name": "X", "type": "island", "lat": 44.0, "lon": -82.0, "rounding": "port"},
                   {"name": "A", "type": "buoy", "lat": 44.0, "lon": -81.0, "rounding": "port"},
                   {"name": "X", "type": "island", "lat": 44.0, "lon": -82.0, "rounding": "port"}],
         "finish": {"points": [{"lat": 44.05, "lon": -83.0}]}}]}
dT, cT, _n = job.remaining_definition(TWICE, "c", 1, 43.9, -82.6)
brgs = [m.get("transit_brg") for m in dT["courses"][0]["marks"] if m["type"] == "island"]
check("island passed twice: two bearings, one each way (~090, ~270)", len(brgs) == 2
      and abs(brgs[0] - 90) < 4 and abs(brgs[1] - 270) < 4)
both = job.load_obstacles(dT, cT, None, None, job._get_boat())[0]          # every barrier at once
leg0 = job.load_obstacles(dT, cT, None, None, job._get_boat(), leg=0)[0]   # boat → A
leg1 = job.load_obstacles(dT, cT, None, None, job._get_boat(), leg=1)[0]   # A → finish
check("(both barriers together wall off the island's meridian)",
      both.blocked(43.9, -82.0) and both.blocked(44.1, -82.0))
check("per leg: out, X to port → only the north side blocked", leg0.blocked(44.1, -82.0)
      and not leg0.blocked(43.9, -82.0))
check("per leg: back, X to port → only the south side blocked", leg1.blocked(43.9, -82.0)
      and not leg1.blocked(44.1, -82.0))
check("island disk and zones on every leg", leg0.blocked(44.0, -82.0) and leg1.blocked(44.0, -82.0))
needT = job.optimizer.course_bbox(dT, cT)
for f in windfield._fhrs_for_cycle(GFS, CYCLE, NOW, NOW + 40 * 3600):
    write_grib(GFS._cache_path(CYCLE, f, "det", needT), 4.2, 4.2)
job.STATE_DIR = os.path.join(_tmp, "fresh-twice")
W.remember_box(job.STATE_DIR, needT)
outT = job.run({"device": "x", "position": {"lat": 43.9, "lon": -82.6}, "next_index": 1,
                "definition": TWICE, "course_id": "c", "models": ["gfs"]}, now=NOW,
               is_online=lambda: False)
check("the TWICE course routes to the finish", outT["available"] and outT["complete"]
      and [lg["to"] for lg in outT["legs"]] == ["A", "Finish"])
pts = outT["points"]
crossings = [(a, b) for a, b in zip(pts, pts[1:]) if (a["lon"] + 82.0) * (b["lon"] + 82.0) <= 0]
check("…passing X to port both ways (south going out, north coming back)", len(crossings) == 2
      and (crossings[0][0]["lat"] + crossings[0][1]["lat"]) / 2 < 44.0
      and (crossings[1][0]["lat"] + crossings[1][1]["lat"]) / 2 > 44.0)
_src = job.geo.COASTLINE_SOURCE
job.geo.COASTLINE_SOURCE = "enc"                       # the Lab's ENC setting, no chart aboard
f8, _ = job.load_obstacles(d6, c6, None, None, job._get_boat())
job.geo.COASTLINE_SOURCE = _src
check("coastline source ENC, no chart: the island is still solid", f8.blocked(44.5, -82.0))
try:
    job.remaining_definition(DEF, "c", 4, 45.3, -82.4)
    check("past the finish → refused", False)
except job.RunError as e:
    check("past the finish → refused, short", str(e) == "Course finished. Nothing to re-route.")
d, cid, names = job.minimal_definition([{"name": "Start", "lat": 43.07, "lon": -82.42},
                                        {"name": "North", "lat": 44.0, "lon": -82.1},
                                        {"name": "Finish", "lat": 45.3, "lon": -82.4}], 1, 43.5, -82.3)
check("no definition aboard → the navigator's marks", names == ["North", "Finish"])
NOSTART = {"race_id": "n", "zones": [], "courses": [{"id": "c", "marks": [
    {"name": "First", "type": "buoy", "lat": 44.0, "lon": -82.1, "rounding": "none"},
    {"name": "Second", "type": "buoy", "lat": 44.5, "lon": -82.2, "rounding": "none"}],
    "finish": {"points": [{"lat": 45.0, "lon": -82.3}]}}]}
d, cid, names = job.remaining_definition(NOSTART, "c", 0, 43.8, -82.0)
check("no positioned start, next index 0 → no mark skipped", names == ["First", "Second", "Finish"])
d, cid, names = job.remaining_definition(NOSTART, "c", None, 43.8, -82.0)
check("…and the default with no start is the first mark", names == ["First", "Second", "Finish"])
d, cid, names = job.remaining_definition(DEF, "c", None, 43.0, -82.5)
check("default with a start: the first mark after it", names[0] == "North")
d, cid, names = job.remaining_definition(DEF, "c", 0, 43.0, -82.5)
check("before the start (index 0): the start line first", names[:2] == ["Start", "North"])

# ---- 3) one run, end to end, offline -----------------------------------------------------------
print("3) one full run, offline, from the cache")
NET.clear()
PLAN = {"variant": "left", "variant_label": "Left side",
        "points": [{"lat": 43.07, "lon": -82.42, "t": NOW - 8 * 3600},
                   {"lat": 44.0, "lon": -82.1, "t": NOW - 2 * 3600},
                   {"lat": 44.9, "lon": -82.25, "t": NOW + 6 * 3600},
                   {"lat": 45.3, "lon": -82.4, "t": NOW + 9 * 3600}]}
plume_box = lab_plume._bbox_for({"path": lab_plume.clean_path(PLAN["points"])})
for f in windfield._fhrs_for_cycle(GFS, CYCLE, NOW, NOW + 24 * 3600):
    write_grib(GFS._cache_path(CYCLE, f, "det", plume_box), 4.2, 4.2)   # what the plume left
REQ = {"device": "iPad 1", "asked_at": NOW, "job_id": "j-test",
       "position": {"lat": 44.2, "lon": -82.2, "t": NOW}, "next_index": 2,
       "definition": DEF, "course_id": "c", "plan": PLAN, "models": ["gfs"]}
job.STATE_DIR = os.path.join(_tmp, "fresh")          # no remembered boxes: only the plume's
phases = []
out = job.run(REQ, now=NOW, on_phase=phases.append, is_online=lambda: False)
check("a route, complete", out["available"] and out["complete"] and not out["degraded"])
check("off the playbook, from the Orin", out["label"] == "Off the playbook" and out["off_playbook"]
      and out["schema"] == "c4.reroute/v1")
check("who asked + run time + memory", out["asked_by"] == "iPad 1" and out["run_s"] >= 0
      and out["peak_rss_mb"]["process"] > 0)
check("points with ETAs, from the boat", len(out["points"]) >= 3 and out["points"][0]["lat"] == 44.2
      and all(p["t"] >= NOW for p in out["points"]))
check("legs to Gate then Finish, with ETAs", [lg["to"] for lg in out["legs"]] == ["Gate", "Finish"]
      and out["legs"][-1]["eta"] == out["finish_eta"])
w = out["weather"]
check("weather: gfs 12Z, 5 h old, offline, no downloads", [m["model"] for m in w["models"]] == ["gfs"]
      and w["models"][0]["cycle"] == "2026-11-01 12Z" and w["newest_age_h"] == 5.0
      and w["online"] is False and w["downloads"] == 0 and not NET)
check("used the plume's cached box", w["box"] == "cache")
v = out["vs_plan"]
check("gain vs the plan, in minutes", v["available"] and isinstance(v["gain_min"], int)
      and v["gain_min"] == v["plan_left_min"] - v["new_left_min"])
check("no chart aboard → it says so, short", out["warnings"][0] == "No chart aboard. Route doesn't check the shore."
      and out["chart"]["land"] is False)
check("phases in order", phases[:3] == ["chart", "weather", "routing"] and phases[-1] == "saving")
ck = {c["id"]: c["state"] for c in out.get("checks") or []}
check("#405 no chart: land + chart coverage not checked, the rest listed too",
      [c["id"] for c in out.get("checks") or []] == ["land", "depth", "zones", "marks", "chart"]
      and ck["land"] == "not_checked" and ck["chart"] == "not_checked" and ck["zones"] == "checked"
      and job.NO_CHART in out["checks"][0]["texts"])
nc = {c["id"]: c for c in job.safety_checks({"checks": job.routesafety.route_checks([], [], True)},
                                           None, False)}
check("#405 no course aboard: zones and sides not checked, said why",
      nc["zones"]["state"] == "not_checked" and nc["marks"]["state"] == "not_checked"
      and nc["zones"]["texts"] == [job.NO_ZONES] and nc["land"]["state"] == "checked"
      and nc["depth"]["state"] == "not_checked" and nc["depth"]["texts"] == [job.NO_DEPTH])
pc = {c["id"]: c["state"] for c in job.safety_checks(
    {"checks": job.routesafety.route_checks([], [], True)[:3]}, None, True)}
check("#405 a check the optimizer left out: not checked, not passed by the boat's list",
      pc["marks"] == "not_checked" and pc["chart"] == "not_checked" and pc["land"] == "checked")
off = job.routesafety.route_checks([{"code": "land", "text": "Land not checked."},
                                    {"code": "box", "text": "Route leaves the chart area."}], [], True)
oc = {c["id"]: c["state"] for c in job.safety_checks({"checks": off}, None, True)}
check("#405 chart aboard, but the route leaves its box: land not checked, coverage failed",
      oc["land"] == "not_checked" and oc["chart"] == "failed")
check("#405 an optimizer with no checks: nothing reads as checked",
      {c["state"] for c in job.safety_checks({"ok": True, "problems": []}, None, True)}
      == {"not_checked"})

os.makedirs(job.CHART_DIR, exist_ok=True)
DEPTH = job.boats.safety_depth_m(job._get_boat())


LAND = (44.0, 43.9, -83.0, -82.9)                       # a fake "land" block, away from the route


def write_chart(defn, fingerprint=True, kind=job.CHART_KIND, full=False):
    """A carried chart like prep_chart.py writes: land only (here one fake block), or — `full` —
    the old style with the whole race's zones and barriers baked in."""
    f = geo.build_for_course(defn, "c", (46.0, 42.5, -83.5, -81.5), coastline_on=False,
                             use_cache=False, zones_on=full, islands_on=full)
    n, s_, w, e = LAND
    f._fill_polygon([[(w, s_), (e, s_), (e, n), (w, n)]], 1, "coastline")
    f.active = True
    d = geo.field_to_dict(f)
    if kind:
        d["kind"] = kind
    if fingerprint:
        d["fingerprint"] = geo.course_fingerprint(defn, "c", DEPTH)
    with open(job.chart_path("huron", "c"), "w") as fh:
        json.dump(d, fh)


write_chart(DEF)
out2 = job.run(REQ, now=NOW, is_online=lambda: False)
check("with a matching chart aboard: used, no warning", out2["chart"]["land"] is True
      and job.NO_CHART not in out2["warnings"] and job.OLD_CHART not in out2["warnings"])
ck2 = {c["id"]: c["state"] for c in out2.get("checks") or []}
check("#405 ...land checked; depth never checked aboard",
      ck2["land"] == "checked" and ck2["depth"] == "not_checked")

print("3b) a chart built for an older version of the course is refused")


def lo(defn):
    """load_obstacles for the boat at 44.2N 82.2W, next mark the gate."""
    d_, c_, _n = job.remaining_definition(defn, "c", 2, 44.2, -82.2)
    return job.load_obstacles(d_, c_, defn, "c", job._get_boat())

def _lon_at(pts, lat):
    """Where the route crosses `lat` (first crossing)."""
    for a, b in zip(pts, pts[1:]):
        if (a["lat"] - lat) * (b["lat"] - lat) <= 0 and a["lat"] != b["lat"]:
            return a["lon"] + (b["lon"] - a["lon"]) * (lat - a["lat"]) / (b["lat"] - a["lat"])
    return -82.2


ZLON = _lon_at(out["points"], 44.55)                # a zone right on the plain route
ZB = (44.65, 44.45, ZLON - 0.15, ZLON + 0.15)       # n, s, w, e
ZONE = {"name": "No-go", "type": "exclusion",
        "geometry": {"north": ZB[0], "south": ZB[1], "west": ZB[2], "east": ZB[3]}}


def in_zone(pts):
    """Any point, or any point along a leg between them, inside ZONE."""
    for a, b in zip(pts, pts[1:]):
        for k in range(21):
            la, lo = a["lat"] + (b["lat"] - a["lat"]) * k / 20, a["lon"] + (b["lon"] - a["lon"]) * k / 20
            if ZB[1] < la < ZB[0] and ZB[2] < lo < ZB[3]:
                return True
    return False


check("(the plain route does cross that water)", in_zone(out["points"]))
DEF2 = dict(DEF, zones=[ZONE])                      # re-deployed with a new exclusion zone
field, note = lo(DEF2)
check("out-of-date chart → not used, said plainly", note == "Chart is out of date. Route doesn't check the shore.")
check("…and the new zone is still avoided", field.blocked(44.55, ZLON) and not field.blocked(44.2, -82.6))
out3 = job.run(dict(REQ, definition=DEF2), now=NOW, is_online=lambda: False)
check("the run says so", out3["warnings"][0] == job.OLD_CHART and out3["chart"]["land"] is False)
check("the route keeps out of the zone", out3["complete"] and not in_zone(out3["points"]))
good = json.load(open(job.chart_path("huron", "c")))
for bad_mask in ("not base64 !!", "aGVsbG8gd29ybGQ="):              # bad base64; not zlib data
    with open(job.chart_path("huron", "c"), "w") as fh:
        json.dump(dict(good, mask_zb64=bad_mask), fh)
    try:
        fb_field, fb_note = lo(DEF)
        check(f"corrupt mask ({bad_mask[:8]}…) → the fallback, not a crash",
              fb_note == job.OLD_CHART and fb_field is not None)
    except Exception as exc:  # noqa: BLE001
        check(f"corrupt mask ({bad_mask[:8]}…) → the fallback, not a crash ({type(exc).__name__})", False)
try:
    geo.field_from_dict(dict(good, mask_zb64="aGVsbG8gd29ybGQ="))
    check("field_from_dict: corrupt mask → ValueError", False)
except ValueError:
    check("field_from_dict: corrupt mask → ValueError", True)
for _bad in (dict(good, res_deg=0), dict(good, res_deg=float("nan")), dict(good, bbox=[1, 2, 3])):
    try:
        geo.field_from_dict(_bad)
        check("field_from_dict: bad grid → ValueError", False)
    except ValueError:
        check("field_from_dict: bad grid → ValueError", True)
try:
    geo.field_from_dict(dict(good, layers=["coastline"]))
    check("field_from_dict: layers not a dict → ValueError", False)
except ValueError:
    check("field_from_dict: layers not a dict → ValueError", True)
good_ch = json.load(open(job.chart_path("huron", "c")))
empty = geo.ObstacleField(tuple(good_ch["bbox"]), res_deg=good_ch["res_deg"])
with open(job.chart_path("huron", "c"), "w") as fh:
    json.dump(dict(good_ch, mask_zb64=geo.field_to_dict(empty)["mask_zb64"]), fh)
field_e, note_e = lo(DEF)
check("a chart with an empty land mask → refused, said plainly",
      note_e == "Chart has no land in it. Route doesn't check the shore.")
with open(job.chart_path("huron", "c"), "w") as fh:
    json.dump(dict(good_ch, mask_zb64=geo.field_to_dict(empty)["mask_zb64"], open_water=True), fh)
check("…unless it was built as open water on purpose", lo(DEF)[1] is None)

print("3b1) a boat in a shoreline cell gets the Lab's start pocket, nothing more")
# the shoreline raster has the boat (44.2N 82.2W) just "on land": 0.2 nm inside the edge
LAND_NEAR = (44.2035, 44.10, -82.35, -82.05)
f_near = geo.build_for_course(DEF, "c", (46.0, 42.5, -83.5, -81.5), coastline_on=False,
                              use_cache=False, zones_on=False, islands_on=False)
n_, s__, w_, e_ = LAND_NEAR
f_near._fill_polygon([[(w_, s__), (e_, s__), (e_, n_), (w_, n_)]], 1, "coastline")
f_near.active = True
with open(job.chart_path("huron", "c"), "w") as fh:
    json.dump(dict(geo.field_to_dict(f_near), kind=job.CHART_KIND,
                   fingerprint=geo.course_fingerprint(DEF, "c", DEPTH)), fh)
fN, nN = lo(DEF)
check("chart used; the boat's own cell is open", nN is None and not fN.blocked(44.2, -82.2))
check("…land beyond the pocket stays", fN.blocked(44.17, -82.2) and fN.blocked(44.2, -82.1))
check("(without the pocket the boat's cell is land)", f_near.blocked(44.2, -82.2))
outN = job.run(REQ, now=NOW, is_online=lambda: False)
check("…and the route leaves from the boat", outN["available"] and outN["complete"])
write_chart(DEF)

print("3b1b) a zone right next to the boat is never carved; a boat inside one doesn't route")
NEAR = {"race_id": "near", "courses": [{"id": "c", "start": {"lat": 43.5, "lon": -82.5}, "marks": [],
        "finish": {"points": [{"lat": 45.0, "lon": -81.5}]}}],
        "zones": [{"name": "Tiny no-go", "type": "exclusion", "geometry": {
            "north": 44.005, "south": 43.995, "west": -81.998, "east": -81.990}}]}
dZ, cZ, _n = job.remaining_definition(NEAR, "c", 1, 44.0, -82.0)       # Codex repro
fZ, nZ = job.load_obstacles(dZ, cZ, None, None, job._get_boat())
check("fallback: the zone 0.15 nm from the boat stays blocked", fZ.blocked(44.001, -81.994))
landZ = geo.build_for_course(NEAR, "c", (45.6, 42.9, -83.1, -80.9), coastline_on=False,
                             use_cache=False, zones_on=False, islands_on=False)
landZ._fill_polygon([[(-83.0, 43.0), (-82.9, 43.0), (-82.9, 43.1), (-83.0, 43.1)]], 1, "coastline")
landZ.active = True
with open(job.chart_path("near", "c"), "w") as fh:
    json.dump(dict(geo.field_to_dict(landZ), kind=job.CHART_KIND,
                   fingerprint=geo.course_fingerprint(NEAR, "c", DEPTH)), fh)
fZ2, nZ2 = job.load_obstacles(dZ, cZ, NEAR, "c", job._get_boat())
check("chart path: same", nZ2 is None and fZ2.blocked(44.001, -81.994))
check("the Lab's own build keeps the zone in its start pocket too (#148)", geo.build_for_course(
    dict(NEAR, courses=[dict(NEAR["courses"][0], start={"lat": 44.0, "lon": -82.0})]), "c",
    (45.6, 42.9, -83.1, -80.9), coastline_on=False, use_cache=False).blocked(44.001, -81.994))
# …nor around a mark (Codex repro): the next buoy 0.4 nm from the boat, beside the same zone
NEARM = dict(NEAR, race_id="nearm", courses=[dict(NEAR["courses"][0], marks=[
    {"name": "Buoy", "type": "buoy", "lat": 44.0, "lon": -81.99, "rounding": "none"}])])
dM, cM, _n = job.remaining_definition(NEARM, "c", 1, 44.0, -82.0)
fM, _ = job.load_obstacles(dM, cM, None, None, job._get_boat())
check("a mark's pocket doesn't open the zone either", fM.blocked(44.001, -81.994))
check("the Lab's default build keeps it too (#148)", geo.build_for_course(
    NEARM, "c", (45.6, 42.9, -83.1, -80.9), coastline_on=False, use_cache=False).blocked(44.001, -81.994))
INZ = dict(NEAR, race_id="inz", courses=[dict(NEAR["courses"][0], marks=[
    {"name": "Buoy", "type": "buoy", "lat": 44.0, "lon": -81.994, "rounding": "none"}])])
try:
    job.run({"device": "x", "position": {"lat": 43.9, "lon": -82.2}, "next_index": 1,
             "definition": INZ, "course_id": "c", "models": ["gfs"]}, now=NOW,
            is_online=lambda: False)
    check("a mark inside a zone → not routed", False)
except job.RunError as e:
    check("a mark inside a zone → not routed, said plainly",
          str(e) == "Mark Buoy is inside a no-go zone. Re-route not run.")
# land pockets at the remaining marks: the gate sits in a shoreline cell of the carried mask
f_gate = geo.build_for_course(DEF, "c", (46.0, 42.5, -83.5, -81.5), coastline_on=False,
                              use_cache=False, zones_on=False, islands_on=False)
f_gate._fill_polygon([[(-82.35, 44.85), (-82.15, 44.85), (-82.15, 44.95), (-82.35, 44.95)]], 1,
                     "coastline")
f_gate.active = True
with open(job.chart_path("huron", "c"), "w") as fh:
    json.dump(dict(geo.field_to_dict(f_gate), kind=job.CHART_KIND,
                   fingerprint=geo.course_fingerprint(DEF, "c", DEPTH)), fh)
fG, nG = lo(DEF)
# #242 (Cole): at marks the Orin uses only the Lab's signed chart overrides, never its own pocket
check("no chart override: the land under a remaining mark stays land", nG is None
      and fG.blocked(44.9, -82.25))
dG, cG, _n = job.remaining_definition(DEF, "c", 2, 44.2, -82.2)
fG2, nG2 = job.load_obstacles(dG, cG, DEF, "c", job._get_boat(),
                              overrides=job.override_names({"overrides": [
                                  {"mark": "Gate", "by": "Cole", "at": 5, "why": "chart"}]}))
check("the Lab's signed override on that mark: opened (pocket), the rest stays", nG2 is None
      and not fG2.blocked(44.9, -82.25) and fG2.blocked(44.94, -82.17))
check("an override on another mark opens nothing here", job.load_obstacles(
    dG, cG, DEF, "c", job._get_boat(),
    overrides=job.override_names({"overrides": [{"mark": "North"}]}))[0].blocked(44.9, -82.25))
check("bad overrides in the request: none", job.override_names({"overrides": "Gate"}) == frozenset()
      and job.override_names({"overrides": [{"by": "x"}, "Gate"]}) == frozenset())
# end to end: the request's `overrides` (from the Pi) reach the mask. The gate sits 0.2 nm
# inside a land block's south edge, so only a pocket lets the route get to it at all.
f_edge = geo.build_for_course(DEF, "c", (46.0, 42.5, -83.5, -81.5), coastline_on=False,
                              use_cache=False, zones_on=False, islands_on=False)
f_edge._fill_polygon([[(-82.35, 44.8967), (-82.15, 44.8967), (-82.15, 44.95), (-82.35, 44.95)]], 1,
                     "coastline")
f_edge.active = True
with open(job.chart_path("huron", "c"), "w") as fh:
    json.dump(dict(geo.field_to_dict(f_edge), kind=job.CHART_KIND,
                   fingerprint=geo.course_fingerprint(DEF, "c", DEPTH)), fh)
outG = job.run(dict(REQ, overrides=[{"mark": "Gate", "by": "Cole", "at": 5, "why": "chart"}]),
               now=NOW, is_online=lambda: False)
outN = job.run(REQ, now=NOW, is_online=lambda: False)
check("a run with the override reaches the gate",
      outG["available"] and outG["legs"] and outG["legs"][0]["reached"])
check("…and without it, it doesn't (no pocket of its own)",
      outN["available"] and not (outN["legs"] and outN["legs"][0]["reached"]))
write_chart(DEF)
REQ_Z = {"device": "iPad 1", "position": {"lat": 44.0, "lon": -81.994}, "next_index": 1,
         "definition": NEAR, "course_id": "c", "models": ["gfs"]}
try:
    job.run(REQ_Z, now=NOW, is_online=lambda: False)
    check("boat inside the zone → not routed", False)
except job.RunError as e:
    check("boat inside the zone → not routed, said plainly",
          str(e) == "Boat is inside an exclusion zone. Re-route not run.")
try:
    job.run(dict(REQ, position={"lat": 44.31, "lon": -82.6}), now=NOW, is_online=lambda: False)
    check("boat inside an island's disk → not routed", False)
except job.RunError as e:
    check("boat inside an island's disk → not routed, said plainly",
          str(e) == "Boat is inside an island's keep-out. Re-route not run.")

print("3b2) prep_chart refuses a mask with no land")
import io  # noqa: E402
import contextlib  # noqa: E402

import prep_chart  # noqa: E402
prep_chart.store.get_race = lambda rid: DEF
_bfc = prep_chart.orinassets.geo.build_for_course
BUILD_KW = {}


def fake_build(*a, **k):
    BUILD_KW.update(k)
    return geo.ObstacleField((46.0, 42.5, -83.5, -81.5))


prep_chart.orinassets.geo.build_for_course = fake_build
buf, err = io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
    rc = prep_chart.main(["x", "huron", "c"])
check("shoreline didn't load → exit 1, nothing written", rc == 1 and buf.getvalue() == ""
      and "shoreline didn't load" in err.getvalue())
buf = io.StringIO()
with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
    rc = prep_chart.main(["x", "huron", "c", "--open-water"])
check("--open-water → written, flagged", rc == 0 and json.loads(buf.getvalue())["open_water"] is True)
check("land only, no waypoint pockets, the current format", BUILD_KW.get("carve_waypoints") is False
      and BUILD_KW.get("zones_on") is False and BUILD_KW.get("islands_on") is False
      and json.loads(buf.getvalue())["kind"] == job.CHART_KIND == prep_chart.CHART_KIND)
prep_chart.orinassets.geo.build_for_course = _bfc
write_chart(DEF, fingerprint=False)
check("a chart with no fingerprint → out of date",
      lo(DEF)[1] == job.OLD_CHART)
write_chart(DEF)
moved = json.loads(json.dumps(DEF))
moved["courses"][0]["marks"][2]["lat"] = 44.95
check("a moved mark → out of date", lo(moved)[1]
      == job.OLD_CHART)

print("3c) only the remaining course's barriers block water")
# the boat past Rock (rounded to starboard on leg 1), sailing the gate leg
BAR = json.loads(json.dumps(DEF))
whole = geo.build_for_course(BAR, "c", (46.0, 42.5, -83.5, -81.5), coastline_on=False,
                             use_cache=False)
d4, c4, _n = job.remaining_definition(BAR, "c", 3, 45.0, -82.5)
check("(the whole race has rounding barriers)", whole.layers["rounding_barrier"] > 0)
write_chart(BAR)
field, note = job.load_obstacles(d4, c4, BAR, "c", job._get_boat())
check("the chart is used, its land kept", note is None and field.blocked(43.95, -82.95))
rock = [(la, lo) for la in np.arange(43.5, 45.0, 0.01) for lo in np.arange(-83.4, -81.6, 0.01)
        if whole.blocked(la, lo) and not geo.build_for_course(
            BAR, "c", (46.0, 42.5, -83.5, -81.5), coastline_on=False, use_cache=False,
            islands_on=False).blocked(la, lo) and abs(la - 44.3) + abs(lo + 82.6) > 0.1][:50]
check("(found water blocked only by Rock's barrier)", len(rock) > 0)
check("chart path: a rounded island's barrier no longer blocks", not any(
    field.blocked(la, lo) for la, lo in rock))
fb, note = job.load_obstacles(d4, c4, None, None, job._get_boat())
# (inside the fallback's own box, the remaining course: outside it nothing was checked, so it
# reads blocked since #258)
check("fallback path: the same", note == job.NO_CHART
      and not any(fb.blocked(la, lo) for la, lo in rock if fb.inside(la, lo)))
d5, c5, _n = job.remaining_definition(BAR, "c", 1, 43.2, -82.4)
field5, _ = job.load_obstacles(d5, c5, BAR, "c", job._get_boat())
check("before rounding Rock its barrier still applies", field5.layers["rounding_barrier"] > 0
      and any(field5.blocked(la, lo) for la, lo in rock))
write_chart(BAR, kind="land")
check("a chart in the old format (pockets at every original mark) → out of date",
      job.load_obstacles(d4, c4, BAR, "c", job._get_boat())[1] == job.OLD_CHART)
write_chart(BAR, full=True, kind=None)
check("an old full-race chart (no 'land' kind) → out of date",
      job.load_obstacles(d4, c4, BAR, "c", job._get_boat())[1] == job.OLD_CHART)
write_chart(DEF)

print("3d) the boat outside the chart's box")
far = dict(REQ, position={"lat": 44.2, "lon": -80.6, "t": NOW})      # east of the mask (-81.5)
DEF3 = json.loads(json.dumps(DEF))
DEF3["zones"] = [{"name": "Far no-go", "type": "exclusion", "geometry": {
    "north": 44.3, "south": 44.1, "west": -80.9, "east": -80.8}}]
write_chart(DEF3)
d3, c3, _n = job.remaining_definition(DEF3, "c", 2, 44.2, -80.6)
field, note = job.load_obstacles(d3, c3, DEF3, "c", job._get_boat())
check("chart doesn't cover the boat → not used, said plainly",
      note == "Chart doesn't cover the boat. Route doesn't check the shore.")
check("the fallback covers the boat's area (zone there blocked)", field.blocked(44.2, -80.85))
need3 = job.optimizer.course_bbox(d3, c3)              # weather cached for that box too
for f in windfield._fhrs_for_cycle(GFS, CYCLE, NOW, NOW + 30 * 3600):
    write_grib(GFS._cache_path(CYCLE, f, "det", need3), 4.2, 4.2)
W.remember_box(job.STATE_DIR, need3)
out5 = job.run(dict(far, definition=DEF3), now=NOW, is_online=lambda: False)
check("the run doesn't claim land", out5["chart"]["land"] is False and out5["warnings"][0] == job.NO_COVER)
ck5 = {c["id"]: c["state"] for c in out5.get("checks") or []}
check("#405 ...land not checked, chart coverage failed", ck5["land"] == "not_checked"
      and ck5["chart"] == "failed")
write_chart(DEF)

print("3e) online, but the downloads fail: the forecasts aboard are used")
_cache0 = models.CACHE
models.CACHE = os.path.join(_tmp, "gribcache-fail")      # a cache with only yesterday's run
OLD2 = dt.datetime(2026, 10, 31, 12, tzinfo=dt.timezone.utc)   # 29 h old, past the 2-cycle step-back
for f in windfield._fhrs_for_cycle(GFS, OLD2, NOW, NOW + 30 * 3600):
    write_grib(GFS._cache_path(OLD2, f, "det", plume_box), 4.2, 4.2)
TRIED = []


class DownGFS(models.GFS):
    """The probe passed, but every download fails."""

    def fetch(self, cycle, fhr, member, bbox, timeout=60):
        TRIED.append(cycle)
        return None


models.MODELS["gfs"] = DownGFS()
job.STATE_DIR = os.path.join(_tmp, "fresh-fail")
out6 = job.run(REQ, now=NOW, is_online=lambda: True)
models.MODELS["gfs"], models.CACHE = GFS, _cache0
w6 = out6.get("weather") or {}
check("downloads were tried", len(TRIED) > 0)
check("a route anyway, from the saved run", out6["available"] and out6["complete"])
check("its age said honestly (29 h)", [m["cycle"] for m in w6["models"]] == ["2026-10-31 12Z"]
      and w6["newest_age_h"] == 29.0)
check("online, no downloads, cache used for gfs", w6["online"] is True and w6["downloads"] == 0
      and w6["from_cache_after_failed_download"] == ["gfs"])

print("3e2) gfs fails, icon loads: both kept, one route")
from app.wind import grib as G  # noqa: E402


class FakeICON(models.ICON):
    """Open-Meteo ICON that answers (online): a steady 6 m/s south-westerly series."""

    def load_series(self, bbox, t_start, t_end, on_progress=None):
        lat, lon = np.arange(42.0, 47.01, 0.25), np.arange(-86.0, -79.99, 0.25)
        u = np.full((lat.size, lon.size), 4.0)
        fr = [G.GribFrame("icon", "det", float(t), lat, lon, u, u.copy(), True)
              for t in range(int(t_start) - 3600, int(t_end) + 7200, 3 * 3600)]
        return {("icon", "det"): fr}, {"model": "icon", "cycle": "open-meteo icon_global",
                                       "members": 1, "frames": len(fr), "expected_frames": len(fr),
                                       "cycle_fallbacks": 0, "priority": 1.15,
                                       "kind": "deterministic"}


print("3e1b) a stalled ICON gets its own timeout, not the budget")


class SlowICON(models.ICON):
    def load_series(self, bbox, t_start, t_end, on_progress=None):
        time.sleep(5)
        return {}, {}


t0 = time.time()
check("ICON/GEM get their own per-load timeout, 60 s by default", W.Budget(True).api_s == 60.0)
b = W.Budget(True, budget_s=180, request_s=20, api_s=0.5)
ser, meta = W.ApiSource(SlowICON(), b).load_series(BOX, NOW, NOW + 3600)
check("gave up after ~the API timeout", time.time() - t0 < 2.5 and meta["skipped"] == "timed out")
check("…and the budget is still there for the rest", not b.exhausted and b.left() > 170)

_icon0 = models.MODELS["icon"]
models.MODELS["gfs"], models.MODELS["icon"] = DownGFS(), FakeICON()
models.CACHE = os.path.join(_tmp, "gribcache-fail")
out7 = job.run(dict(REQ, models=["gfs", "icon"]), now=NOW, is_online=lambda: True)
models.MODELS["gfs"], models.MODELS["icon"], models.CACHE = GFS, _icon0, _cache0
w7 = out7["weather"]
check("both models in the route", sorted(m["model"] for m in w7["models"]) == ["gfs", "icon"]
      and out7["complete"])
check("gfs from its saved run, icon kept as loaded", w7["from_cache_after_failed_download"] == ["gfs"]
      and [m for m in w7["models"] if m["model"] == "icon"][0]["frames"] > 0)

print("3e3) a forecast that ends before the finish says so")
models.CACHE = os.path.join(_tmp, "gribcache-short")
for f in windfield._fhrs_for_cycle(GFS, CYCLE, NOW, NOW + 3 * 3600):
    write_grib(GFS._cache_path(CYCLE, f, "det", plume_box), 4.2, 4.2)
job.STATE_DIR = os.path.join(_tmp, "fresh-short")
out8 = job.run(REQ, now=NOW, is_online=lambda: False)
models.CACHE = _cache0
w8 = out8["weather"]
check("forecast_until reported", w8["forecast_until"] and w8["forecast_until"] <= NOW + 9 * 3600)
check("…and the warning, when the finish is later", out8["finish_eta"] > w8["forecast_until"] + 3600
      and job.SHORT_FORECAST in out8["warnings"])
check("a model per frame count, marked partial", w8["models"][0]["partial"] is True)

print("3e4) a requested model with nothing aboard is named")
job.STATE_DIR = os.path.join(_tmp, "fresh")
out9 = job.run(dict(REQ, models=["gfs", "hrrr"]), now=NOW, is_online=lambda: False)
check("missing: hrrr, said in a warning", out9["weather"]["missing"] == ["hrrr"]
      and "No forecast from hrrr." in out9["warnings"])
# a saved request naming the retired NAM (#360): dropped quietly, never a crash or a warning
out9b = job.run(dict(REQ, models=["gfs", "nam"]), now=NOW, is_online=lambda: False)
check("retired nam dropped quietly", out9b["weather"]["missing"] == []
      and not any("nam" in w for w in out9b["warnings"]) and out9b["weather"]["models"])

print("3e5) no boat profile aboard → refused, never another boat's or the repo's (#304, #483)")
_bid = job.BOAT_ID
job.BOAT_ID = "no-such-boat"
try:
    job.run(REQ, now=NOW, is_online=lambda: False)
    check("refused", False)
except job.RunError as e:
    check("refused: 'No boat profile aboard. Deploy from the Lab.'", str(e) == job.NO_BOAT)
job.BOAT_ID = _bid
_edited = os.path.join(job.boats.EDITED_DIR, "sr33.json")
check("the repo's bundled sr33 seed is there (the test's BOATS_DIR)",
      job.boats._bundled("sr33") is not None)
check("an edited copy put aboard → used", (job._get_boat() or {}).get("boat_id") == "sr33"
      and job.pick_boat(None)[1]["source"] == "orin")
_aside = _edited + ".aside"
# the copy vanishes right after it is read (Codex on #486): the run keeps the copy it read, and
# never looks again (a second lookup would find only the bundled seed)
_orig_text = open(_edited).read()
with open(_edited, "w") as _fh:
    json.dump(dict(json.loads(_orig_text), helm_factor=0.88), _fh)
_real_load = job.boats._load


def _load_then_vanish(path):
    d_ = _real_load(path)
    if path == _edited and os.path.exists(_edited):
        os.rename(_edited, _aside)
    return d_


job.boats._load = _load_then_vanish
try:
    _gb = job._get_boat()
finally:
    job.boats._load = _real_load
    if os.path.exists(_aside):
        os.rename(_aside, _edited)
    with open(_edited, "w") as _fh:
        _fh.write(_orig_text)
check("the copy vanishes after it is read → the copy read is used, never the seed",
      (_gb or {}).get("helm_factor") == 0.88 and _gb.get("polar_files"))
os.rename(_edited, _aside)
try:
    check("only the bundled seed → no boat (NO_BOAT)", job._get_boat() is None
          and job.pick_boat(None) == (None, None, job.NO_BOAT)
          and job.pick_boat({"chart": None, "boat": None}) == (None, None, job.NO_BOAT))
    try:
        job.run(REQ, now=NOW, is_online=lambda: False)
        check("…and the run is refused", False)
    except job.RunError as e:
        check("…and the run is refused, plainly", str(e) == job.NO_BOAT)
finally:
    os.rename(_aside, _edited)
check("short: the refusal", len(job.NO_BOAT.split()) <= 12)
check("with the profile: which one it used", out["boat"]["boat_id"] == "sr33")
check("…and which polar: sr33's own files, from the Orin's checkout, said",
      out["polar"]["boat_id"] == "sr33" and out["polar"]["source"] == "files"
      and out["polar"]["from"] == "orin" and job.NOT_DEPLOYED_POLAR in out["warnings"])

print("3e6) the chart + boat profile carried by the Deploy push (#139, #140)")
from shared import boat_profile  # noqa: E402

REPO_BOAT = job._get_boat()
REVIEWED = dict(REPO_BOAT, helm_factor=0.931,
                polar_adjustments=[{"tws": 10, "twa": 90, "mult": 1.04}] * 24)
CARRY = {"chart": good, "boat": REVIEWED, "boat_version": boat_profile.version(REVIEWED),
         "received_at": NOW - 600}
os.rename(_edited, _aside)
try:
    _bb, _info, _note = job.pick_boat(CARRY)
    check("no copy aboard, only the bundled seed: the Deploy's profile is used (#483)",
          _bb == REVIEWED and _info["source"] == "deploy" and _note is None)
    _bb, _info, _note = job.pick_boat(dict(CARRY, boat_version="0" * 12))
    check("…a bad one from Deploy, no copy aboard → no boat, never the seed",
          _bb is None and _note == job.NO_BOAT)
finally:
    os.rename(_aside, _edited)


def lo_carried(defn, chart, boat=None):
    d_, c_, _n = job.remaining_definition(defn, "c", 2, 44.2, -82.2)
    return job.load_obstacles(d_, c_, defn, "c", boat or REPO_BOAT, chart=chart)


os.remove(job.chart_path("huron", "c"))                       # nothing copied aboard by hand
check("carried chart for this course → used", lo_carried(DEF, good)[1] is None)
check("carried chart for an older course → out of date", lo_carried(DEF2, good)[1] == job.OLD_CHART)
check("carried empty chart (shoreline didn't load) → refused",
      lo_carried(DEF, dict(good, mask_zb64=geo.field_to_dict(empty)["mask_zb64"]))[1] == job.NO_LAND)
EVIL = dict(good, bbox=[46, 42, -84, -80], res_deg=0.000001, nx=1, ny=1,
            mask_zb64=__import__("base64").b64encode(__import__("zlib").compress(b"\x01")).decode())
t_evil = time.time()
check("a carried chart with tiny cells and nx = ny = 1 → refused at once, not 16 TB",
      lo_carried(DEF, EVIL)[1] == job.OLD_CHART and time.time() - t_evil < 30)
f_in, n_in = lo_carried(DEF, dict(good, active=False))
check("a carried chart sent as inactive → its land still blocks (active derived from the mask)",
      n_in is None and f_in.blocked(43.95, -82.95))
check("a cell size that divides to infinity → refused, not a crash",
      lo_carried(DEF, dict(good, res_deg=1e-320))[1] == job.OLD_CHART)
check("mask bytes other than 0 and 1 → refused", lo_carried(DEF, dict(
    good, mask_zb64=__import__("base64").b64encode(__import__("zlib").compress(
        bytes([2]) * (good["nx"] * good["ny"]))).decode()))[1] == job.OLD_CHART)
check("carried chart of another kind → out of date",
      lo_carried(DEF, dict(good, kind="land"))[1] == job.OLD_CHART)
with open(job.chart_path("huron", "c"), "w") as fh:            # an old hand-copied chart on disk…
    json.dump(good, fh)
check("the push carried no chart → the file on disk is NOT used",
      lo_carried(DEF, None)[1] == job.NO_CHART)
check("no assets in the request (an older Pi) → the file on disk, as before", lo(DEF)[1] is None)
os.remove(job.chart_path("huron", "c"))
DEEP = dict(REVIEWED, draft_m=REVIEWED["draft_m"] + 0.5)
check("a chart built for another draft → out of date",
      lo_carried(DEF, good, boat=DEEP)[1] == job.OLD_CHART)

out11 = job.run(dict(REQ, assets=CARRY), now=NOW, is_online=lambda: False)
b11 = out11["boat"]
check("the run used the Deploy's profile and names it (id + version)",
      b11["boat_id"] == "sr33" and b11["version"] == boat_profile.version(REVIEWED)
      and b11["source"] == "deploy" and b11["helm_factor"] == 0.931 and b11["polar_cells"] == 24)
check("…the carried chart, and no profile warning", out11["chart"]["land"] is True
      and job.NOT_DEPLOYED_BOAT not in out11["warnings"] and job.NO_CHART not in out11["warnings"])
# #474: the boat's wind + wave limits come with the Deploy's profile, the race's override with the
# deployed definition; the re-route applies both the Lab's way and says what they did
check("no limits set → none reported", out11["limits"] is None and out["limits"] is None)
LIM_BOAT = dict(REVIEWED, route_limits={"max_tws_up_kn": 30, "max_hs_m": 3, "max_gust_kn": 35})
out_l = job.run(dict(REQ, assets=dict(CARRY, boat=LIM_BOAT,
                                      boat_version=boat_profile.version(LIM_BOAT)),
                     definition=dict(DEF, route_limits={"max_tws_up_kn": 8,
                                                        "max_tws_down_kn": 8})),
                now=NOW, is_online=lambda: False)
lim_l = out_l.get("limits") or {}
check("limits: the race's override on top of the boat's, each named",
      lim_l.get("set") == {"max_tws_up_kn": 8.0, "max_tws_down_kn": 8.0, "max_hs_m": 3.0,
                           "max_gust_kn": 35.0}
      and lim_l["from"] == {"max_tws_up_kn": "race", "max_tws_down_kn": "race",
                            "max_hs_m": "boat", "max_gust_kn": "boat"})
check("limits: all the wind is over them → still a route, and it says it breaks them",
      out_l["available"] and any(w.startswith("Breaks your limits") for w in out_l["warnings"]))
check("limits: gust and (offline) wave limits said not checked",
      "Gust limit not checked: no gust data yet." in lim_l.get("notes", [])
      and "Wave limit not checked: no wave data." in lim_l.get("notes", []))
check("without the push: the Orin's own copy, named and warned", out["boat"]["source"] == "orin"
      and out["boat"]["version"] == boat_profile.version(REPO_BOAT)
      and job.NOT_DEPLOYED_BOAT in out["warnings"])
for name, carry, warn in (
        ("another boat's profile", dict(CARRY, boat=dict(REVIEWED, boat_id="bravo"),
                                         boat_version=boat_profile.version(dict(REVIEWED, boat_id="bravo"))),
         job.OTHER_BOAT),
        ("a profile that doesn't match its version", dict(CARRY, boat_version="0" * 12), job.BAD_BOAT),
        ("a profile with errors", dict(CARRY, boat={"boat_id": "sr33"},
                                       boat_version=boat_profile.version({"boat_id": "sr33"})),
         job.BAD_BOAT)):
    bb, info, note = job.pick_boat(carry)
    check(f"{name} → not used, the Orin's own, said", bb == REPO_BOAT
          and info["source"] == "orin" and note == warn)
for name, field, value in (("polar_adjustments = 1", "polar_adjustments", 1),
                           ("helm factor not a number", "helm_factor", "fast"),
                           ("a draft too large for a float", "draft_m", 10 ** 400)):
    _b = dict(REVIEWED, **{field: value})
    bb, info, note = job.pick_boat(dict(CARRY, boat=_b, boat_version=boat_profile.version(_b)))
    check(f"a carried profile with {name} → not used, no crash", bb == REPO_BOAT and note == job.BAD_BOAT)
bb, info, note = job.pick_boat({"chart": None, "boat": None})
check("the push carried no profile → the Orin's own, warned", info["source"] == "orin"
      and note == job.NOT_DEPLOYED_BOAT)
for w_ in (job.NOT_DEPLOYED_BOAT, job.BAD_BOAT, job.OTHER_BOAT, job.NO_POLAR,
           job.NOT_DEPLOYED_POLAR):
    check(f"short: {w_!r}", len(w_.split()) <= 12)

print("3e6b) a course changed aboard (#406): revisions, and the chart built for the Lab's course")
from shared import courseedit  # noqa: E402

SIDE = courseedit.apply_edits(DEF, "c", [{"op": "rounding", "pos": 0, "name": "North",
                                          "side": "starboard"}])
SHORT = courseedit.apply_edits(DEF, "c", [{"op": "finish_at", "pos": 2, "name": "Gate"}])


def lo_edit(defn, base, chart=None):
    d_, c_, _n = job.remaining_definition(defn, "c", 2, 44.2, -82.2)
    return job.load_obstacles(d_, c_, defn, "c", REPO_BOAT, chart=chart or good,
                              base_definition=base)


check("a changed rounding side, no base sent → the chart is out of date, as before",
      lo_carried(SIDE, good)[1] == job.OLD_CHART)
check("a changed rounding side over the Lab's course → the Lab's chart still checks the shore",
      lo_edit(SIDE, DEF)[1] is None)
f_sh, n_sh = lo_edit(SHORT, DEF)
check("a shortened finish over the Lab's course → the chart still checks the shore",
      n_sh is None and f_sh.blocked(43.95, -82.95))
NEWZONE = dict(SIDE, zones=[ZONE])
f_nz, n_nz = lo_edit(NEWZONE, DEF)
check("a new zone across the route (new water) → land not checked, said plainly",
      n_nz == job.CHANGED_ABOARD and len(job.CHANGED_ABOARD.split()) <= 12)
check("…and the new zone is still avoided", f_nz.blocked(44.55, ZLON))
check("a base the chart wasn't built for → out of date", lo_edit(SIDE, DEF2)[1] == job.OLD_CHART)
MOVED = json.loads(json.dumps(SIDE))
MOVED["courses"][0]["marks"][0]["lat"] = 44.05
check("a moved mark over the Lab's course → land not checked", lo_edit(MOVED, DEF)[1]
      == job.CHANGED_ABOARD)
REV = {"number": 3, "at": NOW - 60, "origin": "boat", "base": 1}
out_sh = job.run(dict(REQ, definition=SHORT, base_definition=DEF, revision=REV, assets=CARRY),
                 now=NOW, is_online=lambda: False)
check("the run on a shortened course names its revision",
      out_sh["course_revision"] == {"number": 3, "at": NOW - 60, "origin": "boat"})
check("…finishes at the shortened finish", out_sh["complete"] and out_sh["marks"] == ["Finish"]
      and abs(out_sh["points"][-1]["lat"] - 44.9) < 0.05)
check("…land checked with the Lab's chart, and says which revision it was built for",
      out_sh["chart"]["land"] is True and out_sh["chart"].get("built_for_revision") == 1
      and job.CHANGED_ABOARD not in out_sh["warnings"])
check("a request with no revision (an older Pi) → none named", out["course_revision"] is None)
LABREV = dict(DEF, course_revision={"number": 4, "at": NOW - 9, "origin": "lab", "edits": []})
check("…else the one stamped in the definition", job.run(
    dict(REQ, definition=LABREV), now=NOW, is_online=lambda: False)["course_revision"]
      == {"number": 4, "at": NOW - 9, "origin": "lab"})

print("3e7) the deployed boat's polar (#304)")
from shared import boat_polar  # noqa: E402

P33 = boat_polar.resolve(REVIEWED)
check("the Deploy's profile without a polar block → the profile's own files, said",
      out11["polar"]["from"] == "orin" and job.NOT_DEPLOYED_POLAR in out11["warnings"])
out12 = job.run(dict(REQ, assets=dict(CARRY, polar=P33)), now=NOW, is_online=lambda: False)
check("with the Deploy's polar: used and named (id, source, version)",
      out12["available"] and out12["polar"] == dict(boat_polar.summary(P33), **{"from": "deploy"})
      and job.NOT_DEPLOYED_POLAR not in out12["warnings"])
check("…same route as the Orin's own copy of sr33's polar",
      out12["total_hours"] == out11["total_hours"] and out12["points"] == out11["points"])
pol, src = job.pick_polar(dict(CARRY, polar=None), REVIEWED, {"source": "deploy"})
check("Deploy said no polar (explicit null) → none, no fallback", pol is None and src is None)
try:
    job.run(dict(REQ, assets=dict(CARRY, polar=None)), now=NOW, is_online=lambda: False)
    check("…and the run is refused", False)
except job.RunError as e:
    check("…and the run is refused: 'No polar for this boat.'", str(e) == job.NO_POLAR)
pol, src = job.pick_polar(dict(CARRY, polar=dict(P33, label="x")), REVIEWED, {"source": "deploy"})
check("a tampered polar block → not used, the profile's own", src == "orin")
BRAVO = json.load(open(os.path.join(REPO, "vps", "lab", "testdata", "boats", "bravo.json")))
PB = boat_polar.resolve(BRAVO)
pol, src = job.pick_polar(dict(CARRY, polar=PB), REVIEWED, {"source": "deploy"})
check("another boat's polar block with sr33's profile → not used", src == "orin"
      and pol["boat_id"] == "sr33")
# Bravo deployed (its Orin's REROUTE_BOAT is bravo): routes on Bravo's cert, no sr33 file opened
import builtins  # noqa: E402
import io  # noqa: E402

opened = []
_open, _io = builtins.open, io.open


def spy(file, *a, **k):
    opened.append(os.path.basename(str(file)))
    return _open(file, *a, **k)


CARRY_B = {"chart": good, "boat": BRAVO, "boat_version": boat_profile.version(BRAVO),
           "polar": PB, "received_at": NOW - 600}
job.BOAT_ID = "bravo"
builtins.open = io.open = spy
try:
    out13 = job.run(dict(REQ, assets=CARRY_B), now=NOW, is_online=lambda: False)
finally:
    builtins.open, io.open = _open, _io
    job.BOAT_ID = _bid
check("Bravo deployed: a route, on Bravo's own cert polar",
      out13["available"] and out13["boat"]["boat_id"] == "bravo"
      and out13["polar"]["boat_id"] == "bravo" and out13["polar"]["source"] == "cert"
      and out13["polar"]["from"] == "deploy")
check("…a different boat, a different route (Bravo's speeds, not sr33's)",
      out13["finish_eta"] != out12["finish_eta"] and out13["points"] != out12["points"])
leaked = sorted(set(opened) & set(REVIEWED["polar_files"].values()))
check(f"…and no sr33 polar file opened (opened: {leaked or 'none'})", not leaked)

print("3e8) the Pi names the boat being sailed (#320): that boat's profile + polar, or nothing")
# This Orin's REROUTE_BOAT is sr33's (job.BOAT_ID). The crew sails Bravo with no Deploy: the Pi
# sends Bravo's library profile + polar and names it. The Orin routes on exactly that.
SB = {"chart": None, "boat": BRAVO, "boat_version": boat_profile.version(BRAVO), "polar": PB,
      "received_at": None, "session_boat": {"boat_id": "bravo", "name": "Bravo", "from": "library",
                                            "at": NOW - 60}}
opened.clear()
builtins.open = io.open = spy
try:
    out14 = job.run(dict(REQ, assets=SB), now=NOW, is_online=lambda: False)
finally:
    builtins.open, io.open = _open, _io
check("sailing Bravo on an sr33 Orin: routes on Bravo's library polar, named",
      out14["available"] and out14["boat"]["boat_id"] == "bravo"
      and out14["boat"]["source"] == "library" and out14["polar"]["boat_id"] == "bravo"
      and out14["polar"]["from"] == "library" and job.OTHER_BOAT not in out14["warnings"]
      and job.NOT_DEPLOYED_POLAR not in out14["warnings"])
leaked = sorted(set(opened) & set(REVIEWED["polar_files"].values()))
check(f"…no sr33 polar file opened (opened: {leaked or 'none'})", not leaked)
for name, carry in (
        ("an Other boat (no profile, no polar)",
         dict(SB, boat=None, boat_version=None, polar=None,
              session_boat={"boat_id": None, "name": "Mystery", "from": None, "at": None})),
        ("a named boat with no polar", dict(SB, polar=None)),
        ("a profile that isn't the named boat's", dict(SB, session_boat=dict(SB["session_boat"],
                                                                              boat_id="sr33"))),
        ("another boat's polar under the named profile", dict(SB, polar=P33))):
    try:
        job.run(dict(REQ, assets=carry), now=NOW, is_online=lambda: False)
        check(f"{name} → refused", False)
    except job.RunError as e:
        # no profile at all → "No boat profile aboard." (#483); a profile but no polar → no polar
        want = job.NO_BOAT if carry.get("boat") is None else job.NO_POLAR
        check(f"{name} → refused ({want!r}), never the Orin's own files", str(e) == want)
check("the same boat from the Deploy push is named as such",
      job.pick_boat(dict(SB, session_boat=dict(SB["session_boat"], **{"from": "deploy"})))[1]["source"]
      == "deploy")

print("3f) an incomplete route makes no finish claim")
_orig = job.routerun.run_course


def stalled(*a, **k):
    r = _orig(*a, **k)
    r.update(complete=False, finish_epoch=NOW + 3600, total_hours=1.0)
    return r


job.routerun.run_course = stalled
out4 = job.run(REQ, now=NOW, is_online=lambda: False)
job.routerun.run_course = _orig
check("no finish time, no total", out4["finish_eta"] is None and out4["total_hours"] is None
      and out4["complete"] is False)
check("no gain vs the plan", out4["vs_plan"] == {"available": False, "note": "Route incomplete."})
check("said plainly, first", out4["warnings"][0] == "Route incomplete.")



def wrong_side(*a, **k):
    r = _orig(*a, **k)
    r["safety"] = {"ok": False, "problems": [
        {"code": "depth", "mark": None, "text": "No depth chart. Depths not checked."},
        {"code": "side", "mark": "Gate", "text": "Route leaves Gate on the wrong side."}]}
    return r


# #242 (Codex on #287): a route the verdict says leaves a mark on the wrong side isn't finished
job.routerun.run_course = wrong_side
out5 = job.run(REQ, now=NOW, is_online=lambda: False)
job.routerun.run_course = _orig
check("a mark on the wrong side: not complete, no finish claim", out5["complete"] is False
      and out5["finish_eta"] is None and out5["vs_plan"]["available"] is False)
check("…said plainly, first", out5["warnings"][:2] == ["Route incomplete.",
                                                       "Route leaves Gate on the wrong side."])
check("(depth not checked is not a reason on its own)",
      "No depth chart. Depths not checked." not in out5["warnings"])
# #384: manual model corrections ride in the job request into the shared wind field, and the route says so
seen = {}


def corrected(*a, **k):
    seen["corrections"] = k.get("corrections")
    r = _orig(*a, **k)
    from app.wind import corrections as CORR
    r.setdefault("windfield", {})["corrections"] = CORR.summary(
        CORR.normalize(k.get("corrections")), used_models=["gfs"])
    return r


job.routerun.run_course = corrected
out6 = job.run(dict(REQ, corrections={"gfs": {"rotate_deg": 10, "scale_pct": 90}}), now=NOW,
               is_online=lambda: False)
job.routerun.run_course = _orig
check("corrections in the job request reach the route run",
      seen.get("corrections") == {"gfs": {"rotate_deg": 10, "scale_pct": 90}})
check("…the result names them", (out6.get("corrections") or {}).get("text")
      == ["GFS: 10° right, speed 90%"])
check("…and the route warns it ran on a corrected forecast",
      "Corrected forecast: GFS: 10° right, speed 90%." in (out6.get("warnings") or []))
out7 = job.run(REQ, now=NOW, is_online=lambda: False)
check("no corrections asked → raw forecasts, nothing said", out7.get("corrections") is None
      and not any(w.startswith("Corrected forecast") for w in out7.get("warnings") or []))
# #483 (c): the route's time cap is the Orin's REROUTE_ROUTE_BUDGET_S, scaled to what's left


def budget_spy(*a, **k):
    seen["budget"] = k.get("time_budget_s")
    return _orig(*a, **k)


job.routerun.run_course = budget_spy
job.run(REQ, now=NOW, is_online=lambda: False)
check("a short course keeps the Orin's own time cap", seen.get("budget") == job.ROUTE_BUDGET_S)
_ref = job.optimizer.BUDGET_REF_NM
job.optimizer.BUDGET_REF_NM = 0.01           # every course is "long" against this
job.run(REQ, now=NOW, is_online=lambda: False)
job.optimizer.BUDGET_REF_NM = _ref
job.routerun.run_course = _orig
_room = job.JOB_TIMEOUT_S - job.W.DOWNLOAD_BUDGET_S - job.JOB_HEADROOM_S
check("…a long one gets more, but never past what the job timeout leaves",
      seen.get("budget") == max(job.ROUTE_BUDGET_S, min(job.optimizer.BUDGET_MAX_S, _room))
      and seen.get("budget") + job.W.DOWNLOAD_BUDGET_S < job.JOB_TIMEOUT_S)
# #501: the re-route follows the race-locked sail chart the Deploy push carried in the boat
# profile, through the same optimizer as the Lab; a draft, or no chart, routes as before
print("3g) the locked sail chart aboard")


def chart_spy(*a, **k):
    seen["sail_chart"] = k.get("sail_chart")
    seen["chart_compare"] = k.get("chart_compare")
    return _orig(*a, **k)


_SQ = [[0, 0], [0, 40], [180, 40], [180, 0]]
LOCKED = {"version": 4, "sails": [{"name": "J1", "color": "#336699", "polygon": _SQ}],
          "locked": {"race_id": "r", "race_name": "Race", "at": 1, "boat_id": "sr33"}}
_own = job._get_boat
job.routerun.run_course = chart_spy
plain = job.run(REQ, now=NOW, is_online=lambda: False)
check("no chart aboard: none routed on, the result says none",
      seen.get("sail_chart") is None and plain.get("sail_chart") is None)
job._get_boat = lambda: dict(_own(), sail_chart={k: v for k, v in LOCKED.items() if k != "locked"})
draft = job.run(REQ, now=NOW, is_online=lambda: False)
check("a draft chart (no lock) is never routed on", seen.get("sail_chart") is None
      and draft.get("sail_chart") is None and draft.get("finish_eta") == plain.get("finish_eta"))
job._get_boat = lambda: dict(_own(), sail_chart=LOCKED)
on_chart = job.run(REQ, now=NOW, is_online=lambda: False)
check("the locked chart reaches the route run, no cost comparison aboard",
      seen.get("sail_chart") == LOCKED and not seen.get("chart_compare"))
check("…the route follows it (only the chart's J1) and says so",
      (on_chart.get("sail_chart") or {}).get("version") == 4
      and set(on_chart.get("sail_plan") or []) <= {"J1"} and on_chart.get("sail_plan"))
job._get_boat = lambda: dict(_own(), sail_chart=dict(LOCKED, locked=dict(LOCKED["locked"],
                                                                        boat_id="bravo")))
job.run(REQ, now=NOW, is_online=lambda: False)
check("a chart locked for another boat is never routed on", seen.get("sail_chart") is None)
job._get_boat = _own
job.routerun.run_course = _orig
try:
    job.run(dict(REQ, position={}), now=NOW, is_online=lambda: False)
    check("no position → refused", False)
except job.RunError as e:
    check("no position → refused, short", str(e) == "No boat position yet.")

# ---- 4) the service: one run at a time ------------------------------------------------------------
print("4) the service: job lifecycle")


class FakeProc:
    def __init__(self, job_dir):
        self.dir, self.rc, self.killed = job_dir, None, False

    def poll(self):
        return self.rc

    def finish(self, rc, result=None, error=None):
        if result is not None:
            json.dump(result, open(os.path.join(self.dir, "result.json"), "w"))
        if error is not None:
            json.dump(error, open(os.path.join(self.dir, "error.json"), "w"))
        self.rc = rc

    def terminate(self):
        self.killed, self.rc = True, -15

    kill = terminate

    def wait(self, timeout=None):
        return self.rc


PROCS = []
CLOCK = [NOW]


def runner(job_dir):
    PROCS.append(FakeProc(job_dir))
    with open(os.path.join(job_dir, "progress.jsonl"), "w") as fh:
        fh.write(json.dumps({"phase": "weather"}) + "\n" + json.dumps({"phase": "routing"}) + "\n")
    return PROCS[-1]


jobs = service.Jobs(state_dir=os.path.join(_tmp, "svc"), runner=runner, timeout_s=600,
                    clock=lambda: CLOCK[0])
check("idle at first", jobs.status()["state"] == "idle" and jobs.result() is None)
code, body = jobs.start({"device": "iPad 1", "position": {"lat": 1, "lon": 2}})
check("run → 202 + job id", code == 202 and body["ok"] and body["job_id"])
jid = body["job_id"]
CLOCK[0] += 30
code, busy = jobs.start({"device": "iPad 2"})
check("second run while one is going → 409 busy", code == 409 and busy["busy"]
      and busy["detail"] == "A re-route is already running." and busy["job_id"] == jid)
check("…with progress", busy["progress"]["step"] == "Finding the fastest route"
      and busy["progress"]["elapsed_s"] == 30 and 0 < busy["progress"]["pct"] <= 95)
st = jobs.status()
check("status: running, who asked", st["state"] == "running" and st["asked_by"] == "iPad 1")
PROCS[-1].finish(0, result={"schema": "c4.reroute/v1", "job_id": jid, "run_s": 42.0,
                            "available": True})
st = jobs.status()
check("done → state done, last result kept", st["state"] == "done" and st["last"]["run_s"] == 42.0
      and jobs.result()["job_id"] == jid)
check("the next run's expected time = the last run's", jobs.start({})[0] == 202
      and jobs._progress()["expected_s"] == 42)
PROCS[-1].finish(1, error={"detail": "Re-route failed. Try again.", "error": "KeyError"})
st = jobs.status()
check("error → state error, short reason; last result untouched", st["state"] == "error"
      and st["last"]["detail"] == "Re-route failed. Try again." and jobs.result()["job_id"] == jid)
check("status still names the job behind /result", st["result_job_id"] == jid
      and st["last"]["job_id"] != jid)
jobs.start({})
CLOCK[0] += 601
st = jobs.status()
check("too long → killed, said plainly", PROCS[-1].killed and st["state"] == "error"
      and st["last"]["detail"] == "Re-route took too long. Try again.")
check("it survives a restart (last result on disk)",
      service.Jobs(state_dir=os.path.join(_tmp, "svc"), runner=runner).status()["last"]["state"] == "error")

print("4b) a run that's killed takes its child processes with it")
import signal  # noqa: E402
import subprocess  # noqa: E402


def stuck_runner(job_dir):
    """A 'job' with a child that would outlive it (like a hung GRIB parser)."""
    return subprocess.Popen(["sh", "-c", "sleep 60 & sleep 60"], start_new_session=True)


gj = service.Jobs(state_dir=os.path.join(_tmp, "groups"), runner=stuck_runner, timeout_s=1,
                  groups=True)
code, _b = gj.start({"device": "x"})
pg = gj.current["proc"].pid
time.sleep(0.5)
check("(the job and its child are running)", len(service._group_members(pg)) >= 2)
time.sleep(1.0)
st = gj.status()
deadline = time.time() + 5
while service._group_members(pg) and time.time() < deadline:
    time.sleep(0.1)
check("too long → the whole group is gone", st["last"]["detail"] == service.TOO_LONG
      and service._group_members(pg) == [])
left = subprocess.Popen(["sleep", "60"], start_new_session=True)      # a straggler still alive
gj.stopping = left.pid
code, body = gj.start({"device": "x"})
check("no new run while the last run's group is alive", code == 409
      and body["detail"] == "Still stopping the last run. Try again soon.")
left.wait(5)
code, _b = gj.start({"device": "x"})
check("…and one starts once it's gone", code == 202)
service._kill_group(gj.current["proc"].pid, signal.SIGKILL)
gj.current["proc"].wait(5)
gj.tick()

print("4c) a run with no usable route keeps the last good one")


def writes(res):
    def runner(job_dir):
        with open(os.path.join(job_dir, "result.json"), "w") as f:
            json.dump(res, f)
        return subprocess.Popen(["true"], start_new_session=True)
    return runner


kj = service.Jobs(state_dir=os.path.join(_tmp, "keep"), runner=writes({"job_id": "g", "available": True}),
                  timeout_s=30, groups=True)
kj.start({"device": "x"})
kj.current["proc"].wait(5)
kj.tick()
good_id = kj.last_done
kj.runner = writes({"available": False, "note": "No forecast aboard. Connect to the internet."})
kj.start({"device": "x"})
kj.current["proc"].wait(5)
kj.tick()
kept = json.load(open(os.path.join(_tmp, "keep", "last_result.json")))
check("no-forecast run: last good route kept, result id unchanged, attempt reported",
      kept.get("available") is True and kj.last_done == good_id
      and kj.last["state"] == "error" and "No forecast" in kj.last["detail"])

print("4d) load shed level 3 (#248): no new run, said plainly; a dead guard blocks nothing")
_shed = os.path.join(_tmp, "shed-state.json")
os.environ["SHED_STATE"] = _shed
STARTED = []


def shed_runner(job_dir):
    STARTED.append(job_dir)
    return FakeProc(job_dir)


sj = service.Jobs(state_dir=os.path.join(_tmp, "shed"), runner=shed_runner, timeout_s=600)
with open(_shed, "w") as f:
    json.dump({"level": 3, "cause": "memory", "updated": time.time()}, f)
code, body = sj.start({"device": "iPad 1"})
check("level 3 → 503, nothing started", code == 503 and body.get("paused") and not STARTED)
check("…'Re-route paused: Orin low on memory.'",
      body.get("detail") == "Re-route paused: Orin low on memory.")
with open(_shed, "w") as f:
    json.dump({"level": 2, "cause": "memory", "updated": time.time()}, f)
check("level 2 (plume shed only) → re-route still runs", sj.start({"device": "x"})[0] == 202)
sj.current["proc"].finish(0, result={"schema": "c4.reroute/v1", "job_id": "s", "available": True})
sj.status()
with open(_shed, "w") as f:
    json.dump({"level": 3, "cause": "memory", "updated": time.time() - 600}, f)
check("stale state (guard dead) → runs", sj.start({"device": "x"})[0] == 202)
os.environ.pop("SHED_STATE")

print("5) the HTTP API")
srv = service.ThreadingHTTPServer(("127.0.0.1", 0), service.make_handler(jobs, allow_from={"127.0.0.1"}))
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"


def call(method, path, body=None, base=base):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


check("bad request → 400", call("POST", "/run", {"device": "x"})[0] == 400)
check("no position → 400, plain", call("POST", "/run", {"marks": [1]})[1]["detail"] == "No boat position yet.")
code, body = call("POST", "/run", {"device": "iPad 1", "position": {"lat": 44, "lon": -82},
                                   "marks": [{"name": "A", "lat": 44, "lon": -82}]})
check("POST /run → 202", code == 202 and body["ok"])
code, body = call("POST", "/run", {"position": {"lat": 44, "lon": -82}, "marks": [{}]})
check("POST /run while running → 409 busy", code == 409 and body["busy"])
check("GET /status → running", call("GET", "/status")[1]["state"] == "running")
PROCS[-1].finish(0, result={"schema": "c4.reroute/v1", "job_id": "x", "run_s": 1, "available": True})
check("GET /result → the route", call("GET", "/result")[1]["job_id"] == "x")
srv2 = service.ThreadingHTTPServer(("127.0.0.1", 0), service.make_handler(jobs, allow_from={"10.10.10.1"}))
threading.Thread(target=srv2.serve_forever, daemon=True).start()
check("a caller outside the allow list → 403",
      call("GET", "/status", base=f"http://127.0.0.1:{srv2.server_address[1]}")[0] == 403)

print("6) a real job.py child: a run that can't start says why")
real = service.Jobs(state_dir=os.path.join(_tmp, "real"))
code, body = real.start({"device": "iPad 1", "position": {"lat": 44.2, "lon": -82.2},
                         "definition": {"courses": [{"id": "c", "start": {"lat": 44.0, "lon": -82.0},
                                                    "marks": []}]}, "next_index": 1})
deadline = time.time() + 120
while real.status()["state"] == "running" and time.time() < deadline:
    time.sleep(0.3)
st = real.status()
check("child exits, reason passed on", st["state"] == "error" and st["last"]["detail"] == "No marks left to route to.")

print("ALL OK" if ok else "SOME CHECKS FAILED")
sys.exit(0 if ok else 1)

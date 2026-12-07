"""#370: a course the Lab can't route says so in plain words, never "0 hours".

The SORC Ocean Race came in from its PDF with every mark right, but its start sits close inshore.
The chart (with the boat's draft) puts it in shallow water, so the optimizer stopped before the
first leg. The run still came back "available" with no legs and total_hours 0.0, and the Gameplan
showed a big "0 hours" with the reason in a banner below it.

Pinned (Gameplan route, `main._run_optimize`):
  * nothing routed (start or first mark blocked) → no route, the reason as the note, the
    route-check verdict kept so the Override button still shows;
  * a mark or finish with no position → refused before any weather is fetched (same words as
    the playbook build, #151);
  * one position only, or every position on one spot → refused before any weather;
  * a finish given as the last mark (type "finish") counts as the finish;
  * a normal course still routes (control);
  * the Gameplan's no-route card shows the route checks (the Override button lives there).

No network: the wind field, current, waves and the chart are stubbed.
"""
import copy
import os
import tempfile

import numpy as np

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
os.environ["GRIB_CACHE"] = os.path.join(_tmp, "gribcache")
os.environ["DEPTH_GRIDS"] = "none"
os.environ.pop("ANTHROPIC_API_KEY", None)

from app import main, boats, current, wave, venue, coursecheck, playbook  # noqa: E402
from app import wind as WIND  # noqa: E402
from app import geo as GEO  # noqa: E402
from app.geo import obstacles as OB  # noqa: E402
from app.wind import grib, windfield  # noqa: E402
import polar_fixture  # noqa: E402
polar_fixture.install()

ok = True


def check(name, cond, detail=""):
    global ok
    ok = ok and bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


T0 = 1_793_534_400
fetched = []


def frames(model):
    lat = np.arange(43.0, 46.01, 0.25)
    lon = np.arange(-84.0, -80.99, 0.25)
    return [grib.GribFrame(model, "det", float(T0 + k * 3600), lat, lon,
                           np.full((lat.size, lon.size), -3.0), np.full((lat.size, lon.size), -5.0),
                           True) for k in range(0, 40, 3)]


def fake_build_windfield(bbox, t_start, t_end, models=(), ensemble_members=0, on_progress=None,
                         model_weights=None, model_bias=None, fallback_tries=None):
    fetched.append(1)
    meta = [{"model": "gfs", "cycle": "2026-11-01 12Z", "members": 1, "frames": 14,
             "expected_frames": 14, "cycle_fallbacks": 0, "priority": 1.0,
             "kind": "deterministic"}]
    return windfield.WindField({("gfs", "det"): frames("gfs")}, meta, bbox, t_start, t_end)


def chart_no_shore(definition, course_id, bbox, source=None, safety_depth=None, **_k):
    """The race's zones only (no shoreline download): enough to block a mark."""
    base = OB.build_for_course(definition, course_id, bbox, coastline_on=False, use_cache=False)
    from shared import race_def
    n = max(0, len(race_def.course_to_marks(definition, course_id)[0]) - 1)
    return base, [base] * n


WIND.build_windfield = fake_build_windfield
current.build_currentfield = lambda *a, **k: current.ZeroCurrent()
wave.build_wavefield = lambda *a, **k: wave.ZeroWave()
venue.resolve = lambda *a, **k: None
GEO.build_leg_fields = chart_no_shore
boats.active_boat = lambda: {"boat_id": "sr33", "name": "SR33", "draft_m": 2.1}

S = (43.9, -82.4)
COURSE = {"race_id": "t370", "name": "T", "zones": [], "courses": [{
    "id": "c", "start": {"lat": S[0], "lon": S[1]},
    "marks": [{"name": "M1", "type": "buoy", "lat": 44.3, "lon": -82.2, "rounding": "port"}],
    "finish": {"points": [{"lat": 44.6, "lon": -82.6}]}}]}


def run(d, avoid=False):
    fetched.clear()
    return main._run_optimize(d, "c", T0, ["gfs"], 0, avoid=avoid, use_waves=False,
                              use_current=False)


print("1) control: a normal course routes")
r = run(COURSE)
check("available, with legs and hours", r.get("available") and r.get("legs")
      and r.get("total_hours", 0) > 0, r.get("note"))

print("2) the start is blocked on the chart → no route, never 0 hours")
blocked = copy.deepcopy(COURSE)
blocked["zones"] = [{"name": "shoal", "type": "exclusion", "geometry": {
    "north": S[0] + 0.02, "south": S[0] - 0.02, "west": S[1] - 0.02, "east": S[1] + 0.02}}]
r = run(blocked, avoid=True)
check("not available", r.get("available") is False, r.get("total_hours"))
check("the note names the start, in plain words",
      "Start" in (r.get("note") or "") and "shallow water" in (r.get("note") or "")
      and not (r.get("note") or "").startswith("No route"), r.get("note"))
check("no hours on it", "total_hours" not in r, r.get("total_hours"))
check("the route checks are kept (the Override button lives there)",
      any(p.get("code") == "blocked" and p.get("mark") == "Start"
          for p in (r.get("safety") or {}).get("problems", [])))
check("the course id is kept (the Override button saves to it)", r.get("course_id") == "c")

fake = {"available": True, "legs": [], "total_hours": 0.0, "safety": {"ok": False},
        "warnings": ["Tidal water, but the current is turned off. The route ignores the tide.",
                     "No route: Start is on land, in shallow water or in a no-go zone on the "
                     "chart. Check the mark."]}
r = main._no_route_if_nothing_routed(fake)
check("the blocking reason is the note, not a warning ahead of it",
      r.get("available") is False and r.get("note", "").startswith("Start is on land"), r.get("note"))
stalled = dict(fake, legs=[{"to": "M1", "reached": False}],
               warnings=["Route INCOMPLETE. The leg to M1 stopped 3 nm short of the mark."])
check("a first leg that stalled: no route either",
      main._no_route_if_nothing_routed(stalled).get("available") is False)
partial = dict(fake, legs=[{"to": "M1", "reached": True}, {"to": "F", "reached": False}],
               total_hours=2.0)
check("a route that reached a mark is left as it is",
      main._no_route_if_nothing_routed(partial) == partial)

print("3) a mark with no position → refused before any weather")
nomark = copy.deepcopy(COURSE)
nomark["courses"][0]["marks"].append({"name": "Sea Buoy", "type": "buoy", "lat": None,
                                      "lon": None, "rounding": "port"})
r = run(nomark)
check("not available", r.get("available") is False)
check("the playbook's words, the mark named", r.get("note") ==
      playbook.MISSING_MARKS.format(names="Sea Buoy"), r.get("note"))
check("no weather fetched", not fetched)
check("the names ride along", r.get("skipped_marks") == ["Sea Buoy"])

print("4) one position only → refused before any weather")
one = {"race_id": "t", "courses": [{"id": "c", "start": {"lat": S[0], "lon": S[1]},
                                    "marks": [], "finish": {"points": [{"lat": S[0],
                                                                        "lon": S[1]}]}}]}
one_only = copy.deepcopy(one)
one_only["courses"][0]["finish"] = {"points": [{"name": "Finish", "lat": None, "lon": None}]}
r = run(one_only)
check("missing finish named", r.get("available") is False and "Finish" in (r.get("note") or ""),
      r.get("note"))
check("no weather fetched", not fetched)
nofin = copy.deepcopy(one)
nofin["courses"][0]["finish"] = None
del nofin["courses"][0]["finish"]
nofin["courses"][0]["marks"] = [{"name": "Finish", "type": "finish", "lat": S[0], "lon": S[1]}]
r = run(nofin)
check("start + finish on one spot: refused, plain", r.get("available") is False
      and r.get("note") == coursecheck.ONE_SPOT, r.get("note"))
check("no weather fetched", not fetched)
r = run(one)
check("start = finish, nothing between: refused", r.get("available") is False
      and r.get("note") == coursecheck.ONE_SPOT, r.get("note"))

print("5) a finish given as the last mark counts as the finish")
fin_mark = copy.deepcopy(COURSE)
del fin_mark["courses"][0]["finish"]
fin_mark["courses"][0]["marks"].append({"name": "Finish - Channel Buoy", "type": "finish",
                                        "lat": 44.6, "lon": -82.6, "rounding": "none"})
check("not a missing position", coursecheck.missing(fin_mark, "c") == [],
      coursecheck.missing(fin_mark, "c"))
r = run(fin_mark)
check("routes", r.get("available") and r.get("total_hours", 0) > 0, r.get("note"))
no_fin = copy.deepcopy(COURSE)
del no_fin["courses"][0]["finish"]
check("a course with no finish at all is still missing it",
      coursecheck.missing(no_fin, "c") == ["Finish"])

print("6) no course positions at all → the old note (unchanged)")
r = run({"courses": []})
check("same note as before", r == {"available": False,
                                   "note": "No mark positions yet. Fix them in Course & Marks."}, r)

print("7) the Gameplan's no-route card shows the route checks")
js = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "app.js")).read()
i = js.index("function renderOptResult(r)")
head = js[i:js.index("const conf = r.route_confidence", i)]
check("safetyPanel in the !available branch", "safetyPanel(r.safety" in head)

print("ALL OK" if ok else "FAILURES")
raise SystemExit(0 if ok else 1)

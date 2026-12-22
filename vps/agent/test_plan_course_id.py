"""The plan line names the course it is for (#595).

GET /course sends `course_hash`, the course aboard's identity (orinroute.course_hash: the course
load, the route and every mark's name and position to 5 dp). GET /playbook/track sends the same
identity for the course its plan was routed on, or null when the playbook aboard was routed on
another course. The iPad draws the plan only while the two are equal.

Pins:
  * the identity is stable (same course → same hash; noise below 5 dp → same hash) and changes on
    a moved, renamed, added or reordered mark, another route, and a new course load (a rounding
    side or zone change aboard comes with a new load id);
  * /course carries the hash of the marks it sends;
  * /playbook/track carries /course's hash when the gameplan was routed on the course aboard,
    null (with a note) when on another one (an old playbook left aboard after a course load,
    a mark moved aboard), and no field for a bundle frozen before the Lab's course hash.

Run:  PYTHONPATH=vps/agent:.:pi/archiver python3 vps/agent/test_plan_course_id.py
"""
import copy
import os
import sys
import tempfile

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "pi", "engine"))
_tmp = tempfile.mkdtemp()
os.environ["ENGINE_DB"] = os.path.join(_tmp, "engine", "engine.db")
os.environ["ONBOARD_LIVE_WS"] = "false"

from shared import race_def  # noqa: E402
from app import gpsout, orinroute  # noqa: E402
from app import navigator as NAV  # noqa: E402

ok = True


def check(name, cond):
    global ok
    ok = ok and bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}")


DEF = {"race_id": "r1", "name": "Test race", "timezone": "America/Toronto",
       "courses": [{"id": "c1", "start": {"lat": 43.0, "lon": -82.4},
                    "marks": [{"name": "Top", "lat": 43.3, "lon": -82.4, "rounding": "port"},
                              {"name": "Rock", "type": "island", "lat": 43.2, "lon": -82.3}],
                    "finish": {"lat": 43.0, "lon": -82.41}}]}


def flat_marks(definition, cid):
    marks, _s, _c = race_def.course_to_marks(definition, cid)
    return [{"name": n, "lat": a, "lon": o} for _seq, n, a, o in marks]


print("the course identity:")
M = flat_marks(DEF, "c1")
orinroute.set_load_id("race", "load-1")
h = orinroute.course_hash("race", M)
check("same course → same hash", h and h == orinroute.course_hash("race", copy.deepcopy(M)))
noise = copy.deepcopy(M)
noise[1]["lat"] += 1e-7
check("a change below 5 decimals → same hash", orinroute.course_hash("race", noise) == h)
moved = copy.deepcopy(M)
moved[1]["lat"] += 0.001
check("a mark moved → another hash", orinroute.course_hash("race", moved) != h)
renamed = copy.deepcopy(M)
renamed[1]["name"] = "Top2"
check("a mark renamed → another hash", orinroute.course_hash("race", renamed) != h)
check("marks reordered → another hash", orinroute.course_hash("race", M[::-1]) != h)
check("a mark added → another hash",
      orinroute.course_hash("race", M + [{"name": "X", "lat": 43.5, "lon": -82.5}]) != h)
check("another route, same marks → another hash", orinroute.course_hash("other", M) != h)
orinroute.set_load_id("race", "load-2")
check("a new course load, same marks (a rounding side changed) → another hash",
      orinroute.course_hash("race", M) != h)

print("the engine endpoints:")
from fastapi.testclient import TestClient  # noqa: E402

import engine_app  # noqa: E402

ABOARD = {"route": "race", "marks": flat_marks(DEF, "c1")}
NAV.active_route = lambda: ABOARD["route"]
NAV._marks = lambda route: ABOARD["marks"] if route == ABOARD["route"] else []
orinroute.save_definition(DEF, "c1", "race")          # what the engine's /course/load keeps
PATH = [{"lat": 43.0 + i * 0.02, "lon": -82.4, "t": 1000 + i} for i in range(8)]
BUNDLE = {"race_id": "r1", "course_id": "c1", "course_hash": race_def.course_hash(DEF, "c1"),
          "recommended": "a", "variants": [{"id": "a", "name": "Plan A", "route": {"path": PATH}}]}
engine_app.deviation._load_playbook = lambda: BUNDLE
client = TestClient(engine_app.app)


def course():
    return client.get("/course").json()


def track():
    return client.get("/playbook/track").json()


c = course()
check("/course sends the hash of the marks it sends",
      c.get("course_hash") and c["course_hash"] == orinroute.course_hash("race", c["marks"]))
check("…the same on a second read", course().get("course_hash") == c["course_hash"])
t = track()
check(f"/playbook/track: routed on the course aboard → /course's hash [{t.get('course_hash')}]",
      t.get("available") and t.get("course_hash") == c["course_hash"] and len(t["points"]) == 8)

# a mark moved aboard after the push: the course and the plan both move off the old hash
ABOARD["marks"] = copy.deepcopy(ABOARD["marks"])
ABOARD["marks"][1]["lat"] += 0.01
c2 = course()
check("a mark moved aboard → /course's hash changes",
      c2.get("course_hash") and c2["course_hash"] != c["course_hash"])
t = track()
check("…and the plan is named for no course aboard (null + a note)",
      "course_hash" in t and t["course_hash"] is None and t.get("course_note") == gpsout.PLAN_OLD_COURSE
      and t.get("available"))
ABOARD["marks"] = flat_marks(DEF, "c1")
check("(control) marks back → the plan is for the course aboard again",
      track().get("course_hash") == course().get("course_hash"))

# another course loaded aboard, the old playbook left loaded
load = orinroute._read(orinroute._load_id_path())
orinroute.set_load_id("race", "practice-load")
c3, t = course(), track()
check("another course load → a new /course hash, and the old plan is null",
      c3.get("course_hash") not in (None, c["course_hash"]) and t.get("course_hash") is None)
orinroute.set_load_id("race", load["load_id"])

ABOARD["route"] = "practice"
ABOARD["marks"] = [{"name": "W", "lat": 43.1, "lon": -82.4}, {"name": "L", "lat": 43.0, "lon": -82.4}]
t = track()
check("a practice course aboard → the race plan is null", t.get("course_hash") is None)
ABOARD["route"], ABOARD["marks"] = "race", flat_marks(DEF, "c1")

engine_app.deviation._load_playbook = lambda: {**BUNDLE, "course_hash": None}
t = track()
check("a bundle frozen before the Lab's course hash → no field (the iPad keeps its own check)",
      t.get("available") and "course_hash" not in t)
engine_app.deviation._load_playbook = lambda: {}
check("no playbook → unavailable, no field", track() == {"available": False, "note": "no playbook aboard"})

ABOARD["marks"] = []
c4 = course()
check("no course aboard → unavailable, no hash", c4.get("available") is False and "course_hash" not in c4)

print("ALL OK" if ok else "FAILED")
raise SystemExit(0 if ok else 1)

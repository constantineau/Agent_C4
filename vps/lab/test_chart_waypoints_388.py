"""#388: the race's own chart waypoints, and a mark moved on the chart.

  1) {"only": "waypoints"} on POST /api/races replaces the waypoints and nothing else;
  2) the waypoints are cleaned: longitude to -180..180, a blank name gets "WP n", ids kept or made,
     off-the-map or too many refused with a plain reason; an empty list removes them;
  3) every other save keeps the stored waypoints (a tab's older copy, a re-ingest draft);
  4) a mark moved on the chart saves through the ordinary course save, keeps its rounding side
     (each rounding of a repeated mark its own), and the course hash changes only with the course;
  5) waypoints are not part of the course: the course hash ignores them.
Run: python3 vps/lab/test_chart_waypoints_388.py
"""
import copy
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
os.environ["GRIB_CACHE"] = os.path.join(_tmp, "gribcache")
os.environ.pop("ANTHROPIC_API_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, main, store  # noqa: E402
from shared import race_def  # noqa: E402

ok = True


def check(name, cond, extra=""):
    global ok
    ok = ok and bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}{('  — ' + str(extra)) if extra else ''}")


client = TestClient(main.app)
TEAM = {"Authorization": "Bearer " + auth.issue_token()}

RACE = {
    "race_id": "wp-race", "name": "Waypoint test", "timezone": "UTC",
    "courses": [{
        "id": "c1", "name": "Course 1",
        "start": {"lat": 45.0, "lon": -82.5, "coords_source": "si"},
        "marks": [
            {"seq": 1, "name": "Alpha", "type": "buoy", "rounding": "port", "lat": 45.2, "lon": -82.4,
             "coords_source": "si"},
            {"seq": 2, "name": "Bravo", "type": "buoy", "rounding": "starboard", "lat": 45.3, "lon": -82.2,
             "coords_source": "si"},
            {"seq": 3, "name": "Alpha", "type": "buoy", "rounding": "starboard", "lat": 45.2, "lon": -82.4,
             "coords_source": "si"},
        ],
        "finish": {"type": "line", "points": [{"name": "Finish", "lat": 45.01, "lon": -82.51}],
                   "coords_source": "si"},
    }],
}


def save(defn, **extra):
    return client.post("/api/races", headers=TEAM, json=dict({"definition": copy.deepcopy(defn)}, **extra))


def wps(defn):
    return client.post("/api/races", headers=TEAM,
                       json={"definition": {"race_id": "wp-race", "waypoints": defn}, "only": "waypoints"})


print("1) a waypoints save changes the waypoints only")
r = save(RACE)
check("race saved", r.status_code == 200 and r.json().get("saved"), r.text[:200])
stale_copy = store.get_race("wp-race")             # a tab's copy, loaded before any waypoint
r = wps([{"name": "Shoal  check ", "lat": 45.1, "lon": -82.45}])
check("200 + saved", r.status_code == 200 and r.json().get("saved"), r.text[:200])
got = store.get_race("wp-race")
check("stored", got.get("waypoints") == [{"id": "wp1", "name": "Shoal check", "lat": 45.1, "lon": -82.45}],
      got.get("waypoints"))
check("the course is untouched", got["courses"] == RACE["courses"])
check("the name is untouched", got["name"] == "Waypoint test")
r = client.post("/api/races", headers=TEAM, json={"definition": {"race_id": "wp-race", "name": "Hacked",
                "waypoints": []}, "only": "waypoints"})
check("other fields sent with it are ignored", store.get_race("wp-race")["name"] == "Waypoint test")
check("an empty list removes them", "waypoints" not in store.get_race("wp-race"))

print("2) cleaning and refusals")
r = wps([{"id": "keep-me", "name": "", "lat": 10, "lon": 190},
         {"id": "keep-me", "name": "x" * 60, "lat": -10, "lon": -181}])
w = r.json().get("waypoints") or []
check("lon past the dateline wraps", len(w) == 2 and w[0]["lon"] == -170.0 and w[1]["lon"] == 179.0, w)
check("blank name -> WP n", w and w[0]["name"] == "WP 1", w)
check("long name cut to 40", len(w) == 2 and len(w[1]["name"]) == main.WAYPOINT_NAME_MAX, w)
check("id kept, a repeat gets a new one", [x["id"] for x in w] == ["keep-me", "wp2"], w)
for bad, why in (([{"lat": 91, "lon": 0}], "off the map"), ([{"lat": "x", "lon": 0}], "no position"),
                 ({"lat": 1}, "must be a list"), ([1], "not a point"),
                 ([{"lat": 1, "lon": 1}] * (main.MAX_WAYPOINTS + 1), "at most")):
    r = wps(bad)
    check(f"refused: {why}", r.status_code == 422 and why in r.json().get("detail", ""), r.text[:120])
check("a refused save keeps what was there", len(store.get_race("wp-race").get("waypoints") or []) == 2)
r = client.post("/api/races", headers=TEAM, json={"definition": {"race_id": "nope", "waypoints": []},
                                                  "only": "waypoints"})
check("unknown race 404", r.status_code == 404)

print("3) every other save keeps the stored waypoints")
r = save(stale_copy)
check("a tab's older copy (no waypoints key) keeps them", len(store.get_race("wp-race").get("waypoints") or []) == 2)
older = dict(stale_copy, waypoints=[{"id": "old", "name": "Old", "lat": 1, "lon": 1}])
save(older)
check("an older copy with other waypoints doesn't replace them",
      [x["id"] for x in store.get_race("wp-race")["waypoints"]] == ["keep-me", "wp2"])
save(dict(stale_copy, waypoints=[]), draft=True)
check("a re-ingest draft keeps them", len(store.get_race("wp-race").get("waypoints") or []) == 2)

print("4) a mark moved on the chart: the ordinary course save, sides kept")
before = store.get_race("wp-race")
h0 = race_def.course_hash(before, "c1")
moved = copy.deepcopy(before)
for m in moved["courses"][0]["marks"]:
    if m["name"] == "Alpha":                     # the chart moves every rounding of the mark
        m["lat"], m["lon"], m["coords_source"] = 45.25, -82.35, "approx"
r = save(moved)
check("saved through POST /api/races", r.status_code == 200 and r.json().get("saved"), r.text[:200])
after = store.get_race("wp-race")
ms = after["courses"][0]["marks"]
check("both roundings moved", ms[0]["lat"] == 45.25 and ms[2]["lat"] == 45.25)
check("each keeps its own side", [m["rounding"] for m in ms] == ["port", "starboard", "starboard"])
sides = race_def.course_sides(after, "c1")
check("the router's sides by seq: Alpha port, Bravo starboard, Alpha starboard",
      [v for v in sides.values() if v in ("port", "starboard")] == ["port", "starboard", "starboard"], sides)
check("the course hash changed", race_def.course_hash(after, "c1") != h0)

print("5) waypoints are not part of the course")
h1 = race_def.course_hash(after, "c1")
wps([{"name": "Anywhere", "lat": 44, "lon": -83}])
check("the course hash ignores waypoints", race_def.course_hash(store.get_race("wp-race"), "c1") == h1)

print("ALL OK" if ok else "FAILURES")
sys.exit(0 if ok else 1)

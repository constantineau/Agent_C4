"""#388: the race's own chart waypoints, and a mark moved on the chart.

  1) POST /api/races/{rid}/waypoints makes one edit (add / rename / delete by id), so two people
     adding at once both keep their point; Undo of a delete puts it back in place;
  2) each point is cleaned: longitude to -180..180, a blank name gets "WP n", a taken id a new one;
     off the map, an unknown id, a blank rename, too many, a bad op: refused with a plain reason;
  3) every other save keeps the stored waypoints (a tab's older copy, a re-ingest draft);
  4) a mark moved on the chart saves through the ordinary course save, keeps its rounding side
     (each rounding of a repeated mark its own), and the course hash changes only with the course;
  5) waypoints are not part of the course: the course hash ignores them.
Run: python3 vps/lab/test_chart_waypoints_388.py
"""
import copy
import re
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


def wp(body, rid="wp-race"):
    return client.post(f"/api/races/{rid}/waypoints", headers=TEAM, json=body)


def stored():
    return store.get_race("wp-race").get("waypoints") or []


print("1) one edit at a time: add, rename, delete by id")
r = save(RACE)
check("race saved", r.status_code == 200 and r.json().get("saved"), r.text[:200])
stale_copy = store.get_race("wp-race")             # a tab's copy, loaded before any waypoint
r = wp({"op": "add", "name": "Shoal  check ", "lat": 45.1, "lon": -82.45})
check("add: 200 + saved", r.status_code == 200 and r.json().get("saved"), r.text[:200])
first = stored()[0]["id"] if stored() else None
check("stored", stored() == [{"id": first, "name": "Shoal check", "lat": 45.1, "lon": -82.45}], stored())
check("a random id", bool(re.fullmatch(r"w[0-9a-f]{10}", first or "")), first)
check("answers the whole list and the new point", r.json()["waypoint"]["id"] == first and len(r.json()["waypoints"]) == 1)
# the rest of this test talks about wp1..wp3: give the stored points those (old-style) ids
_d = store.get_race("wp-race"); _d["waypoints"][0]["id"] = "wp1"; main._write_race(_d, waypoints=True)
check("the course is untouched", store.get_race("wp-race")["courses"] == RACE["courses"])
# two people, each with an old copy of the list, add at the same time: both points stay
wp({"op": "add", "name": "From Ann", "lat": 45.2, "lon": -82.3})
wp({"op": "add", "name": "From Bob", "lat": 45.3, "lon": -82.2})
_d = store.get_race("wp-race")
for _i, _w in enumerate(_d["waypoints"]):
    _w["id"] = f"wp{_i + 1}"                  # old-style ids still work for rename and delete
main._write_race(_d, waypoints=True)
check("two adds from two clients both kept", [w["name"] for w in stored()] == ["Shoal check", "From Ann", "From Bob"], stored())
check("each gets its own id", len({w["id"] for w in stored()}) == 3)
r = wp({"op": "rename", "id": "wp2", "name": "  Ann's  turn "})
check("rename one", r.status_code == 200 and stored()[1]["name"] == "Ann's turn", stored())
r = wp({"op": "delete", "id": "wp1"})
check("delete one, the others stay", [w["id"] for w in stored()] == ["wp2", "wp3"], stored())
r = wp({"op": "add", "id": "wp1", "at": 0, "name": "Shoal check", "lat": 45.1, "lon": -82.45})
check("undo of a delete puts it back with its id, in its place", [w["id"] for w in stored()] == ["wp1", "wp2", "wp3"], stored())

r = wp({"op": "delete", "id": "wp3"})            # the last one: a count-based id would come back
r = wp({"op": "add", "name": "After delete", "lat": 45.0, "lon": -82.0})
new_id = r.json()["waypoint"]["id"]
check("an id is never handed out again: the add after deleting wp3 isn't wp3", new_id != "wp3", new_id)
r = wp({"op": "delete", "id": "wp3"})            # a stale delete from another tab
check("a stale delete of the old id doesn't remove the new point", r.status_code == 404
      and any(w["id"] == new_id for w in stored()), stored())
wp({"op": "delete", "id": new_id})
wp({"op": "add", "id": "wp3", "at": 2, "name": "From Bob", "lat": 45.3, "lon": -82.2})

print("2) cleaning and refusals")
r = wp({"op": "add", "id": "wp1", "name": "", "lat": 10, "lon": 190})
w = r.json().get("waypoint") or {}
check("lon past the dateline wraps", w.get("lon") == -170.0, w)
check("a taken id gets a new one", w.get("id") not in ("wp1", "wp2", "wp3"), w)
check("blank name -> WP n", w.get("name") == "WP 4", w)
r = wp({"op": "add", "name": "x" * 60, "lat": -10, "lon": -181})
check("long name cut to 40", len(r.json()["waypoint"]["name"]) == main.WAYPOINT_NAME_MAX)
check("-181 wraps to 179", r.json()["waypoint"]["lon"] == 179.0)
n_before = len(stored())
for body, code, why in (({"op": "add", "lat": 91, "lon": 0}, 422, "position"),
                        ({"op": "add", "lat": "x", "lon": 0}, 422, "position"),
                        ({"op": "rename", "id": "nope", "name": "x"}, 404, "gone"),
                        ({"op": "delete", "id": "nope"}, 404, "gone"),
                        ({"op": "rename", "id": "wp2", "name": "   "}, 422, "name"),
                        ({"op": "replace", "waypoints": []}, 422, "op must be")):
    r = wp(body)
    check(f"refused {code}: {why}", r.status_code == code and why in r.json().get("detail", ""), r.text[:120])
check("a refused edit changes nothing", len(stored()) == n_before)
check("unknown race 404", wp({"op": "add", "lat": 1, "lon": 1}, rid="nope").status_code == 404)
d = store.get_race("wp-race")
d["waypoints"] = [{"id": f"x{i}", "name": "n", "lat": 1, "lon": 1} for i in range(main.MAX_WAYPOINTS)]
main._write_race(d, waypoints=True)
r = wp({"op": "add", "lat": 1, "lon": 1})
check("refused: too many", r.status_code == 422 and "at most" in r.json()["detail"])
d["waypoints"] = [{"id": "wp1", "name": "A", "lat": 1, "lon": 1}, {"id": "wp2", "name": "B", "lat": 2, "lon": 2}]
main._write_race(d, waypoints=True)
r = save(dict(RACE, waypoints=[]), only="waypoints")
check("the old whole-list write is gone: an ordinary save keeps them", len(stored()) == 2, stored())

print("3) every other save keeps the stored waypoints")
r = save(stale_copy)
check("a tab's older copy (no waypoints key) keeps them", len(store.get_race("wp-race").get("waypoints") or []) == 2)
older = dict(stale_copy, waypoints=[{"id": "old", "name": "Old", "lat": 1, "lon": 1}])
save(older)
check("an older copy with other waypoints doesn't replace them",
      [x["id"] for x in store.get_race("wp-race")["waypoints"]] == ["wp1", "wp2"])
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
wp({"op": "add", "name": "Anywhere", "lat": 44, "lon": -83})
check("the course hash ignores waypoints", race_def.course_hash(store.get_race("wp-race"), "c1") == h1)

print("6) a course save and a waypoint edit landing together both survive (#551 review)")
import asyncio  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

_real_get = store.get_race


def interleave(first, second):
    """Run `first` in a thread and hold it just after it reads the stored race; run `second`
    meanwhile (in another thread); then let `first` go on. Returns how long `second` waited."""
    hold, read = threading.Event(), threading.Event()
    me = {}

    def slow_get(rid):
        d = _real_get(rid)
        if threading.current_thread() is me.get("t") and not read.is_set():
            read.set()
            hold.wait(5)
        return d
    store.get_race = slow_get
    main.store.get_race = slow_get
    try:
        t1 = threading.Thread(target=first)
        me["t"] = t1
        t1.start()
        read.wait(5)
        t2 = threading.Thread(target=second)
        t2.start()
        time.sleep(0.3)
        blocked = t2.is_alive()                # the second write waits for the first
        hold.set()
        t1.join(5); t2.join(5)
        return blocked
    finally:
        store.get_race = _real_get
        main.store.get_race = _real_get


# the routes themselves, each in its own thread (the test client would put both on one loop)
def course_save(defn):
    return lambda: asyncio.run(main.save_race({"definition": copy.deepcopy(defn)}))


def wp_add(name, lat):
    return lambda: main.race_waypoints_edit("wp-race", {"op": "add", "name": name, "lat": lat, "lon": -82})


base = store.get_race("wp-race")
course_edit = copy.deepcopy(base)
course_edit.pop("waypoints", None)             # the page's copy, loaded before the waypoint below
course_edit["courses"][0]["marks"][1]["lat"] = 45.4
blocked = interleave(course_save(course_edit), wp_add("Mid-save", 44.5))
after = store.get_race("wp-race")
check("the waypoint add waited for the course save", blocked)
check("course save then waypoint: the course edit survives", after["courses"][0]["marks"][1]["lat"] == 45.4)
check("course save then waypoint: the waypoint survives", any(w["name"] == "Mid-save" for w in after.get("waypoints") or []))

course_edit2 = copy.deepcopy(store.get_race("wp-race"))
course_edit2["courses"][0]["marks"][1]["lat"] = 45.5
blocked = interleave(wp_add("First in", 44.6), course_save(course_edit2))
after = store.get_race("wp-race")
check("the course save waited for the waypoint edit", blocked)
check("waypoint then course save: the course edit survives", after["courses"][0]["marks"][1]["lat"] == 45.5)
check("waypoint then course save: the waypoint survives", any(w["name"] == "First in" for w in after.get("waypoints") or []))

r = client.post("/api/races/wp-race/stations", headers=TEAM, json={"picked": None})
check("the locked routes still answer (stations)", r.status_code == 200, r.text[:120])
r = client.post("/api/races/wp-race/route-limits", headers=TEAM, json={"limits": None})
check("the locked routes still answer (route limits)", r.status_code == 200, r.text[:120])
r = client.post("/api/races/wp-race/approve", headers=TEAM, json={"approved": False})
check("the locked routes still answer (approve)", r.status_code == 200, r.text[:120])
check("all of it kept the waypoints", len(store.get_race("wp-race").get("waypoints") or []) >= 2)

print("ALL OK" if ok else "FAILURES")
sys.exit(0 if ok else 1)

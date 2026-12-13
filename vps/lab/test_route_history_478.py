"""#478: every Lab route run kept per race and course (newest 10 + pinned), listed, pinned and
compared. No network: the route itself is faked; the store is a temp dir."""
import os
import tempfile
import threading
import time

import pytest

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp

from app import labstate, routehistory as RH  # noqa: E402

labstate._PATH = os.path.join(_tmp, "_labstate.json")

T0 = 1_800_000_000
COURSE = {"id": "c1", "start": {"name": "Start", "lat": 45.0, "lon": 0.0},
          "marks": [{"name": "M1", "lat": 45.5, "lon": 0.0, "rounding": "port"}],
          "finish": {"name": "Finish", "lat": 45.5, "lon": 0.5}}
RACE = {"race_id": "rh1", "name": "History race", "courses": [COURSE]}


def fake_result(minutes=300, east=0.0, course_id="c1"):
    """A route the optimizer could have made: north to M1 (bending `east` deg), then east."""
    pts = [(45.0 + 0.05 * i, east * (1 - abs(5 - i) / 5)) for i in range(11)]
    pts += [(45.5, 0.05 * i) for i in range(1, 11)]
    path = [{"lat": la, "lon": lo, "t": T0 + 60 * k} for k, (la, lo) in enumerate(pts)]
    return {"available": True, "course_id": course_id, "start_epoch": T0,
            "finish_epoch": T0 + minutes * 60, "total_hours": round(minutes / 60, 1),
            "total_sailed_nm": 51.2, "total_tacks": 3, "complete": True, "degraded": False,
            "path": path, "leg_end_idx": [10, 20],
            "legs": [{"to": "M1", "leg_minutes": 180, "sailed_nm": 30, "tacks": 2,
                      "point_of_sail": "upwind", "sail": "J1", "eta_epoch": T0 + 10800},
                     {"to": "Finish", "leg_minutes": 120, "sailed_nm": 21, "tacks": 1,
                      "point_of_sail": "reach", "sail": "A3", "eta_epoch": T0 + 18000}],
            "windfield": {"models": [{"model": "gfs", "cycle": "2026-12-13 06Z"},
                                     {"model": "hrrr", "cycle": "2026-12-13 12Z"},
                                     {"model": "icon", "cycle": "open-meteo (latest run)"}]},
            "boat": {"boat_id": "b1", "name": "Bravo"},
            "polar": {"boat_id": "b1", "source": "orc", "label": "ORC 2026", "version": "v3"},
            "wind_grid": {"frames": [[1] * 50]}}


@pytest.fixture()
def store_dir(monkeypatch):
    d = tempfile.mkdtemp(dir=_tmp)
    monkeypatch.setattr(RH, "RUNS_DIR", d)
    from app import store
    monkeypatch.setattr(store, "get_race", lambda rid: RACE if rid == "rh1" else None)
    return d


def test_snapshot_keeps_what_the_issue_asks():
    run = RH.snapshot(RACE, "c1", fake_result(), {"use_waves": False, "models": ["gfs"],
                                                  "boat_id": "b1", "boat_version": "abc123"}, now=T0)
    assert run["course_id"] == "c1" and run["race_id"] == "rh1"
    assert len(run["path"]) == 21 and run["path"][0] == [45.0, 0.0, T0]
    assert run["leg_end_idx"] == [10, 20] and run["legs"][0]["to"] == "M1"
    assert run["finish_epoch"] == T0 + 18000 and run["complete"] is True
    short = RH.snapshot(RACE, "c1", dict(fake_result(), complete=False))
    assert short["complete"] is False
    assert run["models"][0] == {"model": "gfs", "cycle": "2026-12-13 06Z"}
    assert run["boat"] == {"boat_id": "b1", "name": "Bravo", "version": "abc123"}
    assert run["polar"]["version"] == "v3"
    assert run["course_hash"] and run["settings"]["use_waves"] is False
    assert "wind_grid" not in run                            # the line, not the map layers
    # a version read for another boat (the selection changed mid-run) is not claimed
    other = RH.snapshot(RACE, "c1", fake_result(), {"boat_id": "b2", "boat_version": "zz"})
    assert other["boat"]["version"] is None
    assert run["name"] == "GFS 06Z + HRRR 12Z + ICON · Bravo · no waves"


def test_no_route_is_not_kept(store_dir):
    assert RH.record(RACE, "c1", {"available": False, "note": "no"}) is None
    assert RH.record(RACE, "c1", None) is None
    assert RH.runs("rh1") == []


def test_newest_ten_plus_pinned_per_course(store_dir, monkeypatch):
    clock = [T0]
    monkeypatch.setattr(RH.time, "time", lambda: clock[0])
    ids = []
    for i in range(12):
        clock[0] += 60
        ids.append(RH.record(RACE, "c1", fake_result(300 + i)))
    clock[0] += 60
    other = RH.record(RACE, "c2", fake_result(course_id="c2"))
    kept = [r["run_id"] for r in RH.runs("rh1", "c1")]
    assert kept == list(reversed(ids))[:10]                  # newest first, oldest two gone
    assert [r["run_id"] for r in RH.runs("rh1", "c2")] == [other]
    # pin the oldest kept one; then 10 more runs: it stays, as the 11th
    assert RH.set_pinned("rh1", ids[2], True)["pinned"]
    for i in range(10):
        clock[0] += 60
        RH.record(RACE, "c1", fake_result())
    kept = [r["run_id"] for r in RH.runs("rh1", "c1")]
    assert len(kept) == 11 and ids[2] in kept
    # unpinned, it is past the newest 10: it goes at once
    RH.set_pinned("rh1", ids[2], False)
    assert ids[2] not in [r["run_id"] for r in RH.runs("rh1", "c1")]
    assert RH.set_pinned("rh1", "nope", True) is None


def test_concurrent_saves_lose_nothing(store_dir, monkeypatch):
    monkeypatch.setattr(RH, "KEEP", 100)
    out = []

    def go():
        out.append(RH.record(RACE, "c1", fake_result()))
    ts = [threading.Thread(target=go) for _ in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len([x for x in out if x]) == 12
    assert {r["run_id"] for r in RH.runs("rh1")} == set(out)
    assert not [f for f in os.listdir(store_dir) if f.endswith(".tmp")]


def test_an_unreadable_file_is_never_written_over(store_dir):
    """A run file that can't be read is kept as it is: no save or pin replaces it (it holds the
    pins); the route still returns, the list says so."""
    a = RH.record(RACE, "c1", fake_result())
    path = RH._path("rh1")
    with open(path) as f:
        good = f.read()
    for bad in (good[: len(good) // 2], "[]", '{"runs": 3}'):
        with open(path, "w") as f:
            f.write(bad)
        assert RH.record(RACE, "c1", fake_result()) is None
        with pytest.raises(RH.Unreadable):
            RH.set_pinned("rh1", a, True)
        with open(path) as f:
            assert f.read() == bad
        assert RH.runs("rh1") == [] and RH.unreadable("rh1")
    # a missing file is just no runs yet
    os.remove(path)
    assert not RH.unreadable("rh1") and RH.record(RACE, "c1", fake_result())


def test_a_failed_save_never_costs_the_route(store_dir, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(RH.atomicio, "write_json", boom)
    assert RH.record(RACE, "c1", fake_result()) is None


@pytest.fixture()
def lab(store_dir):
    from fastapi.testclient import TestClient
    from app import auth, main
    c = TestClient(main.app)
    c.headers.update({"Authorization": "Bearer " + auth.issue_token()})
    return c, main


def test_endpoints_list_get_pin_compare(lab, monkeypatch):
    c, _ = lab
    a = RH.record(RACE, "c1", fake_result(300))
    time.sleep(0.01)
    b = RH.record(RACE, "c1", fake_result(325, east=0.1))
    lst = c.get("/api/races/rh1/route-runs?course_id=c1").json()
    assert [r["run_id"] for r in lst["runs"]] == [b, a] and lst["keep"] == RH.KEEP
    assert "path" not in lst["runs"][0] and lst["runs"][0]["course_changed"] is False
    one = c.get(f"/api/races/rh1/route-runs/{a}").json()
    assert len(one["path"]) == 21
    assert c.get("/api/races/rh1/route-runs/nope").status_code == 404
    assert c.post(f"/api/races/rh1/route-runs/{a}/pin", json={"pinned": True}).json()["pinned"]
    assert RH.get("rh1", a)["pinned"] is True
    cmp = c.get(f"/api/races/rh1/route-runs/compare?a={a}&b={b}").json()
    assert cmp["eta_min"] == 25 and cmp["side"]["new"] == "right"
    assert cmp["text"].startswith("ETA 25 min later. Now goes right of the direct line to M1.")
    assert c.get(f"/api/races/rh1/route-runs/compare?a={a}&b=nope").status_code == 404
    # a run that stopped short: kept with complete False, listed so, no ETA claimed
    s = RH.record(RACE, "c1", dict(fake_result(200), complete=False))
    assert next(r for r in c.get("/api/races/rh1/route-runs").json()["runs"]
                if r["run_id"] == s)["complete"] is False
    cmp = c.get(f"/api/races/rh1/route-runs/compare?a={a}&b={s}").json()
    assert cmp["eta_min"] is None and cmp["text"].startswith("This run doesn't finish.")


def test_unreadable_file_through_the_endpoints(lab):
    c, main = lab
    a = RH.record(RACE, "c1", fake_result())
    with open(RH._path("rh1"), "w") as f:
        f.write("{not json")
    lst = c.get("/api/races/rh1/route-runs?course_id=c1").json()
    assert lst["runs"] == [] and lst["note"] == RH.UNREADABLE
    r = c.post(f"/api/races/rh1/route-runs/{a}/pin", json={"pinned": True})
    assert r.status_code == 409 and r.json()["detail"] == RH.UNREADABLE
    with open(RH._path("rh1")) as f:
        assert f.read() == "{not json"


def test_course_changed_label(lab, monkeypatch):
    c, _ = lab
    a = RH.record(RACE, "c1", fake_result())
    moved = dict(RACE, courses=[dict(COURSE, marks=[dict(COURSE["marks"][0], lat=45.6)])])
    from app import store
    monkeypatch.setattr(store, "get_race", lambda rid: moved)
    r = c.get("/api/races/rh1/route-runs?course_id=c1").json()["runs"][0]
    assert r["run_id"] == a and r["course_changed"] and r["label"] == "course changed"
    b = RH.record(moved, "c1", fake_result())
    assert RH.compare_runs("rh1", a, b)["course_changed"]


def test_find_route_saves_the_run(lab, monkeypatch):
    """The Gameplan's Find route keeps its run and says which one; the route itself unchanged."""
    c, main = lab
    from app import store
    monkeypatch.setattr(store, "get_race", lambda rid: RACE)
    got = fake_result()
    monkeypatch.setattr(main, "_run_optimize", lambda *a, **k: dict(got))
    st = c.post("/api/optimize", json={"race_id": "rh1", "course_id": "c1",
                                       "start_epoch": T0, "use_waves": False}).json()
    for _ in range(200):
        s = c.get("/api/optimize/status?job_id=" + st["job_id"]).json()
        if s["state"] != "running":
            break
        time.sleep(0.02)
    r = s["result"]
    assert r["run_id"] and r["path"] == got["path"] and r["finish_epoch"] == got["finish_epoch"]
    kept = RH.get("rh1", r["run_id"])
    assert kept["settings"]["use_waves"] is False and kept["settings"]["start_epoch"] == T0
    assert "boat_version" not in r                   # the route result itself is untouched

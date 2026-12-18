"""Router check (#418, app/valsuite.py): past races routed blind vs the times sailed.

Offline: a temp retro archive, fake routes, no weather downloads.
Run: python -m pytest -q test_valsuite.py
"""
import json
import math
import time

import pytest

from app import retrostore as rs
from app import study, valsuite


@pytest.fixture
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "RETRO_DB", str(tmp_path / "retro.db"))
    monkeypatch.setattr(valsuite, "OUT_DIR", str(tmp_path / "valsuite"))
    return tmp_path


def _fleet(race_id, boats, runs):
    """boats: [(team_id, name, elapsed_s or None)]; runs: [(team_id, total_hours, config)]"""
    with rs._conn() as c:
        c.execute("INSERT INTO races VALUES (?,?,?,?,?)", (race_id, "yb", 1.7e9, "{}", time.time()))
        for tid, name, el in boats:
            c.execute("INSERT INTO entries (race_id, team_id, boat, division) VALUES (?,?,?,?)",
                      (race_id, tid, name, "A"))
            c.execute("INSERT INTO results (race_id, team_id, division, elapsed_s, finished) "
                      "VALUES (?,?,?,?,?)", (race_id, tid, "A", el, 1 if el else 0))
    for tid, hours, cfg in runs:
        rs.save_run(race_id, tid, "gun_forecast", cfg, {}, {"total_hours": hours, "path": []})


# ---- one case, the spread ----------------------------------------------------------------------
def test_case_row_error_sign_and_size():
    c = valsuite.case_row("fleet", "r", "b", 10.0, 9.0, basis="gun forecast")
    assert c["error_min"] == -60.0 and c["error_pct"] == -10.0     # route faster than sailed
    assert valsuite.case_row("own", "r", "b", None, 9.0, basis="x")["error_pct"] is None
    assert valsuite.case_row("own", "r", "b", 0, 9.0, basis="x")["error_pct"] is None


def test_summarize_bias_and_spread():
    cases = [valsuite.case_row("fleet", "r", str(i), 10.0, h, basis="g")
             for i, h in enumerate([9.0, 9.5, 10.0, 10.5, 11.0])]
    s = valsuite.summarize(cases)
    assert s["n"] == 5
    assert s["bias_pct"] == 0.0
    assert s["spread_pct"] == pytest.approx(7.91, abs=0.01)        # stdev of -10,-5,0,5,10
    assert s["p10_pct"] == pytest.approx(-8.0) and s["p90_pct"] == pytest.approx(8.0)
    assert s["mean_abs_min"] == 36.0
    assert valsuite.summarize([])["spread_pct"] is None
    assert valsuite.summarize(cases[:1])["spread_pct"] is None      # one case: no spread


# ---- the Study's tie threshold (#414's hook) ----------------------------------------------------
def _res(own, fleet=()):
    cases = ([valsuite.case_row("own", "r", str(i), 10.0, 10.0 * (1 + p / 100), basis="g")
              for i, p in enumerate(own)]
             + [valsuite.case_row("fleet", "f", str(i), 10.0, 10.0 * (1 + p / 100), basis="g")
                for i, p in enumerate(fleet)])
    return {"summary": valsuite.summarize(cases),
            "summary_own": valsuite.summarize([c for c in cases if c["source"] == "own"])}


def test_tie_comes_from_our_recordings_only():
    # crew speed is in the fleet spread: a wide fleet doesn't drive the tie (#454)
    wide_fleet = _res(own=[-1, 0], fleet=[-15, -8, 0, 8, 15])
    m, note = valsuite.tie_for(10.0, results=wide_fleet)
    assert m == valsuite.TIE_FLOOR_MIN and "default 5 min" in note
    m, note = valsuite.tie_for(10.0, results=None)
    assert m == valsuite.TIE_FLOOR_MIN and "default 5 min" in note


def test_tie_measured_capped_and_floored():
    own = _res(own=[-1, 0, 1, 2])                                  # stdev 1.29%
    m, note = valsuite.tie_for(10.0, results=own)
    assert m == pytest.approx(7.7) and "±7.7 min" in note and "4 of our races" in note
    assert "at most" not in note
    wide = _res(own=[-10, -5, 0, 5, 10])                           # 7.9%: capped at 3%
    m, note = valsuite.tie_for(10.0, results=wide)
    assert m == pytest.approx(18.0) and "at most" in note
    m, note = valsuite.tie_for(1.0, results=own)                   # 0.8 min: the 5 min floor
    assert m == valsuite.TIE_FLOOR_MIN and "5 min" in note
    assert valsuite.tie_for(None, results=own)[0] == valsuite.TIE_FLOOR_MIN


def test_study_uses_measured_tie_or_falls_back(tmp_store):
    m, note = study.tie_threshold(10.0)
    assert m == study.TIE_MIN and "default 5 min" in note           # no results yet
    cases = [valsuite.case_row("own", "r", str(i), 10.0, h, basis="g")
             for i, h in enumerate([9.9, 10.0, 10.1, 10.2])]
    valsuite.save({"ok": True, "ran_at": time.time(), "summary": valsuite.summarize(cases),
                   "summary_own": valsuite.summarize(cases), "cases": cases})
    m, note = study.tie_threshold(10.0)
    assert m == pytest.approx(7.7) and "our races" in note
    rows = [{"id": "base", "ok": True, "finish_epoch": 1, "minutes": 600.0},
            {"id": "x", "ok": True, "finish_epoch": 2, "minutes": 600.0 + m - 0.5},
            {"id": "y", "ok": True, "finish_epoch": 3, "minutes": 600.0 + m + 0.5}]
    out = study.summarize(rows, tie_min=m, tie_note=note)
    assert out["tie_note"] == note and out["tie_min"] == m
    assert rows[1]["tie"] and not rows[2]["tie"]
    assert "Rough" in study.summarize(rows)["tie_note"]             # no note given: the old one


def test_run_keeps_our_spread_apart(tmp_store, monkeypatch):
    monkeypatch.setattr(valsuite, "refresh_fleet", lambda limit, say: [])
    monkeypatch.setattr(valsuite, "fleet_cases", lambda: (
        [valsuite.case_row("fleet", "f", "A", 10, 8, basis="g")], []))
    monkeypatch.setattr(valsuite, "own_cases", lambda say=None: (
        [valsuite.case_row("own", "r", "Us", 10, 10.1, basis="g")], []))
    out = valsuite.run()
    assert out["summary"]["n"] == 2 and out["summary_own"]["n"] == 1


def test_study_falls_back_on_a_broken_results_file(tmp_store):
    import os
    os.makedirs(valsuite.OUT_DIR, exist_ok=True)
    with open(os.path.join(valsuite.OUT_DIR, "last.json"), "w") as fh:
        fh.write("{not json")
    assert study.tie_threshold(5.0)[0] == study.TIE_MIN


# ---- sailed time on our own recordings ----------------------------------------------------------
GUN = 1.80e9
# start/finish at (45, -83), one mark 3 nm north: a 6 nm windward-return
MARKS = [(0, "Start", 45.0, -83.0), (1, "Top", 45.05, -83.0), (2, "Finish", 45.0, -83.0)]


def _track(points, t0=GUN, dt=60):
    return [{"lat": la, "lon": lo, "t": t0 + i * dt} for i, (la, lo) in enumerate(points)]


def _up_and_back(n=30):
    up = [(45.0 + 0.05 * k / n, -83.0) for k in range(n + 1)]
    return up + list(reversed(up))[1:]


def test_sailed_hours_finishes_only_after_most_of_the_course():
    fixes = _track([(45.0, -83.0)] * 3 + _up_and_back(30) + [(45.0, -83.0)] * 5)
    h, why = valsuite.sailed_hours(fixes, GUN, MARKS)
    assert why is None
    # 3 fixes at the line, then 60 steps out and back: the finish is the first fix within 0.5 nm
    # of the line on the way back, not one of the first fixes at the gun
    assert 50 / 60 < h < 63 / 60


def test_sailed_hours_refuses_what_it_cant_trust():
    assert valsuite.sailed_hours(_track(_up_and_back()[:31]), GUN, MARKS) == (None, "Never reached the finish.")
    late = _track(_up_and_back(), t0=GUN + 3600)
    assert valsuite.sailed_hours(late, GUN, MARKS)[1] == "Recording starts after the gun."
    early = _track(_up_and_back(), t0=GUN - 7200, dt=60)               # ended before the gun
    assert valsuite.sailed_hours(early[:60], GUN, MARKS)[1] == "Recording ended before the gun."
    rel = [dict(f, t=i * 60.0) for i, f in enumerate(_track(_up_and_back()))]
    assert valsuite.sailed_hours(rel, GUN, MARKS)[1] == "No clock on the track."
    assert valsuite.sailed_hours(_track(_up_and_back()), None, MARKS)[1] == "No gun or course."


def test_recording_must_be_running_at_the_gun():
    # Codex round 4 on #454: a recording that started 10 min late passed the start check (the
    # old slack was 30 min). A fix at or before the gun is needed, with 2 min for a gap.
    pre = [(45.0, -83.0)] * 3 + _up_and_back(30) + [(45.0, -83.0)] * 5
    assert valsuite.sailed_hours(_track(pre, t0=GUN + 600), GUN, MARKS) == (
        None, "Recording starts after the gun.")
    assert valsuite.sailed_hours(_track(pre, t0=GUN + 90), GUN, MARKS)[1] is None
    assert valsuite.sailed_hours(_track(pre, t0=GUN - 300), GUN, MARKS)[1] is None


def test_sailed_hours_needs_the_marks_in_order():
    # Codex round 2 on #454: on a start/finish loop, a boat that sails 3 nm off to the side and
    # back has covered the course length and is back at the finish, but never went to the mark
    east = [(45.0, -83.0 + 0.0707 * k / 30) for k in range(31)]     # ~3 nm east
    fixes = _track([(45.0, -83.0)] * 3 + east + list(reversed(east))[1:] + [(45.0, -83.0)] * 5)
    assert valsuite.sailed_hours(fixes, GUN, MARKS) == (None, "Didn't pass Top.")
    # two marks visited in the wrong order: not proven either
    marks = [(0, "Start", 45.0, -83.0), (1, "A", 45.05, -83.0), (2, "B", 45.05, -82.93),
             (3, "Finish", 45.0, -83.0)]
    to_b = [(45.05 * k / 30 + 45.0 * (1 - k / 30), -83.0 + 0.07 * k / 30) for k in range(31)]
    b_to_a = [(45.05, -82.93 - 0.07 * k / 30) for k in range(31)]
    a_home = [(45.05 - 0.05 * k / 30, -83.0) for k in range(31)]
    wrong = _track([(45.0, -83.0)] * 2 + to_b + b_to_a[1:] + a_home[1:])
    h, why = valsuite.sailed_hours(wrong, GUN, marks)
    assert h is None and why == "Didn't pass B."
    # the right order finishes
    a_to_b = list(reversed(b_to_a))
    b_home = list(reversed(to_b))
    right = _track([(45.0, -83.0)] * 2 + list(reversed(a_home)) + a_to_b[1:] + b_home[1:])
    assert valsuite.sailed_hours(right, GUN, marks)[1] is None


def test_start_proof_needs_fixes_close_to_the_gun_on_both_sides():
    # #457: one fix before the gun and the next one hours later passed the start check
    pre = [(45.0, -83.0)] * 3 + _up_and_back(30) + [(45.0, -83.0)] * 5
    fixes = _track(pre, t0=GUN + 3 * 3600)
    lone = [{"lat": 45.0, "lon": -83.0, "t": GUN - 30}] + fixes
    assert valsuite.sailed_hours(lone, GUN, MARKS) == (None, "Recording has a gap at the gun.")
    # a fix long before and the next one just after the gun: a gap on the before side
    early = [{"lat": 45.0, "lon": -83.0, "t": GUN - 3600}] + _track(pre, t0=GUN + 60)
    assert valsuite.sailed_hours(early, GUN, MARKS)[1] == "Recording has a gap at the gun."
    # fixes within the gap either side: fine
    ok = [{"lat": 45.0, "lon": -83.0, "t": GUN - 100}] + _track(pre, t0=GUN + 100)
    assert valsuite.sailed_hours(ok, GUN, MARKS)[1] is None


# an island ~0.4 nm east of the first leg, to be left to starboard (on the right going north)
ISLE = [(1, "Rock", 45.025, -82.99, "starboard")]


def _via(lon):
    """Up to the mark and back, bowing out to `lon` at half-way up."""
    up = [(45.0 + 0.05 * k / 30, -83.0 + (lon + 83.0) * math.sin(math.pi * k / 30))
          for k in range(31)]
    back = [(45.05 - 0.05 * k / 30, -83.0) for k in range(1, 31)]
    return _track([(45.0, -83.0)] * 3 + up + back + [(45.0, -83.0)] * 5)


def test_island_rounding_is_checked_from_the_course():
    # #457: course_to_marks leaves islands out, so a track on the wrong side of one passed
    right = _via(-83.0)                      # straight up: Rock (east) on the right hand
    wrong = _via(-82.98)                     # out east round it: Rock on the left
    assert valsuite.sailed_hours(right, GUN, MARKS, ISLE)[1] is None
    assert valsuite.sailed_hours(wrong, GUN, MARKS)[1] is None          # unchecked: passes
    assert valsuite.sailed_hours(wrong, GUN, MARKS, ISLE) == (None, "Didn't leave Rock to starboard.")
    port = [(1, "Rock", 45.025, -82.99, "port")]
    assert valsuite.sailed_hours(wrong, GUN, MARKS, port)[1] is None


def test_course_islands_sit_on_their_leg():
    d = {"courses": [{"id": "c1", "start": {"lat": 45.0, "lon": -83.0},
                      "marks": [{"name": "Rock", "type": "island", "lat": 45.02, "lon": -82.99,
                                 "rounding": "starboard"},
                                {"name": "Top", "type": "buoy", "lat": 45.05, "lon": -83.0},
                                {"name": "Shoal", "type": "island", "lat": 45.03, "lon": -83.02,
                                 "rounding": "none"},
                                {"name": "Reef", "type": "island", "lat": 45.01, "lon": -83.01,
                                 "rounding": "port"}],
                      "finish": {"points": [{"lat": 45.0, "lon": -83.0}]}}]}
    assert valsuite.course_islands(d, "c1") == ([(1, "Rock", 45.02, -82.99, "starboard"),
                                                 (2, "Reef", 45.01, -83.01, "port")], [])


def test_island_legs_count_marks_as_course_to_marks_does():
    # Codex on #464: a gate with no second end is still a mark in course_to_marks, so the
    # island after it is on the next leg (the old count skipped the gate)
    d = {"courses": [{"id": "c1", "start": {"lat": 45.0, "lon": -83.0},
                      "marks": [{"name": "G", "type": "gate", "lat": 45.02, "lon": -83.0},
                                {"name": "Rock", "type": "island", "lat": 45.03, "lon": -82.99,
                                 "rounding": "port"},
                                {"name": "Top", "type": "buoy", "lat": 45.05, "lon": -83.0}]}]}
    from shared import race_def
    names = [m[1] for m in race_def.course_to_marks(d, "c1")[0]]
    assert names[:3] == ["Start", "G", "Top"]
    assert valsuite.course_islands(d, "c1")[0] == [(2, "Rock", 45.03, -82.99, "port")]


def test_island_missing_a_coordinate_is_unplaced():
    # Codex on #464: an island with a lat but no lon was skipped without a word
    d = {"courses": [{"id": "c1", "start": {"lat": 45.0, "lon": -83.0},
                      "marks": [{"name": "Rock", "type": "island", "lat": 45.03,
                                 "rounding": "port"},
                                {"name": "Top", "type": "buoy", "lat": 45.05, "lon": -83.0}]}]}
    assert valsuite.course_islands(d, "c1") == ([], ["Rock"])


def test_island_side_is_the_passage_not_one_heading():
    # Codex on #464: passing EAST of Rock going north leaves it to port. A tack abeam the
    # island (the fix after the closest one is back south) pointed the old one-fix heading
    # south, so it read "starboard" and passed.
    pts = [(45.0, -83.0)] * 3
    for k in range(31):
        pts.append((45.0 + 0.05 * k / 30, -83.0 + 0.02 * math.sin(math.pi * k / 30)))
        if k == 15:
            pts.append((45.0225, -82.98))                  # tacked back south for a moment
    pts += [(45.05 - 0.05 * k / 30, -83.0) for k in range(1, 31)] + [(45.0, -83.0)] * 5
    assert valsuite.sailed_hours(_track(pts), GUN, MARKS, ISLE) == (
        None, "Didn't leave Rock to starboard.")
    # a track that never swings round the island: no side can be told
    far = [(1, "Rock", 45.10, -82.80, "starboard")]
    assert valsuite.sailed_hours(_via(-83.0), GUN, MARKS, far) == (
        None, "Can't tell which side of Rock it passed.")


def test_one_recording_per_race(tmp_store, monkeypatch):
    # Codex round 2 on #454: three recordings of one race met the 3-race minimum on their own
    from app import store, track, routerun, racestart
    from app.wind import archive
    from shared import race_def
    full = _track([(45.0, -83.0)] * 3 + _up_and_back(30) + [(45.0, -83.0)] * 5)
    sparse = full[::3] + [full[-1]]
    recs = {"lib": {10: full[::2], 20: full, 30: sparse}, "lib2": {40: full}}
    monkeypatch.setattr(store, "list_races", lambda: [{"race_id": r} for r in recs])
    monkeypatch.setattr(store, "get_race", lambda rid: {"race_id": rid, "name": rid,
                                                         "courses": [{"id": "c1"}]})
    monkeypatch.setattr(racestart, "race_start", lambda dd: {"epoch": GUN})
    monkeypatch.setattr(track, "list_tracks", lambda rid: [{"recording": k} for k in recs[rid]])
    monkeypatch.setattr(track, "load_track", lambda rid, rec: {"fixes": recs[rid][rec], "boat": "Us",
                                                               "source": "boatlog",
                                                               "window": {"start_ts": rec}})
    _our_sessions(monkeypatch, [10, 20, 30, 40])
    monkeypatch.setattr(race_def, "course_to_marks", lambda dd, cid=None: (MARKS, [], "c1"))
    monkeypatch.setattr(archive, "gun_sources", lambda gun, context=None: [])
    routed = []
    monkeypatch.setattr(routerun, "run_course", lambda d, *a, **k: routed.append(d["race_id"]) or {
        "available": True, "total_hours": 0.9,
        "path": [{"lat": 45.0, "lon": -83.0}, {"lat": 45.0, "lon": -83.0}]})
    cases, skipped = valsuite.own_cases(boat={"name": "Us", "boat_id": "us"})
    assert sorted(c["race"] for c in cases) == ["lib", "lib2"]       # one per race
    assert sorted(routed) == ["lib", "lib2"]                          # the others aren't routed
    assert [k["note"] for k in skipped] == ["Another recording of this race was used."] * 2
    lib = next(c for c in cases if c["race"] == "lib")
    assert lib["recording"] == 20                                     # the most complete one


def _our_sessions(monkeypatch, starts, boat_id="us"):
    """The boat log's sessions for these recording starts, sailed on `boat_id`."""
    from app import labstate
    monkeypatch.setattr(labstate, "get", lambda key, default=None: default)
    monkeypatch.setattr(valsuite, "_sessions", lambda: [
        {"kit": "kit1", "start_ts": st - 30, "window": {"start_ts": st}, "boat_id": boat_id}
        for st in starts])


def _own_setup(monkeypatch, tracks, marks=MARKS, skipped_marks=()):
    """One library race with these stored tracks {recording: track}; every route finishes."""
    from app import store, track, routerun, racestart
    from app.wind import archive
    from shared import race_def
    monkeypatch.setattr(store, "list_races", lambda: [{"race_id": "lib"}])
    monkeypatch.setattr(store, "get_race", lambda rid: {"race_id": rid, "name": "lib",
                                                         "courses": [{"id": "c1"}]})
    monkeypatch.setattr(racestart, "race_start", lambda dd: {"epoch": GUN})
    monkeypatch.setattr(track, "list_tracks", lambda rid: [{"recording": k} for k in tracks])
    monkeypatch.setattr(track, "load_track", lambda rid, rec: tracks[rec])
    monkeypatch.setattr(race_def, "course_to_marks",
                        lambda dd, cid=None: (marks, list(skipped_marks), "c1"))
    monkeypatch.setattr(archive, "gun_sources", lambda gun, context=None: [])
    monkeypatch.setattr(routerun, "run_course", lambda *a, **k: {
        "available": True, "total_hours": 0.9,
        "path": [{"lat": 45.0, "lon": -83.0}, {"lat": 45.0, "lon": -83.0}]})


US = {"name": "Us", "boat_id": "us"}
FULL = _track([(45.0, -83.0)] * 3 + _up_and_back(30) + [(45.0, -83.0)] * 5)


def test_race_with_an_unplaced_mark_is_left_out(tmp_store, monkeypatch):
    # Codex round 3 on #454: an ungeocoded mark is dropped from the course, so a track could
    # "pass every mark" without going near it
    _own_setup(monkeypatch, {10: {"fixes": FULL, "source": "boatlog", "window": {"start_ts": 10}}},
               skipped_marks=["Wing"])
    _our_sessions(monkeypatch, [10])
    cases, skipped = valsuite.own_cases(boat=US)
    assert not cases
    assert skipped == [{"source": "own", "race": "lib", "boat": None, "note": "Mark Wing has no position."}]


def test_only_our_own_boat_counts(tmp_store, monkeypatch):
    # Codex round 3 on #454: a tracker track of another boat (longer, so it would win the pick)
    # or another boat's session must not stand in for ours
    longer = _track([(45.0, -83.0)] * 3 + _up_and_back(60) + [(45.0, -83.0)] * 5, dt=30)
    tracks = {
        10: {"fixes": FULL, "source": "boatlog", "window": {"start_ts": 10}},        # ours
        20: {"fixes": longer, "source": "yb", "boat": "Rival"},                       # their YB track
        30: {"fixes": longer, "source": "boatlog", "window": {"start_ts": 30}},       # their session
        40: {"fixes": longer, "source": "gpx"},                                       # nobody's
        50: {"fixes": longer, "source": "boatlog", "window": {"start_ts": 50}},       # no session
    }
    _own_setup(monkeypatch, tracks)
    from app import labstate
    monkeypatch.setattr(labstate, "get", lambda key, default=None: default)
    monkeypatch.setattr(valsuite, "_sessions", lambda: [
        {"kit": "k", "start_ts": 9, "window": {"start_ts": 10}, "boat_id": "us"},
        {"kit": "k", "start_ts": 29, "window": {"start_ts": 30}, "boat_id": "rival"}])
    cases, skipped = valsuite.own_cases(boat=US)
    assert [c["recording"] for c in cases] == [10]
    notes = sorted(k["note"] for k in skipped)
    assert notes == sorted(["Another boat's track (Rival).", "Another boat's session.",
                            "Can't tell whose boat this GPX is.",
                            "No boat log session for this recording."])
    # our own boat's YB track counts
    tracks[20]["boat"] = "US"
    cases, _s = valsuite.own_cases(boat=US)
    assert [c["recording"] for c in cases] == [20]                     # the longer one wins now


# ---- fleet cases --------------------------------------------------------------------------------
def test_fleet_cases_newest_route_vs_elapsed(tmp_store):
    cfg = {"def_race_id": "lib-race", "course_id": "c1"}
    _fleet("yb1", [(1, "Alpha", 36000), (2, "Bravo", 40000), (3, "Charlie", None)],
           [(1, 9.0, cfg), (1, 9.5, cfg), (2, 12.0, cfg), (3, 8.0, cfg)])
    cases, skipped = valsuite.fleet_cases()
    by = {c["boat"]: c for c in cases}
    assert set(by) == {"Alpha", "Bravo"}
    assert by["Alpha"]["routed_h"] == 9.5                          # the newest run counts
    assert by["Alpha"]["sailed_h"] == 10.0 and by["Alpha"]["error_min"] == -30.0
    assert by["Bravo"]["error_pct"] == pytest.approx(8.0)
    assert skipped == [{"source": "fleet", "race": "yb1", "boat": "Charlie", "note": "No finish time."}]


def _eligible(race_id, team_ids):
    """Give these teams a track and a matched polar (what the retro batch needs to route them)."""
    with rs._conn() as c:
        for tid in team_ids:
            c.execute("INSERT INTO tracks (race_id, team_id, n_fixes, fixes_json) VALUES (?,?,?,?)",
                      (race_id, tid, 2, "[]"))
            c.execute("INSERT INTO polars (race_id, team_id, polar_json) VALUES (?,?,?)",
                      (race_id, tid, "[]"))


def test_fleet_cases_only_compare_routes_on_one_course(tmp_store):
    # Codex round 4 on #454: Retro scored some boats on one course and others on another; the
    # newest route per boat mixed both into the spread. Only the race's newest course counts.
    old = {"def_race_id": "lib-race", "course_id": "short"}
    new = {"def_race_id": "lib-race", "course_id": "long"}
    _fleet("yb1", [(1, "Alpha", 36000), (2, "Bravo", 40000), (3, "Charlie", 38000)],
           [(1, 4.0, old), (2, 11.0, new), (3, 10.0, new)])
    cases, skipped = valsuite.fleet_cases()
    assert sorted(c["boat"] for c in cases) == ["Bravo", "Charlie"]
    assert all(c["course"] == "long" for c in cases)
    assert skipped == [{"source": "fleet", "race": "yb1", "boat": "Alpha",
                        "note": "Routed on another course."}]


def test_refresh_reroutes_finished_boats_on_the_last_course(tmp_store, monkeypatch):
    from app import retro
    calls = []
    monkeypatch.setattr(retro, "run_fleet_held", lambda *a, **k: calls.append((a, k)) or {"ran": 2})
    cfg = {"def_race_id": "lib-race", "course_id": "c1"}
    _fleet("yb1", [(1, "Alpha", 36000), (2, "Bravo", 40000), (3, "Charlie", None), (4, "Delta", 30000)],
           [(1, 9.0, cfg)])
    _eligible("yb1", [1, 2, 3, 4])
    _fleet("yb2", [(1, "Echo", 36000)], [])                        # never scored: no course to use
    notes = valsuite.refresh_fleet(limit=2)
    assert len(calls) == 1
    a, k = calls[0]
    assert a == ("yb1", "lib-race", "c1")
    assert k["teams"] == ["Alpha", "Bravo"]                        # finished only, up to the limit
    assert notes == [{"race": "yb1", "ran": 2, "failed": [], "note": None}]
    assert valsuite.refresh_fleet(limit=0) == []


def test_refresh_caps_after_the_retro_checks(tmp_store, monkeypatch):
    # Codex on #454: the first boats finished but have no track or no polar; capping before
    # that check re-routed nobody while later boats qualified, and stale routes set the spread
    from app import retro
    calls = []
    monkeypatch.setattr(retro, "run_fleet_held", lambda *a, **k: calls.append(k["teams"]) or {
        "ran": 1, "failed": [{"boat": "Golf", "note": "route incomplete"}]})
    cfg = {"def_race_id": "lib-race", "course_id": "c1"}
    _fleet("yb1", [(i, n, 36000) for i, n in enumerate(
        ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf"], start=1)], [(7, 9.0, cfg)])
    with rs._conn() as c:                                           # 1-3: no polar, 4-6: no track
        for tid in (1, 2, 3):
            c.execute("INSERT INTO tracks (race_id, team_id, n_fixes, fixes_json) VALUES ('yb1',?,2,'[]')", (tid,))
        for tid in (4, 5, 6):
            c.execute("INSERT INTO polars (race_id, team_id, polar_json) VALUES ('yb1',?,'[]')", (tid,))
    _eligible("yb1", [7])
    notes = valsuite.refresh_fleet(limit=6)
    assert calls == [["Golf"]]
    # what didn't route is in the results, not lost
    assert notes[0]["failed"] == [{"boat": "Golf", "note": "route incomplete"}]


def test_refresh_failure_is_reported(tmp_store, monkeypatch):
    from app import retro
    monkeypatch.setattr(retro, "run_fleet_held", lambda *a, **k: {"ok": False, "note": "gun wind field failed"})
    cfg = {"def_race_id": "lib-race", "course_id": "c1"}
    _fleet("yb1", [(1, "Alpha", 36000)], [(1, 9.0, cfg)])
    _eligible("yb1", [1])
    assert valsuite.refresh_fleet(limit=6) == [
        {"race": "yb1", "ran": 0, "failed": [], "note": "gun wind field failed"}]


# ---- our own recordings (blind) -----------------------------------------------------------------
def test_own_cases_route_blind_on_the_gun_forecast(tmp_store, monkeypatch):
    from app import store, track, routerun, racestart
    from app.wind import archive
    d = {"race_id": "lib", "name": "Test race", "courses": [{"id": "c1"}]}
    fixes = _track([(45.0, -83.0)] * 3 + _up_and_back(30) + [(45.0, -83.0)] * 5)
    monkeypatch.setattr(store, "list_races", lambda: [{"race_id": "lib"}])
    monkeypatch.setattr(store, "get_race", lambda rid: d)
    monkeypatch.setattr(racestart, "race_start", lambda dd: {"epoch": GUN})
    monkeypatch.setattr(track, "list_tracks", lambda rid: [{"recording": GUN - 600}, {"recording": 1}])
    monkeypatch.setattr(track, "load_track", lambda rid, rec: (
        {"fixes": fixes, "boat": "Us", "source": "boatlog", "window": {"start_ts": rec}} if rec != 1 else
        {"fixes": _track(_up_and_back()[:20]), "boat": "Us", "source": "yb"}))
    from shared import race_def
    monkeypatch.setattr(race_def, "course_to_marks", lambda dd, cid=None: (MARKS, [], "c1"))
    monkeypatch.setattr(archive, "gun_sources", lambda gun, context=None: ["archived-gfs"])
    seen = {}

    def fake_run(definition, course_id, start, models, **kw):
        seen.update(definition=definition, course_id=course_id, start=start, models=models, **kw)
        return {"available": True, "total_hours": 0.9,
                "path": [{"lat": 45.0, "lon": -83.0}, {"lat": 45.0, "lon": -83.0}]}
    monkeypatch.setattr(routerun, "run_course", fake_run)
    _our_sessions(monkeypatch, [GUN - 600])
    us_chart = {"version": 4, "sails": [{"name": "J1", "polygon": [[0, 0], [0, 40], [180, 40], [180, 0]]}]}
    cases, skipped = valsuite.own_cases(boat={"name": "Us", "boat_id": "us", "sail_chart": us_chart})
    assert len(cases) == 1 and cases[0]["routed_h"] == 0.9 and cases[0]["source"] == "own"
    assert skipped and skipped[0]["note"] == "Didn't pass Top."       # stopped short of the mark
    # blind: routed from the gun on the gun-time forecast, nothing from the track goes in
    assert seen["start"] == GUN and seen["models"] == ["archived-gfs"]
    assert not any(isinstance(v, list) and v and isinstance(v[0], dict) and "t" in v[0]
                   for v in seen.values())
    assert seen["boat"]["boat_id"] == "us" and seen["t_end"] > GUN
    assert seen["sail_chart"] == us_chart            # #501: the boat's current chart, no lock

    # a route that stops short isn't compared
    monkeypatch.setattr(routerun, "run_course", lambda *a, **k: {
        "available": True, "total_hours": 0.5, "path": [{"lat": 45.0, "lon": -83.0}],
        "incomplete": {"short_nm": 2, "to": "Top", "reason": "stalled"}})
    cases, skipped = valsuite.own_cases(boat={"name": "Us", "boat_id": "us"})
    assert not cases and any(s["note"].startswith("Route failed") for s in skipped)


# ---- run, store, one at a time ------------------------------------------------------------------
def test_run_saves_last_and_history(tmp_store, monkeypatch):
    monkeypatch.setattr(valsuite, "refresh_fleet", lambda limit, say: [{"race": "yb1", "ran": 1}])
    monkeypatch.setattr(valsuite, "fleet_cases", lambda: (
        [valsuite.case_row("fleet", "yb1", "A", 10, 9, basis="g")], []))
    monkeypatch.setattr(valsuite, "own_cases", lambda say=None: (
        [valsuite.case_row("own", "lib", "Us", 5, 5.5, basis="g")], [{"note": "x"}]))
    out = valsuite.run()
    assert out["ok"] and out["summary"]["n"] == 2 and out["refreshed"] == [{"race": "yb1", "ran": 1}]
    assert valsuite.load()["summary"]["n"] == 2
    valsuite.run(refresh=False, own=False)
    h = valsuite.history()
    assert len(h) == 2 and h[-1]["n"] == 1
    assert json.dumps(valsuite.load())                              # plain JSON on disk


def test_one_run_at_a_time(tmp_store):
    with rs.batch_lock() as ok:
        assert ok
        assert valsuite.running()
        assert valsuite.run() == {"ok": False, "note": valsuite.BUSY}
    assert not valsuite.running()


def test_retro_batch_and_router_check_share_one_lock(tmp_store, monkeypatch):
    # Codex on #454: the check refused only a Retro job already running; one could start right
    # after, and the nightly CLI skipped the check. Both now take the same file lock.
    from app import retro, store
    monkeypatch.setattr(store, "get_race", lambda rid: {"race_id": rid})
    with rs.batch_lock() as ok:                                     # the router check holds it
        assert ok
        r = retro.run_fleet("yb1", "lib-race")
        assert r["ok"] is False and r["note"] == retro.BATCH_BUSY
        assert retro.start_fleet_job("yb1", "lib-race", None, None, None, "auto")["note"] == retro.BATCH_BUSY
    seen = []
    monkeypatch.setattr(valsuite, "fleet_cases", lambda: ([], []))
    monkeypatch.setattr(valsuite, "own_cases", lambda say=None: ([], []))

    def refresh(limit, say):
        seen.append(retro.run_fleet("yb1", "lib-race")["note"])     # a Retro batch mid-check
        return []
    monkeypatch.setattr(valsuite, "refresh_fleet", refresh)
    assert valsuite.run()["ok"]
    assert seen == [retro.BATCH_BUSY]
    assert not rs.batch_busy()


def test_cli_show_without_results(tmp_store, capsys):
    assert valsuite.main(["show"]) == 0
    assert valsuite.NO_RESULTS in capsys.readouterr().out


def test_own_cases_leave_out_a_track_that_skips_an_island(tmp_store, monkeypatch):
    # #457: the island comes from the race's course definition, not from course_to_marks
    from app import store
    from shared import race_def
    real = race_def.course_to_marks
    _own_setup(monkeypatch, {10: {"fixes": _via(-82.98), "source": "boatlog",
                                  "window": {"start_ts": 10}}})
    monkeypatch.setattr(race_def, "course_to_marks", real)
    _our_sessions(monkeypatch, [10])
    course = {"id": "c1", "start": {"lat": 45.0, "lon": -83.0},
              "marks": [{"name": "Rock", "type": "island", "lat": 45.025, "lon": -82.99,
                         "rounding": "starboard"},
                        {"name": "Top", "type": "buoy", "lat": 45.05, "lon": -83.0}],
              "finish": {"points": [{"lat": 45.0, "lon": -83.0}]}}
    monkeypatch.setattr(store, "get_race", lambda rid: {"race_id": rid, "name": "lib",
                                                         "courses": [course]})
    cases, skipped = valsuite.own_cases(boat=US)
    assert not cases
    assert skipped[0]["note"] == "Didn't leave Rock to starboard."
    # an island missing a coordinate: the race is left out, said plainly
    del course["marks"][0]["lon"]
    cases, skipped = valsuite.own_cases(boat=US)
    assert not cases
    assert skipped == [{"source": "own", "race": "lib", "boat": None,
                        "note": "Island Rock has no position."}]

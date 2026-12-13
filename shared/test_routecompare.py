"""shared/routecompare.py (#478): two runs of the same route, compared. Routes drawn by hand."""
import pytest

from shared import routecompare as RC

T0 = 1_800_000_000


def line(*pts, n=20):
    """A path through `pts` [(lat, lon)], each stretch cut into `n` steps."""
    path = [[pts[0][0], pts[0][1], T0]]
    for (a, b) in zip(pts, pts[1:]):
        for i in range(1, n + 1):
            f = i / n
            path.append([a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1]), T0 + len(path) * 60])
    return path


def run(legs, finish_min=300, complete=True, course_hash="c1"):
    """legs: [(mark name, [(lat, lon) waypoints ending at the mark])], from START."""
    ends, names = [], [name for name, _ in legs]
    path = [[START[0], START[1], T0]]
    for name, wps in legs:
        prev = (path[-1][0], path[-1][1])
        for wp in wps:
            seg = line(prev, wp)[1:]
            path += seg
            prev = wp
        ends.append(len(path) - 1)
    return {"path": path, "leg_end_idx": ends, "legs": [{"to": n} for n in names],
            "finish_epoch": T0 + finish_min * 60, "complete": complete, "course_hash": course_hash}


START, M1, M2 = (45.0, 0.0), (45.5, 0.0), (45.5, 0.5)
OLD = run([("M1", [M1]), ("M2", [M2])])


def test_same_route_is_the_same_line():
    c = RC.compare(OLD, OLD)
    assert c["same"] and c["eta_min"] == 0
    assert c["split"] is None and c["side"] is None and c["widest"] is None
    assert c["text"] == "Same ETA. Same line."


def test_right_on_the_first_leg_and_later():
    new = run([("M1", [(45.25, 0.1), M1]), ("M2", [M2])], finish_min=325)
    c = RC.compare(OLD, new)
    assert c["eta_min"] == 25
    assert c["side"] == {"leg": 0, "to": "M1", "old": "middle", "new": "right"}
    assert c["split"]["leg"] == 0 and c["split"]["at"] == "the start"
    # 0.1 deg of longitude at 45 N is about 4.2 nm
    assert c["widest"]["nm"] == pytest.approx(4.24, abs=0.15)
    assert c["text"] == ("ETA 25 min later. Now goes right of the direct line to M1. "
                         "Splits at the start. Up to 4.2 nm apart.")
    assert not c["same"]


def test_split_at_a_mark_and_left_side_back():
    new = run([("M1", [M1]), ("M2", [(45.4, 0.25), M2])], finish_min=290)
    c = RC.compare(OLD, new)
    assert c["split"]["at"] == "M1" and c["split"]["to"] == "M2"
    assert c["side"]["to"] == "M2" and c["side"]["new"] == "right"      # heading east, south = right
    assert c["text"].startswith("ETA 10 min earlier. Now goes right of the direct line to M2. "
                                "Splits at M1.")
    # and the other way round: the old one went right, the new one is back on the line
    back = RC.compare(new, OLD)
    assert back["side"] is None and back["split"]["at"] == "M1"


def test_split_mid_leg():
    new = run([("M1", [(45.3, 0.0), (45.4, 0.08), M1]), ("M2", [M2])])
    c = RC.compare(OLD, new)
    assert c["split"]["at"] is None and c["split"]["to"] == "M1"
    assert "Splits on the leg to M1." in c["text"]


def test_old_detour_the_new_route_cuts():
    """The new line lies on the old one all the way (it cuts a detour the old route sailed):
    measured new -> old they never part, but the old one leaves at M1."""
    old = run([("M1", [M1]), ("M2", [(45.8, 0.0), M1, M2])], finish_min=340)
    c = RC.compare(old, OLD)
    assert c["split"] is not None and c["split"]["at"] == "M1" and c["split"]["to"] == "M2"
    assert c["widest"]["nm"] == pytest.approx(18.0, abs=0.5)
    assert c["text"] == "ETA 40 min earlier. Splits at M1. Up to 17.9 nm apart."
    assert not c["same"]


def test_stopped_short_split_is_on_the_leg_it_was_sailing():
    """Reached M1, then stopped on the leg to M2 after heading off south: the split is at M1 on
    the leg to M2 (the vertices past M1 belong to the leg it was on, not the M1 leg)."""
    full = run([("M1", [M1]), ("M2", [(45.3, 0.25)])], complete=False)
    short = dict(full, leg_end_idx=full["leg_end_idx"][:1])        # only M1 reached
    c = RC.compare(OLD, short)
    assert c["split"]["at"] == "M1" and c["split"]["to"] == "M2" and c["split"]["leg"] == 1
    assert "Splits at M1." in c["text"] and c["text"].startswith("This run doesn't finish.")
    assert RC._leg_of(25, [20]) == 1 and RC._leg_of(20, [20]) == 0


def test_course_changed_and_no_finish():
    new = run([("M1", [M1]), ("M2", [M2])], complete=False, course_hash="c2")
    c = RC.compare(OLD, new)
    assert c["course_changed"] and c["eta_min"] is None
    assert c["text"] == "Course changed. This run doesn't finish."
    assert RC.compare(new, OLD)["text"] == "Course changed. Earlier run didn't finish."


def test_a_route_that_stops_short_has_no_eta_change():
    """An incomplete route's finish_epoch is where it stopped, not an ETA: no "ETA x later"."""
    short = run([("M1", [M1]), ("M2", [M2])], finish_min=200, complete=False)
    c = RC.compare(OLD, short)
    assert c["eta_min"] is None and c["finishes"] == {"old": True, "new": False}
    assert c["text"] == "This run doesn't finish. Same line."
    assert RC.compare(short, OLD)["text"] == "Earlier run didn't finish. Same line."
    assert RC.compare(short, short)["text"] == ("Earlier run didn't finish. This run doesn't "
                                                "finish. Same line.")
    assert not RC.compare(OLD, short)["same"]


def test_hours_in_the_eta():
    new = run([("M1", [M1]), ("M2", [M2])], finish_min=300 + 70)
    assert RC.compare(OLD, new)["text"] == "ETA 1 h 10 min later. Same line."


def test_dict_points_and_across_180():
    def shift(r):
        out = dict(r)
        out["path"] = [{"lat": p[0], "lon": ((p[1] + 179.8 + 180) % 360) - 180, "t": p[2]}
                       for p in r["path"]]
        return out
    c = RC.compare(shift(OLD), shift(OLD))
    assert c["same"]
    new = shift(run([("M1", [(45.25, 0.1), M1]), ("M2", [M2])]))
    c = RC.compare(shift(OLD), new)
    assert c["widest"]["nm"] == pytest.approx(4.24, abs=0.15)
    assert -180 <= c["widest"]["lon"] <= 180


def test_empty_runs_do_not_raise():
    c = RC.compare({}, {})
    assert c["split"] is None and c["eta_min"] is None

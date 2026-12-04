"""#444: a course wider than half the globe (-170, 0, 170) has no box that holds it: neither the
plain span nor the short way across 180°. Rather than build a wrong box, the Lab refuses it with
one plain line, at the choke points: `optimizer.course_bbox` raises `CourseTooWide`, the router,
the route run and the Study answer {available: False, note}, and a background job records the
plain line (no exception class name). Every narrower course, across 180° or not, is unchanged.
No network.
"""
import pytest

from app import optimizer as O
from app import jobs, routerun, study
import optval_fixtures as F

LAT = 10.0
T0 = 1_800_000_000.0
WIDE = F.course([(LAT, 0.0), (LAT, 170.0)], start=(LAT, -170.0))


def test_the_line():
    assert O.TOO_WIDE == "Course is wider than half the globe. Not supported."


@pytest.mark.parametrize("lons", [(-170.0, 0.0, 170.0), (-90.0, 0.0, 95.0), (-120.0, 10.0, 130.0)])
def test_bbox_refuses_a_course_wider_than_half_the_globe(lons):
    d = F.course([(LAT, lo) for lo in lons[1:]], start=(LAT, lons[0]))
    with pytest.raises(O.CourseTooWide) as e:
        O.course_bbox(d, "c")
    assert str(e.value) == O.TOO_WIDE
    assert isinstance(e.value, ValueError)


@pytest.mark.parametrize("lons", [(-83.0, -82.0), (-90.0, 89.9), (179.0, -179.0), (100.0, -100.0),
                                  (-100.0, 0.0, 79.0)])
def test_narrower_courses_still_get_their_box(lons):
    d = F.course([(LAT, lo) for lo in lons[1:]], start=(LAT, lons[0]))
    n, s, w, e = O.course_bbox(d, "c")
    assert e - w <= 181.0 + 1e-6


def test_router_refuses_plainly():
    r = O.optimize_course(WIDE, "c", T0, wf=None)
    assert r["available"] is False and r["note"] == O.TOO_WIDE


def test_router_refuses_the_rest_of_a_wide_course_too():
    """From a later mark the remaining marks may fit one box, but the obstacle fields are sized from
    the whole course (course_bbox), so the answer must not depend on whether they were given
    (Codex on #445)."""
    r = O.optimize_course(WIDE, "c", T0, wf=None, from_mark=1)
    assert r["available"] is False and r["note"] == O.TOO_WIDE


def test_route_run_refuses_before_any_download(monkeypatch):
    monkeypatch.setattr(routerun, "boat_inputs",
                        lambda *_a, **_k: {"boat_polar": [(10, 90, 6)], "helm_factor": 1.0})

    def no_weather(*_a, **_k):
        raise AssertionError("no weather fetch for a refused course")
    monkeypatch.setattr("app.wind.build_windfield", no_weather)
    r = routerun.run_course(WIDE, "c", T0, ["gfs"])
    assert r["available"] is False and r["note"] == O.TOO_WIDE


def test_study_refuses_plainly(monkeypatch):
    monkeypatch.setattr(routerun, "boat_inputs",
                        lambda *_a, **_k: {"boat_polar": [(10, 90, 6)], "helm_factor": 1.0})
    r = study.run(WIDE, "c", T0, ["gfs"], study.parse_axes({}))
    assert r["available"] is False and r["note"] == O.TOO_WIDE


def test_a_job_records_the_plain_line():
    import time

    def work(_progress):
        O.course_bbox(WIDE, "c")
    jobs.start("t444", work)
    for _ in range(200):
        st = jobs.status("t444")
        if st.get("state") != "running":
            break
        time.sleep(0.01)
    assert st["state"] == "error" and st["error"] == O.TOO_WIDE


def test_an_endpoint_answers_400_with_the_line():
    import asyncio
    import json
    from app import main
    handler = main.app.exception_handlers[O.CourseTooWide]
    r = asyncio.run(handler(None, O.CourseTooWide()))
    assert r.status_code == 400 and json.loads(r.body) == {"detail": O.TOO_WIDE}


def test_race_box_leaves_out_a_wide_course():
    """Station lookup uses the courses that fit; a wide one beside them doesn't 400 it."""
    from app import main
    ok = F.course([(LAT, -82.0)], start=(LAT, -83.0))
    d = {"courses": [dict(WIDE["courses"][0], id="wide"), dict(ok["courses"][0], id="ok")],
         "marks": (WIDE.get("marks") or []) + (ok.get("marks") or [])}
    n, s, w, e = main._race_bbox(d)
    assert -84.0 < w < e < -81.0
    assert main._race_bbox({"courses": [dict(WIDE["courses"][0], id="wide")],
                            "marks": WIDE.get("marks") or []}) is None

"""A real optimizer result for the Lab's route-pane tests (U3a): the optimizer itself, run on a
real WindField with two models that agree for the first beat and run, then split on the second
beat. Nothing here is hand-written route data: what the tests read is what `optimize_course`
returns (plus the `run_id` and `race_id` the /api/optimize job adds).

`build()` runs it (lab image: numpy). `build("gaps")` is the second case: both forecasts start
half an hour after the gun (the first minutes sail on a held frame) and HRRR stops after 1.5 h,
so the later legs have one model only (confidence 1.0, nothing to agree with). `build("edges")`:
the models split only away from a leg's midpoint, and the finish is within one frame step past
the last forecast frame. `build("nowind")`: the grid stops short of the top mark, so part of
every leg near it is on fallback wind. `trimmed(r)` keeps what the route panes read and drops the
big grids, so the JSON fixture the node tests load stays small:
    tools/lab-web/fixtures/route_result_u3a.json
Regenerate them (lab image) with:
    python3 /repo/vps/lab/route_result_fixture.py > tools/lab-web/fixtures/route_result_u3a.json
    python3 /repo/vps/lab/route_result_fixture.py gaps > tools/lab-web/fixtures/route_result_u3a_gaps.json
    python3 /repo/vps/lab/route_result_fixture.py edges > tools/lab-web/fixtures/route_result_u3a_edges.json
    python3 /repo/vps/lab/route_result_fixture.py nowind > tools/lab-web/fixtures/route_result_u3a_nowind.json
test_route_why_u3a.py checks the committed file still has the shape a fresh run has."""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import numpy as np  # noqa: E402

import optval_fixtures as F  # noqa: E402
from app import optimizer as O  # noqa: E402
from app.wind import grib  # noqa: E402
from app.wind.windfield import WindField  # noqa: E402

T0 = 1_800_000_000          # 2027-01-15 08:00Z: the route's start
H = 3600.0
LAT = np.arange(F.LAT0 - 0.5, F.LAT0 + 0.51, 0.25)
LON = np.arange(F.LON0 - 0.5, F.LON0 + 0.51, 0.25)
BBOX = (float(LAT[-1]), float(LAT[0]), float(LON[0]), float(LON[-1]))
SPLIT_H = 1.0               # the models part ways an hour in: the second beat is the split one
FIXTURES = os.path.join(HERE, "..", "..", "tools", "lab-web", "fixtures")
FIXTURE = os.path.join(FIXTURES, "route_result_u3a.json")
FIXTURE_GAPS = os.path.join(FIXTURES, "route_result_u3a_gaps.json")
FIXTURE_EDGES = os.path.join(FIXTURES, "route_result_u3a_edges.json")
FIXTURE_NOWIND = os.path.join(FIXTURES, "route_result_u3a_nowind.json")

# windward-leeward twice: beat, run, beat, run (3 nm legs)
TOP = (F.LAT0 + 0.05, F.LON0)
BOTTOM = (F.LAT0, F.LON0 + 0.001)
COURSE = F.course([TOP, BOTTOM, TOP, BOTTOM])


def _uv(tws_kn, twd):
    s = tws_kn / grib.KN_PER_MS
    r = math.radians(twd)
    return -s * math.sin(r), -s * math.cos(r)


def _series(model, hours, wind_of_h, from_h=0.0, per_h=4):
    out = []
    for k in range(int(from_h * per_h), int(hours * per_h) + 1):     # a frame every 15 min
        h = k / float(per_h)
        u, v = _uv(*wind_of_h(h))
        out.append(grib.GribFrame(model, "det", T0 + h * H, LAT, LON,
                                  np.full((LAT.size, LON.size), u),
                                  np.full((LAT.size, LON.size), v), True))
    return out


def _meta(model, cycle_h_before, frames):
    """The meta row windfield.load writes for a model (cycle string as GRIB models give it)."""
    import datetime as dt
    cyc = dt.datetime.fromtimestamp(T0 - cycle_h_before * H, dt.timezone.utc)
    return {"model": model, "cycle": cyc.strftime("%Y-%m-%d %HZ"), "members": 1, "frames": frames,
            "expected_frames": frames, "cycle_fallbacks": 0, "priority": 1.0, "kind": "grib"}


def field(hours=6):
    gfs = _series("gfs", hours, lambda h: (12.0, 0.0))
    # HRRR: the same until SPLIT_H, then it veers 50 degrees and lightens
    hrrr = _series("hrrr", hours, lambda h: (12.0, 0.0) if h < SPLIT_H
                   else (7.0, min(50.0, 50.0 * (h - SPLIT_H) / 0.25)))
    meta = [_meta("gfs", 8, len(gfs)), _meta("hrrr", 2, len(hrrr))]
    return WindField({("gfs", "det"): gfs, ("hrrr", "det"): hrrr}, meta, BBOX, T0, T0 + hours * H)


def field_gaps(hours=6):
    """Both start 30 min after the gun; HRRR stops at 1.5 h. GFS alone after that."""
    gfs = _series("gfs", hours, lambda h: (12.0, 0.0), from_h=0.5)
    hrrr = _series("hrrr", 1.5, lambda h: (12.0, 10.0), from_h=0.5)
    meta = [_meta("gfs", 8, len(gfs)), _meta("hrrr", 2, len(hrrr))]
    return WindField({("gfs", "det"): gfs, ("hrrr", "det"): hrrr}, meta, BBOX, T0, T0 + hours * H)


def field_edges():
    """Half-hourly frames to 2.0 h, so the last leg finishes within one frame step (30 min) past
    the forecast: an edge frame, not `held`. HRRR differs from GFS only in its 1.5 h frame, so the
    split falls at the end of the first run, away from that leg's midpoint."""
    gfs = _series("gfs", 2.0, lambda h: (14.0, 0.0), per_h=2)
    hrrr = _series("hrrr", 2.0, lambda h: (6.0, 90.0) if abs(h - 1.5) < 0.01 else (14.0, 0.0), per_h=2)
    meta = [_meta("gfs", 8, len(gfs)), _meta("hrrr", 2, len(hrrr))]
    return WindField({("gfs", "det"): gfs, ("hrrr", "det"): hrrr}, meta, BBOX, T0, T0 + 3 * H)


def field_nowind(hours=6):
    """The forecast grid stops short of the top mark: the end of each beat and the start of each
    run are on the router's fallback wind (no forecast there). Both models agree where they reach."""
    lat = np.arange(F.LAT0 - 0.2, F.LAT0 + 0.0301, 0.01)
    lon = np.arange(F.LON0 - 0.2, F.LON0 + 0.2001, 0.01)

    def ser(model):
        u, v = _uv(12.0, 0.0)
        return [grib.GribFrame(model, "det", T0 + k * 900, lat, lon, np.full((lat.size, lon.size), u),
                               np.full((lat.size, lon.size), v), True) for k in range(hours * 4 + 1)]
    bbox = (float(lat[-1]), float(lat[0]), float(lon[0]), float(lon[-1]))
    gfs, hrrr = ser("gfs"), ser("hrrr")
    meta = [_meta("gfs", 8, len(gfs)), _meta("hrrr", 2, len(hrrr))]
    return WindField({("gfs", "det"): gfs, ("hrrr", "det"): hrrr}, meta, bbox, T0, T0 + hours * H)


def build(case="split"):
    P = F.polar("keelboat")
    wf = {"gaps": field_gaps, "edges": field_edges, "nowind": field_nowind}.get(case, field)()
    r = O.optimize_course(COURSE, "c", T0, wf, polar=P, avoid=False, time_budget_s=300,
                          emit_exploration=False, steps=True,
                          route_limits={"max_tws_up_kn": 30})
    r["race_id"] = COURSE["race_id"]          # the /api/optimize job adds these two
    r["run_id"] = "1800000000-abc123"
    return r


KEEP = ("available", "course_id", "race_id", "run_id", "safety", "start_epoch", "finish_epoch",
        "total_minutes", "total_hours", "total_sailed_nm", "total_direct_nm", "total_tacks",
        "route_confidence", "min_confidence", "wind_coverage", "wind_uncovered", "held", "degraded", "forecast_end",
        "complete", "incomplete", "warnings", "data", "legs", "leg_end_idx", "path", "steps",
        "windfield", "limits", "marks")


def trimmed(r):
    out = {k: r.get(k) for k in KEEP if k in r}
    for lg in out.get("legs") or []:
        lg.pop("sail_track", None)
    return out


if __name__ == "__main__":
    json.dump(trimmed(build(sys.argv[1] if len(sys.argv) > 1 else "split")), sys.stdout, indent=1,
              sort_keys=True)
    sys.stdout.write("\n")

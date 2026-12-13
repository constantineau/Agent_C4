"""#477: the per-step route table. One row per router step, rebuilt from the final path: the rows
are the path's points, each row's heading + speed through the water plus the current carries the
boat to the next point, the wind numbers are the forecast's, and a route that doesn't ask for
steps (the Orin re-route) comes out exactly as before. Run with -s to see the timing."""
import math
import time

import pytest

from app import optimizer as O
from app import routesteps as RS
from app import current as CUR
import optval_fixtures as F

P = F.polar("keelboat")
LAT0, LON0 = F.LAT0, F.LON0
WL = F.course([(LAT0 + 0.05, LON0), (LAT0, LON0 + 0.001)])      # 3 nm up, 3 nm back


def _route(wf, cur=None, steps=True, d=WL):
    return O.optimize_course(d, "c", 0, wf, polar=P, avoid=False, cur=cur, time_budget_s=300,
                             emit_exploration=False, steps=steps)


def _xy(lat, lon):
    return (lon - LON0) * 60.0 * math.cos(math.radians(lat)), (lat - LAT0) * 60.0


def _check_steps_rebuild_path(r, cur=None):
    st, path = r["steps"], r["path"]
    assert len(st) == len(path)
    for s, p in zip(st, path):
        assert (s["lat"], s["lon"], s["t"]) == (p["lat"], p["lon"], p["t"])
    for k in range(len(st) - 1):
        s, q = st[k], path[k + 1]
        dt_h = (q["t"] - s["t"]) / 3600.0
        if dt_h == 0:                  # the path repeats a mark point between legs: no step
            assert s["hdg"] is None and s["bsp"] is None
            continue
        # bsp is the step's average through the water (tack time included), on the router's
        # heading; the rest of the ground step is the current's drift for s <= the step's time
        coslat = math.cos(math.radians(s["lat"]))
        gx, gy = (q["lon"] - s["lon"]) * 60 * coslat, (q["lat"] - s["lat"]) * 60
        if s["hdg"] is None:
            rx, ry = gx, gy
        else:
            sail_nm = s["bsp"] * dt_h
            rx = gx - sail_nm * math.sin(math.radians(s["hdg"]))
            ry = gy - sail_nm * math.cos(math.radians(s["hdg"]))
        cx = cy = 0.0
        if cur is not None:
            cs, cd = cur.current_at(s["lat"], s["lon"], s["t"])
            cx, cy = cd * math.sin(math.radians(cs)), cd * math.cos(math.radians(cs))
        c2 = cx * cx + cy * cy
        drift_h = (rx * cx + ry * cy) / c2 if c2 else 0.0
        assert -0.01 <= drift_h <= dt_h + 0.01, (k, s, drift_h, dt_h)
        # within rounding (bsp 0.01 kn, hdg 1 deg) over the step
        tol_nm = 0.02 + (s["bsp"] or 0) * dt_h * math.radians(1.0)
        assert math.hypot(rx - drift_h * cx, ry - drift_h * cy) < tol_nm, (k, s)
    last = st[-1]
    assert last["hdg"] is None and last["bsp"] is None and last["sail"] is None


def test_steady_wind_steps_match_the_path_and_the_wind():
    r = _route(F.steady(12.0, 0.0))
    _check_steps_rebuild_path(r)
    sailed = r["steps"][:-1]
    for s in sailed:
        assert s["tws"] == 12.0 and s["twd"] == 0 and s["conf"] == 1.0
        assert s["twa"] == round(abs(((0 - s["hdg"]) + 180) % 360 - 180))
        assert s["tack"] in ("port", "stbd")
        assert s["cog"] == s["hdg"] and s["sog"] == s["bsp"]       # no current
        assert s["cur_set"] is None and s["hs"] is None             # none loaded
        assert s["bsp"] <= s["target"] * 1.01                       # never beats the polar
        assert s["aws"] > s["tws"] if s["twa"] < 90 else True       # upwind: apparent is more
    # tack changes in the table = the route's own tack count
    flips = sum(1 for a, b in zip(sailed, sailed[1:]) if a["tack"] != b["tack"])
    assert flips == r["total_tacks"]
    # each step names the mark it sails to, in course order
    legs = [s["leg"] for s in r["steps"]]
    assert legs[0] == r["legs"][0]["to"] and legs[-1] == r["legs"][-1]["to"]


def test_in_a_current_heading_is_through_the_water_and_cog_over_the_ground():
    cur = CUR.ConstantCurrent(90.0, 1.0)
    r = _route(F.steady(12.0, 0.0), cur=cur)
    _check_steps_rebuild_path(r, cur)
    s = next(s for s in r["steps"] if s["hdg"] is not None and s["twa"] < 80)
    assert s["cur_set"] == 90 and s["cur_drift"] == 1.0
    assert s["cog"] != s["hdg"] and s["sog"] != s["bsp"]


def test_tack_time_in_a_cross_current_keeps_the_routers_heading():
    """A tack adds clock with no drift (route_leg): the table must not put that clock's drift
    into the heading. 60 s tacks, 2 kn cross current: every board on the router's angle."""
    cur = CUR.ConstantCurrent(90.0, 2.0)
    wf = F.steady(12.0, 0.0)
    r = O.optimize_course(WL, "c", 0, wf, polar=P, avoid=False, cur=cur, time_budget_s=300,
                          emit_exploration=False, steps=True, tack_cost_s=60)
    assert r["total_tacks"] >= 1
    _check_steps_rebuild_path(r, cur)
    beat = [s for s in r["steps"] if s["twa"] is not None and s["twa"] < 90]
    run = [s for s in r["steps"] if s["twa"] is not None and s["twa"] >= 90]
    assert max(s["twa"] for s in beat) - min(s["twa"] for s in beat) <= 3, beat
    assert max(s["twa"] for s in run) - min(s["twa"] for s in run) <= 5, run
    # the tack steps are slower on average (tack time in them), never faster than the polar
    assert all(s["bsp"] <= s["target"] * 1.01 for s in beat + run)
    # the old reading (all of the step drifting) bent a tack step's heading off the router's
    old = RS.route_steps(r["path"], wf, P, legs=r["legs"], leg_end_idx=r["leg_end_idx"], cur=cur,
                         wind_over_water=O._wind_over_water, polar_speed=O._polar_speed)
    assert any(a["hdg"] != b["hdg"] for a, b in zip(old, r["steps"]))


def test_mark_rounding_boards_carry_no_current(monkeypatch):
    """The router sails and prices a rounding board on the forecast wind, no drift: the table
    must not take a 2 kn current off it (that read ~2 kn low, with the apparent wind off)."""
    d = F.course([(LAT0 + 0.05, LON0), (LAT0 + 0.05, LON0 + 0.07), (LAT0, LON0)])
    for m in d["courses"][0]["marks"]:
        m["rounding"] = "starboard"
    cur, wf = CUR.ConstantCurrent(45.0, 2.0), F.steady(12.0, 270.0)   # along the first board
    seen = {}
    real = RS.route_steps
    monkeypatch.setattr(RS, "route_steps", lambda *a, **k: seen.update(k) or real(*a, **k))
    r = O.optimize_course(d, "c", 0, wf, polar=P, avoid=False, cur=cur, time_budget_s=300,
                          emit_exploration=False, steps=True)
    st, flags = r["steps"], seen["no_current"]
    corner = [st[k] for k in range(len(st) - 1) if flags[k + 1]]
    assert len(corner) >= 2
    for s in corner:
        assert s["bsp"] == pytest.approx(s["target"], rel=0.03), s
        assert s["twa"] == round(abs(((270 - s["hdg"]) + 180) % 360 - 180))     # forecast wind
    # read with the current taken off, a board along the current comes out ~2 kn slow
    old = real(r["path"], wf, P, hdg_in=seen["hdg_in"], legs=r["legs"],
               leg_end_idx=r["leg_end_idx"], cur=cur, wind_over_water=O._wind_over_water,
               polar_speed=O._polar_speed)
    assert any(abs(old[k]["bsp"] - st[k]["bsp"]) > 1.0 for k in range(len(st) - 1) if flags[k + 1])


def test_without_steps_the_route_is_unchanged():
    for cur in (None, CUR.ConstantCurrent(45.0, 0.8), CUR.ConstantCurrent(90.0, 2.0)):
        a = _route(F.persistent(10.0, 350.0, 6.0), cur=cur, steps=False)
        b = _route(F.persistent(10.0, 350.0, 6.0), cur=cur, steps=True)
        assert "steps" not in a
        b.pop("steps")
        a.pop("timed_out"), b.pop("timed_out")
        assert a == b


def test_sail_comes_from_the_sail_plan_by_time():
    path = [{"lat": LAT0 + i * 0.01, "lon": LON0, "t": i * 600} for i in range(5)]
    plan = [{"sail": "J1", "t": 0}, {"sail": "A2", "t": 1800}]     # first flown INTO point 3
    st = RS.route_steps(path, F.steady(10.0, 180.0), P, legs=[{"to": "F"}], leg_end_idx=[4],
                        sail_plan=plan)
    assert [s["sail"] for s in st] == ["J1", "J1", "A2", "A2", None]
    # no timed plan: the leg's headline sail
    st = RS.route_steps(path, F.steady(10.0, 180.0), P, legs=[{"to": "F", "sail": "J2"}],
                        leg_end_idx=[4], sail_plan=[{"sail": "J2", "from_leg": "F"}])
    assert [s["sail"] for s in st][:-1] == ["J2"] * 4


def test_calm_wait_has_no_heading():
    path = [{"lat": LAT0, "lon": LON0, "t": 0}, {"lat": LAT0, "lon": LON0, "t": 1800},
            {"lat": LAT0 + 0.05, "lon": LON0, "t": 3600}]
    st = RS.route_steps(path, F.steady(10.0, 90.0), P, legs=[{"to": "F"}], leg_end_idx=[2])
    assert st[0]["hdg"] is None and st[0]["bsp"] == 0.0 and st[0]["tack"] is None
    assert st[1]["hdg"] == 0 and st[1]["twa"] == 90 and st[1]["tack"] == "stbd"


def test_run_course_asks_for_steps_only_with_the_lab_extras(monkeypatch):
    """The Lab (grids on) gets steps; the Orin (grids=False) doesn't pay for them."""
    from app import routerun as RR, wave as WAV
    seen = []

    def fake_opt(definition, cid, start_epoch, wf, **k):
        seen.append(k.get("steps"))
        return {"available": True, "finish_epoch": start_epoch + 3600, "path": [], "legs": [],
                "warnings": []}
    monkeypatch.setattr(RR.optimizer, "optimize_course", fake_opt)
    monkeypatch.setattr(RR, "wind_grid", lambda *a, **k: {"bbox": None, "times": [], "step_deg": 0.1})
    polar = {"boat_id": "t", "envelope": [[tws, twa, 6.0] for tws in (6, 12) for twa in (40, 90, 180)]}
    wf = F.steady(10.0, 0.0)
    common = dict(boat_polar=polar, boat=None, model_skill=False, briefing=False, windfield=wf,
                  currents=CUR.ZeroCurrent(), seastate=WAV.ZeroWave(), t_end=7200)
    RR.run_course(WL, "c", 0, ["gfs"], **common)
    RR.run_course(WL, "c", 0, ["gfs"], grids=False, **common)
    assert seen == [True, False]


def test_timing_cost_of_steps():
    """What the table costs against routing the course (printed; must stay small)."""
    d = F.course([(LAT0 + 0.08, LON0 - 0.03), (LAT0 - 0.02, LON0 + 0.05), (LAT0, LON0)])
    wf = F.oscillating(14.0, 10.0, 8.0, 30.0)
    cur = CUR.ConstantCurrent(120.0, 0.6)
    t0 = time.perf_counter()
    r = _route(wf, cur=cur, steps=False, d=d)
    t_route = time.perf_counter() - t0
    t0 = time.perf_counter()
    st = RS.route_steps(r["path"], wf, P, legs=r["legs"], leg_end_idx=r["leg_end_idx"],
                        sail_plan=r["sail_plan"], cur=cur, wind_over_water=O._wind_over_water,
                        polar_speed=O._polar_speed, nearby_wind=O._nearby_wind)
    t_steps = time.perf_counter() - t0
    print(f"\n#477 timing: route {t_route * 1000:.0f} ms, steps {t_steps * 1000:.1f} ms "
          f"for {len(st)} rows ({100 * t_steps / t_route:.2f}% of the route)")
    assert len(st) == len(r["path"])
    assert t_steps < 0.05 * t_route


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-s"]))

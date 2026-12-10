"""shared/laylines.py (#390): current-adjusted laylines and layline bounds, answers worked by hand."""
import math

import pytest

from shared import laylines as LL


def near(a, b, tol=0.05):
    return abs(LL.wrap180(a - b)) <= tol


def test_ground_velocity_adds_the_current():
    # 6 kn north through the water, 1 kn current setting east -> 6 north, 1 east over the ground
    gx, gy = LL.ground_velocity(0.0, 6.0, 90.0, 1.0)
    assert gx == pytest.approx(1.0) and gy == pytest.approx(6.0)
    assert LL.ground_velocity(0.0, 6.0, None, None) == pytest.approx((0.0, 6.0))


def test_ground_laylines_with_a_known_current():
    # wind 000, beat 45 deg, 6 kn: starboard heads 315, port 045. A 1 kn current setting 090
    # pushes both boards east. Starboard: (-4.243+1, 4.243) -> 322.6 deg; port (5.243, 4.243) -> 51.0
    g = LL.ground_laylines(0.0, 45.0, 6.0, 90.0, 1.0)
    sx, sy = -6 * math.sin(math.radians(45)) + 1.0, 6 * math.cos(math.radians(45))
    px, py = 6 * math.sin(math.radians(45)) + 1.0, sy
    assert near(g["starboard"], math.degrees(math.atan2(sx, sy)) % 360)
    assert near(g["port"], math.degrees(math.atan2(px, py)) % 360)
    assert near(g["starboard"], 322.6, 0.1) and near(g["port"], 51.0, 0.1)
    # no current: the plain headings
    g0 = LL.ground_laylines(0.0, 45.0, 6.0, None, None)
    assert near(g0["starboard"], 315.0) and near(g0["port"], 45.0)


def test_a_board_the_current_carries_backwards_has_no_ground_layline():
    # 2 kn through the water on starboard (315) against a 3 kn current setting 135: backwards
    g = LL.ground_laylines(0.0, 45.0, 2.0, 135.0, 3.0)
    assert g["starboard"] is None and g["port"] is not None


def test_twd_range_across_north():
    # winds 350..010 (one per degree): the 10th..90th percentile is 352..008, not 2..358
    degs = [(350 + i) % 360 for i in range(21)]
    lo, hi = LL.twd_range(degs, 10)
    assert near(lo, 352.0) and near(hi, 8.0)


def test_twd_range_steady_wind_is_one_line():
    lo, hi = LL.twd_range([200.0] * 30, 10)
    assert near(lo, 200.0) and near(hi, 200.0)
    assert LL.twd_range([], 10) is None


def test_wind_over_water_matches_the_optimizer_formula():
    # 10 kn from 000 (blowing south), 1 kn current setting south: the water feels 9 kn from 000
    tws, twd = LL.wind_over_water(10.0, 0.0, 180.0, 1.0)
    assert tws == pytest.approx(9.0) and near(twd, 0.0)
    assert LL.wind_over_water(10.0, 0.0, 180.0, 0.0) == (10.0, 0.0)


def test_leeway_model_from_heel_and_speed():
    # coeff 10, 20 deg heel at 6 kn -> 10 * 20 / 36 = 5.56 deg; heel either side gives the same
    assert LL.leeway_model(20.0, 6.0, 10.0) == pytest.approx(5.556, abs=0.01)
    assert LL.leeway_model(-20.0, 6.0, 10.0) == pytest.approx(5.556, abs=0.01)
    assert LL.leeway_model(30.0, 1.0, 10.0) == LL.LEEWAY_MAX_DEG          # capped
    assert LL.leeway_model(None, 6.0, 10.0) is None
    assert LL.leeway_model(20.0, 6.0, None) is None


def test_course_through_water_slides_to_leeward():
    # wind on the starboard bow (from 045): the boat slides to port of its heading 000
    assert near(LL.course_through_water(0.0, 45.0, 5.0), 355.0)
    # wind on the port bow (from 315): to starboard
    assert near(LL.course_through_water(0.0, 315.0, 5.0), 5.0)
    # no leeway, no wind, or head to wind: the heading
    assert near(LL.course_through_water(10.0, 45.0, 0.0), 10.0)
    assert near(LL.course_through_water(10.0, None, 5.0), 10.0)
    assert near(LL.course_through_water(10.0, 10.0, 5.0), 10.0)

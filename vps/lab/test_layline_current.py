"""#390: the Lab's laylines into a mark in a current.

Without current: two lines through the water (as before), starboard heading TWD - TWA (#41).
In a known steady current: two more lines over the ground (`frame: "ground"`): each board's
heading through the water (the VMG angle off the wind over the water) at polar speed, plus the
current. The maths is shared/laylines.py, the one the engine uses aboard.
"""
import math

import pytest

from app import optimizer as O
from shared import laylines as LL

# a moderate breeze: beat VMG ~42
P8 = [(t, a, s) for t in (6.0, 8.5, 12.0) for a, s in {
    30: 2.8, 40: 4.2, 42: 4.4, 50: 4.9, 60: 5.3, 75: 5.7, 90: 5.9, 110: 5.8, 135: 5.2, 150: 4.6,
    165: 4.0, 180: 3.2}.items()]
MLAT, MLON = 44.0, -82.3


def _brg(ll):
    (a, b), (c, d) = ll["pts"]
    return O._bearing(a, b, c, d)


def test_no_current_is_two_water_lines_starboard_left_of_the_wind():
    out = O._layline_pair(P8, 8.5, 0.0, "beat", MLAT, MLON, 2.0)
    assert [ll["frame"] for ll in out] == ["water", "water"]
    stbd = next(ll for ll in out if ll["tack"] == "stbd")
    twa = O._vmg_twa_cached(P8, 8.5, "beat")
    # starboard sails 360 - twa toward the mark, so the line runs back from the mark at 180 - twa
    assert abs(O._wrap180(_brg(stbd) - (180.0 - twa))) < 0.5


def test_a_cross_current_adds_ground_lines_with_the_known_answer():
    cset, drift = 90.0, 1.0
    out = O._layline_pair(P8, 8.5, 0.0, "beat", MLAT, MLON, 2.0, cset, drift)
    ground = {ll["tack"]: ll for ll in out if ll["frame"] == "ground"}
    assert set(ground) == {"stbd", "port"}
    tws_w, twd_w = O._wind_over_water(8.5, 0.0, cset, drift)
    twa = O._vmg_twa_cached(P8, tws_w, "beat")
    sp = O._polar_speed(P8, tws_w, twa)
    # starboard: heading twd_w - twa through the water, plus 1 kn east, over the ground
    gx = sp * math.sin(math.radians(twd_w - twa)) + drift
    gy = sp * math.cos(math.radians(twd_w - twa))
    cog = math.degrees(math.atan2(gx, gy)) % 360
    assert abs(O._wrap180(_brg(ground["stbd"]) - LL.from_mark(cog))) < 0.5
    # the current sets east: on a northward beat both boards track further clockwise over the
    # ground, and so do their lines back from the mark
    water = {ll["tack"]: ll for ll in out if ll["frame"] == "water"}
    for t in ("stbd", "port"):
        assert O._wrap180(_brg(ground[t]) - _brg(water[t])) > 1.0


@pytest.mark.parametrize("drift", [0.0, 0.03])
def test_no_or_tiny_current_adds_nothing(drift):
    out = O._layline_pair(P8, 8.5, 0.0, "beat", MLAT, MLON, 2.0, 90.0, drift)
    assert all(ll["frame"] == "water" for ll in out)

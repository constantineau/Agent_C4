"""#544 (Codex round 2 on #562): aboard, a flown Code 0 is judged on the sail chart's Code 0 shape
carried in the frozen boat model (`code0.polygon`), not on its bounding box. A triangle's box would
call 110° in 20 kn fine; the shape says the Code 0 is overpowered there. An older boat model with
only the box is judged on the box, as before.
"""
import os

os.environ["BOAT_ID"] = "sr33"

from app import sails  # noqa: E402
from shared import sail_chart as SC  # noqa: E402

TRI = [[50, 0], [110, 0], [50, 20]]
BAND = SC.code0_band({"version": 1, "sails": [{"name": "C0", "color": "#336699",
                                                "polygon": TRI}]}, {"sail_inventory": ["C0"]})
BM = {"boat_id": "sr33", "sail_inventory": ["J1", "C0", "A3"], "code0": BAND}


def fit(tws, twa, bm=BM):
    return sails._fit_and_change("C0", twa, tws, "A3", False, False, bm)


def test_the_shape_decides_not_the_box():
    assert BAND["twa_max"] == 110.0 and BAND["tws_max"] == 20.0     # the box covers 110° / 20 kn
    assert fit(20, 110) == ("overpowered", "A3")                     # the shape doesn't
    assert fit(5, 60) == ("in_range", None)
    assert fit(5, 150) == ("wrong_angle", "A3")


def test_an_older_band_is_judged_on_its_box():
    old = dict(BM, code0={"enabled": True, "tws_max": 20, "twa_min": 50, "twa_max": 110})
    assert fit(19, 108, old) == ("in_range", None)
    assert fit(21, 80, old) == ("overpowered", "A3")
    assert fit(5, 150, old) == ("wrong_angle", "A3")
    off = dict(BM, code0=dict(BAND, enabled=False))
    assert fit(5, 60, off) == ("no_model", None)


def test_a_thin_part_of_the_shape_is_found_590():
    """#590: the shape's exact wind range at this TWA, not a 0.5 kn scan (Codex's examples)."""
    for poly, twa, tws in (([[50, 0], [100, 0.2], [50, 20]], 99.9, 5),
                           ([[50, 0], [50, 20], [110, 10.2]], 109.5, 15)):
        band = SC.code0_band({"version": 1, "sails": [{"name": "C0", "color": "#336699",
                                                       "polygon": poly}]},
                             {"sail_inventory": ["C0"]})
        assert fit(tws, twa, dict(BM, code0=band)) == ("overpowered", "A3")

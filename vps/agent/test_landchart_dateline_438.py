"""#438: the Pi's land chart across 180°.

The Lab's chart for a course across 180° runs past 180 (179..181 here). The GPS steer-to check
asks with fixes and waypoints in -180..180 (-179.5) or past 180 (180.5): both must read the same
cell, and a step across the line must be seen. No network, no files.
"""
import base64
import zlib

from app import landchart

RES = 0.1
BBOX = [11.0, 9.0, 179.0, 181.0]                 # n, s, w, e: 20 x 20 cells


def chart():
    nx = ny = 20
    mask = bytearray(nx * ny)
    for iy in range(9, 11):                       # land at 180.4..180.6, 9.9..10.1
        for ix in range(14, 16):
            mask[iy * nx + ix] = 1
    return {"bbox": BBOX, "res_deg": RES, "nx": nx, "ny": ny,
            "mask_zb64": base64.b64encode(zlib.compress(bytes(mask))).decode()}


def test_lookups_take_either_longitude():
    m = landchart.LandMask(chart())
    assert m.covers(10.0, -179.5) and m.covers(10.0, 180.5) and m.covers(10.0, 179.5)
    assert not m.covers(10.0, -178.9)
    assert m.blocked(10.0, -179.5) and m.blocked(10.0, 180.5)
    assert not m.blocked(10.0, 179.5) and not m.blocked(10.0, -179.2)
    # a step across the land, given wrapped or unwrapped
    assert m.crosses(10.0, 179.8, 10.0, -179.2) and m.crosses(10.0, 179.8, 10.0, 180.8)
    assert not m.crosses(10.5, 179.8, 10.5, -179.2)
    assert any(True for _ in m.cells_touched(10.0, 179.95, 10.0, -179.95))


def test_carve_and_open_boat_with_a_wrapped_fix():
    m = landchart.LandMask(chart())
    m.carve(10.0, -179.5, radius_nm=6.0)
    assert not m.blocked(10.0, -179.5)
    m = landchart.LandMask(chart())
    m.open_boat(10.0, -179.55)
    assert not m.blocked(10.0, -179.55)


def test_an_ordinary_chart_is_unchanged():
    c = dict(chart(), bbox=[11.0, 9.0, -83.0, -81.0])
    m = landchart.LandMask(c)
    assert m.blocked(10.0, -81.5) and not m.covers(10.0, 278.5)

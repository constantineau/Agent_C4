"""#438 item 2: charts across 180°.

The land, zone and depth layers index -180..180, while a route across the line runs on one
continuous axis past 180 (#436). The obstacle field now reads both halves of a box across 180°
(west..180 and -180..east-360), moves the east half's shapes +360 onto the route's frame, and
takes a point or step given either way (179.9 / -179.9 / 180.1). So:
  * a course across 180° with an island on the line routes round it and passes the route gate;
  * a course across 180° with no land passes the gate;
  * a race zone drawn across the line, island marks east of it and depth grids all land on the
    frame; a carried field (the Orin's chart) keeps the wrapped lookups.
Normal courses take the same code path as before (their boxes never cross). No network: the
shoreline and the chart are stubs that refuse any box outside -180..180.
"""
import math

import pytest

from app import optimizer as O
from app.geo import obstacles as OB
import optval_fixtures as F

LAT = 10.0
T0 = 1_800_000_000.0


def _in_range(b):
    n, s, w, e = b
    assert -180.0 <= w < e <= 180.0, f"a -180..180 dataset was asked for {b}"


def square(w, e, s, n):
    return [[(w, s), (e, s), (e, n), (w, n), (w, s)]]


def _touches(poly, b):
    xs = [x for x, _y in poly[0]]
    ys = [y for _x, y in poly[0]]
    n, s, w, e = b
    return not (max(xs) < w or min(xs) > e or max(ys) < s or min(ys) > n)


class Chart:
    """An ENC-like chart: `land` polygons in -180..180, deep water charted everywhere else."""
    name, label, navigational, kind, data_version = "stub_chart", "Stub", True, "chart", "stub1"

    def __init__(self, land):
        self.land, self.asked = land, []

    def covers(self, b):
        return True

    def layers(self, b, cache_dir, depth):
        _in_range(b)
        self.asked.append(b)
        n, s, w, e = b
        return {"land": [p for p in self.land if _touches(p, b)], "shoal": [], "obstruction": [],
                "depth_cover": [square(w, e, s, n)], "missing": []}


@pytest.fixture()
def charts(monkeypatch):
    """Install a stub shoreline + chart holding `land`; returns the chart (to see what it read)."""
    OB._FIELD_CACHE.clear()

    def install(land):
        chart = Chart(land)

        def shore(b, cache_dir=None):
            _in_range(b)
            return {"land": [p for p in land if _touches(p, b)], "lakes": [], "islands": []}
        monkeypatch.setattr(OB.coastline, "ensure_global", lambda cache_dir=None: {})
        monkeypatch.setattr(OB.coastline, "layers_in_bbox", shore)
        monkeypatch.setattr(OB.depthsrc, "sources_for", lambda b: [chart])
        monkeypatch.setattr(OB.depthsrc, "data_version", lambda b: "stub1")
        return chart
    yield install
    OB._FIELD_CACHE.clear()


def course(start, marks, zones=()):
    d = F.course(marks, start=start)
    d["zones"] = list(zones)
    return d


def route(d):
    return O.optimize_course(d, "c", T0, F.steady(12.0, 0.0), polar=F.polar("keelboat"),
                             emit_exploration=False, resolution="fine", time_budget_s=120,
                             source="enc", safety_depth=2.5)


def _unwrapped(lon, ref):
    return lon + 360.0 * round((ref - lon) / 360.0)


def _path_stays_out(path, w, e, s, n):
    """No path point and no straight step between two points enters the box [w..e]×[s..n]
    (lons unwrapped onto the path's own axis)."""
    for a, b in zip(path, path[1:]):
        for k in range(21):
            f = k / 20.0
            la = a["lat"] + f * (b["lat"] - a["lat"])
            lo = a["lon"] + f * (b["lon"] - a["lon"])
            lo_box = _unwrapped(w, lo)
            if s <= la <= n and lo_box <= lo <= lo_box + (e - w):
                return False
    return True


# --- the route -----------------------------------------------------------------------------------
def test_island_on_the_line_is_routed_round_and_passes_the_gate(charts):
    # an island across 180°, as GSHHG holds one: two polygons split at the line
    west, east = square(179.96, 180.0, LAT - 0.02, LAT + 0.02), \
        square(-180.0, -179.96, LAT - 0.02, LAT + 0.02)
    chart = charts([west, east])
    d = course((LAT, 179.85), [(LAT, -179.85)])
    r = route(d)
    assert r["crosses_180"] and r["complete"], r.get("warnings")
    ob = r["obstacles"]
    assert ob["land"] == "ok" and ob["depth"] == "ok" and ob["active"]
    assert ob["layers"]["coastline"] > 0
    assert r["safety"]["ok"], r["safety"]["problems"]
    assert not r["degraded"], r["warnings"]
    # the route goes round it: never inside 179.96..180.04 (the island on the route's axis)
    assert _path_stays_out(r["path"], 179.96, 180.04, LAT - 0.02, LAT + 0.02)
    # longer than the straight line (it bent round the island), and both halves were read
    assert r["total_sailed_nm"] > r["total_direct_nm"]
    assert any(b[3] == 180.0 for b in chart.asked) and any(b[2] == -180.0 for b in chart.asked)


def test_open_water_across_the_line_passes_the_gate(charts):
    charts([])
    r = route(course((LAT, 179.85), [(LAT + 0.05, -179.85)]))
    assert r["crosses_180"] and r["complete"]
    assert r["obstacles"]["land"] == "ok" and r["obstacles"]["depth"] == "ok"
    assert r["safety"]["ok"], r["safety"]["problems"]
    assert not r["degraded"], r["warnings"]


def test_land_east_of_the_line_blocks_on_the_frame(charts):
    charts([square(-179.95, -179.90, LAT - 0.02, LAT + 0.02)])
    d = course((LAT, 179.9), [(LAT, -179.8)])
    base, legs = OB.build_leg_fields(d, "c", O.course_bbox(d, "c"), source="enc",
                                     safety_depth=2.5)
    assert isinstance(base, OB.WrappedObstacleField) and legs == [base]
    assert base.bbox[2] < 180.0 < base.bbox[3]
    # the same point, either longitude
    assert base.blocked(LAT, 180.075) and base.blocked(LAT, -179.925)
    assert not base.blocked(LAT, 179.95) and not base.blocked(LAT, -179.85)
    # a step across the island, given wrapped or unwrapped
    assert base.crosses(LAT, 179.97, LAT, -179.85) and base.crosses(LAT, 179.97, LAT, 180.15)
    assert not base.crosses(LAT + 0.05, 179.97, LAT + 0.05, -179.85)
    assert not base.no_depth(LAT + 0.05, 179.97, LAT + 0.05, -179.85)
    # the map draws it on the route's frame (past 180), next to the route
    xs = [p[1] for ring in base.geometry["land_rings"] for p in ring]
    assert xs and min(xs) > 180.0


def test_zone_and_island_mark_across_the_line(charts):
    charts([])
    zone = {"name": "Z", "type": "exclusion",
            "geometry": {"coordinates": [[[179.98, LAT + 0.03], [-179.98, LAT + 0.03],
                                          [-179.98, LAT + 0.06], [179.98, LAT + 0.06]]]}}
    d = course((LAT, 179.9), [(LAT + 0.1, -179.9)], zones=[zone])
    d["courses"][0]["marks"].insert(0, {"name": "Rock", "type": "island", "lat": LAT,
                                        "lon": -179.95, "radius_nm": 0.3, "rounding": "none"})
    base, _legs = OB.build_leg_fields(d, "c", O.course_bbox(d, "c"), source="natural_earth")
    assert base.layers["zones"] > 0 and base.layers["islands"] > 0
    assert base.blocked(LAT + 0.045, 180.0) and base.blocked(LAT + 0.045, 179.99)
    assert base.blocked(LAT + 0.045, -179.99)
    assert not base.blocked(LAT + 0.045, 179.96)
    assert base.blocked(LAT, -179.95) and base.blocked(LAT, 180.05)


def test_carried_field_keeps_the_wrapped_lookups(charts):
    charts([square(-179.95, -179.90, LAT - 0.02, LAT + 0.02)])
    d = course((LAT, 179.9), [(LAT, -179.8)])
    base, _legs = OB.build_leg_fields(d, "c", O.course_bbox(d, "c"), source="enc",
                                      safety_depth=2.5)
    back = OB.field_from_dict(OB.field_to_dict(base))
    assert isinstance(back, OB.WrappedObstacleField)
    assert back.blocked(LAT, -179.925) and back.blocked(LAT, 180.075)
    assert not back.blocked(LAT, -179.85)


def test_wrapped_box_given_either_way_builds_the_same_frame(charts):
    charts([])
    d = course((LAT, 179.9), [(LAT, -179.8)])
    a = OB.build_for_course(d, "c", (LAT + 1, LAT - 1, 179.0, -179.0), source="natural_earth")
    b = OB.build_for_course(d, "c", (LAT + 1, LAT - 1, 179.0, 181.0), source="natural_earth")
    assert a.bbox == b.bbox == (LAT + 1, LAT - 1, 179.0, 181.0)


def test_ordinary_box_is_an_ordinary_field(charts):
    charts([])
    d = course((LAT, -83.0), [(LAT, -82.5)])
    base, _legs = OB.build_leg_fields(d, "c", O.course_bbox(d, "c"), source="natural_earth")
    assert type(base) is OB.ObstacleField


# --- depth grids ---------------------------------------------------------------------------------
class Grid:
    """A depth grid in -180..180: 1 m between -179.99 and -179.97 and at 179.99..180, 40 m
    elsewhere. A cell is `full` only when the grid covers all of it."""
    name, label, navigational, fallback = "g", "Grid", False, False

    def __init__(self):
        self.asked = []

    @staticmethod
    def depth(lon):
        return 1.0 if (-179.99 <= lon <= -179.97 or lon >= 179.99) else 40.0

    def cells(self, bbox, res, nx, ny, cache_dir):
        n, s, w, e = bbox
        self.asked.append((w, w + nx * res))
        d, full = [], []
        for _r in range(ny):
            for c in range(nx):
                x0, x1 = w + c * res, w + (c + 1) * res
                if x1 <= -180.0 or x0 >= 180.0:
                    d.append(None)
                    full.append(False)
                    continue
                lo, hi = max(x0, -180.0), min(x1, 180.0)
                # the shallowest over the part of the cell the grid has
                d.append(min(self.depth(lo + (hi - lo) * k / 10.0) for k in range(11)))
                full.append(x0 >= -180.0 and x1 <= 180.0)
        return d, full


@pytest.mark.parametrize("w", [179.9, 179.9025])     # 180 on a cell edge, and through a cell
def test_depth_grid_is_read_from_both_halves(w):
    f = OB.new_field((LAT + 0.01, LAT, w, w + 0.2), res_deg=0.005)
    g = Grid()
    depths, full = OB._grid_cells(g, f, None)
    assert len(depths) == len(full) == f.nx * f.ny
    assert all(-180.0 - 0.005 <= a < b <= 180.0 + 0.005 for a, b in g.asked), g.asked
    for c in range(f.nx):
        x0, x1 = f.w + c * f.res, f.w + (c + 1) * f.res
        if x1 <= 180.0 + 1e-9:
            want = min(Grid.depth(x0 + (x1 - x0) * k / 10.0) for k in range(11))
            assert depths[c] == want and full[c], c
        elif x0 >= 180.0 - 1e-9:
            want = min(Grid.depth(x0 - 360 + (x1 - x0) * k / 10.0) for k in range(11))
            assert depths[c] == want and full[c], c
        else:                          # the column across the line: both halves, never "full"
            assert depths[c] == 1.0 and not full[c], c
    # a shoal east of the line lands past 180 on the frame
    shoal_cols = [c for c in range(f.nx) if depths[c] == 1.0]
    assert any(f.w + c * f.res > 180.0 for c in shoal_cols)


def test_a_course_near_the_line_whose_pad_crosses_it(charts):
    """Marks at 179.0..179.6: the box's padding runs past 180. That box used to be refused (no
    chart across 180); now both halves are read and the field is a wrapped one."""
    chart = charts([])
    d = course((LAT, 179.0), [(LAT, 179.6)])
    base, _legs = OB.build_leg_fields(d, "c", O.course_bbox(d, "c"), source="enc",
                                      safety_depth=2.5)
    assert isinstance(base, OB.WrappedObstacleField) and base.depth == "ok"
    assert math.isclose(base.bbox[3], 180.1, abs_tol=1e-3)
    assert any(b[2] == -180.0 for b in chart.asked)
    r = route(d)
    assert r["safety"]["ok"] and "crosses_180" not in r, r["safety"]["problems"]

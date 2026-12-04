"""#440: follow-ups to the charts across 180° (#438 / #439).

  * a course near -180 whose padded box runs past it (west < -180, e.g. -180.4..-178.9): the map
    grid points the fields report at 179.8 move -360 onto the route's axis;
  * an island mark on a dateline chart is drawn where it blocks (its overlay longitude on the
    chart's frame, like the mask), and so are rounding barriers;
  * a race zone drawn across the line holds a mark given either way, so the Lab offers the
    right button (`_override_helps`). An ordinary zone and mark: the same answer as before.
No network: the shoreline and chart are the #438 stubs.
"""
import pytest

from app import optimizer as O
from app import routerun
from app.geo import obstacles as OB
from test_dateline_charts_438 import LAT, charts, course  # noqa: F401  (fixture)


# --- 1) the map grid near -180 ---------------------------------------------------------------------
def test_grid_points_near_minus_180_move_onto_the_route_axis():
    box = (11.0, 9.0, -180.4, -178.9)
    pts = [{"lat": 10.0, "lon": lon} for lon in (179.6, 179.8, -180.0, -179.5, -178.9)]
    out = routerun.on_route_frame(pts, box)
    assert [p["lon"] for p in out] == [-180.4, -180.2, -180.0, -179.5, -178.9]
    assert all(box[2] <= p["lon"] <= box[3] for p in out)


def test_wind_grid_near_minus_180():
    class Field:
        def sample_grid(self, t, step, bbox):
            return [{"lat": 10.0, "lon": lon, "tws": 10.0, "twd": 0.0, "confidence": 1.0}
                    for lon in (179.8, -179.6)]
    wg = routerun.wind_grid(Field(), (11.0, 9.0, -180.4, -178.9), 0, 3600)
    assert sorted({p["lon"] for fr in wg["frames"] for p in fr}) == [-180.2, -179.6]


@pytest.mark.parametrize("box", [(46.0, 43.0, -84.0, -81.0), (11.0, 9.0, -179.9, -170.0)])
def test_ordinary_boxes_still_unchanged(box):
    pts = [{"lat": 10.0, "lon": 179.8}, {"lat": 10.0, "lon": -82.0}]
    assert routerun.on_route_frame(pts, box) is pts


# --- 2) the island overlay -----------------------------------------------------------------------
def test_island_overlay_is_drawn_where_it_blocks(charts):  # noqa: F811
    charts([])
    d = course((LAT, 179.9), [(LAT + 0.1, -179.9)])
    d["courses"][0]["marks"].insert(0, {"name": "Rock", "type": "island", "lat": LAT,
                                        "lon": -179.95, "radius_nm": 0.3, "rounding": "none"})
    base, _legs = OB.build_leg_fields(d, "c", O.course_bbox(d, "c"), source="natural_earth")
    isl = base.geometry["islands"]
    assert len(isl) == 1 and isl[0]["lon"] == pytest.approx(180.05)
    assert base.blocked(isl[0]["lat"], isl[0]["lon"])
    # the course definition itself is untouched
    assert d["courses"][0]["marks"][0]["lon"] == -179.95


def test_island_overlay_on_an_ordinary_chart_is_as_given(charts):  # noqa: F811
    charts([])
    d = course((LAT, -83.0), [(LAT + 0.1, -82.5)])
    d["courses"][0]["marks"].insert(0, {"name": "Rock", "type": "island", "lat": LAT,
                                        "lon": -82.75, "radius_nm": 0.3, "rounding": "none"})
    base, _legs = OB.build_leg_fields(d, "c", O.course_bbox(d, "c"), source="natural_earth")
    assert [i["lon"] for i in base.geometry["islands"]] == [-82.75]


def test_rounding_barrier_overlay_on_the_frame():
    f = OB.new_field((LAT + 1, LAT - 1, 179.0, 181.0), res_deg=0.005)
    OB._add_barriers(f, [{"lat": LAT, "lon": -179.95, "radius_nm": 0.3, "transit_brg": 90.0,
                          "side": "port"}])
    (b,) = f.geometry["rounding_barriers"]
    assert b["lon"] == pytest.approx(180.05)


# --- 3) a zone across the line and the override button -------------------------------------------
ZONE = {"name": "Z", "type": "exclusion",
        "geometry": {"coordinates": [[[179.98, LAT - 0.03], [-179.98, LAT - 0.03],
                                      [-179.98, LAT + 0.03], [179.98, LAT + 0.03]]]}}


@pytest.mark.parametrize("lon", [179.99, -179.99, 180.01])
def test_override_not_offered_for_a_mark_in_a_zone_across_the_line(lon):
    d = {"zones": [ZONE], "courses": [{"id": "c"}]}
    marks = [(0, "M", LAT, lon)]
    assert O._override_helps(d, "c", "M", marks, []) is False
    # the same mark outside the zone: the override could help
    assert O._override_helps(d, "c", "M", [(0, "M", LAT + 0.1, lon)], []) is True


def test_rings_near_leaves_an_ordinary_zone_alone():
    ring = [(-82.0, 44.0), (-81.9, 44.0), (-81.9, 44.1), (-82.0, 44.1)]
    assert OB.rings_near([ring], -81.95)[0] is ring
    across = OB.rings_near(OB._zone_rings(ZONE["geometry"]), -179.99)[0]
    assert [round(x, 2) for x, _y in across] == [-180.02, -179.98, -179.98, -180.02]


def test_a_zone_across_180_doesnt_cover_greenwich():
    # Codex on #441: every corner of 179.98..-179.98 is within 180 of 0, yet it must stay at 180
    from app.geo import obstacles as OBS
    ring = [(179.98, -1.0), (-179.98, -1.0), (-179.98, 1.0), (179.98, 1.0)]
    near0 = OBS.rings_near([ring], 0.0)[0]
    assert min(abs(x) for x, _y in near0) > 170.0
    near180 = OBS.rings_near([ring], 179.99)[0]
    assert max(x for x, _y in near180) - min(x for x, _y in near180) < 1.0

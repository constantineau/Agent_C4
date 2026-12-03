"""#438 item 3: the map grids and the exports across 180°.

  * the route across 180° runs past 180 (#436) while the wind, current and wave fields sample in
    -180..180: the map's grid points move onto the route's axis, so the barbs draw beside the
    route, not on the other copy of the world. Any other box: unchanged;
  * GPX wants -180..180: a route point at 180.25 goes out as -179.75.
No network.
"""
import re

import pytest

from app import gpx, routerun

BOX = (11.0, 9.0, 178.5, 181.5)


class Field:
    """A field that samples like WindField.sample_grid across 180°: reports -180..180."""

    def sample_grid(self, t, step, bbox):
        return [{"lat": 10.0, "lon": lon, "tws": 10.0, "twd": 0.0, "confidence": 1.0,
                 "drift": 1.0, "set": 90.0, "hs": 1.0}
                for lon in (178.5, 179.5, -180.0, -179.0, -178.5)]


def test_wind_grid_points_sit_on_the_route_axis():
    wg = routerun.wind_grid(Field(), BOX, 0, 3600)
    lons = sorted({p["lon"] for fr in wg["frames"] for p in fr})
    assert lons == [178.5, 179.5, 180.0, 181.0, 181.5]
    assert wg["bbox"] == list(BOX)


def test_current_and_wave_grids_too():
    cg = routerun.current_grid(Field(), BOX, [0, 3600], 0.5)
    sg = routerun.wave_grid(Field(), BOX, [0, 3600], 0.5)
    for g in (cg, sg):
        assert all(BOX[2] <= p["lon"] <= BOX[3] for fr in g["frames"] for p in fr)


@pytest.mark.parametrize("box", [(46.0, 43.0, -84.0, -81.0), (11.0, 9.0, 170.0, 179.9),
                                 (11.0, 9.0, -179.9, -170.0)])
def test_other_boxes_unchanged(box):
    pts = [{"lat": 10.0, "lon": -179.0}, {"lat": 10.0, "lon": 179.0}, {"lat": 44.0, "lon": -82.0}]
    assert routerun.on_route_frame(pts, box) is pts


def test_wrapped_box_form_also_moves_points():
    pts = [{"lat": 10.0, "lon": -179.0}, {"lat": 10.0, "lon": 179.0}]
    assert [p["lon"] for p in routerun.on_route_frame(pts, (11.0, 9.0, 178.5, -178.5))] == \
        [181.0, 179.0]


def test_gpx_wraps_longitudes_past_180():
    bundle = {"race_id": "r", "recommended": "a", "variants": [{"id": "a", "route": {"path": [
        {"lat": 10.0, "lon": 179.9, "t": 0}, {"lat": 10.0, "lon": 180.25, "t": 60},
        {"lat": 10.0, "lon": 181.0, "t": 120}]}}]}
    text = gpx.bundle_gpx(bundle, marks=[{"name": "F", "lat": 10.0, "lon": -179.0}])
    lons = [float(x) for x in re.findall(r'lon="([-0-9.]+)"', text)]
    assert lons and all(-180.0 <= x <= 180.0 for x in lons)
    assert -179.75 in lons and 179.9 in lons and -179.0 in lons
    # an ordinary route is written as it was
    bundle["variants"][0]["route"]["path"] = [{"lat": 44.0, "lon": -82.123456, "t": 0},
                                              {"lat": 44.1, "lon": -82.0, "t": 60}]
    assert 'lon="-82.123456"' in gpx.bundle_gpx(bundle)

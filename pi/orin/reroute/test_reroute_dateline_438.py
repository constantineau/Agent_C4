"""#438 item 4: the Orin's re-route gets a chart across 180°.

The Lab builds the land-only chart for a course across 180° on the route's frame (west in
-180..180, east past 180). Aboard, what's left of the course may sit wholly east of the line
(-179.x), or still across it. Either way the carried chart is used: it covers the remaining
course 360° along, the boat's pocket opens at the boat, the land east of the line blocks, and the
race layer (here an exclusion zone) lands on the same frame. No network: a stub shoreline.

Runs in the Lab image: tools/ci/run.sh (REROUTE_BOAT is set there).
"""
import os
import sys
import tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
_tmp = tempfile.mkdtemp()
os.environ.setdefault("REROUTE_BOAT", "ci-boat")
os.environ["REROUTE_DIR"] = os.path.join(_tmp, "reroute")
os.environ["GRIB_CACHE"] = os.path.join(_tmp, "gribcache")
os.environ["PLUME_DIR"] = os.path.join(_tmp, "plume")
os.environ["INGESTED_DIR"] = os.path.join(_tmp, "ingested")
sys.path.insert(0, HERE)

import job  # noqa: E402
from app import orinassets  # noqa: E402
from app.geo import obstacles as geo  # noqa: E402

LAT = 10.0
BOAT = {"boat_id": "x", "draft_m": 2.0}
# land east of the line, on the way to the finish
LAND = [[(-179.95, LAT - 0.02), (-179.90, LAT - 0.02), (-179.90, LAT + 0.02),
         (-179.95, LAT + 0.02), (-179.95, LAT - 0.02)]]
ZONE = {"name": "Z", "type": "exclusion",
        "geometry": {"coordinates": [[[-179.86, LAT + 0.05], [-179.82, LAT + 0.05],
                                      [-179.82, LAT + 0.09], [-179.86, LAT + 0.09]]]}}


def definition():
    return {"race_id": "dl", "zones": [ZONE], "courses": [{
        "id": "c", "start": {"lat": LAT, "lon": 179.8},
        "marks": [{"name": "M1", "type": "mark", "lat": LAT + 0.1, "lon": -179.95}],
        "finish": {"points": [{"lat": LAT, "lon": -179.7}, {"lat": LAT, "lon": -179.6998}]}}]}


@pytest.fixture()
def chart(monkeypatch):
    def shore(b, cache_dir=None):
        n, s, w, e = b
        assert -180.0 <= w < e <= 180.0, b
        return {"land": [LAND] if w <= -179.9 and e >= -179.95 else [], "lakes": [], "islands": []}
    monkeypatch.setattr(geo.coastline, "ensure_global", lambda cache_dir=None: {})
    monkeypatch.setattr(geo.coastline, "layers_in_bbox", shore)
    geo._FIELD_CACHE.clear()
    ch, why = orinassets.build_chart(definition(), "c", BOAT, source="natural_earth")
    assert why is None, why
    assert ch["bbox"][2] < 180.0 < ch["bbox"][3]
    return ch


@pytest.mark.parametrize("boat_at,nxt", [((LAT + 0.02, 179.9), 1),      # still west of the line
                                         ((LAT + 0.05, -179.97), 2)])   # past it: all east
def test_carried_chart_across_180_is_used(chart, boat_at, nxt):
    full = definition()
    d, cid, _names = job.remaining_definition(full, "c", nxt, *boat_at)
    field, note = job.load_obstacles(d, cid, full, "c", BOAT, chart=chart)
    assert note is None, note
    assert isinstance(field, geo.WrappedObstacleField)
    # the land east of the line, either longitude
    assert field.blocked(LAT, -179.925) and field.blocked(LAT, 180.075)
    # the race's zone, on the same frame
    assert field.blocked(LAT + 0.07, -179.84) and field.blocked(LAT + 0.07, 180.16)
    # the boat's pocket (it is where it is) and open water elsewhere
    assert not field.blocked(*boat_at)
    assert not field.blocked(LAT - 0.1, -179.8)


def test_chart_not_covering_the_rest_is_still_refused(chart):
    full = definition()
    d, cid, _names = job.remaining_definition(full, "c", 2, LAT, -178.0)   # far east of the chart
    _field, note = job.load_obstacles(d, cid, full, "c", BOAT, chart=chart)
    assert note == job.NO_COVER

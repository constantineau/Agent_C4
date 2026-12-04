"""#440: the Orin's "boat in zone" check across 180°.

A race zone drawn across the line (179.98 .. -179.98) holds the boat, or a mark still to sail,
given as 179.99, -179.99 or 180.01. An ordinary zone answers as before.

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

LAT = 10.0


def definition(zone_ring, mark_lon=-179.5):
    return {"race_id": "dl",
            "zones": [{"name": "Z", "type": "exclusion", "geometry": {"coordinates": [zone_ring]}}],
            "courses": [{"id": "c", "start": {"lat": LAT, "lon": 179.5},
                         "marks": [{"name": "M1", "type": "mark", "lat": LAT, "lon": mark_lon}],
                         "finish": {"points": [{"lat": LAT + 0.5, "lon": -179.0},
                                               {"lat": LAT + 0.5, "lon": -178.9998}]}}]}


ACROSS = [[179.98, LAT - 0.03], [-179.98, LAT - 0.03], [-179.98, LAT + 0.03],
          [179.98, LAT + 0.03]]


@pytest.mark.parametrize("lon", [179.99, -179.99, 180.01])
def test_boat_in_a_zone_across_the_line(lon):
    assert job.boat_in_no_go(definition(ACROSS), "c", LAT, lon) == job.BOAT_IN_ZONE


@pytest.mark.parametrize("lon", [179.99, -179.99])
def test_mark_in_a_zone_across_the_line(lon):
    why = job.boat_in_no_go(definition(ACROSS, mark_lon=lon), "c", LAT + 0.2, 179.5)
    assert why and "M1" in why


def test_boat_outside_the_zone():
    assert job.boat_in_no_go(definition(ACROSS), "c", LAT + 0.1, -179.99) is None
    assert job.boat_in_no_go(definition(ACROSS), "c", LAT, 179.9) is None


def test_ordinary_zone_unchanged():
    ring = [[-82.0, 44.0], [-81.9, 44.0], [-81.9, 44.1], [-82.0, 44.1]]
    d = definition(ring, mark_lon=-81.5)
    assert job.boat_in_no_go(d, "c", 44.05, -81.95) == job.BOAT_IN_ZONE
    assert job.boat_in_no_go(d, "c", 44.05, -81.8) is None

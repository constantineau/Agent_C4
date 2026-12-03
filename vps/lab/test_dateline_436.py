"""#436: routing across the 180° line, beyond the wind layer #435 fixed.

  * `course_bbox` gives the small box over the line (marks at 179 and -179 → 178.5..181.5), not a
    box round the whole globe; every other course's box is unchanged;
  * the router runs a course across 180° on one continuous longitude axis: the same course moved
    to 0° takes the same time, and the path never jumps 360°;
  * it does so through a real WindField from a whole-globe frame, cropped the way a fetch crops it;
  * the charts don't work across 180° yet: the obstacle field says land failed (never "checked
    open water"), and the route says so in plain words;
  * wave and model-area lookups compare wrapped longitudes; the NOMADS subset asks for one rising
    span (leftlon 178, rightlon 182: the wrapped 178/-178 form comes back empty);
  * `grib._bilinear` samples (lon, lat)-ordered arrays as its docstring says.
Steady wind, an injected polar, no network.
"""
import math

import numpy as np
import pytest

from app import optimizer as O
from app import wave as W
from app.geo import obstacles as OB
from app.wind import grib, models
from app.wind.windfield import WindField
import optval_fixtures as F

LAT = 10.0
T0 = 1_800_000_000.0


def course(start, marks):
    return F.course(marks, start=start)


def dlon(nm, lat=LAT):
    return nm / (60.0 * math.cos(math.radians(lat)))


def wrap(lon):
    return ((lon + 180.0) % 360.0) - 180.0


# --- the box -------------------------------------------------------------------------------------
def test_bbox_across_180_is_the_small_box():
    d = course((LAT, 179.0), [(LAT + 0.2, -179.0)])
    n, s, w, e = O.course_bbox(d, "c")
    assert (w, e) == pytest.approx((178.5, 181.5), abs=1e-3)   # the finish line is 0.0002 wide
    assert grib.crosses_180((n, s, w, e))
    # the other way round: start at -179, mark at 179
    _n, _s, w, e = O.course_bbox(course((LAT, -179.0), [(LAT, 179.0)]), "c")
    assert (w, e) == pytest.approx((178.5, 181.5), abs=1e-3)
    # three marks either side
    _n, _s, w, e = O.course_bbox(course((LAT, 178.0), [(LAT, -179.5), (LAT, 179.5)]), "c")
    assert (w, e) == pytest.approx((177.5, 181.0), abs=1e-3)


@pytest.mark.parametrize("lons", [(-83.0, -82.0), (-1.0, 1.0), (170.0, 179.9), (-179.9, -170.0),
                                  (-90.0, 89.9)])
def test_bbox_unchanged_off_the_line(lons):
    d = course((LAT, lons[0]), [(LAT + 0.1, lons[1])])
    _n, _s, w, e = O.course_bbox(d, "c")
    assert w == min(lons) - 0.5
    assert e == pytest.approx(max(lons) + 0.5, abs=1e-3)


def test_marks_unwrap_only_across_180():
    normal = [(0, "S", LAT, -83.0), (1, "M", LAT, -82.0)]
    assert O._unwrap_marks(normal) is normal
    across = O._unwrap_marks([(0, "S", LAT, 179.9), (1, "M", LAT, -179.9), (2, "F", LAT, 179.95)])
    assert [round(m[3], 6) for m in across] == [179.9, 180.1, 179.95]


# --- the route -----------------------------------------------------------------------------------
def _beat(lon0, wf, **kw):
    """A beat to a mark 4 nm at 045 from (LAT, lon0), then a run back: crosses 180 from 179.97."""
    m = (LAT + 4 * math.cos(math.radians(45)) / 60.0, lon0 + dlon(4 * math.sin(math.radians(45))))
    d = course((LAT, lon0), [(m[0], wrap(m[1])), (LAT, wrap(lon0))])
    return O.optimize_course(d, "c", T0, wf, polar=F.polar("keelboat"), emit_exploration=False,
                             resolution="fine", time_budget_s=120, **kw)


def _check_continuous(r, lo, hi):
    lons = [p["lon"] for p in r["path"]]
    assert all(abs(b - a) < 0.05 for a, b in zip(lons, lons[1:])), "path jumps"
    assert lo <= min(lons) and max(lons) <= hi, (min(lons), max(lons))


def test_route_across_180_takes_the_same_time_as_at_0():
    wind = F.steady(12.0, 0.0)
    near0 = _beat(-0.03, wind, avoid=False)
    across = _beat(179.97, wind, avoid=False)
    assert all(leg["reached"] for leg in near0["legs"] + across["legs"])
    t0 = near0["finish_epoch"] - T0
    t1 = across["finish_epoch"] - T0
    print(f"near 0°: {t0 / 3600:.4f} h, across 180°: {t1 / 3600:.4f} h")
    assert abs(t1 - t0) <= 0.002 * t0
    assert near0["total_tacks"] == across["total_tacks"]
    _check_continuous(across, 179.9, 180.2)
    assert across.get("crosses_180") is True and "crosses_180" not in near0
    assert O.CROSSES_180 in across["warnings"]
    assert O.CROSSES_180 not in near0["warnings"]


def _globe_field(bbox, tws_kn=12.0, twd=0.0):
    """A WindField from a whole-globe 0..360 steady frame, normalised and cropped like a fetch."""
    lat = np.arange(-30.0, 30.01, 0.5)
    lon = np.arange(0.0, 360.0, 0.5)
    ms = tws_kn / 1.943844
    u = np.full((lat.size, lon.size), -ms * math.sin(math.radians(twd)))
    v = np.full((lat.size, lon.size), -ms * math.cos(math.radians(twd)))
    la, lo, u, v = grib._ascending_lon(lat, grib._norm_lon(lon), u, v)
    frames = [grib.GribFrame("gfs", "det", T0 + k * 6 * 3600, la, lo, u, v, True).crop(bbox)
              for k in range(3)]
    return WindField({("gfs", "det"): frames}, [{"model": "gfs"}], bbox, T0, T0 + 12 * 3600)


def test_route_across_180_through_a_real_windfield():
    d_across = course((LAT, 179.97), [(LAT + 0.05, -179.95)])
    d_zero = course((LAT, -0.03), [(LAT + 0.05, 0.05)])
    out = []
    for d in (d_zero, d_across):
        bbox = O.course_bbox(d, "c")
        wf = _globe_field(bbox)
        assert wf.wind_at(LAT, bbox[2] + 0.6, T0) is not None
        r = O.optimize_course(d, "c", T0, wf, polar=F.polar("keelboat"), avoid=False,
                              emit_exploration=False, resolution="fine", time_budget_s=120)
        assert all(leg["reached"] for leg in r["legs"]), r.get("incomplete")
        out.append(r)
    t0, t1 = (r["finish_epoch"] - T0 for r in out)
    print(f"WindField near 0°: {t0 / 3600:.4f} h, across 180°: {t1 / 3600:.4f} h")
    assert abs(t1 - t0) <= 0.002 * t0
    _check_continuous(out[1], 179.9, 180.1)
    # the wind is the frame's (12 kn from the north), on both sides of the line
    wf = _globe_field(O.course_bbox(d_across, "c"))
    for lon in (179.99, 180.01, -179.99):
        tws, twd = wf.wind_at(LAT, lon, T0)
        assert abs(tws - 12.0) < 0.01 and min(twd, 360 - twd) < 0.01


def test_charts_across_180_say_land_not_checked():
    d = course((LAT, 179.97), [(LAT + 0.05, -179.95)])
    bbox = O.course_bbox(d, "c")
    base, legs = OB.build_leg_fields(d, "c", bbox)
    assert base.land == "failed" and not base.active and base.land_error
    assert legs == [base]
    r = O.optimize_course(d, "c", T0, F.steady(12.0, 0.0), polar=F.polar("keelboat"),
                          emit_exploration=False, resolution="fine", time_budget_s=120)
    assert r["obstacles"]["land"] == "failed"
    assert r["degraded"] and r["warnings"][:2] == [O.CROSSES_180, O.LAND_FAILED]
    assert all(leg["reached"] for leg in r["legs"])


# --- sea and model lookups ----------------------------------------------------------------------
def test_wave_lookup_wraps():
    lat2d, lon2d = np.meshgrid(np.arange(9.0, 11.01, 0.5), np.array([179.0, 179.5, -180.0, -179.5]),
                               indexing="ij")
    hs = np.tile(np.array([1.0, 1.5, 2.0, 2.5]), (lat2d.shape[0], 1))
    wv = W.GLWUWave(lat2d, lon2d, [(T0, hs), (T0 + 3600, hs)], {})
    assert wv.wave_at(LAT, 180.4, T0) == pytest.approx(2.5)       # = -179.6: the -179.5 cell
    assert wv.wave_at(LAT, -179.6, T0) == wv.wave_at(LAT, 180.4, T0)
    assert wv.wave_at(LAT, 179.9, T0) == pytest.approx(2.0)       # nearest is -180 across the line


def test_model_area_takes_an_unwrapped_lon():
    class Regional(models.ModelSource):
        name = "regional-test"
        coverage = (-50.0, 0.0, -180.0, -170.0)
    assert Regional().covers_point(-40.0, 185.0)
    assert not Regional().covers_point(-40.0, 175.0)


def test_nomads_subset_asks_one_rising_span():
    for bbox in ((1.0, -1.0, 178.0, -178.0), (1.0, -1.0, 178.0, 182.0)):
        q = models._nomads_qs("filter_gfs_0p25.pl", "f", "/d", bbox)
        assert "leftlon=178.0" in q and "rightlon=182.0" in q, q
    q = models._nomads_qs("filter_gfs_0p25.pl", "f", "/d", (45.0, 43.0, -83.5, -80.5))
    assert "leftlon=-83.5" in q and "rightlon=-80.5" in q
    import datetime
    url = W._gfswave_url(datetime.datetime(2026, 1, 1), 0, (-1.0, 1.0, 178.0, -178.0), "global.0p16")
    assert "leftlon=178.0" in url and "rightlon=182.0" in url


# --- grib._bilinear ------------------------------------------------------------------------------
def test_bilinear_reads_lon_lat_ordered_arrays():
    lats = np.array([40.0, 41.0, 42.0])
    lons = np.array([-83.0, -82.0, -81.0, -80.0])
    U = lons[None, :] + 100.0 * lats[:, None]       # u = lon + 100·lat: bilinear is exact
    V = -U
    want = -81.5 + 100.0 * 40.25
    for u, v in ((U, V), (U.T, V.T)):                # (lat, lon) and (lon, lat) order
        got = grib._bilinear(lats, lons, u, v, 40.25, -81.5)
        assert got == pytest.approx((want, -want)), u.shape
    # descending lats, (lon, lat) order
    got = grib._bilinear(lats[::-1], lons, U[::-1].T, V[::-1].T, 40.25, -81.5)
    assert got == pytest.approx((want, -want))
    # a frame built (lon, lat) samples the same through GribFrame
    f = grib.GribFrame("gfs", "det", T0, lats, lons, U.T.copy(), V.T.copy(), True)
    assert f.sample_uv(40.25, -81.5) == pytest.approx((want, -want))


def test_a_square_crop_of_a_lon_lat_frame_samples_right():
    # Codex on #437: a (4 lon, 3 lat) frame cropped to 3x3 was read as (lat, lon)
    lats = np.array([40.0, 41.0, 42.0])
    lons = np.array([-83.0, -82.0, -81.0, -80.0])
    U = lons[None, :] + 100.0 * lats[:, None]
    f = grib.GribFrame("gfs", "det", T0, lats, lons, U.T.copy(), (-U).T.copy(), True)
    c = f.crop((42.0, 40.0, -82.5, -79.5), pad_deg=0.0)      # lons -82, -81, -80: 3x3
    assert c.u.shape == (3, 3) and c.lon.size == 3
    want = -81.5 + 100.0 * 40.25
    assert c.sample_uv(40.25, -81.5) == pytest.approx((want, -want))


def test_a_course_wider_than_half_the_globe_is_not_wrapped():
    # Codex on #437: -170, 0, 170 has no short way across 180; wrapping made a 190 deg first leg
    from app import optimizer as OPT
    assert OPT._lon_span([-170.0, 0.0, 170.0]) == (-170.0, 170.0)
    marks = [(0, "a", 0.0, -170.0), (1, "b", 0.0, 0.0), (2, "c", 0.0, 170.0)]
    assert OPT._unwrap_marks(marks) == marks
    assert OPT._lon_span([179.0, -179.0]) == (179.0, 181.0)          # the short crossing still wraps

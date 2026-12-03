"""#434 item 1: a series past its own frames drops out while another series covers the time.

Before, a series kept blending its edge frame for up to one frame step outside its own span, beside
models that really covered that hour (hourly HRRR ending at +6 h still fed its +6 h wind into +7 h
next to GFS), while the debrief called the race fully covered. Now the one-step tolerance only
applies when no series covers the time inside its own frames. No network: frames are in memory.
"""
import numpy as np
import pytest

from app.wind import grib
from app.wind.windfield import WindField

T0 = 1_800_000_000.0
H = 3600.0
LAT = np.arange(43.0, 45.01, 0.25)
LON = np.arange(-83.5, -80.49, 0.25)
NARROW_LON = np.arange(-81.5, -80.49, 0.25)          # misses -82.0


def series(model, first_h, last_h, step, u, v, lon=LON):
    return [grib.GribFrame(model, "det", T0 + k * H, LAT, lon, np.full((LAT.size, lon.size), u),
                           np.full((LAT.size, lon.size), v), True)
            for k in range(first_h, last_h + 1, step)]


def field(**named):
    return WindField({(m, "det"): fr for m, fr in named.items()},
                     [{"model": m} for m in named], (45, 43, -83.5, -80.5), T0, T0 + 48 * H)


HRRR6 = series("hrrr", 0, 6, 1, 6.0, 0.0)            # from the west, ends +6 h
GFS = series("gfs", 0, 48, 3, 0.0, -6.0)             # from the north, to +48 h


def test_inside_both_spans_blend():
    d = field(hrrr=HRRR6, gfs=GFS).detail_at(44.0, -82.0, T0 + 5 * H)
    assert d["models"] == ["gfs", "hrrr"] and not d.get("held")


@pytest.mark.parametrize("h", [6.5, 6.99])
def test_past_its_end_drops_beside_a_covering_model(h):
    d = field(hrrr=HRRR6, gfs=GFS).detail_at(44.0, -82.0, T0 + h * H)
    assert d["models"] == ["gfs"] and d["n_samples"] == 1 and not d.get("held")
    assert abs(((d["twd"] + 180) % 360) - 180) < 1.0     # GFS's northerly, not pulled west


def test_at_its_last_frame_still_counts():
    d = field(hrrr=HRRR6, gfs=GFS).detail_at(44.0, -82.0, T0 + 6 * H)
    assert d["models"] == ["gfs", "hrrr"]


def test_before_its_start_drops_beside_a_covering_model():
    late = series("hrrr", 6, 12, 1, 6.0, 0.0)
    d = field(hrrr=late, gfs=GFS).detail_at(44.0, -82.0, T0 + 5.5 * H)
    assert d["models"] == ["gfs"] and not d.get("held")


def test_tolerance_kept_when_nothing_else_covers():
    # GFS alone ends +48 h: within one step past it, it is still a forecast (not held)
    d = field(gfs=GFS).detail_at(44.0, -82.0, T0 + 49 * H)
    assert d["models"] == ["gfs"] and not d.get("held")


def test_two_models_both_just_past_their_ends_both_count():
    a = series("hrrr", 0, 6, 1, 6.0, 0.0)
    b = series("gfs", 0, 6, 3, 0.0, -6.0)
    d = field(hrrr=a, gfs=b).detail_at(44.0, -82.0, T0 + 6.5 * H)
    assert d["models"] == ["gfs", "hrrr"] and not d.get("held")


def test_covering_model_off_the_position_does_not_hide_the_edge():
    # GFS covers +6.5 h in time but its grid misses the boat: HRRR's one-step tolerance stands
    off = series("gfs", 0, 48, 3, 0.0, -6.0, lon=NARROW_LON)
    d = field(hrrr=HRRR6, gfs=off).detail_at(44.0, -82.0, T0 + 6.5 * H)
    assert d is not None and d["models"] == ["hrrr"] and not d.get("held")


def test_past_every_model_still_held():
    d = field(hrrr=HRRR6, gfs=GFS).detail_at(44.0, -82.0, T0 + 60 * H)
    assert d["held"] is True and d["models"] == ["gfs"]


# ---- #434 item 2: races across 180° longitude ---------------------------------------------------
from app.wind import archive as AR  # noqa: E402
from app.wind import models as MD  # noqa: E402

BOX = (-17.0, -19.0, 178.0, -178.0)       # Fiji-ish box, written wrapped (w > e)
GLAT = np.array([-16.0, -17.0, -18.0, -19.0, -20.0])


def globe(lon):
    """A whole-globe frame whose u is the (normalised) longitude itself, v the latitude."""
    u = np.tile(grib._norm_lon(lon), (GLAT.size, 1))
    v = np.tile(GLAT[:, None], (1, lon.size))
    return u, v


@pytest.mark.parametrize("raw", [np.arange(0.0, 360.0, 0.5),            # GFS layout 0..359.5
                                 np.arange(-180.0, 180.0, 0.5)])        # already -180..179.5
@pytest.mark.parametrize("box", [BOX, (-17.0, -19.0, 178.0, 182.0)])    # wrapped or unwrapped
def test_crop_across_180_gives_one_ascending_axis(raw, box):
    lon = grib._norm_lon(raw)
    u, v = globe(raw)
    lat2, lon2, u2, v2 = grib._ascending_lon(GLAT, lon, u, v)
    f = grib.GribFrame("gfs", "det", T0, lat2, lon2, u2, v2, True).crop(box)
    assert np.all(np.diff(f.lon) > 0)
    assert f.lon.min() < 178.0 and f.lon.max() > 182.0                 # spans the line
    assert f.lon.size < 30                                              # really cropped
    for q in (179.5, 180.0, -179.5, -178.5, 181.5):                    # grid nodes
        got = f.sample_uv(-18.0, q)[0]                                  # 180 and -180 alike
        assert (got + 180.0) % 360.0 - 180.0 == pytest.approx((q + 180.0) % 360.0 - 180.0)
    assert f.sample_uv(-18.5, 179.9)[1] == pytest.approx(-18.5)
    assert f.sample_uv(-18.0, 0.0) is None                              # far off the crop


def test_crop_across_180_lon_by_lat_layout():
    raw = np.arange(0.0, 360.0, 1.0)
    u, v = globe(raw)
    f = grib.GribFrame("gfs", "det", T0, GLAT, raw, u.T.copy(), v.T.copy(), True).crop(BOX)
    assert np.all(np.diff(f.lon) > 0) and f.u.shape == (f.lon.size, f.lat.size)
    assert list(f.u[:, 0]) == [178.0, 179.0, 180.0, -179.0, -178.0, -177.0][:f.lon.size] or \
        f.u[list(f.lon).index(181.0), 0] == pytest.approx(-179.0)


def test_curvilinear_nearest_across_180():
    lat2d, lon2d = np.meshgrid(GLAT, np.array([179.0, 179.5, -180.0, -179.5]), indexing="ij")
    u = lon2d.copy()
    f = grib.GribFrame("x", "det", T0, lat2d, lon2d, u, np.zeros_like(u), False)
    assert f.sample_uv(-18.0, 179.9)[0] == pytest.approx(-180.0)
    assert f.sample_uv(-18.0, -179.6)[0] == pytest.approx(-179.5)


def test_windfield_across_180():
    raw = np.arange(0.0, 360.0, 0.5)
    u, v = globe(raw)
    lat2, lon2, u2, v2 = grib._ascending_lon(GLAT, grib._norm_lon(raw), u * 0 + 5.0, v * 0)
    frames = [grib.GribFrame("gfs", "det", T0 + k * 3 * H, lat2, lon2, u2, v2, True).crop(BOX)
              for k in range(3)]
    wf = WindField({("gfs", "det"): frames}, [{"model": "gfs"}], BOX, T0, T0 + 6 * H)
    for q in (179.0, -179.0, 180.0, 181.0):
        d = wf.detail_at(-18.0, q, T0 + 2 * H)
        assert d and d["twd"] == pytest.approx(270.0) and not d.get("held")
    pts = wf.sample_grid(T0, 1.0)
    lons = sorted({p["lon"] for p in pts})
    assert lons and all(-180.0 <= x < 180.0 for x in lons) and 179.0 in lons and -179.0 in lons


def test_model_areas_across_180():
    hrrr = MD.MODELS["hrrr"]
    assert not hrrr.covers_bbox(BOX)                                    # US-only model: not here
    assert MD.MODELS["gfs"].covers_bbox(BOX)
    assert not AR._inside(BOX, (21.0, 53.0, -134.0, -60.0))             # a regional area: no
    assert AR._inside(BOX, None)
    assert AR.analysis_source(BOX)["cls"] is AR.ArchiveGFS
    # a regional area that does touch the line on the far side still counts as overlapping
    src = MD.ModelSource.__new__(MD.ModelSource)
    src.coverage = (-25.0, -10.0, -179.0, -170.0)
    assert MD.ModelSource.covers_bbox(src, BOX)


def test_api_grid_across_180_asks_normalised_longitudes():
    icon = MD.MODELS["icon"]
    lats, lons = icon._grid(BOX)
    assert lons[0] == pytest.approx(178.0) and lons[-1] >= 182.0 and np.all(np.diff(lons) > 0)


# ---- #434 item 4: the debrief's forecast gap is per model step ----------------------------------
import datetime as _dt  # noqa: E402

from app import judge as JD  # noqa: E402

CYC = _dt.datetime(2026, 7, 1, 0, tzinfo=_dt.timezone.utc)


class _Fr:
    def __init__(self, t):
        self.valid_time = t


class _WF:
    loaded = True

    def __init__(self, **by_model):          # model -> forecast hours from CYC
        c0 = CYC.timestamp()
        self.series = {(m, "det"): [_Fr(c0 + f * H) for f in fh] for m, fh in by_model.items()}
        self.meta = [{"model": m, "cycle": CYC.strftime("%Y-%m-%d %HZ")} for m in by_model]


def _gap(wf, f0, f1):
    c0 = CYC.timestamp()
    return JD._coverage_gap(wf, c0 + f0 * H, c0 + f1 * H, JD.FORECAST_MAX_GAP_S, per_model=True)


def test_ecmwf_six_hourly_past_f144_is_no_hole():
    wf = _WF(ecmwf=list(range(138, 145, 3)) + list(range(150, 181, 6)))
    assert _gap(wf, 140, 175) is None
    assert JD._covers(wf, "forecast", CYC.timestamp() + 140 * H, CYC.timestamp() + 175 * H)
    # the flat 3 h rule (analyses / the old forecast rule) still calls it a gap
    assert JD._coverage_gap(wf, CYC.timestamp() + 140 * H, CYC.timestamp() + 175 * H,
                            JD.FORECAST_MAX_GAP_S) == "gap"


def test_ecmwf_missing_a_frame_before_f144_is_still_a_hole():
    wf = _WF(ecmwf=[0, 3, 9, 12])                                   # f6 missing, 3-hourly here
    assert _gap(wf, 0, 12) == "gap"


def test_ecmwf_missing_a_six_hourly_frame_is_a_hole():
    wf = _WF(ecmwf=[150, 156, 168, 174])                            # f162 missing
    assert _gap(wf, 150, 174) == "gap"


def test_gfs_stays_three_hourly():
    assert _gap(_WF(gfs=[0, 3, 6, 9, 12]), 0, 12) is None
    assert _gap(_WF(gfs=[0, 3, 9, 12]), 0, 12) == "gap"


def test_unknown_model_or_cycle_uses_the_flat_rule():
    wf = _WF(mystery=[0, 6, 12])
    assert _gap(wf, 0, 12) == "gap"
    wf = _WF(ecmwf=[150, 156, 162])
    wf.meta = [{"model": "ecmwf", "cycle": "open-meteo"}]
    assert _gap(wf, 150, 162) == "gap"


def test_two_models_pooled_holes_still_caught():
    # GFS ends f6, ECMWF from f12: 6-12 is in nobody's span
    assert _gap(_WF(gfs=[0, 3, 6], ecmwf=[12, 15]), 0, 15) == "gap"

"""#473 / Codex on #487: the re-route's weather window and downloads stay boat-sized.

A long course could size the Orin's window past 72 h when the cache "reached" further. One stray
long-range file (a lone GFS f240) must not count: only an unbroken cached series does. And
whatever the window, live downloads stop at REROUTE_DOWNLOAD_H (72 h).

No network: cache files are written by hand, the model's fetch is counted.
"""
import datetime as dt
import os
import sys
import tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
_tmp = tempfile.mkdtemp()
os.environ["GRIB_CACHE"] = os.path.join(_tmp, "gribcache")
os.environ["REROUTE_DIR"] = os.path.join(_tmp, "reroute")
os.environ.setdefault("REROUTE_BOAT", "ci-boat")
os.environ["INGESTED_DIR"] = os.path.join(_tmp, "ingested")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "plume"))

import job  # noqa: E402
import orin_weather as W  # noqa: E402
from app.wind import models  # noqa: E402

H = 3600.0
CYCLE = dt.datetime(2026, 11, 1, 12, tzinfo=dt.timezone.utc)
NOW = CYCLE.timestamp() + 5 * H
BOX = (46.0, 43.0, -84.0, -81.0)
NET = []


class CountingGFS(models.GFS):
    def fetch(self, cycle, fhr, member, bbox, timeout=60):
        NET.append(fhr)
        return None


GFS = CountingGFS()


def _cache(fhrs, cycle=CYCLE):
    for f in fhrs:
        p = GFS._cache_path(cycle, f, "det", BOX)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b"GRIB" + b"0" * 200)


def _course(nm):
    return {"race_id": "w", "name": "W", "zones": [], "courses": [{
        "id": "c", "start": {"lat": 44.0, "lon": -82.5}, "marks": [],
        "finish": {"points": [{"lat": 44.0 + nm / 60.0, "lon": -82.5}]}}]}


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    import shutil
    shutil.rmtree(models.CACHE, ignore_errors=True)
    monkeypatch.setitem(models.MODELS, "gfs", GFS)
    NET.clear()


def test_a_stray_long_range_file_does_not_widen_the_window():
    _cache(list(range(0, 49, 3)) + [240])              # 0..48 h, then a lone f240
    assert W.cached_until(["gfs"], BOX, now=NOW) == CYCLE.timestamp() + 48 * H
    h = job.window_hours(_course(600), "c", None, ["gfs"], BOX, [], NOW)
    assert h == job.DOWNLOAD_H                          # the 72 h default, not 235 h


def test_an_unbroken_cached_series_does_count():
    _cache(list(range(0, 121, 3)) + list(range(126, 241, 6)))
    assert W.cached_until(["gfs"], BOX, now=NOW) == CYCLE.timestamp() + 240 * H
    h = job.window_hours(_course(1000), "c", None, ["gfs"], BOX, [], NOW)   # ~320 h at 5 kn
    assert h == pytest.approx((CYCLE.timestamp() + 240 * H - NOW) / H)     # to the cache's end


def test_a_series_starting_after_now_does_not_count():
    _cache(range(12, 49, 3))                            # first frame at 24:00Z, now is 17:00Z
    assert W.cached_until(["gfs"], BOX, now=NOW) is None


def test_live_downloads_stop_at_the_download_cap():
    until = NOW + job.DOWNLOAD_H * H
    src = W.GribSource(GFS, W.Budget(True), BOX, NOW, NOW + 200 * H, download_until=until)
    src.fetch(CYCLE, 30, "det", BOX)                    # near-term: asked for
    src.fetch(CYCLE, 150, "det", BOX)                   # past the cap: not asked for
    assert NET == [30]
    _cache([150])
    assert src.fetch(CYCLE, 150, "det", BOX)            # but read from the cache when aboard


def test_an_open_meteo_model_requests_no_more_than_the_cap():
    asked = []

    class FakeApi:
        name, priority, kind = "rrfs", 1.0, "deterministic"

        def load_series(self, bbox, t_start, t_end, on_progress=None):
            asked.append((t_start, t_end))
            return {}, {"model": "rrfs"}

    src = W.ApiSource(FakeApi(), W.Budget(True), download_until=NOW + job.DOWNLOAD_H * H)
    src.load_series(BOX, NOW, NOW + 200 * H)           # cached GFS widened the window to 200 h
    assert asked == [(NOW, NOW + job.DOWNLOAD_H * H)]
    asked.clear()
    W.ApiSource(FakeApi(), W.Budget(True)).load_series(BOX, NOW, NOW + 30 * H)
    assert asked == [(NOW, NOW + 30 * H)]              # no cap given: the window as asked

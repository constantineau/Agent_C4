"""#581: Find route shows each weather model's newest run and its age before any route exists.
GET /api/models adds "cycle" (UTC) per model: the run a route would ask for now, from the
model's own clock rule (cycle hours + posting lag). No download, no network.
"""
import datetime as dt

import pytest
from freezegun import freeze_time

from app import main
from app.wind import models as M

NOW = "2026-12-24 16:30:00"


@freeze_time(NOW)
def test_every_model_gets_its_newest_run():
    got = main.models()["models"]
    assert set(got) == set(M.available_models())
    now = dt.datetime(2026, 12, 24, 16, 30, tzinfo=dt.timezone.utc)
    for name, info in got.items():
        assert info["cycle"] == M.MODELS[name].pick_cycle(now).strftime("%Y-%m-%dT%H:%MZ"), name
        run = dt.datetime.strptime(info["cycle"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc)
        assert run <= now and now - run < dt.timedelta(hours=36), (name, info["cycle"])


@freeze_time(NOW)
def test_the_old_fields_stay():
    got = main.models()
    assert got["default"] == list(M.DEFAULT_MODELS)
    for name, info in M.available_models().items():
        assert {k: got["models"][name][k] for k in info} == info


def test_a_model_without_a_clock_rule_just_has_no_cycle(monkeypatch):
    class NoClock:
        def pick_cycle(self):
            raise RuntimeError("no rule")
    monkeypatch.setitem(M.MODELS, "gfs", NoClock())
    out = main._with_cycles({"gfs": {"kind": "deterministic"}})
    assert out == {"gfs": {"kind": "deterministic"}}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))

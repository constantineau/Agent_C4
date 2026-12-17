"""#438 item 1: the other boat-profile writers merge their own keys under the save lock.

The sail config (reef points) used to read the active boat, edit it and save the whole profile, so
an edit landing at the same time (a Draft change) could be overwritten by a stale copy. Now it
merges only its keys, read and write under one lock. #544 retired the jib change-down editor and
the Code 0 band edit (the sail chart's now). No network: a temp boat library.
"""
import json
import os
import shutil
import tempfile
import threading
import time

import pytest

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
HERE = os.path.dirname(os.path.abspath(__file__))

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, boats, main  # noqa: E402

JIB = {"jib_crossovers": [{"sail": "J1", "tws_max": 11}, {"sail": "J2", "tws_min": 11,
                                                            "tws_max": 17},
                          {"sail": "J3", "tws_min": 17}]}
SC = {"code0": {"enabled": True, "tws_max": 9, "twa_min": 50, "twa_max": 100},
      "main_reefs": {"r1_tws_kn": 20, "r1_a3_slot_tws_kn": 16}}


@pytest.fixture()
def lab(monkeypatch):
    root = tempfile.mkdtemp(dir=_tmp)
    monkeypatch.setattr(boats, "EDITED_DIR", os.path.join(root, "edited"))
    monkeypatch.setattr(boats, "BUNDLED_DIR", os.path.join(root, "bundled"))
    monkeypatch.setattr(boats, "active_id", lambda: "bravo")
    os.makedirs(boats.BUNDLED_DIR)
    shutil.copy(os.path.join(HERE, "testdata", "boats", "bravo.json"), boats.BUNDLED_DIR)
    c = TestClient(main.app)
    c.headers.update({"Authorization": "Bearer " + auth.issue_token()})
    return c


def stored(bid="bravo"):
    with open(os.path.join(boats.EDITED_DIR, f"{bid}.json")) as f:
        return json.load(f)


def test_retired_jib_crossovers_save_nothing(lab):
    """#544: the jib change-downs are the chart's; the old editor answers 410 and saves nothing."""
    r = lab.post("/api/boats/jib-crossovers", json=JIB)
    assert r.status_code == 410 and "sail chart" in r.json()["detail"]
    assert not os.path.exists(os.path.join(boats.EDITED_DIR, "bravo.json"))


def test_sail_config_merges_reefs_only(lab):
    before = boats.get_boat("bravo")
    r = lab.post("/api/boats/sail-config", json={"main_reefs": SC["main_reefs"]})
    assert r.status_code == 200 and r.json()["saved"], r.text
    d = stored()
    assert d["main_reefs"] == SC["main_reefs"]
    for k, v in before.items():
        if k != "main_reefs":
            assert d[k] == v, k


def test_sail_config_refuses_a_code0_band(lab):
    """#544: the Code 0 band is the chart's Code 0 shape: a body with code0 is 410, nothing saved
    (not even the reefs that came with it)."""
    r = lab.post("/api/boats/sail-config", json=SC)
    assert r.status_code == 410 and "Sail chart" in r.json()["detail"]
    assert not os.path.exists(os.path.join(boats.EDITED_DIR, "bravo.json"))


@pytest.mark.parametrize("path,body", [
    ("/api/boats/sail-config", {"main_reefs": {"r1_tws_kn": 100}}),
    ("/api/boats/sail-config", {"main_reefs": "x"}),
])
def test_bad_bodies_save_nothing(lab, path, body):
    assert lab.post(path, json=body).status_code == 400
    assert not os.path.exists(os.path.join(boats.EDITED_DIR, "bravo.json"))


def test_concurrent_edits_from_two_editors_all_survive(lab, monkeypatch):
    """Reef points and Draft racing, each reading the profile slowly. With a whole-profile save
    the last write drops the other's edit; merged under the lock, both stay."""
    real_get = boats.get_boat

    def slow_get(bid):
        d = real_get(bid)
        time.sleep(0.2)
        return d

    monkeypatch.setattr(boats, "get_boat", slow_get)
    calls = [("/api/boats/sail-config", {"main_reefs": SC["main_reefs"]}),
             ("/api/boats/bravo/fields", {"draft_m": 2.2})]
    codes = []
    ts = [threading.Thread(target=lambda p=p, b=b: codes.append(lab.post(p, json=b).status_code))
          for p, b in calls]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert codes == [200, 200]
    d = stored()
    assert d["main_reefs"] == SC["main_reefs"]
    assert d["draft_m"] == 2.2


def test_no_active_boat_is_404(lab, monkeypatch):
    monkeypatch.setattr(boats, "active_id", lambda: None)
    assert lab.post("/api/boats/sail-config", json={"main_reefs": SC["main_reefs"]}).status_code == 404

"""#438 item 1: the other boat-profile writers merge their own keys under the save lock.

Jib change-downs and the sail config (Code 0 band, reef points) used to read the active boat, edit
it and save the whole profile, so an edit landing at the same time (a Draft change, the other
section of Boat model) could be overwritten by a stale copy. Now each merges only its keys, read
and write under one lock. No network: a temp boat library.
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


def test_jib_crossovers_merge_only_their_key(lab):
    before = boats.get_boat("bravo")
    r = lab.post("/api/boats/jib-crossovers", json=JIB)
    assert r.status_code == 200 and r.json()["saved"], r.text
    after = stored()
    assert after["jib_crossovers"] == JIB["jib_crossovers"]
    for k, v in before.items():
        if k != "jib_crossovers":
            assert after[k] == v, k


def test_sail_config_merges_and_adds_a_code0(lab):
    r = lab.post("/api/boats/sail-config", json=SC)
    assert r.status_code == 200 and r.json()["saved"], r.text
    d = stored()
    assert d["code0"] == SC["code0"] and d["main_reefs"] == SC["main_reefs"]
    from shared import sail_vocab
    assert sail_vocab.of_family("code0", d)


@pytest.mark.parametrize("path,body", [
    ("/api/boats/jib-crossovers", {"jib_crossovers": "x"}),
    ("/api/boats/sail-config", {"code0": {"enabled": True, "tws_max": 99, "twa_min": 1,
                                          "twa_max": 2}}),
    ("/api/boats/sail-config", {"main_reefs": {"r1_tws_kn": 100}}),
])
def test_bad_bodies_save_nothing(lab, path, body):
    assert lab.post(path, json=body).status_code == 400
    assert not os.path.exists(os.path.join(boats.EDITED_DIR, "bravo.json"))


def test_concurrent_edits_from_three_editors_all_survive(lab, monkeypatch):
    """Jib change-downs, sail config and Draft racing, each reading the profile slowly. With a
    whole-profile save the last write drops the others' edits; merged under the lock, all stay."""
    real_get = boats.get_boat

    def slow_get(bid):
        d = real_get(bid)
        time.sleep(0.2)
        return d

    monkeypatch.setattr(boats, "get_boat", slow_get)
    calls = [("/api/boats/jib-crossovers", JIB), ("/api/boats/sail-config", SC),
             ("/api/boats/bravo/fields", {"draft_m": 2.2})]
    codes = []
    ts = [threading.Thread(target=lambda p=p, b=b: codes.append(lab.post(p, json=b).status_code))
          for p, b in calls]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert codes == [200, 200, 200]
    d = stored()
    assert d["jib_crossovers"] == JIB["jib_crossovers"]
    assert d["code0"] == SC["code0"] and d["main_reefs"] == SC["main_reefs"]
    assert d["draft_m"] == 2.2


def test_no_active_boat_is_404(lab, monkeypatch):
    monkeypatch.setattr(boats, "active_id", lambda: None)
    assert lab.post("/api/boats/jib-crossovers", json=JIB).status_code == 404
    assert lab.post("/api/boats/sail-config", json=SC).status_code == 404

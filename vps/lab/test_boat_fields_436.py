"""#436 item 2: POST /api/boats/{id}/fields merges single fields into the stored profile.

Gameplan's Draft, Helm % and Mast height used to GET the whole profile and POST it back, so two
quick edits could overwrite each other (the second carried the first's stale value). Now each sends
only its field and the server merges under the save lock. No network: a temp boat library.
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


@pytest.fixture()
def lab(monkeypatch):
    root = tempfile.mkdtemp(dir=_tmp)
    monkeypatch.setattr(boats, "EDITED_DIR", os.path.join(root, "edited"))
    monkeypatch.setattr(boats, "BUNDLED_DIR", os.path.join(root, "bundled"))
    os.makedirs(boats.BUNDLED_DIR)
    shutil.copy(os.path.join(HERE, "testdata", "boats", "bravo.json"), boats.BUNDLED_DIR)
    c = TestClient(main.app)
    c.headers.update({"Authorization": "Bearer " + auth.issue_token()})
    return c


def stored(bid="bravo"):
    with open(os.path.join(boats.EDITED_DIR, f"{bid}.json")) as f:
        return json.load(f)


def test_one_field_merges_and_keeps_the_rest(lab):
    before = boats.get_boat("bravo")
    r = lab.post("/api/boats/bravo/fields", json={"helm_factor": 0.93})
    assert r.status_code == 200, r.text
    after = stored()
    assert after["helm_factor"] == 0.93
    for k, v in before.items():
        if k != "helm_factor":
            assert after[k] == v, k
    assert r.json()["summary"]["helm_factor"] == 0.93


def test_draft_in_feet_is_stored_in_metres(lab):
    r = lab.post("/api/boats/bravo/fields", json={"draft_ft": 6})
    assert r.status_code == 200, r.text
    assert stored()["draft_m"] == pytest.approx(1.8288)


def test_mast_height_set_then_cleared(lab):
    assert lab.post("/api/boats/bravo/fields", json={"air_draft_m": 17.5}).status_code == 200
    assert stored()["air_draft_m"] == 17.5
    assert lab.post("/api/boats/bravo/fields", json={"air_draft_m": None}).status_code == 200
    assert "air_draft_m" not in stored()


def test_sail_change_cost_set_then_cleared(lab):          # #483
    r = lab.post("/api/boats/bravo/fields", json={"peel_cost_s": 120})
    assert r.status_code == 200, r.text
    assert stored()["peel_cost_s"] == 120 and r.json()["summary"]["peel_cost_s"] == 120
    assert lab.post("/api/boats/bravo/fields", json={"peel_cost_s": None}).status_code == 200
    assert "peel_cost_s" not in stored()


@pytest.mark.parametrize("body", [
    {"draft_m": -1}, {"draft_m": None}, {"helm_factor": 2}, {"air_draft_m": 500},
    {"name": "x"}, {}, {"draft_ft": "deep"},
    {"draft_m": "nan"}, {"safety_margin_m": "nan"}, {"helm_factor": "inf"},     # Codex on #437
    {"peel_cost_s": -5}, {"peel_cost_s": 900}, {"peel_cost_s": "slow"},          # #483
])
def test_bad_fields_are_refused_and_nothing_saved(lab, body):
    r = lab.post("/api/boats/bravo/fields", json=body)
    assert r.status_code == 400, (body, r.text)
    assert not os.path.exists(os.path.join(boats.EDITED_DIR, "bravo.json"))


def test_unknown_boat_is_404(lab):
    assert lab.post("/api/boats/nope/fields", json={"helm_factor": 0.9}).status_code == 404


def test_two_quick_edits_both_survive(lab, monkeypatch):
    """Two field updates racing: each reads the profile slowly, as the old GET+POST did over the
    network. Without the merge under one lock, the later write drops the earlier field."""
    real_get = boats.get_boat

    def slow_get(bid):
        d = real_get(bid)
        time.sleep(0.2)
        return d

    monkeypatch.setattr(boats, "get_boat", slow_get)
    bodies = [{"draft_m": 2.2}, {"helm_factor": 0.91}, {"air_draft_m": 16.0}]
    codes = []
    ts = [threading.Thread(target=lambda b=b: codes.append(
        lab.post("/api/boats/bravo/fields", json=b).status_code)) for b in bodies]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert codes == [200, 200, 200]
    d = stored()
    assert (d["draft_m"], d["helm_factor"], d["air_draft_m"]) == (2.2, 0.91, 16.0)

"""#501 part 4: the sail chart from our own sailing, end to end through the Lab's endpoints:
look at the record, list proposals, Accept (a NEW chart version, the race's locked copy
untouched), Reject (remembered until the evidence grows), and the refusals.

No network: a fake agent serving one recording in the boat log's shape (fixes {t, lat, lon, sog,
cog, tws, twa 0-360, stw}, sail-log taps {t, flying, reef, out_of_service}), a temp boat library,
race store and learning archive.
"""
import json
import os
import shutil
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
HERE = os.path.dirname(os.path.abspath(__file__))

from shared import sail_chart as SC  # noqa: E402

from app import boats, labstate, learning, monitor, sessionboat  # noqa: E402
from app import sailtests as ST  # noqa: E402

labstate._PATH = os.path.join(_tmp, "_labstate.json")

START = 1_784_000_000.0
BLOCK = 220                                  # one sail per block: settle, then a steady test


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


CHART = [{"name": "J2", "color": "#4f6bed", "polygon": sq(30, 100, 0, 14)},
         {"name": "J3", "color": "#3fbf5f", "polygon": sq(30, 100, 14, 30)},
         {"name": "A3", "color": "#e04a5a", "polygon": sq(100, 180, 0, 30)}]


def recording(blocks, start=START):
    """J2 and J3 in turn at 13 kn, 45 deg; J3 0.6 kn faster. `blocks` sail changes."""
    fixes, log = [], []
    for k in range(blocks):
        sail = "J2" if k % 2 == 0 else "J3"
        t0 = start + k * BLOCK
        log.append({"t": t0, "flying": [sail], "reef": None, "out_of_service": []})
        for i in range(BLOCK):
            fixes.append({"t": t0 + i, "lat": 43.0, "lon": -82.4, "sog": 6.0, "cog": 10.0,
                          "tws": 13.0, "twa": 45.0, "stw": 6.0 if sail == "J2" else 6.6})
    return fixes, log


STATE = {"blocks": 10, "second": False}
SECOND = START + 100_000


def session(i, start):
    end = start + STATE["blocks"] * BLOCK
    return {"id": i, "name": f"Race {i}", "race_id": "r1", "boat_id": "sr33", "start_ts": start,
            "window": {"start_ts": start, "end_ts": end, "hours": 1.0}}


def fake_agent(path, timeout=None):
    if path.startswith("/racelog/sessions"):
        return {"sessions": [session(1, START)] + ([session(2, SECOND)] if STATE["second"] else [])}
    if path.startswith("/racelog/track"):
        start = float(path.split("start=")[1].split("&")[0])
        fixes, log = recording(STATE["blocks"], start)
        return {"fixes": fixes, "sail_log": log}
    return {"danger": {}, "summary": {"line": "no danger windows", "danger_s": 0}}


@pytest.fixture()
def lab(monkeypatch):
    from fastapi.testclient import TestClient
    from app import auth, main
    root = tempfile.mkdtemp(dir=_tmp)
    monkeypatch.setattr(boats, "EDITED_DIR", os.path.join(root, "edited"))
    monkeypatch.setattr(boats, "BUNDLED_DIR", os.path.join(root, "bundled"))
    monkeypatch.setattr(learning, "LEARNING_DB", os.path.join(root, "learning", "learning.db"))
    monkeypatch.setattr(monitor, "agent_json", fake_agent)
    os.makedirs(boats.BUNDLED_DIR)
    shutil.copy(os.path.join(HERE, "boats", "sr33.json"), boats.BUNDLED_DIR)
    STATE["blocks"] = 10
    STATE["second"] = False
    main._write_race({"race_id": "r1", "name": "Race 1", "courses": []})
    c = TestClient(main.app)
    c.headers.update({"Authorization": "Bearer " + auth.issue_token()})
    r = c.post("/api/boats/sr33/sail-chart", json={"chart": {"sails": CHART}, "base_version": None})
    assert r.status_code == 200, r.text
    return c, main


def learn(c, **body):
    r = c.post("/api/boats/sr33/sail-chart/learn", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_nothing_looked_at_yet(lab):
    c, _ = lab
    r = c.get("/api/boats/sr33/sail-chart/learn").json()
    assert r["built"] is False and r["proposals"] == [] and r["stretches"] == []
    assert c.get("/api/boats/nobody/sail-chart/learn").status_code == 404


def test_look_finds_stretches_cells_and_a_proposal(lab):
    c, _ = lab
    r = learn(c)
    assert r["built"] and len(r["races"]) == 1 and r["races"][0]["sail_taps"] == 10
    assert r["counts"]["stretches"] == 10                     # one steady test per block
    assert {s["sail"] for s in r["stretches"]} == {"J2", "J3"}
    assert all(s["seconds"] >= ST.MIN_SECONDS for s in r["stretches"])
    cells = {(x["sail"], x["ti"], x["ai"]): x for x in r["cells"]}
    assert cells[("J3", 6, 3)]["n"] == 5 and cells[("J2", 6, 3)]["n"] == 5
    assert len(r["proposals"]) == 1
    p = r["proposals"][0]
    assert p["status"] == "proposed" and p["chart_version"] == 1 and not p["stale"]
    assert p["text"].startswith("Move J2/J3 from 14 to 12 kn at 30–50°: 10 stretches, J3 0.6 kn faster")
    assert p["proposal"]["cells"] and p["proposal"]["evidence"]["J3"]["n"] == 5
    # GET shows the same look without reading the record again
    g = c.get("/api/boats/sr33/sail-chart/learn").json()
    assert [x["id"] for x in g["proposals"]] == [p["id"]]


def test_per_race_selection(lab):
    c, _ = lab
    r = learn(c, recordings=[START + 999999])                 # a race with nothing in it
    assert r["counts"]["stretches"] == 0 and r["proposals"] == []
    r = learn(c, recordings=[START])
    assert r["counts"]["stretches"] == 10 and len(r["proposals"]) == 1


def test_thin_data_gives_no_proposal(lab):
    c, _ = lab
    STATE["blocks"] = 4                                       # 2 tests a sail: under the bar
    assert learn(c, refresh=True)["proposals"] == []


def test_accept_saves_a_new_version_and_leaves_the_lock(lab):
    c, _ = lab
    lk = c.post("/api/races/r1/sail-chart-lock", json={"boat_id": "sr33", "version": 1})
    assert lk.status_code == 200, lk.text
    locked = json.loads(json.dumps(lk.json()["sail_chart"]))
    p = learn(c)["proposals"][0]
    r = c.post(f"/api/sail-chart/proposals/{p['id']}/accept", json={"note": "agreed"})
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2
    chart = c.get("/api/boats/sr33/sail-chart").json()["chart"]
    assert chart["version"] == 2
    assert SC.sails_at(chart, 13.0, 45.0) == ["J3"] and SC.sails_at(chart, 9.0, 45.0) == ["J2"]
    assert [s for s in chart["sails"] if s["name"] == "A3"] == [CHART[2]]
    # the race's locked copy is still v1, shapes and all
    _, main = lab
    from app import store
    assert store.get_race("r1")["sail_chart"] == locked
    assert locked["version"] == 1 and SC.sails_at(locked, 13.0, 45.0) == ["J2"]
    # the audit trail; the chart now agrees, so nothing is open
    g = c.get("/api/boats/sr33/sail-chart/learn").json()
    assert g["proposals"] == []
    d = g["decided"][0]
    assert d["status"] == "applied" and d["applied_version"] == 2 and d["decided_note"] == "agreed"
    # deciding twice is refused
    assert c.post(f"/api/sail-chart/proposals/{p['id']}/accept").status_code == 409


def test_accept_refuses_when_the_chart_changed(lab):
    c, _ = lab
    p = learn(c)["proposals"][0]
    moved = [dict(CHART[0], polygon=sq(30, 95, 0, 14))] + CHART[1:]
    assert c.post("/api/boats/sr33/sail-chart",
                  json={"chart": {"sails": moved}, "base_version": 1}).status_code == 200
    assert c.get("/api/boats/sr33/sail-chart/learn").json()["proposals"][0]["stale"]
    r = c.post(f"/api/sail-chart/proposals/{p['id']}/accept")
    assert r.status_code == 409 and "changed" in r.json()["detail"]
    assert c.get("/api/boats/sr33/sail-chart").json()["chart"]["version"] == 2     # not v3
    assert c.post("/api/sail-chart/proposals/9999/accept").status_code == 404


def test_reject_is_remembered_until_the_evidence_grows(lab):
    c, _ = lab
    p = learn(c)["proposals"][0]
    r = c.post(f"/api/sail-chart/proposals/{p['id']}/reject", json={"note": "J2 was old"})
    assert r.status_code == 200
    assert learn(c)["proposals"] == []                         # same evidence: stays away
    g = c.get("/api/boats/sr33/sail-chart/learn").json()
    assert g["decided"][0]["status"] == "rejected" and g["decided"][0]["decided_note"] == "J2 was old"
    STATE["blocks"] = 10 + 2 * ST.GROW                         # GROW more tests of each sail
    again = learn(c, refresh=True)["proposals"]
    assert len(again) == 1 and again[0]["key"] == p["key"] and again[0]["n"] > p["n"]
    assert c.post(f"/api/sail-chart/proposals/{p['id']}/reject").status_code == 409
    assert c.get("/api/boats/sr33/sail-chart").json()["chart"]["version"] == 1      # untouched


def test_no_chart_no_proposals(lab):
    c, _ = lab
    assert c.post("/api/boats/sr33/sail-chart",
                  json={"chart": None, "base_version": 1}).status_code == 200
    r = learn(c)
    assert r["proposals"] == [] and r["counts"]["stretches"] == 10
    assert any("Save a chart" in n for n in r["notes"])
    assert sessionboat.revision() == 0


def test_two_decisions_on_one_proposal(lab):
    c, _ = lab
    p = learn(c)["proposals"][0]
    assert c.post(f"/api/sail-chart/proposals/{p['id']}/accept").status_code == 200
    r = c.post(f"/api/sail-chart/proposals/{p['id']}/reject")
    assert r.status_code == 409 and "applied" in r.json()["detail"]
    r = c.post(f"/api/sail-chart/proposals/{p['id']}/accept")
    assert r.status_code == 409
    from app import sailchart_learn as SL
    assert SL.get_proposal(p["id"])["status"] == "applied"
    assert c.get("/api/boats/sr33/sail-chart").json()["chart"]["version"] == 2     # saved once


def test_two_accepts_at_once_save_once(lab):
    import threading
    from app import sailchart_learn as SL
    c, _ = lab
    p = learn(c)["proposals"][0]
    out, go = [], threading.Barrier(2)

    def click():
        go.wait()
        r = SL.accept(p["id"], {})
        out.append(getattr(r, "status_code", 200))
    ts = [threading.Thread(target=click) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(out) == [200, 409]
    assert SL.get_proposal(p["id"])["status"] == "applied"
    assert c.get("/api/boats/sr33/sail-chart").json()["chart"]["version"] == 2


def test_a_reject_while_accepting_is_refused_and_a_failed_accept_lets_go(lab):
    from app import sailchart_learn as SL
    c, _ = lab
    p = learn(c)["proposals"][0]
    assert SL._decide(p["id"], SL.DECIDING)                     # an accept in flight
    r = c.post(f"/api/sail-chart/proposals/{p['id']}/reject")
    assert r.status_code == 409 and "deciding" in r.json()["detail"]
    assert SL._decide(p["id"], "proposed", frm=SL.DECIDING)
    # an accept refused on the way (the page showed a different change) leaves it open
    con = SL._conn()
    row = json.loads(con.execute("SELECT proposal_json FROM sail_chart_proposals WHERE id=?",
                                 (p["id"],)).fetchone()[0])
    row["preview"]["change"]["J3"]["added"] = []
    con.execute("UPDATE sail_chart_proposals SET proposal_json=? WHERE id=?", (json.dumps(row), p["id"]))
    con.commit()
    con.close()
    r = c.post(f"/api/sail-chart/proposals/{p['id']}/accept")
    assert r.status_code == 409
    assert SL.get_proposal(p["id"])["status"] == "proposed"
    assert c.get("/api/boats/sr33/sail-chart").json()["chart"]["version"] == 1


def test_the_proposal_carries_its_full_change(lab):
    c, _ = lab
    p = learn(c)["proposals"][0]["proposal"]
    pv = p["preview"]
    assert pv["problem"] is None
    assert {tuple(x) for x in pv["change"]["J3"]["added"]} == {tuple(x) for x in p["edit"]["add"]["J3"]}
    assert pv["change"]["J2"]["lost"] and pv["change"]["J3"]["added_boxes"]


def test_a_new_race_is_seen_without_reading_the_log_again(lab):
    c, _ = lab
    assert learn(c)["counts"]["stretches"] == 10
    STATE["second"] = True                                     # a race recorded since
    r = learn(c)                                               # "Look again", no refresh
    assert len(r["races"]) == 2 and r["counts"]["stretches"] == 20
    assert learn(c, recordings=[SECOND])["counts"]["stretches"] == 10


def crash_mid_accept(c, save):
    """An accept that claimed the proposal, wrote its target and (when `save`) saved the chart,
    then died before recording the result."""
    from app import sailchart_learn as SL
    p = learn(c)["proposals"][0]
    assert SL._decide(p["id"], SL.DECIDING, "my note")
    row = SL.get_proposal(p["id"])
    boat = boats.get_boat("sr33")
    chart = boat["sail_chart"]
    sails, problem, _ = ST.apply_edit(chart, row["proposal"]["edit"])
    assert problem is None
    SL._set_target(p["id"], 2, sails)
    if save:
        r = c.post("/api/boats/sr33/sail-chart",
                   json={"chart": {"sails": sails, "from": "edit"}, "base_version": 1})
        assert r.json()["chart"]["version"] == 2
    return SL, p


def test_an_accept_that_died_after_the_save_is_recorded_as_applied(lab):
    c, _ = lab
    SL, p = crash_mid_accept(c, save=True)
    g = c.get("/api/boats/sr33/sail-chart/learn").json()       # the next load settles it
    row = SL.get_proposal(p["id"])
    assert row["status"] == "applied" and row["applied_version"] == 2
    assert SL.RECOVERED in row["decided_note"] and "my note" in row["decided_note"]
    assert g["decided"][0]["id"] == p["id"]


def test_an_accept_that_died_before_the_save_is_open_again(lab):
    c, _ = lab
    SL, p = crash_mid_accept(c, save=False)
    learn(c)                                                   # the next look settles it
    assert SL.get_proposal(p["id"])["status"] in ("proposed", "superseded")
    assert c.get("/api/boats/sr33/sail-chart").json()["chart"]["version"] == 1
    # a hand save to the target version with other shapes is not this accept
    SL2, p2 = crash_mid_accept(c, save=False)
    moved = [dict(CHART[0], polygon=sq(30, 95, 0, 14))] + CHART[1:]
    c.post("/api/boats/sr33/sail-chart", json={"chart": {"sails": moved}, "base_version": 1})
    c.get("/api/boats/sr33/sail-chart/learn")
    assert SL2.get_proposal(p2["id"])["status"] == "proposed"

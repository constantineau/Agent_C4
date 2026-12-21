"""#501 part 1: the sail chart in the Lab: save (versioned), build from the polar, Expedition table
import/export, the race lock, the playbook freeze and the Deploy push.

No network: a temp boat library and race store.
"""
import json
import os
import shutil
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ["INGESTED_DIR"] = _tmp
HERE = os.path.dirname(os.path.abspath(__file__))

from app import boats, labstate, sailchart  # noqa: E402

labstate._PATH = os.path.join(_tmp, "_labstate.json")


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


J1 = {"name": "J1", "color": "#4f6bed", "polygon": sq(30, 100, 0, 30)}
A3 = {"name": "A3", "color": "#e04a5a", "polygon": sq(90, 180, 0, 30)}


@pytest.fixture()
def lab(monkeypatch):
    from fastapi.testclient import TestClient
    from app import auth, main
    root = tempfile.mkdtemp(dir=_tmp)
    monkeypatch.setattr(boats, "EDITED_DIR", os.path.join(root, "edited"))
    monkeypatch.setattr(boats, "BUNDLED_DIR", os.path.join(root, "bundled"))
    os.makedirs(boats.BUNDLED_DIR)
    shutil.copy(os.path.join(HERE, "testdata", "boats", "bravo.json"), boats.BUNDLED_DIR)
    # sr33 has sail polars and a sail list (the build); bravo has neither (a cert-only boat)
    shutil.copy(os.path.join(HERE, "boats", "sr33.json"), boats.BUNDLED_DIR)
    main._write_race({"race_id": "r1", "name": "Race 1", "courses": []})
    main._write_race({"race_id": "r2", "name": "Race 2", "courses": []})
    c = TestClient(main.app)
    c.headers.update({"Authorization": "Bearer " + auth.issue_token()})
    return c, main


def stored(bid):
    with open(os.path.join(boats.EDITED_DIR, f"{bid}.json")) as f:
        return json.load(f)


def save(c, bid, sails, base=None, **kw):
    return c.post(f"/api/boats/{bid}/sail-chart",
                  json=dict({"chart": {"sails": sails}, "base_version": base}, **kw))


# ---- save + versions ----------------------------------------------------------------------------
def test_get_with_no_chart_seeds_one_from_the_polar(lab):
    """#501 single source: a boat that never had a chart gets one built from its polar, saved
    as v1, the first time it is read. A boat with no sail polars gets none."""
    c, _ = lab
    r = c.get("/api/boats/sr33/sail-chart").json()
    assert r["chart"]["version"] == 1 and r["chart"]["from"] == "polar" and r["locks"] == []
    assert stored("sr33")["sail_chart"]["version"] == 1 and stored("sr33")["sail_chart_rev"] == 1
    assert {"J1", "A3"} <= {s["name"] for s in r["chart"]["sails"]}
    assert "J1" in r["sails"] and r["has_sail_polars"]
    assert r["targets"]["up"] and r["targets"]["down"]
    assert c.get("/api/boats/sr33/sail-chart").json()["chart"] == r["chart"]   # read again: same
    assert c.get("/api/boats/bravo/sail-chart").json()["chart"] is None        # no sail polars
    assert c.get("/api/boats/nobody/sail-chart").status_code == 404


def test_seeding_never_overwrites_and_is_safe_to_rerun(lab):
    c, _ = lab
    save(c, "sr33", [J1, A3])                                                 # the owner's v1
    assert sailchart.seed_chart("sr33")[0]["sails"] == [J1, A3]
    out = dict((b, (v, n)) for b, v, n in sailchart.seed_all(say=lambda *_: None))
    assert out["sr33"] == (1, None) and out["bravo"][0] is None
    assert stored("sr33")["sail_chart"]["sails"] == [J1, A3]
    # a chart deleted on purpose stays deleted
    assert c.post("/api/boats/sr33/sail-chart",
                  json={"chart": None, "base_version": 1}).status_code == 200
    ch, note = sailchart.seed_chart("sr33")
    assert ch is None and "deleted" in note and "sail_chart" not in stored("sr33")


def test_seed_all_seeds_every_boat_without_a_chart(lab):
    out = dict((b, v) for b, v, _n in sailchart.seed_all(say=lambda *_: None))
    assert out["sr33"] == 1 and out["bravo"] is None
    assert stored("sr33")["sail_chart"]["from"] == "polar"
    assert dict((b, v) for b, v, _n in sailchart.seed_all(say=lambda *_: None)) == out


def test_save_bumps_the_version_only_on_a_change(lab):
    c, _ = lab
    r = save(c, "sr33", [J1, A3])
    assert r.status_code == 200, r.text
    assert r.json()["chart"]["version"] == 1 and stored("sr33")["sail_chart"]["version"] == 1
    assert save(c, "sr33", [J1, A3], base=1).json()["chart"]["version"] == 1     # same shapes
    moved = dict(J1, polygon=sq(30, 95, 0, 30))
    assert save(c, "sr33", [moved, A3], base=1).json()["chart"]["version"] == 2
    assert r.json()["summary"]["sail_chart_version"] == 1


def test_save_refuses_a_stale_page_and_bad_charts(lab):
    c, _ = lab
    save(c, "sr33", [J1])
    assert save(c, "sr33", [J1, A3], base=None).status_code == 409        # opened before v1
    bad = save(c, "sr33", [dict(J1, name="X9")], base=1)
    assert bad.status_code == 400 and "sail list" in bad.json()["detail"]
    assert save(c, "sr33", [dict(J1, polygon=[[30, 0]])], base=1).status_code == 400
    assert c.post("/api/boats/sr33/sail-chart", json={"chart": "x"}).status_code == 400
    assert save(c, "nobody", [J1]).status_code == 404
    assert stored("sr33")["sail_chart"]["sails"] == [J1]                    # untouched


def test_save_null_removes_and_add_sails_extends_the_list(lab):
    c, _ = lab
    r = save(c, "sr33", [J1, dict(A3, name="BIGKITE")], add_sails=["bigkite"])
    assert r.status_code == 200, r.text
    assert stored("sr33")["sail_inventory"][-1] == "BIGKITE"
    assert c.post("/api/boats/sr33/sail-chart",
                  json={"chart": None, "base_version": 1}).status_code == 200
    assert "sail_chart" not in stored("sr33")


def test_build_from_polar_endpoint(lab):
    c, _ = lab
    r = c.post("/api/boats/sr33/sail-chart/build")
    assert r.status_code == 200, r.text
    ch = r.json()["chart"]
    assert ch["from"] == "polar" and {"J1", "A3"} <= {s["name"] for s in ch["sails"]}
    assert "sail_chart" not in stored_or_empty("sr33")                     # nothing saved
    assert c.post("/api/boats/bravo/sail-chart/build").status_code == 400  # cert only: no sails
    # what it built saves as is
    assert save(c, "sr33", ch["sails"], **{"chart": dict(ch)}).status_code == 200


def stored_or_empty(bid):
    try:
        return stored(bid)
    except OSError:
        return {}


# ---- Expedition table ---------------------------------------------------------------------------
TABLE = "TWS\\TWA\t40\t90\t140\n4\tJ1\tJ1\tA3\n12\tJ1\tXK\tA3\n20\tJ1\tA3\tA3\n"


def test_import_asks_for_unknown_names_then_traces(lab):
    c, _ = lab
    r = c.post("/api/boats/sr33/sail-chart/import", json={"text": TABLE}).json()
    assert r["chart"] is None and r["unknown"] == ["XK"]
    r = c.post("/api/boats/sr33/sail-chart/import",
               json={"text": TABLE, "mapping": {"XK": "A3"}}).json()
    assert [s["name"] for s in r["chart"]["sails"]] == ["J1", "A3"]
    assert c.post("/api/boats/sr33/sail-chart/import", json={"text": ""}).status_code == 400
    assert c.post("/api/boats/sr33/sail-chart/import", json={}).status_code == 400


def test_export(lab):
    c, _ = lab
    assert c.get("/api/boats/sr33/sail-chart/export").status_code == 404
    save(c, "sr33", [J1, A3])
    r = c.get("/api/boats/sr33/sail-chart/export")
    assert r.status_code == 200
    assert "sr33-sailchart-v1.txt" in r.headers["content-disposition"]
    lines = r.text.split("\r\n")
    assert lines[0].startswith("TWS\\TWA\t30\t35") and lines[1].startswith("0\tJ1")


# ---- the lock -----------------------------------------------------------------------------------
def test_lock_freezes_a_copy_and_relock_is_explicit(lab):
    c, main = lab
    from app import store
    save(c, "sr33", [J1, A3])
    assert c.post("/api/races/r1/sail-chart-lock",
                  json={"boat_id": "sr33", "version": 2}).status_code == 409     # not that version
    r = c.post("/api/races/r1/sail-chart-lock", json={"boat_id": "sr33", "version": 1})
    assert r.status_code == 200, r.text
    assert r.json()["label"] == "Locked for Race 1 (v1)"
    # edit the boat's chart: the race keeps v1
    save(c, "sr33", [dict(J1, polygon=sq(30, 95, 0, 30)), A3], base=1)
    lk = store.get_race("r1")["sail_chart"]
    assert lk["version"] == 1 and lk["sails"][0]["polygon"] == sq(30, 100, 0, 30)
    assert lk["locked"]["boat_id"] == "sr33"
    # another save of the race (another tab, older copy) keeps the lock
    main._write_race({"race_id": "r1", "name": "Race 1", "courses": []})
    assert store.get_race("r1")["sail_chart"]["version"] == 1
    main._write_race({"race_id": "r1", "name": "Race 1", "courses": [], "sail_chart": None})
    assert store.get_race("r1")["sail_chart"]["version"] == 1
    # locks are listed on the boat
    locks = c.get("/api/boats/sr33/sail-chart").json()["locks"]
    assert [(x["race_id"], x["version"]) for x in locks] == [("r1", 1)]
    # re-lock: explicit
    assert c.post("/api/races/r1/sail-chart-lock",
                  json={"boat_id": "sr33", "version": 2}).json()["label"] == "Locked for Race 1 (v2)"
    assert c.post("/api/races/r1/sail-chart-lock", json={"unlock": True}).status_code == 200
    assert "sail_chart" not in store.get_race("r1")
    assert c.post("/api/races/nope/sail-chart-lock", json={"unlock": True}).status_code == 404
    assert c.post("/api/races/r1/sail-chart-lock",
                  json={"boat_id": "bravo", "version": 1}).status_code == 400   # no chart


# ---- the playbook freezes it; Deploy carries it -------------------------------------------------
def lock_of(version=3, boat="sr33"):
    from shared import sail_chart as SC
    return SC.locked_copy({"version": version, "sails": [J1, A3]}, "r1", "Race 1", 100, boat)


def test_playbook_freezes_the_race_lock(monkeypatch):
    from app import synthesis
    seen = {}

    def fake(definition, *a, **k):
        seen["chart"] = synthesis._frozen_sail_chart()
        seen["model"] = a[-2]
        return {}

    monkeypatch.setattr(synthesis, "_synthesize", fake)
    boat = {"boat_id": "nochart", "draft_m": 2.0}
    synthesis.synthesize({"courses": [], "sail_chart": lock_of(boat="nochart")}, "c", 0, [],
                         boat=boat, boat_polar={"x": 1})
    assert seen["chart"]["version"] == 3 and not seen["chart"]["locked"].get("unlocked")
    assert seen["model"]["sail_zones_from"] == "Locked for Race 1 (v3)"
    synthesis.synthesize({"courses": [], "sail_chart": lock_of(boat="other")}, "c", 0, [],
                         boat=boat, boat_polar={"x": 1})
    assert seen["chart"] is None                    # locked for another boat, and no chart
    synthesis.synthesize({"courses": []}, "c", 0, [], boat=boat, boat_polar={"x": 1})
    assert seen["chart"] is None and "sail_zones_from" not in seen["model"]
    # and the bundle carries the chart the routes followed under `sail_chart`
    import inspect
    assert '"sail_chart": _frozen_sail_chart(),' in inspect.getsource(synthesis)


def test_playbook_freezes_the_current_chart_when_nothing_is_locked(monkeypatch):
    """#501 single source: no lock → the boat's current chart routes the playbook and is frozen
    with it, stamped so the Deploy push carries it (labelled as unlocked); a lock still wins."""
    from app import synthesis
    seen = {}
    monkeypatch.setattr(synthesis, "_synthesize",
                        lambda *a, **k: seen.update(chart=synthesis._frozen_sail_chart()) or {})
    boat = {"boat_id": "sr33", "draft_m": 2.0, "sail_chart": {"version": 7, "sails": [J1, A3]}}
    synthesis.synthesize({"race_id": "r1", "name": "Race 1", "courses": []}, "c", 0, [],
                         boat=boat, boat_polar={"x": 1})
    fz = seen["chart"]
    assert fz["version"] == 7 and fz["sails"] == [J1, A3]
    assert fz["locked"]["unlocked"] is True and fz["locked"]["boat_id"] == "sr33"
    from shared import sail_chart as SC
    assert SC.lock_label(fz) == "Unlocked chart v7" == SC.chart_label(fz)
    # Deploy carries it, and the boat's own reader takes it (aboard_chart: locked() only)
    from shared import chart_route as CR
    ch, why = sailchart.carried_chart({"sail_chart": fz}, {"race_id": "r1"}, "sr33")
    assert ch == fz and why is None and CR.locked(ch, "sr33") is ch
    # the race locks one later: the signed playbook still goes, and it says the lock changed
    ch, why = sailchart.carried_chart({"sail_chart": fz}, {"sail_chart": lock_of(3)}, "sr33")
    assert ch == fz and why == sailchart.LOCK_CHANGED
    synthesis.synthesize({"courses": [], "sail_chart": lock_of(3)}, "c", 0, [], boat=boat,
                         boat_polar={"x": 1})
    assert seen["chart"]["version"] == 3 and "unlocked" not in seen["chart"]["locked"]


def test_carried_chart_rules():
    d = {"sail_chart": lock_of(3)}
    assert sailchart.carried_chart(None, d, "sr33")[0]["version"] == 3      # no playbook: the lock
    assert sailchart.carried_chart(None, {}, "sr33") == (None, None)
    assert sailchart.carried_chart(None, d, "other") == (None, None)
    pb = {"sail_chart": lock_of(3)}
    assert sailchart.carried_chart(pb, d, "sr33")[1] is None
    ch, why = sailchart.carried_chart({"sail_chart": lock_of(2)}, d, "sr33")
    assert ch["version"] == 2 and why == sailchart.LOCK_CHANGED            # the signed one goes
    ch, why = sailchart.carried_chart({"sail_chart": None}, d, "sr33")
    assert ch is None and why == sailchart.LOCK_CHANGED
    assert sailchart.carried_chart({"plays": []}, d, "sr33")[0]["version"] == 3   # older bundle


def test_deploy_carries_the_locked_chart_not_the_draft(lab, monkeypatch):
    c, _ = lab
    from app import orinassets as OA
    from shared import boat_profile
    save(c, "sr33", [J1, A3])
    save(c, "sr33", [dict(J1, polygon=sq(30, 95, 0, 30)), A3], base=1)     # draft v2
    monkeypatch.setattr(OA, "build_chart", lambda *a, **k: ({"x": 1}, None))
    monkeypatch.setenv("DEPLOY_BOAT_ID", "sr33")
    d = {"race_id": "r1", "sail_chart": lock_of(1)}
    p, problems = OA.build(d, "c", now=1)
    assert p["boat"]["sail_chart"]["version"] == 1 and p["boat"]["sail_chart"]["locked"]
    assert p["boat_version"] == boat_profile.version(p["boat"])
    assert boat_profile.validate(p["boat"])[0] == [] and boat_profile.shape_errors(p["boat"]) == []
    assert not any("chart" in x.lower() for x in problems if "Sail" in x)
    p, _ = OA.build({"race_id": "r1"}, "c", now=1)                          # nothing locked
    # no playbook, no lock: the current chart (v2) goes, frozen now and labelled unlocked (#544)
    assert p["boat"]["sail_chart"]["version"] == 2
    assert p["boat"]["sail_chart"]["locked"]["unlocked"] is True
    assert stored("sr33")["sail_chart"]["version"] == 2                     # the draft stays put


def test_library_leaves_the_draft_ashore(lab):
    c, _ = lab
    save(c, "sr33", [J1, A3])
    lib = boats.library()
    prof = next(b for b in lib["boats"] if b["boat_id"] == "sr33")["profile"]
    assert "sail_chart" not in prof


def test_versions_never_repeat_after_a_delete(lab):
    """Codex on #505: delete then create must not reuse v1/v2: a stale page or an old playbook
    would pass for current."""
    c, _ = lab
    from app import store
    save(c, "sr33", [J1])                                                     # v1
    save(c, "sr33", [J1, A3], base=1)                                         # v2
    d = {"race_id": "r1", "sail_chart": None}
    assert c.post("/api/races/r1/sail-chart-lock",
                  json={"boat_id": "sr33", "version": 2}).status_code == 200
    frozen = {"sail_chart": store.get_race("r1")["sail_chart"]}               # a playbook on v2
    assert c.post("/api/boats/sr33/sail-chart",
                  json={"chart": None, "base_version": 2}).status_code == 200
    assert "sail_chart" not in stored("sr33") and stored("sr33")["sail_chart_rev"] == 2
    r = save(c, "sr33", [A3])                                                 # a new chart
    assert r.status_code == 200, r.text
    assert r.json()["chart"]["version"] >= 3
    v = r.json()["chart"]["version"]
    for stale in (1, 2):
        assert save(c, "sr33", [J1], base=stale).status_code == 409
    assert stored("sr33")["sail_chart"]["version"] == v
    # lock the new chart: the playbook frozen on the old one is stale
    assert c.post("/api/races/r1/sail-chart-lock",
                  json={"boat_id": "sr33", "version": v}).status_code == 200
    d = store.get_race("r1")
    _ch, why = sailchart.carried_chart(frozen, d, "sr33")
    assert why == sailchart.LOCK_CHANGED
    # and the next edit goes on up
    assert save(c, "sr33", [A3, J1], base=v).json()["chart"]["version"] == v + 1


def test_profile_checks_the_revision():
    from shared import boat_profile
    base = {"boat_id": "b", "name": "B", "draft_m": 2.0,
            "sail_chart": {"version": 3, "sails": [J1]}}
    assert boat_profile.validate(dict(base, sail_chart_rev=3))[0] == []
    assert boat_profile.validate(dict(base, sail_chart_rev=2))[0]             # below the chart
    assert boat_profile.validate({"boat_id": "b", "draft_m": 2.0, "sail_chart_rev": -1})[0]
    assert boat_profile.shape_errors({"boat_id": "b", "draft_m": 2.0, "sail_chart_rev": "3"})


def test_a_whole_profile_save_keeps_the_chart_rev_lock_and_limits(lab):
    """Codex on #505: POST /api/boats replaces the profile. A copy read before the chart (or the
    route limits) existed must not wipe them; only their own endpoints change them."""
    c, _ = lab
    from app import store
    old = c.get("/api/boats/sr33").json()["boat"]                          # read before any chart
    save(c, "sr33", [J1])
    save(c, "sr33", [J1, A3], base=1)
    assert c.post("/api/races/r1/sail-chart-lock",
                  json={"boat_id": "sr33", "version": 2}).status_code == 200
    assert c.post("/api/boats/sr33/route-limits",
                  json={"limits": {"max_tws_up_kn": 25}}).status_code == 200
    assert c.post("/api/boats/sr33/fields", json={"peel_cost_s": 45}).status_code == 200
    r = c.post("/api/boats", json=dict(old, helm_factor=0.95))
    assert r.status_code == 200, r.text
    after = stored("sr33")
    assert after["helm_factor"] == 0.95                                    # the edit itself lands
    assert after["sail_chart"]["version"] == 2 and after["sail_chart_rev"] == 2
    assert after["route_limits"] == {"max_tws_up_kn": 25}
    assert store.get_race("r1")["sail_chart"]["version"] == 2
    # a full save that SENDS other values for them can't change them either
    c.post("/api/boats", json=dict(old, sail_chart=None, sail_chart_rev=0, route_limits=None))
    after = stored("sr33")
    assert after["sail_chart"]["version"] == 2 and after["sail_chart_rev"] == 2
    assert after["route_limits"] == {"max_tws_up_kn": 25}
    # peel_cost_s is an ordinary field of the whole profile: the save sets what it sends
    assert "peel_cost_s" not in after
    # their own endpoints still change them
    assert c.post("/api/boats/sr33/route-limits", json={"limits": None}).status_code == 200
    assert "route_limits" not in stored("sr33")
    assert save(c, "sr33", [A3], base=2).json()["chart"]["version"] == 3


def test_a_save_that_drops_a_charted_sail_is_refused(lab):
    """Codex on #505: the stored chart is restored after the body was checked, so a save that
    takes J2 off the sail list while the chart uses it must be refused, not stored invalid."""
    c, _ = lab
    from shared import boat_profile
    J2 = {"name": "J2", "color": "#3fbf5f", "polygon": sq(30, 90, 14, 20)}
    save(c, "sr33", [J1, J2])
    before = stored("sr33")
    body = dict(before, sail_inventory=[s for s in before["sail_inventory"] if s != "J2"])
    body.pop("sail_chart")
    r = c.post("/api/boats", json=body)
    assert r.status_code == 400
    assert r.json()["detail"] == "J2 is on the sail chart. Remove it from the chart first."
    assert stored("sr33") == before
    assert boat_profile.validate(stored("sr33"))[0] == []
    assert "sr33" in [b["boat_id"] for b in boats.library()["boats"]]
    body["sail_inventory"] = [s for s in body["sail_inventory"] if s != "J1"]
    assert c.post("/api/boats", json=body).json()["detail"] == \
        "J1, J2 are on the sail chart. Remove them from the chart first."
    # take it off the chart first: then the sail can go
    save(c, "sr33", [J1], base=1)
    body = dict(stored("sr33"), sail_inventory=[s for s in before["sail_inventory"] if s != "J2"])
    assert c.post("/api/boats", json=body).status_code == 200
    assert "J2" not in stored("sr33")["sail_inventory"]

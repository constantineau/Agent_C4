"""#383: score each weather model against our own logged wind, and pool it into the blend weights.

Synthetic log + stubbed past forecasts where the right answer is known. No network.
"""
import datetime as dt
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ["LEARNING_DB"] = os.path.join(_tmp, "learning.db")
os.environ["INGESTED_DIR"] = _tmp

from app import modelskill, ownskill  # noqa: E402

modelskill.SKILL_DB = os.environ["LEARNING_DB"]
modelskill.OPENMETEO_MIN_GAP_S = 0.0

T0 = dt.datetime(2026, 7, 18, 12, tzinfo=dt.timezone.utc).timestamp()
H = 3


def make_track(tws=12.0, twd=200.0, hours=H, trust=True, danger=None, lat0=44.0):
    """One fix a minute heading north (COG 0), so TWD = TWA. TWA > 180 is stored wrapped 0..360."""
    fixes = []
    for i in range(int(hours * 60)):
        fixes.append({"t": T0 + i * 60, "lat": lat0 + i * 1e-4, "lon": -83.0, "cog": 0.0,
                      "sog": 6.0, "tws": tws, "twa": twd % 360.0})
    tr = {"available": True, "danger": {"heading": danger or []}} if trust else {"available": False}
    return {"fixes": fixes, "trust": tr, "window": {"start_ts": T0, "end_ts": T0 + hours * 3600}}


def stub_fetch(values):
    """{model: (tws, twd)} constant forecasts, hourly over the asked dates."""
    def fetch(lat, lon, sd, ed, m):
        if m not in values:
            return {}
        a = dt.datetime.fromisoformat(sd).replace(tzinfo=dt.timezone.utc).timestamp()
        b = dt.datetime.fromisoformat(ed).replace(tzinfo=dt.timezone.utc).timestamp() + 86400
        return {float(t): values[m] for t in range(int(a), int(b), 3600)}
    return fetch


FC = {"gfs": (10.8, 192.0), "ecmwf": (13.2, 208.0)}


def test_bias_and_rms_known_answer():
    r = ownskill.score_race(make_track(), T0, T0 + H * 3600, ["gfs", "ecmwf"], fetch=stub_fetch(FC))
    assert r["available"] and r["trusted"]
    by = {m["model"]: m for m in r["models"]}
    g, e = by["gfs"], by["ecmwf"]
    assert g["tws_bias_kn"] == pytest.approx(-1.2, abs=0.01)
    assert g["tws_rms_kn"] == pytest.approx(1.2, abs=0.01)
    assert g["twd_bias_deg"] == pytest.approx(-8.0, abs=0.1)
    assert g["twd_rms_deg"] == pytest.approx(8.0, abs=0.1)
    assert e["tws_bias_kn"] == pytest.approx(1.2, abs=0.01)
    assert e["twd_bias_deg"] == pytest.approx(8.0, abs=0.1)
    assert g["n"] == H * 6 and g["coverage"] == 1.0
    assert r["hours"] == pytest.approx(H)
    assert "GFS: wind 1.2 kn light, 8° left on average." in r["lines"]
    assert "ECMWF: wind 1.2 kn strong, 8° right on average." in r["lines"]
    # the stored raw samples carry each model's value
    assert r["bins"][0]["fc"]["gfs"] == [10.8, 192.0]


def test_common_offset_removed_for_weights():
    # both models 2 kn windier than the log, same direction: a sensor reading light would do this
    fc = {"gfs": (14.0, 200.0), "ecmwf": (14.0, 200.0)}
    r = ownskill.score_race(make_track(), T0, T0 + H * 3600, ["gfs", "ecmwf"], fetch=stub_fetch(fc))
    for m in r["models"]:
        assert m["vector_rmse_kn"] == pytest.approx(2.0, abs=0.01)
        assert m["vector_rmse_rel_kn"] == pytest.approx(0.0, abs=0.01)
    assert r["common"]["tws_kn"] == pytest.approx(2.0, abs=0.01)


def test_direction_is_circular():
    r = ownskill.score_race(make_track(twd=355.0), T0, T0 + H * 3600, ["gfs"],
                            fetch=stub_fetch({"gfs": (12.0, 5.0)}))
    g = r["models"][0]
    assert g["twd_bias_deg"] == pytest.approx(10.0, abs=0.1)
    assert g["twd_rms_deg"] == pytest.approx(10.0, abs=0.1)
    assert r["lines"] == ["GFS: wind about right, 10° right on average."]


def test_trust_gate_and_unchecked_sensor():
    danger = [[T0 + 3600, T0 + 7200]]
    r = ownskill.score_race(make_track(danger=danger), T0, T0 + H * 3600, ["gfs"],
                            fetch=stub_fetch(FC))
    assert r["refused_min"] >= 60
    assert r["models"][0]["n"] == 2 * 6
    assert r["models"][0]["coverage"] == pytest.approx(0.67, abs=0.01)
    u = ownskill.score_race(make_track(trust=False), T0, T0 + H * 3600, ["gfs"], fetch=stub_fetch(FC))
    assert u["available"] and u["trusted"] is False
    assert any("isn't used" in n for n in u["notes"])


def test_masthead_height_lowers_log():
    r = ownskill.score_race(make_track(), T0, T0 + H * 3600, ["gfs"], height_m=20.0,
                            fetch=stub_fetch({"gfs": (12.0, 200.0)}))
    # 12 kn at 20 m is about 11.1 kn at 10 m: the model at 12 reads ~0.9 kn strong
    assert r["models"][0]["tws_bias_kn"] == pytest.approx(12.0 - 12.0 * 0.5 ** 0.11, abs=0.02)


def test_light_air_scores_speed_only():
    r = ownskill.score_race(make_track(tws=2.0), T0, T0 + H * 3600, ["gfs"],
                            fetch=stub_fetch({"gfs": (3.0, 90.0)}))
    g = r["models"][0]
    assert g["twd_bias_deg"] is None and g["tws_bias_kn"] == pytest.approx(1.0, abs=0.01)
    assert r["lines"] == ["GFS: wind 1.0 kn strong on average."]


def test_offline_and_empty():
    def down(*_a):
        raise OSError("no network")
    r = ownskill.score_race(make_track(), T0, T0 + H * 3600, ["gfs", "ecmwf"], fetch=down)
    assert not r["available"] and any("Couldn't reach" in n for n in r["notes"])
    short = ownskill.score_race(make_track(hours=0.5), T0, T0 + 1800, ["gfs"], fetch=stub_fetch(FC))
    assert not short["available"]


def test_outside_area_model_is_skipped():
    # HRRR is US only: a track off Europe gets a plain note and no score for it
    tr = make_track(lat0=50.0)
    for f in tr["fixes"]:
        f["lon"] = 5.0
    r = ownskill.score_race(tr, T0, T0 + H * 3600, ["gfs", "hrrr"],
                            fetch=stub_fetch({"gfs": (12.0, 200.0), "hrrr": (12.0, 200.0)}))
    assert [m["model"] for m in r["models"]] == ["gfs"]
    assert any("HRRR" in n for n in r["notes"])


# ------------------------------------------------------------------------------------- store + blend
def _venue(key):
    st = {"id": "KXYZ", "kind": "metar", "lat": 44.0, "lon": -83.0, "name": "Test"}
    return {"key": key, "label": key, "station": st, "stations": [st]}


def _shore(key):
    modelskill.save_scores(key, "KXYZ", "metar", ["2021", "2025"], {
        "gfs": {"n": 100, "vector_rmse_kn": 3.0, "speed_bias_kn": 0.5, "dir_bias_deg": 4.0},
        "ecmwf": {"n": 100, "vector_rmse_kn": 3.0, "speed_bias_kn": -0.5, "dir_bias_deg": -2.0},
    })


def _run(key, gfs_rel, ecmwf_rel, trusted=True, rec=T0, n=36):
    rep = {"available": True, "trusted": trusted, "hours": n / 6, "models": [
        {"model": "gfs", "n": n, "vector_rmse_kn": gfs_rel, "vector_rmse_rel_kn": gfs_rel},
        {"model": "ecmwf", "n": n, "vector_rmse_kn": ecmwf_rel, "vector_rmse_rel_kn": ecmwf_rel}]}
    return ownskill.save_run(key, rep, race_id="r1", recording=rec, label="Test race")


def test_off_until_switched_on_and_bias_stays_shore():
    key = "vtest1"
    _shore(key)
    _run(key, 1.0, 5.0)
    before = modelskill.venue_weights(_venue(key), models=("gfs", "ecmwf"), refresh=False)
    assert before["skill_source"] == "shore stations"
    assert before["model_weights"]["gfs"] == before["model_weights"]["ecmwf"]
    assert before["own_skill"]["enabled"] is False and before["own_skill"]["runs"] == 1
    ownskill.set_enabled(key, True)
    after = modelskill.venue_weights(_venue(key), models=("gfs", "ecmwf"), refresh=False)
    assert after["skill_source"] == "shore stations + our log"
    assert after["own_skill"]["used"] and "our log" in after["own_skill"]["note"]
    assert after["model_weights"]["gfs"] > after["model_weights"]["ecmwf"]
    assert after["model_bias"] == before["model_bias"]          # de-bias stays the shore stations'


def test_one_race_cannot_swing_it_wholly():
    shore = {"gfs": {"n": 10, "vector_rmse_kn": 3.0, "speed_bias_kn": 0.0, "dir_bias_deg": 0.0}}
    own = {"gfs": {"w": 1000.0, "vector_rmse_kn": 1.0, "races": 1}}
    c = ownskill.combine(shore, own)["gfs"]
    assert c["own_w"] == pytest.approx(10 * ownskill.OWN_MAX_SHARE / (1 - ownskill.OWN_MAX_SHARE))
    assert c["vector_rmse_kn"] == pytest.approx(((3.0 ** 2 + 1.0 ** 2) / 2) ** 0.5, abs=0.01)
    # each race counts at most RACE_CAP_H hours
    key = "vtest2"
    ownskill.set_enabled(key, True)
    _run(key, 1.0, 2.0, n=int(ownskill.RACE_CAP_H * 6 * 5))
    p = ownskill.pooled(key)
    assert p["gfs"]["w"] == pytest.approx(ownskill.RACE_CAP_H * ownskill.OWN_HOUR_WEIGHT)


def test_unchecked_and_left_out_runs_dont_count_and_changes_are_logged():
    key = "vtest3"
    ownskill.set_enabled(key, True)
    _run(key, 1.0, 2.0, trusted=False, rec=T0)
    assert ownskill.pooled(key) == {}
    rid = _run(key, 1.0, 2.0, rec=T0 + 86400)
    assert ownskill.pooled(key)
    assert ownskill.set_use(rid, False)
    assert ownskill.pooled(key) == {}
    # a re-run of the same recording keeps it left out
    _run(key, 1.5, 2.0, rec=T0 + 86400)
    assert ownskill.pooled(key) == {}
    st = ownskill.area_state(key)
    actions = [x["action"] for x in st["log"]]
    for a in ("on", "added", "left out", "replaced"):
        assert a in actions
    assert ownskill.run_for(key, "r1", T0 + 86400)["use"] is False


def test_own_log_alone_without_station():
    key = "vtest4"
    ownskill.set_enabled(key, True)
    _run(key, 1.0, 3.0, n=72)
    _run(key, 1.0, 3.0, n=72, rec=T0 + 86400)
    v = {"key": key, "label": key, "station": None, "stations": []}
    w = modelskill.venue_weights(v, models=("gfs", "ecmwf"), refresh=False)
    assert w["enabled"] and w["model_weights"]["gfs"] > w["model_weights"]["ecmwf"]
    assert w["model_bias"]["gfs"] == (0.0, 0.0)


def test_lab_endpoints():
    from fastapi.testclient import TestClient
    from app import auth, main
    client = TestClient(main.app)
    hdr = {"Authorization": "Bearer " + auth.issue_token()}
    key = "vtest5"
    rid = _run(key, 1.0, 2.0)
    r = client.get("/api/model-skill/own", params={"area": key}, headers=hdr).json()
    assert r["enabled"] is False and r["runs"][0]["id"] == rid and "bins" not in r["runs"][0]
    r = client.post("/api/model-skill/own", json={"area": key, "enabled": True}, headers=hdr).json()
    assert r["enabled"] is True
    assert client.post("/api/model-skill/own", json={"run_id": rid, "use": False},
                       headers=hdr).json()["ok"]
    assert ownskill.area_state(key)["runs"][0]["use"] is False
    assert client.post("/api/model-skill/own", json={"run_id": 99999, "use": True},
                       headers=hdr).status_code == 404
    assert client.post("/api/model-skill/own", json={"area": key}, headers=hdr).status_code == 422
    assert client.get("/api/model-skill/own", params={"area": key}).status_code == 401


def test_debrief_wiring(monkeypatch):
    """The debrief scores a practice sail, keys it by its water, keeps it, and drops the samples."""
    from app import judge
    stub = stub_fetch({"gfs": (10.8, 192.0), "ecmwf": (13.2, 208.0)})
    monkeypatch.setattr(modelskill, "fetch_forecast", lambda la, lo, sd, ed, m, **_k: stub(la, lo, sd, ed, m))
    t = make_track()
    blk, area = judge._own_skill(t, {}, {}, None, 0, None, {}, True, lambda *_: None)
    assert blk["available"] and area and area.startswith("v")
    assert {m["model"] for m in blk["models"]} >= {"gfs", "ecmwf"}
    report = {"own_skill": blk, "race_name": "Practice"}
    judge._save_own_skill(report, area, None, t, {"boat_id": "ci-boat"})
    assert "bins" not in report["own_skill"]
    assert report["own_skill"]["run"]["use"] is True
    st = ownskill.area_state(area)
    assert st["runs"] and st["runs"][0]["trusted"] is True


def test_zero_relative_error_is_kept_in_pooling():
    """Two models sharing a 2 kn sensor offset have relative error 0: pooling must use 0, not the
    2 kn absolute error (Codex on #459)."""
    key = "vtest6"
    ownskill.set_enabled(key, True)
    rep = {"available": True, "trusted": True, "hours": 6, "models": [
        {"model": "gfs", "n": 36, "vector_rmse_kn": 2.0, "vector_rmse_rel_kn": 0.0},
        {"model": "ecmwf", "n": 36, "vector_rmse_kn": 2.0, "vector_rmse_rel_kn": 1.5}]}
    ownskill.save_run(key, rep, race_id="r1", recording=T0)
    p = ownskill.pooled(key)
    assert p["gfs"]["vector_rmse_kn"] == 0.0
    shore = {"gfs": {"n": 100, "vector_rmse_kn": 3.0, "speed_bias_kn": 0.0, "dir_bias_deg": 0.0},
             "ecmwf": {"n": 100, "vector_rmse_kn": 3.0, "speed_bias_kn": 0.0, "dir_bias_deg": 0.0}}
    w = modelskill.derive_weights(ownskill.combine(shore, p))
    assert w["gfs"]["weight"] > w["ecmwf"]["weight"]


def test_rerun_keeps_the_run_id_and_left_out_state():
    """An archived debrief's 'Leave this race out' button holds the run id: a re-run must keep it."""
    key = "vtest7"
    rid = _run(key, 1.0, 2.0)
    assert ownskill.set_use(rid, False)
    rid2 = _run(key, 1.5, 2.5)
    assert rid2 == rid
    st = ownskill.area_state(key)
    assert len(st["runs"]) == 1 and st["runs"][0]["use"] is False
    assert st["runs"][0]["models"][0]["vector_rmse_kn"] == 1.5
    assert ownskill.set_use(rid, True)


def test_zero_error_from_our_log_alone_still_weighs():
    own = {"gfs": {"w": 48.0, "vector_rmse_kn": 0.0, "races": 1},
           "ecmwf": {"w": 48.0, "vector_rmse_kn": 2.0, "races": 1}}
    w = modelskill.derive_weights(ownskill.combine({}, own))
    assert set(w) == {"gfs", "ecmwf"} and w["gfs"]["weight"] > w["ecmwf"]["weight"]


def test_one_model_gets_no_relative_score():
    """A steady 5 kn error from the only model scored must not read as zero relative error
    (Codex round 2 on #459): no relative score, a plain note, and the run doesn't count."""
    r = ownskill.score_race(make_track(), T0, T0 + H * 3600, ["gfs"],
                            fetch=stub_fetch({"gfs": (17.0, 200.0)}))
    g = r["models"][0]
    assert g["vector_rmse_kn"] == pytest.approx(5.0, abs=0.01)
    assert g["vector_rmse_rel_kn"] is None and r["common"] is None
    assert any("won't change how much each forecast counts" in n for n in r["notes"])
    key = "vtest8"
    ownskill.set_enabled(key, True)
    ownskill.save_run(key, r, race_id="r1", recording=T0)
    assert ownskill.pooled(key) == {}


def test_relative_score_needs_shared_samples():
    """Two models that never overlap (one only in the first hour, one only later) have no shared
    samples: no relative score for either."""
    tr = make_track()
    early = {"gfs": (14.0, 200.0)}
    late = {"ecmwf": (14.0, 200.0)}
    bins = ownskill.log_bins(tr, T0, T0 + H * 3600)["bins"]
    half = len(bins) // 2
    fcs = {"gfs": [early["gfs"] if i < half else None for i in range(len(bins))],
           "ecmwf": [late["ecmwf"] if i >= half else None for i in range(len(bins))]}
    out, common = ownskill.score(bins, fcs, T0, T0 + H * 3600)
    assert common is None
    assert out["gfs"]["vector_rmse_rel_kn"] is None and out["ecmwf"]["vector_rmse_rel_kn"] is None


def test_two_boats_same_race_and_recording_are_separate():
    key = "vtest9"
    rep = {"available": True, "trusted": True, "hours": 6, "models": [
        {"model": "gfs", "n": 36, "vector_rmse_kn": 1.0, "vector_rmse_rel_kn": 1.0}]}
    a = ownskill.save_run(key, rep, race_id="r1", recording=T0, boat_id="boat-a")
    b = ownskill.save_run(key, rep, race_id="r1", recording=T0, boat_id="boat-b")
    assert a != b
    ownskill.set_use(a, False)
    assert ownskill.run_for(key, "r1", T0, "boat-a")["use"] is False
    assert ownskill.run_for(key, "r1", T0, "boat-b")["use"] is True
    assert ownskill.save_run(key, rep, race_id="r1", recording=T0, boat_id="boat-b") == b
    assert len(ownskill.area_state(key)["runs"]) == 2


def test_pooling_weighs_by_shared_samples():
    """The relative score uses only the shared samples: pooling weighs it by those (Codex round 3)."""
    tr = make_track(hours=6)
    bins = ownskill.log_bins(tr, T0, T0 + 6 * 3600)["bins"]
    n = len(bins)
    fcs = {"gfs": [(14.0, 200.0)] * n,                                   # everywhere
           "hrrr": [(13.0, 200.0) if i < 12 else None for i in range(n)]}  # first 2 h only
    out, _common = ownskill.score(bins, fcs, T0, T0 + 6 * 3600)
    assert out["gfs"]["n"] == n and out["gfs"]["n_rel"] == 12
    key = "vtest10"
    ownskill.set_enabled(key, True)
    ownskill.save_run(key, {"available": True, "trusted": True, "hours": 6,
                            "window": [T0, T0 + 6 * 3600],
                            "models": [{"model": m, **st} for m, st in out.items()]},
                      race_id="r1", recording=T0)
    p = ownskill.pooled(key)
    assert p["gfs"]["w"] == pytest.approx(2.0 * ownskill.OWN_HOUR_WEIGHT)
    assert p["gfs"]["hours"] == pytest.approx(2.0)


def test_rerun_keeps_models_it_could_not_fetch():
    key = "vtest11"
    full = ownskill.score_race(make_track(), T0, T0 + H * 3600, ["gfs", "ecmwf", "icon"],
                               fetch=stub_fetch({**FC, "icon": (12.5, 205.0)}))
    rid = ownskill.save_run(key, full, race_id="r1", recording=T0)
    part = ownskill.score_race(make_track(), T0, T0 + H * 3600, ["gfs", "ecmwf", "icon"],
                               fetch=stub_fetch({"gfs": (11.0, 195.0), "ecmwf": (13.0, 205.0)}))
    assert "icon" in part["missing"]
    assert ownskill.save_run(key, part, race_id="r1", recording=T0) == rid
    run = ownskill.area_state(key)["runs"][0]
    by = {m["model"]: m for m in run["models"]}
    assert set(by) == {"gfs", "ecmwf", "icon"}
    assert by["gfs"]["tws_bias_kn"] == pytest.approx(-1.0, abs=0.01)       # refreshed
    assert by["icon"]["kept_from"] and by["icon"]["tws_bias_kn"] == pytest.approx(0.5, abs=0.01)
    assert by["gfs"].get("kept_from") is None
    import json as _json
    import sqlite3 as _sq
    with _sq.connect(modelskill.SKILL_DB) as c:
        rep = _json.loads(c.execute("SELECT report_json FROM own_skill_runs WHERE id=?",
                                    (rid,)).fetchone()[0])
    assert rep["kept_bins"]["icon"] and rep["kept_bins"]["icon"][0][3] == [12.5, 205.0]
    assert "icon" not in rep["missing"]
    assert any("kept ICON" in x["detail"] for x in ownskill.area_state(key)["log"])


def test_backtest_only_learns_from_earlier_races():
    key = "vtest12"
    ownskill.set_enabled(key, True)
    later = T0 + 30 * 86400
    rep = {"available": True, "trusted": True, "hours": 6, "window": [later, later + 6 * 3600],
           "models": [{"model": "gfs", "n": 36, "n_rel": 36, "vector_rmse_kn": 1.0,
                       "vector_rmse_rel_kn": 1.0},
                      {"model": "ecmwf", "n": 36, "n_rel": 36, "vector_rmse_kn": 3.0,
                       "vector_rmse_rel_kn": 3.0}]}
    ownskill.save_run(key, rep, race_id="r2", recording=later)
    v = {"key": key, "label": key, "station": None, "stations": []}
    route_day = dt.datetime.fromtimestamp(T0, dt.timezone.utc).date()      # before the debriefed race
    w = modelskill.venue_weights(v, models=("gfs", "ecmwf"), race_date=route_day, refresh=False)
    assert not w["enabled"] and not (w["own_skill"] or {}).get("used")
    after = (dt.datetime.fromtimestamp(later, dt.timezone.utc) + dt.timedelta(days=1)).date()
    w2 = modelskill.venue_weights(v, models=("gfs", "ecmwf"), race_date=after, refresh=False)
    assert w2["own_skill"]["used"]

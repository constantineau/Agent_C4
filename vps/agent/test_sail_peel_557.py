"""#557: mid-peel, the sail advice judges the sail the peel is going TO, not the one coming down.

A peel flies two headsails for a while (J1 and J3 both up). The stored `hoisted` mirrors one
driver of the set (matcher._primary), so the advice judged the old sail and kept calling
"J1 -> J3, change now" after the J3 was already up. Now, when the sail a change calls for is
already in the flying set, the peel is under way: the advice is the target sail's, and
`peel_from` names the sail still to come down. No sail names in the logic: membership only.

Run:  PYTHONPATH=vps/agent:. python3 -m pytest vps/agent/test_sail_peel_557.py
"""
import json
import os

import pytest  # noqa: F401  (tools/ci/run.sh runs files that import pytest under pytest)

os.environ["BOAT_ID"] = "sr33"     # the shore agent's sail guide is its own boat's (#304)

from app import sails  # noqa: E402

BOAT = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "..", "lab", "boats", "sr33.json")))


def advise(sail):
    return sails.get_sail_advice(22, 40, sail, BOAT)


def test_the_old_sail_alone_still_owes_the_change():
    out = advise("J1")
    assert out["change_to"] == "J3" and out["fit"] == "overpowered"
    assert sails.settle_peel(out, ["J1"], advise) is out


def test_both_up_mid_peel_judges_the_target_and_names_the_old_one():
    out = sails.settle_peel(advise("J1"), ["J1", "J3"], advise)
    assert out["crew_sail"] == "J3"
    assert out["fit"] == "in_range" and not out.get("change_to")
    assert out["peel_from"] == "J1"


def test_the_flying_set_matches_any_case():
    out = sails.settle_peel(advise("J1"), ["j1", "j3"], advise)
    assert out["crew_sail"] == "J3" and out["peel_from"] == "J1"


def test_a_change_to_a_sail_not_flying_is_still_owed():
    out = advise("J1")
    assert sails.settle_peel(out, ["J1", "J2"], advise) is out


def test_no_change_called_leaves_the_advice_alone():
    out = sails.get_sail_advice(8, 40, "J1", BOAT)
    assert not out.get("change_to")
    assert sails.settle_peel(out, ["J1", "J3"], advise) is out


def test_unavailable_or_no_flying_set_is_a_no_op():
    gone = {"available": False, "note": "x"}
    assert sails.settle_peel(gone, ["J1", "J3"], advise) is gone
    out = advise("J1")
    assert sails.settle_peel(out, None, advise) is out
    assert sails.settle_peel(out, [], advise) is out


def test_names_only_by_family_with_a_fake_advisor():
    """No boat-specific names: the boat's own families say which sails share a slot."""
    calls = []

    def fake(sail):
        calls.append(sail)
        return {"available": True, "crew_sail": sail, "fit": "in_range", "change_to": None}
    src = {"sail_inventory": ["GENOA", "BLADE"], "sail_families": {"GENOA": "genoa", "BLADE": "jib"}}
    out = {"available": True, "crew_sail": "GENOA", "fit": "overpowered", "change_to": "BLADE"}
    got = sails.settle_peel(out, ["GENOA", "BLADE"], fake, src=src)
    assert calls == ["BLADE"] and got["crew_sail"] == "BLADE" and got["peel_from"] == "GENOA"


def test_two_sails_flown_together_are_not_a_peel():
    """Codex on #607: C0 + J2 fly together (different slots). Advice calling for the J2 that is
    already up keeps the C0's advice; the C0 is not 'coming down'."""
    def fake(sail):
        raise AssertionError("re-judged a combination as a peel: " + sail)
    out = {"available": True, "crew_sail": "C0", "fit": "wrong_angle", "change_to": "J2"}
    assert sails.settle_peel(out, ["C0", "J2"], fake, src={}) is out


def test_a_broken_sail_keeps_its_change_advice():
    """Never settle away advice about a broken sail: the J1 is marked out of service."""
    out = advise("J1")
    assert sails.settle_peel(out, ["J1", "J3"], advise, out_of_service={"J1"}) is out
    assert sails.settle_peel(out, ["J1", "J3"], advise, out_of_service={"j3"}) is out


def test_a_sail_of_no_known_family_is_never_a_peel():
    def fake(sail):
        raise AssertionError("guessed a slot for " + sail)
    out = {"available": True, "crew_sail": "BIG", "fit": "overpowered", "change_to": "SMALL"}
    assert sails.settle_peel(out, ["BIG", "SMALL"], fake, src={}) is out


def test_the_frozen_boat_models_own_families_make_a_peel():
    """Codex on #607: custom sails classed as jibs only in the frozen boat model are a peel, with
    the same vocabulary the advice uses (sails.vocab)."""
    bm = {"sail_inventory": ["HEAVY", "BLADE", "BIGKITE"],
          "sail_families": {"HEAVY": "jib", "BLADE": "jib", "BIGKITE": "asym"}}

    def fake(sail):
        return {"available": True, "crew_sail": sail, "fit": "in_range", "change_to": None}
    out = {"available": True, "crew_sail": "HEAVY", "fit": "underpowered", "change_to": "BLADE"}
    got = sails.settle_peel(out, ["HEAVY", "BLADE"], fake, src=sails.vocab(bm))
    assert got["crew_sail"] == "BLADE" and got["peel_from"] == "HEAVY"
    kite = {"available": True, "crew_sail": "HEAVY", "fit": "wrong_angle", "change_to": "BIGKITE"}
    assert sails.settle_peel(kite, ["HEAVY", "BIGKITE"], fake, src=sails.vocab(bm)) is kite


CUSTOM = {"sail_inventory": ["J1", "J3", "HEAVY", "BLADE"],
          "sail_families": {"HEAVY": "jib", "BLADE": "jib"}}


def test_one_answer_reads_one_guide(monkeypatch):
    """Codex round 4 on #607: the peel's second judgement uses the guide the first one read. A
    Deploy swapping the guide between the two can't mix them: the loader is read once."""
    reads = []
    real = sails._guide

    def counting():
        if sails._PINNED.get() is None:
            reads.append(1)
        return real()
    monkeypatch.setattr(sails, "_guide", counting)
    out = sails.get_sail_advice(22, 40, "J1", BOAT, flying=["J1", "J3"], out_of_service=set())
    assert out["crew_sail"] == "J3" and out["peel_from"] == "J1"
    assert len(reads) == 1, reads


def test_get_sail_advice_settles_from_the_flying_set():
    out = sails.get_sail_advice(22, 40, "J1", BOAT, flying=["J1", "J3"])
    assert out["crew_sail"] == "J3" and out["peel_from"] == "J1"
    assert sails.get_sail_advice(22, 40, "J1", BOAT, flying=["J1", "J3"],
                                 out_of_service={"J1"})["change_to"] == "J3"
    assert sails.get_sail_advice(22, 40, "J1", BOAT)["change_to"] == "J3"


def _fake_advice(table):
    """sails._advice stand-in: {sail: (fit, change_to)}; the boat's polar isn't aboard in CI."""
    def fake(tws, twa, sail, boat_model, src):
        fit, to = table.get(sail, ("in_range", None))
        return {"available": True, "crew_sail": sail, "fit": fit, "change_to": to}
    return fake


def test_engine_sail_endpoint(monkeypatch):
    """The Pi engine's GET /sail settles the peel from the crew's flying set."""
    import sys
    import tempfile
    sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "pi", "engine"))
    os.environ.setdefault("ENGINE_DB", os.path.join(tempfile.mkdtemp(), "engine", "engine.db"))
    os.environ.setdefault("ONBOARD_LIVE_WS", "false")
    import engine_app
    S = engine_app.sails
    monkeypatch.setattr(engine_app.matcher, "get_sail_state",
                        lambda: {"flying": ["J1", "J3"], "hoisted": "J1"})
    monkeypatch.setattr(engine_app.deviation, "_load_playbook", lambda: {"boat_model": CUSTOM})
    monkeypatch.setattr(S, "_with_chart", lambda out, tws, twa, src: out)
    monkeypatch.setattr(S, "_advice", _fake_advice({"J1": ("overpowered", "J3"),
                                                    "HEAVY": ("underpowered", "BLADE")}))
    monkeypatch.setattr(S, "_out_of_service", lambda: set())
    out = engine_app.sail(tws=22, twa=40)
    assert out["crew_sail"] == "J3" and out["peel_from"] == "J1" and not out.get("change_to")
    # an explicit `hoisted` asks about that sail alone: no peel settling
    one = engine_app.sail(tws=22, twa=40, hoisted="J1")
    assert one["change_to"] == "J3" and "peel_from" not in one
    # the J1 marked broken: its change advice stands
    monkeypatch.setattr(S, "_out_of_service", lambda: {"J1"})
    broke = engine_app.sail(tws=22, twa=40)
    assert broke["change_to"] == "J3" and "peel_from" not in broke
    # custom names the frozen boat model classes as jibs: a peel too
    monkeypatch.setattr(S, "_out_of_service", lambda: set())
    monkeypatch.setattr(engine_app.matcher, "get_sail_state",
                        lambda: {"flying": ["HEAVY", "BLADE"], "hoisted": "HEAVY"})
    custom = engine_app.sail(tws=22, twa=40)
    assert custom["crew_sail"] == "BLADE" and custom["peel_from"] == "HEAVY"

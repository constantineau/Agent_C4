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


def test_names_only_by_membership_with_a_fake_advisor():
    """No boat-specific names: any sail the change calls for that is flying settles the peel."""
    calls = []

    def fake(sail):
        calls.append(sail)
        return {"available": True, "crew_sail": sail, "fit": "in_range", "change_to": None}
    out = {"available": True, "crew_sail": "GENOA", "fit": "overpowered", "change_to": "BLADE"}
    got = sails.settle_peel(out, ["GENOA", "BLADE"], fake)
    assert calls == ["BLADE"] and got["crew_sail"] == "BLADE" and got["peel_from"] == "GENOA"


def test_engine_sail_endpoint_reads_the_flying_set(monkeypatch):
    """The Pi engine's GET /sail settles the peel from the crew's flying set."""
    import sys
    import tempfile
    sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "pi", "engine"))
    os.environ.setdefault("ENGINE_DB", os.path.join(tempfile.mkdtemp(), "engine", "engine.db"))
    os.environ.setdefault("ONBOARD_LIVE_WS", "false")
    import engine_app
    monkeypatch.setattr(engine_app.matcher, "get_sail_state",
                        lambda: {"flying": ["J1", "J3"], "hoisted": "J1"})
    monkeypatch.setattr(engine_app.deviation, "_load_playbook", lambda: {})

    def fake(tws, twa, sail, boat_model=None):     # the boat's polar isn't aboard in CI
        if sail == "J1":
            return {"available": True, "crew_sail": "J1", "fit": "overpowered", "change_to": "J3"}
        return {"available": True, "crew_sail": sail, "fit": "in_range", "change_to": None}
    monkeypatch.setattr(engine_app.sails, "get_sail_advice", fake)
    out = engine_app.sail(tws=22, twa=40)
    assert out["crew_sail"] == "J3" and out["peel_from"] == "J1" and not out.get("change_to")
    # an explicit `hoisted` asks about that sail alone: no peel settling
    one = engine_app.sail(tws=22, twa=40, hoisted="J1")
    assert one["change_to"] == "J3" and "peel_from" not in one

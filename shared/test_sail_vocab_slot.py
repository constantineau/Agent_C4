"""#557 / Codex on #607: which sails fill the same slot (a peel swaps two of them).

Run:  PYTHONPATH=. python3 shared/test_sail_vocab_slot.py
"""
from shared import sail_vocab as SV

ok = True


def check(name, cond):
    global ok
    ok = ok and bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}")


check("headsails share a slot", SV.slot("J1") == SV.slot("J3") == SV.slot("G2") == "headsail")
check("kites share a slot", SV.slot("A3") == SV.slot("S2") == "kite")
check("a Code 0 is its own slot", SV.slot("C0") == "code0" != SV.slot("J2"))
check("a staysail is its own slot", SV.slot("SS") == "staysail")
check("the boat's own families decide", SV.slot("Heavy", {"sail_families": {"Heavy": "jib"}}) == "headsail")
check("no known family: no slot, never guessed", SV.slot("BIG", {}) is None and SV.slot("") is None)
raise SystemExit(0 if ok else 1)

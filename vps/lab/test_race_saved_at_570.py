"""The race GET says when the race was last saved (#570 Fleet "saved" age, #572 Deploy rows), and
that time never goes back into the stored race. Run in-container: python test_race_saved_at_570.py
"""
import json
import os
import sys
import tempfile
import time

os.environ["INGESTED_DIR"] = tempfile.mkdtemp()

from app import main, store  # noqa: E402

ok = True


def check(name, cond):
    global ok
    ok = ok and bool(cond)
    print(("[OK ] " if cond else "[FAIL] ") + name)


before = time.time() - 2
main._write_race({"race_id": "t-saved", "name": "T", "saved_at": 123})
with open(os.path.join(main.INGESTED_DIR, "t-saved.json")) as f:
    disk = json.load(f)
check("a save that sends the GET's saved_at doesn't store it", "saved_at" not in disk)
got = main.race("t-saved")
check("the GET carries saved_at = the file's write time",
      isinstance(got, dict) and got.get("saved_at") and got["saved_at"] >= before)
check("store.race_saved_at matches the file", store.race_saved_at("t-saved") == got["saved_at"])
check("an unknown race has none", store.race_saved_at("nope") is None)
check("an unknown race is still a 404", getattr(main.race("nope"), "status_code", None) == 404)
check("Deploy readiness passes it on", '"saved_at": store.race_saved_at(race_id)' in
      open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "deploy.py")).read())

sys.exit(0 if ok else 1)

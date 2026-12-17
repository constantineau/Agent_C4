"""U3a route panes: the real optimizer result the node tests read is still what the optimizer
gives, and the Lab page is wired to the three panes.

1. tools/lab-web/fixtures/route_result_u3a.json (route_why.test.mjs reads it) equals a fresh
   `optimize_course` run of route_result_fixture.py, on every field Why this route reads. When
   the optimizer changes on purpose, regenerate it (the command is in route_result_fixture.py).
2. The fresh run itself: two models that split after an hour give the second beat the lowest
   agreement, the models are listed with their cycles, and every route check is there.
3. app.js / index.html / styles.css: the pane is in the Route rail, the per-check pills aren't
   shown twice, and the new styles use tokens only.

No network. Run in-container (make ci): python3 /repo/vps/lab/test_route_why_u3a.py
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import route_result_fixture as RF  # noqa: E402

WEB = os.path.join(HERE, "web")
ok = True


def check(name, cond):
    global ok
    ok = ok and bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}")


def read(name):
    return open(os.path.join(WEB, name)).read()


fresh = json.loads(json.dumps(RF.trimmed(RF.build())))   # through JSON, as the browser gets it
saved = json.load(open(RF.FIXTURE))

print("1. the committed fixture is a real optimizer result:")
legs = lambda r: [(lg["to"], lg["point_of_sail"], (lg.get("wind") or {}).get("confidence"))  # noqa: E731
                  for lg in r["legs"]]
check("legs: names, points of sail and model agreement match a fresh run", legs(fresh) == legs(saved))
for key in ("route_confidence", "min_confidence", "wind_coverage", "complete", "forecast_end",
            "limits", "start_epoch", "finish_epoch", "run_id", "race_id"):
    check(f"{key} matches", fresh.get(key) == saved.get(key))
check("windfield.models match", fresh["windfield"]["models"] == saved["windfield"]["models"])
check("safety.checks match", fresh["safety"]["checks"] == saved["safety"]["checks"])
check("steps: same rows (times, legs)",
      [(s["t"], s["leg"]) for s in fresh["steps"]] == [(s["t"], s["leg"]) for s in saved["steps"]])
check("the same top-level fields", sorted(fresh) == sorted(saved))
if not ok:
    print("  regenerate: python3 /repo/vps/lab/route_result_fixture.py > "
          "tools/lab-web/fixtures/route_result_u3a.json (lab image)")

print("2. the run says what the panes need:")
conf = [lg["wind"]["confidence"] for lg in fresh["legs"]]
check("the first beat: models agree", conf[0] >= 0.6)
check("the second beat: models split (below 0.4)", fresh["legs"][2]["point_of_sail"] == "beat"
      and conf[2] < 0.4)
check("two models listed with GRIB cycles", [m["model"] for m in fresh["windfield"]["models"]]
      == ["gfs", "hrrr"] and all(re.match(r"^\d{4}-\d\d-\d\d \d\dZ$", m["cycle"])
                                 for m in fresh["windfield"]["models"]))
check("all five route checks, each with a state",
      [c["id"] for c in fresh["safety"]["checks"]] == ["land", "depth", "zones", "marks", "chart"])
check("the limits summary is there (a boat limit was set)", fresh["limits"]["set"] == {"max_tws_up_kn": 30.0})
check("steps carry the time the slider moves to", all("t" in s for s in fresh["steps"]))

print("3. the page:")
app = read("app.js")
render = app[app.index("function renderOptResult("):app.index("function optLegRow(")]
check("Why this route sits in the Route rail", "RouteWhy.paneHtml(r, Date.now() / 1000)" in render)
check("the stats tile says the confidence in a word, not 0.73",
      "RouteWhy.confidenceWord(r)" in render and "confidence (low" not in render)
check("the route's safety panel leaves the check pills to Why this route",
      re.search(r'safetyPanel\(r\.safety, "route", \{[^}]*\}, \{ checks: typeof RouteWhy === "undefined" \}\)',
                render))
sp = app[app.index("function safetyPanel("):app.index("async function chartOverride(")]
check("safetyPanel still shows the pills by default (playbook, no-route)",
      'opts && opts.checks === false ? ""' in sp)
idx = read("index.html")
check("index.html loads routewhy.js", '<script src="/routewhy.js"></script>' in idx)
css = read("styles.css")
rw = "\n".join(line for line in css.splitlines() if re.match(r"\s*\.(rw|rh-legend|routemap \.mv-sw\.rh-legend)", line)
               or line.startswith("  border-top: 2px dashed"))
check("the new styles exist", ".rw-conf" in rw and "i.rh-dash" in rw)
check("the new styles use tokens only (no hex, no rgb)", not re.search(r"#[0-9a-fA-F]{3,6}\b|rgba?\(", rw))
check("the new styles' text is never under --fs-sm", not re.search(r"font-size:\s*\d", rw))
for f in ("routewhy.js", "routehistory.js"):           # (the #517 meteogram keeps its own)
    src = read(f)
    check(f"{f}: no inline colours", not re.search(r'["\']#[0-9a-fA-F]{3,6}["\']', src))
for word in ("Orin", "Helm %", "copilot"):
    check(f"routewhy.js doesn't say {word!r}", word not in read("routewhy.js"))

print("ALL OK" if ok else "FAILURES")
sys.exit(0 if ok else 1)

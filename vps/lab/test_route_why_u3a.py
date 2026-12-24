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
legs = lambda r: [(lg["to"], lg["point_of_sail"], (lg.get("wind") or {}).get("confidence"),  # noqa: E731
                   (lg.get("wind") or {}).get("models"), (lg.get("wind") or {}).get("conf_min"),
                   (lg.get("wind") or {}).get("no_wind"))
                  for lg in r["legs"]]
check("legs: names, points of sail and model agreement match a fresh run", legs(fresh) == legs(saved))
for key in ("route_confidence", "min_confidence", "wind_coverage", "wind_uncovered", "held", "complete", "forecast_end",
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

print("2b. Codex on #549, the second real run (both forecasts start late, HRRR stops at 1.5 h):")
gfresh = json.loads(json.dumps(RF.trimmed(RF.build("gaps"))))
gsaved = json.load(open(RF.FIXTURE_GAPS))
check("the gaps fixture matches a fresh run (legs, held, coverage, warnings)",
      legs(gfresh) == legs(gsaved) and all(gfresh.get(k) == gsaved.get(k) for k in
                                           ("held", "wind_coverage", "forecast_end", "warnings")))
gw = [lg["wind"] for lg in gfresh["legs"]]
check("legs on GFS alone carry models == 1 (and the 1.0 a lone sample gives)",
      [w["models"] for w in gw][2:] == [1, 1] and all(w["confidence"] == 1.0 for w in gw[2:]))
check("legs with both models carry models == 2", [w["models"] for w in gw][:2] == [2, 2])
check("wind_coverage still counts the held start as covered (100%)", gfresh["wind_coverage"] == 1.0)
check("held.start says how much of the route sailed before the forecast",
      0 < gfresh["held"]["start"] < 1 and gfresh["held"]["end"] == 0.0)
check("the split run has nothing held", fresh["held"] == {"start": 0.0, "end": 0.0, "start_n": 0, "end_n": 0})
check("a fixed test wind (no model list) gives models None, not 0",
      RF.O._leg_wind(RF.F.steady(10, 0), [{"lat": 44.0, "lon": -82.0, "t": 0}])[0] is None)

print("2c. Codex round 2: a split away from the midpoint; a finish within one frame step past the end:")
m2 = fresh["legs"][1]["wind"]
check("split run: the first run's midpoint reads agree, its lowest point reads split",
      m2["confidence"] >= 0.6 and m2["conf_min"] < 0.4)
check("conf_min is never above the midpoint's confidence",
      all(lg["wind"]["conf_min"] <= lg["wind"]["confidence"] for lg in fresh["legs"]))
efresh = json.loads(json.dumps(RF.trimmed(RF.build("edges"))))
esaved = json.load(open(RF.FIXTURE_EDGES))
check("the edges fixture matches a fresh run (legs, held, coverage, forecast_end)",
      legs(efresh) == legs(esaved) and all(efresh.get(k) == esaved.get(k) for k in
                                           ("held", "wind_coverage", "forecast_end", "warnings",
                                            "degraded")))
check("edges: legs whose midpoint misses HRRR's odd frame still dip (conf_min < confidence)",
      all(efresh["legs"][i]["wind"]["conf_min"] < efresh["legs"][i]["wind"]["confidence"]
          for i in (1, 3)))
last_t = max(fr.valid_time for frs in RF.field_edges().series.values() for fr in frs)
check("edges: the finish is past the last frame, within one frame step (30 min)",
      0 < efresh["finish_epoch"] - last_t <= 1800)
check("edges: the optimizer doesn't call it held (no forecast_end, not degraded)",
      efresh["forecast_end"] is None and efresh["degraded"] is False)
check("edges: wind_coverage says 100%, held.end says how much sailed on the edge frame",
      efresh["wind_coverage"] == 1.0 and 0 < efresh["held"]["end"] < 1)
wfe = RF.field_edges()
d_in = wfe.detail_at(RF.F.LAT0, RF.F.LON0, last_t - 60)
d_edge = wfe.detail_at(RF.F.LAT0, RF.F.LON0, last_t + 900)
d_held = wfe.detail_at(RF.F.LAT0, RF.F.LON0, last_t + 3600)
check("wind field: inside the frames, no edge_side; 15 min past, edge_side 'end' and not held",
      "edge_side" not in d_in and d_edge.get("edge_side") == "end" and not d_edge.get("held"))
check("wind field: past one frame step it is held, as before (no edge_side)",
      d_held.get("held") and d_held.get("held_side") == "end" and "edge_side" not in d_held)

print("2d. Codex round 3: every point, fallback wind, a held point in a long route:")


class _OnePointSplit:
    """A wind field that splits at one point only (index `at`): the old every-other-point walk
    skipped odd ones."""
    def __init__(self, at, gap=None):
        self.at, self.gap = at, gap

    def detail_at(self, lat, lon, t):
        if t == self.gap:
            return None
        return {"tws": 10, "twd": 0, "models": ["gfs", "hrrr"],
                "confidence": 0.1 if t == self.at else 0.95}


long_leg = [{"lat": 44.0, "lon": -82.0, "t": float(k)} for k in range(201)]
check("a split at one odd point of a 201-point leg is found",
      RF.O._leg_wind(_OnePointSplit(at=137.0), long_leg)[1] == 0.1)
check("one point with no wind is counted, not skipped",
      RF.O._leg_wind(_OnePointSplit(at=-1, gap=99.0), long_leg)[2] == 1)
nfresh = json.loads(json.dumps(RF.trimmed(RF.build("nowind"))))
nsaved = json.load(open(RF.FIXTURE_NOWIND))
check("the nowind fixture matches a fresh run",
      legs(nfresh) == legs(nsaved) and all(nfresh.get(k) == nsaved.get(k) for k in
                                           ("held", "wind_coverage", "warnings")))
check("nowind: every leg has points on fallback wind, and still reads confidence 1.0 / 2 models",
      all(lg["wind"]["no_wind"] > 0 and lg["wind"]["confidence"] == 1.0 and lg["wind"]["models"] == 2
          for lg in nfresh["legs"]))
check("nowind: wind_uncovered counts the points with no forecast, and matches the fixture",
      nfresh["wind_uncovered"] > 0 and nfresh["wind_uncovered"] == nsaved["wind_uncovered"]
      and fresh["wind_uncovered"] == 0)
check("the other runs have no fallback points", all(lg["wind"]["no_wind"] == 0 for lg in fresh["legs"]))
# one held point in a long route: a real wind field (edges: frames end at 2 h), 300 points
wfe2 = RF.field_edges()
end_t = max(fr.valid_time for frs in wfe2.series.values() for fr in frs)
# (a second apart: the last point sails half a second of the route's 50 min)
route = [{"lat": RF.F.LAT0, "lon": RF.F.LON0, "t": end_t - 3000 + k} for k in range(3001)]
route.append({"lat": RF.F.LAT0, "lon": RF.F.LON0, "t": end_t + 1})
hs = RF.O._held_share(wfe2, route)
check("one edge point in 3002 keeps a nonzero share and an exact count",
      hs["end"] == 0.01 and hs["end_n"] == 1 and hs["start"] == 0.0 and hs["start_n"] == 0)
# #586: the share is of the route's time, not its points. 300 points 10 s apart before the end,
# then 3 points an hour apart past it: 3 of 303 points (1%), but 3 of the route's 3.8 h held.
uneven = [{"lat": RF.F.LAT0, "lon": RF.F.LON0, "t": end_t - 3600 + k * 10} for k in range(300)]
uneven += [{"lat": RF.F.LAT0, "lon": RF.F.LON0, "t": end_t + 600 + k * 3600} for k in range(3)]
hu = RF.O._held_share(wfe2, uneven)
span = uneven[-1]["t"] - uneven[0]["t"]
want = ((uneven[-2]["t"] - uneven[-4]["t"]) / 2 + 3600 + 3600 / 2) / span    # half each side
print(f"     uneven: end {hu['end']} of the route's time (want {want:.2f}), {hu['end_n']} points")
check("held by time: 3 widely spaced points weigh what they sailed, not 1%",
      hu["end_n"] == 3 and abs(hu["end"] - round(want, 2)) < 1e-9 and hu["end"] > 0.5)
# the reverse: many held points close together at the end of a long route are a small share
dense = [{"lat": RF.F.LAT0, "lon": RF.F.LON0, "t": end_t - 9 * 3600 + k * 3600} for k in range(10)]
dense += [{"lat": RF.F.LAT0, "lon": RF.F.LON0, "t": end_t + 1 + k * 5} for k in range(10)]
hd = RF.O._held_share(wfe2, dense)
check("held by time: 10 of 20 points, but under a minute of 9 h is the smallest share",
      hd["end_n"] == 10 and hd["end"] == 0.01)
check("held share: an empty route is no share", RF.O._held_share(wfe2, []) ==
      {"start": 0.0, "end": 0.0, "start_n": 0, "end_n": 0})

# #587: one model has nothing to agree with: the plain briefing doesn't give an agreement figure
_key = RF.O.API_KEY
RF.O.API_KEY = None
try:
    full = RF.build()
    two = RF.O.briefing(full, "Test race")
    one_r = json.loads(json.dumps(full))
    one_r["windfield"]["models"] = one_r["windfield"]["models"][:1]
    one = RF.O.briefing(one_r, "Test race")
finally:
    RF.O.API_KEY = _key
check("two models: the briefing gives the agreement", "Model agreement" in two and "forecasts agree:" in two)
check("one model: 'One model. No agreement check.', no agreement figure",
      "One model. No agreement check." in one and "Model agreement" not in one and "forecasts agree" not in one)
print("     one-model briefing:", next(ln for ln in one.splitlines() if "One model" in ln))

# #602 review 2: each leg's caveats on their own, the same cases as the Lab's legs table
CASES = json.load(open(os.path.join(HERE, "..", "..", "tools", "lab-web", "fixtures",
                                    "leg_agreement_cases.json")))["cases"]
def _ctx(route):
    return RF.O._route_ctx({"windfield": {"models": [
        {"model": x[0], "members": x[1], "frames": 10, **({"members_loaded": x[2]} if len(x) > 2 else {})}
        for x in route]}})


for k in CASES:
    got = RF.O._leg_agreement(k["wind"], _ctx(k["route"]))
    check(f"leg agreement, {k['name']}: {k['word']} {k['notes']}", got == (k["word"], k["notes"]))
check("briefing tail: a split before one model ran out says both",
      RF.O._leg_agreement_text({"models": 1, "conf_min": 0.3}, _ctx([["gfs", 1], ["hrrr", 1]]))
      == " (forecasts agree: low; one model on part).")
check("briefing tail: agreeing with a gap says the gap",
      RF.O._leg_agreement_text({"models": 2, "conf_min": 0.9, "no_wind": 3}, _ctx([["gfs", 1], ["hrrr", 1]]))
      == " (forecasts agree: high; no forecast on part).")
check("briefing tail: one model for the route, nothing more to say",
      RF.O._leg_agreement_text({"models": 1, "conf_min": 1.0}, _ctx([["gfs", 1]])) == ".")
# #602 review 3: one ensemble's members can disagree; only one deterministic run has nothing to check
check("route runs: a deterministic model is one run, an ensemble one per member",
      _ctx([["gfs", 1]]) == {"runs": 1, "one_route": True, "ens": False}
      and _ctx([["gefs", 10]]) == {"runs": 10, "one_route": False, "ens": True}
      and _ctx([["gfs", 0]])["runs"] == 1)
check("route runs: an ensemble counts the members that loaded, not the ones asked for",
      _ctx([["gefs", 10, 1]]) == {"runs": 1, "one_route": True, "ens": False}
      and _ctx([["gefs", 10, 7]])["runs"] == 7)
# (the loader records members_loaded: test_model_corrections.py)
# a real run: the gaps fixture's later legs are on GFS alone, agreeing where both ran
_key = RF.O.API_KEY
RF.O.API_KEY = None
try:
    gfull = RF.build("gaps")
    gsplit = json.loads(json.dumps(gfull))
    gsplit["legs"][2]["wind"]["conf_min"] = 0.3      # the models split before HRRR ran out
    gtxt, stxt = RF.O.briefing(gfull, "Test race"), RF.O.briefing(gsplit, "Test race")
finally:
    RF.O.API_KEY = _key
ens_r = json.loads(json.dumps(gsplit))
ens_r["windfield"]["models"] = [{"model": "gefs", "members": 10, "frames": 40, "cycle": "2027-01-15 00Z"}]
for lg in ens_r["legs"]:
    lg["wind"].update(models=1, runs=10)
ens_r["legs"][1]["wind"]["conf_min"] = 0.2
RF.O.API_KEY = None
try:
    etxt = RF.O.briefing(ens_r, "Test race")
finally:
    RF.O.API_KEY = _key
leg_lines = lambda t: [ln for ln in t.splitlines() if ln.startswith("• To")]  # noqa: E731
check("real run with HRRR stopping: the one-model legs say so, no agreement",
      leg_lines(gtxt)[3].endswith("(only one model).") and "forecasts agree: high)" in leg_lines(gtxt)[0])
check("the same leg split before one model ran out: the split and the caveat",
      leg_lines(stxt)[2].endswith("(forecasts agree: low; one model on part)."))

check("one ensemble whose runs split: the agreement and the split are in the briefing",
      "Model agreement" in etxt and "One model" not in etxt
      and leg_lines(etxt)[1].endswith("(forecasts agree: low).")
      and leg_lines(etxt)[0].endswith("(forecasts agree: high)."))
check("real runs: each leg records its fewest runs (two deterministic models: 2)",
      all(lg["wind"].get("runs") == 2 for lg in fresh["legs"]))

print("3. the page:")
app = read("app.js")
render = app[app.index("function renderOptResult("):app.index("function optLegRow(")]
check("Why this route sits in the Route rail", "RouteWhy.paneHtml(r, Date.now() / 1000)" in render)
check("the stats tile says the confidence in a word, not 0.73",
      "RouteWhy.confidenceWord(r)" in render and "confidence (low" not in render)
check("the tile's colour comes from the same verdict as its word (Codex on #549)",
      'class="conf ${typeof RouteWhy !== "undefined" ? RouteWhy.confidenceClass(r) : confCls}"' in render)
check("the route's safety panel leaves the check pills to Why this route",
      re.search(r'safetyPanel\(r\.safety, "route", \{[^}]*\}, \{ checks: typeof RouteWhy === "undefined" \}\)',
                render))
sp = app[app.index("function safetyPanel("):app.index("async function chartOverride(")]
check("safetyPanel still shows the pills by default (playbook, no-route)",
      'opts && opts.checks === false ? ""' in sp)
run = app[app.index("async function runOptimize("):app.index("function renderOptResult(")]
check("after Find route, the result is scrolled into view (it sits below the fold on an iPad)",
      run.index("await renderGameplan();") < run.index('shown.scrollIntoView({ block: "start" })'))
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

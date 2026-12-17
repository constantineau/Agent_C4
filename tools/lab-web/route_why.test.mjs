// Why this route (U3a): confidence in words, the model runs and their age, every check in one list.
// The main cases read a REAL optimizer result (fixtures/route_result_u3a.json, made by
// vps/lab/route_result_fixture.py: optimize_course on two models that split after an hour);
// test_route_why_u3a.py keeps that file in step with the optimizer.
// Run: node --test tools/lab-web/route_why.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const RW = require(path.join(here, "..", "..", "vps", "lab", "web", "routewhy.js"));
const REAL = JSON.parse(fs.readFileSync(path.join(here, "fixtures", "route_result_u3a.json"), "utf8"));
const T0 = REAL.start_epoch;                     // 2027-01-15 08:00Z
const clone = () => JSON.parse(JSON.stringify(REAL));

test("the real result: models split on the second beat and the second run, by name", () => {
  const c = RW.confidence(REAL);
  assert.equal(c.level, "watch");
  assert.equal(c.text, "Models split on the second beat (to M3) and the second run (to Finish).");
  assert.equal(c.more, "");
  assert.equal(RW.confidenceWord(REAL), "Split");
});

test("leg names count by point of sail; a lone one is just 'the reach'", () => {
  assert.deepEqual(RW.legNames(REAL.legs), ["the first beat (to M1)", "the first run (to M2)",
    "the second beat (to M3)", "the second run (to Finish)"]);
  assert.deepEqual(RW.legNames([{ point_of_sail: "beat", to: "A" }, { point_of_sail: "reach", to: "B" }]),
    ["the beat (to A)", "the reach (to B)"]);
});

test("every leg agreeing, partly agreeing, one model, no figure", () => {
  const r = clone();
  r.legs.forEach((l) => { l.wind.confidence = 0.9; });
  assert.deepEqual(RW.confidence(r), { level: "ok", text: "Models agree on every leg." });
  assert.equal(RW.confidenceWord(r), "Agree");
  r.legs[2].wind.confidence = 0.5;
  assert.equal(RW.confidence(r).text, "Models partly agree on the second beat (to M3).");
  assert.equal(RW.confidenceWord(r), "Partly");
  r.legs[3].wind.confidence = 0.2;
  assert.equal(RW.confidence(r).text, "Models split on the second run (to Finish).");
  assert.equal(RW.confidence(r).more, "They partly agree on the second beat (to M3).");
  r.windfield.models = r.windfield.models.slice(0, 1);
  assert.equal(RW.confidence(r).text, "One model only. Nothing to check it against.");
  assert.equal(RW.confidenceWord(r), "One model");
  const none = clone();
  none.legs.forEach((l) => { l.wind = null; });
  assert.equal(RW.confidence(none).level, "na");
});

test("model runs: newest first, with their age; a 'not here' model isn't one it used", () => {
  const ms = RW.models(REAL, T0);
  assert.deepEqual(ms.map((m) => [m.name, m.run, m.age, m.old]),
    [["HRRR", "06Z run", "2 h old", false], ["GFS", "00Z run", "8 h old", false]]);
  const r = clone();
  r.windfield.models[0].cycle_fallbacks = 1;
  r.windfield.models.push({ model: "hrdps", cycle: null, frames: 0, note: "HRDPS: not here (Canada only)" });
  const later = RW.models(r, T0 + 10 * 3600);
  assert.equal(later.length, 2);
  assert.deepEqual(later.map((m) => m.old), [false, true]);         // 12 h, 18 h
  assert.match(later[1].notes.join(), /older run/);
  // an Open-Meteo run has no cycle time: no age, never "old"
  const om = RW.models({ windfield: { models: [{ model: "icon", cycle: "open-meteo icon_seamless (latest run)", frames: 20 }] } }, T0);
  assert.deepEqual([om[0].run, om[0].age, om[0].old], ["latest run", "", false]);
});

test("checks: the route checks as the optimizer gave them, the limits, the forecast coverage", () => {
  const ck = RW.checks(REAL);
  assert.deepEqual(ck.map((c) => [c.id, c.state]), [["land", "watch"], ["depth", "watch"], ["zones", "watch"],
    ["marks", "ok"], ["chart", "watch"], ["limits", "ok"], ["coverage", "ok"]]);
  assert.equal(ck[0].text, "not checked.");                      // not "Land: Land not checked."
  assert.equal(ck[1].text, "not checked. No depth chart.");
  assert.equal(ck[2].text, "not checked.");
  assert.equal(ck[3].text, "passed.");
  assert.equal(ck[5].text, "Route stays inside them.");
  assert.equal(ck[6].text, "Forecast covers the whole route.");
  assert.equal(RW.checksSummary(ck), "3 of 7 passed, 4 not checked or partly.");
});

test("checks: broken limits, no limits, short forecast, no finish, an old verdict", () => {
  const r = clone();
  r.limits.broken = { max_tws_up_kn: 1800 };
  r.limits.notes = ["Breaks your limits: upwind over 30 kn for 30 min."];
  let lim = RW.checks(r).find((c) => c.id === "limits");
  assert.deepEqual([lim.state, lim.text], ["act", "Breaks your limits: upwind over 30 kn for 30 min."]);
  r.limits = null;
  lim = RW.checks(r).find((c) => c.id === "limits");
  assert.deepEqual([lim.state, lim.text], ["na", "None set."]);
  r.forecast_end = { epoch: T0, hours_short: 3.5 };
  assert.equal(RW.checks(r).find((c) => c.id === "coverage").text, "Forecast ends 3.5 h before the finish.");
  r.complete = false;
  assert.equal(RW.checks(r).find((c) => c.id === "coverage").state, "act");
  r.complete = true; r.forecast_end = null; r.wind_coverage = 0.72;
  assert.deepEqual(RW.checks(r).filter((c) => c.id === "coverage").map((c) => [c.state, c.text]),
    [["watch", "Forecast covers 72% of the route."]]);
  r.safety = { ok: true };
  assert.deepEqual(RW.checks(r)[0], { id: "route", label: "Route checks", state: "watch", text: "Not listed. Run it again." });
});

test("the pane: plain words, no agreement numbers, every model and check listed", () => {
  const html = RW.paneHtml(REAL, T0);
  assert.match(html, /Why this route/);
  assert.match(html, /Models split on the second beat/);
  assert.match(html, /<b>HRRR<\/b> 06Z run, 2 h old/);
  assert.equal((html.match(/class="rw-check /g) || []).length, 7);
  assert.match(html, /data-check="land"/);
  for (const n of [REAL.route_confidence, REAL.min_confidence, ...REAL.legs.map((l) => l.wind.confidence)]) {
    assert.ok(!html.includes(">" + n) && !html.includes(" " + n + " "), "no raw number " + n);
  }
  assert.doesNotMatch(html, /style=/);                     // tokens via classes only
  assert.equal(RW.paneHtml({ available: false }, T0), "");
  assert.equal(RW.paneHtml(null, T0), "");
});

test("the pane escapes what it shows", () => {
  const r = clone();
  r.legs[2].to = "<b>x</b>";
  r.safety.checks[0].texts = ['Land <script>'];
  const html = RW.paneHtml(r, T0);
  assert.ok(!html.includes("<b>x</b>") && !html.includes("<script>"));
});

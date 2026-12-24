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
const EDGES = JSON.parse(fs.readFileSync(path.join(here, "fixtures", "route_result_u3a_edges.json"), "utf8"));
const NOWIND = JSON.parse(fs.readFileSync(path.join(here, "fixtures", "route_result_u3a_nowind.json"), "utf8"));
const GAPS = JSON.parse(fs.readFileSync(path.join(here, "fixtures", "route_result_u3a_gaps.json"), "utf8"));
const clone = () => JSON.parse(JSON.stringify(REAL));

test("the real result: models split on the first run, the second beat and the second run, by name", () => {
  const c = RW.confidence(REAL);
  assert.equal(c.level, "watch");
  // the first run's midpoint reads 0.72; the split comes at its end (conf_min 0.3)
  assert.deepEqual([REAL.legs[1].wind.confidence, REAL.legs[1].wind.conf_min], [0.72, 0.3]);
  assert.equal(c.text, "Models split on the first run (to M2), the second beat (to M3) and the second run (to Finish).");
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
  r.legs.forEach((l) => { l.wind.confidence = l.wind.conf_min = 0.9; });
  assert.deepEqual(RW.confidence(r), { level: "ok", word: "Agree", text: "Models agree on every leg.", more: "" });
  assert.equal(RW.confidenceWord(r), "Agree");
  r.legs[2].wind.confidence = r.legs[2].wind.conf_min = 0.5;
  assert.equal(RW.confidence(r).text, "Models partly agree on the second beat (to M3).");
  assert.equal(RW.confidenceWord(r), "Partly");
  r.legs[3].wind.confidence = r.legs[3].wind.conf_min = 0.2;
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
  assert.match(html, /Models split on the first run/);
  assert.match(html, /<b>HRRR<\/b> 06Z run, 2 h old/);
  assert.equal((html.match(/class="rw-check /g) || []).length, 7);
  assert.match(html, /data-check="land"/);
  for (const n of [REAL.route_confidence, REAL.min_confidence, ...REAL.legs.map((l) => l.wind.confidence), ...REAL.legs.map((l) => l.wind.conf_min)]) {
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

// ---- Codex on #549 ---------------------------------------------------------------------------
test("real run, HRRR stops partway: legs on GFS alone are 'one model', never 'agree'", () => {
  // the optimizer gives those legs confidence 1.0: one sample has nothing to disagree with
  assert.deepEqual(GAPS.legs.map((l) => [l.wind.models, l.wind.confidence]), [[2, 0.93], [2, 0.93], [1, 1], [1, 1]]);
  const c = RW.confidence(GAPS);
  assert.equal(c.level, "watch");
  assert.equal(c.word, "One model");
  assert.equal(c.text, "Only one model on the second beat (to M3) and the second run (to Finish). Nothing to check it against.");
  assert.equal(c.more, "Models agree on the other legs.");
  assert.equal(RW.confidenceClass(GAPS), "warn");
  assert.doesNotMatch(RW.paneHtml(GAPS, T0), /Models agree on every leg/);
});

test("a one-model leg beside a split one is said too; a leg with no figure is said", () => {
  const r = clone();
  r.legs[0].wind.models = r.legs[0].wind.runs = 1;
  const c = RW.confidence(r);
  assert.equal(c.text, "Models split on the first run (to M2), the second beat (to M3) and the second run (to Finish).");
  assert.equal(c.more, "Only one model on the first beat (to M1). Nothing to check it against.");
  const u = clone();
  u.legs.forEach((l) => { l.wind.confidence = l.wind.conf_min = 0.9; });
  u.legs[1].wind = null;
  assert.equal(RW.confidence(u).text, "Models agree where there is a figure.");
  assert.equal(RW.confidence(u).more, "No agreement figure for the first run (to M2).");
  assert.notEqual(RW.confidence(u).level, "ok");
});

test("a result from before the per-leg model count never says 'every leg'", () => {
  const r = clone();
  r.legs.forEach((l) => { l.wind.confidence = 0.9; delete l.wind.models; delete l.wind.conf_min; });
  const c = RW.confidence(r);
  assert.equal(c.level, "watch");
  assert.equal(c.text, "Models agree.");
  assert.match(c.more, /Run it again/);
});

test("the stats tile's colour comes from the same verdict as its word", () => {
  assert.deepEqual([RW.confidenceWord(REAL), RW.confidenceClass(REAL)], ["Split", "warn"]);
  // the average (0.58) would have been near-green; the worst leg decides
  const r = clone();
  r.route_confidence = 0.9;
  assert.equal(RW.confidenceClass(r), "warn");
  r.legs.forEach((l) => { l.wind.confidence = l.wind.conf_min = 0.9; });
  assert.deepEqual([RW.confidenceWord(r), RW.confidenceClass(r)], ["Agree", "ok"]);
});

test("real run, forecast starts after the gun: coverage fails though wind_coverage says 100%", () => {
  assert.equal(GAPS.wind_coverage, 1);
  assert.equal(GAPS.forecast_end, null);
  assert.ok(GAPS.held.start > 0);
  const cov = RW.checks(GAPS).find((c) => c.id === "coverage");
  assert.equal(cov.state, "act");
  assert.equal(cov.text, `Forecast starts after the gun: the first ${Math.round(GAPS.held.start * 100)}% of the route uses the first forecast hour, held.`);
});

test("held end without a forecast_end, and an old result with only the warning", () => {
  const r = clone();
  r.held = { start: 0, end: 0.2 };
  assert.deepEqual(RW.checks(r).filter((c) => c.id === "coverage").map((c) => [c.state, c.text]),
    [["act", "Past the forecast's end for 20% of the route: the last hour is held."]]);
  const old = clone();
  delete old.held;
  old.warnings = ["Forecast starts after the gun: first hours use the first forecast."];
  assert.equal(RW.checks(old).find((c) => c.id === "coverage").text,
    "Forecast starts after the gun: the start uses the first forecast hour, held.");
  assert.equal(RW.checks(REAL).find((c) => c.id === "coverage").state, "ok");   // nothing held
});

// ---- Codex round 2 on #549 ---------------------------------------------------------------------
test("real runs, split away from a leg's midpoint: the verdict reads the leg's lowest agreement", () => {
  // the split fixture: the first run's midpoint says 0.72 (agree), its end 0.3 (split)
  const m2 = REAL.legs[1].wind;
  assert.deepEqual([m2.confidence, m2.conf_min], [0.72, 0.3]);
  assert.match(RW.confidence(REAL).text, /^Models split on the first run \(to M2\)/);
  const mid = JSON.parse(JSON.stringify(REAL));
  mid.legs.forEach((l) => { delete l.wind.conf_min; });       // midpoint only: it was missed
  assert.doesNotMatch(RW.confidence(mid).text, /first run/);
  // the edges fixture: HRRR differs in one frame only; legs whose midpoint misses it still dip
  for (const i of [1, 3]) {
    const w = EDGES.legs[i].wind;
    assert.equal(w.confidence, 1);
    assert.ok(w.conf_min < 0.8, `leg ${i} conf_min ${w.conf_min}`);
  }
  assert.equal(RW.confidence(EDGES).text, "Models split on the second beat (to M3).");
});

test("real run, finish within one frame step past the last forecast: not 'covers the whole route'", () => {
  assert.equal(EDGES.wind_coverage, 1);
  assert.equal(EDGES.forecast_end, null);      // the optimizer doesn't call it held...
  assert.equal(EDGES.degraded, false);
  assert.ok(EDGES.held.end > 0);               // ...but the edge frame stood in
  const cov = RW.checks(EDGES).find((c) => c.id === "coverage");
  assert.equal(cov.state, "act");
  assert.equal(cov.text, `Past the forecast's end for ${Math.round(EDGES.held.end * 100)}% of the route: the last hour is held.`);
});

// ---- Codex round 3 on #549 ---------------------------------------------------------------------
test("real run, part of each leg on fallback wind: agreement unknown, never 'agree'", () => {
  // every leg reads confidence 1.0 from two models where the forecast reaches
  assert.ok(NOWIND.legs.every((l) => l.wind.confidence === 1 && l.wind.models === 2 && l.wind.no_wind > 0));
  const c = RW.confidence(NOWIND);
  assert.equal(c.level, "watch");
  assert.equal(c.word, "Unknown");
  assert.equal(c.text, "No forecast for part of the first beat (to M1), the first run (to M2) and 2 more legs. Agreement there is unknown.");
  assert.equal(c.more, "");
  assert.equal(RW.confidenceClass(NOWIND), "warn");
  assert.doesNotMatch(RW.paneHtml(NOWIND, T0), /Models agree on every leg/);
  assert.equal(RW.checks(NOWIND).find((x) => x.id === "coverage").state, "watch");   // 65%
});

test("one fallback leg beside agreeing ones names both", () => {
  const r = JSON.parse(JSON.stringify(NOWIND));
  r.legs.forEach((l, i) => { if (i !== 1) l.wind.no_wind = 0; });
  const c = RW.confidence(r);
  assert.equal(c.text, "No forecast for part of the first run (to M2). Agreement there is unknown.");
  assert.equal(c.more, "Models agree on the other legs.");
});

test("one held or edge point fails coverage, even when its share rounds to 0", () => {
  const r = clone();
  r.held = { start: 0, end: 0, start_n: 0, end_n: 1 };
  const cov = RW.checks(r).find((x) => x.id === "coverage");
  assert.deepEqual([cov.state, cov.text], ["act", "Past the forecast's end for 1% of the route: the last hour is held."]);
  r.held = { start: 0, end: 0, start_n: 1, end_n: 0 };
  assert.equal(RW.checks(r).find((x) => x.id === "coverage").state, "act");
  assert.deepEqual(EDGES.held, { start: 0, end: 0.13, start_n: 0, end_n: 4 });   // by time (#586): 0.18 by points
});

// ---- Codex round 4 on #549 ---------------------------------------------------------------------
test("99.6% covered: never 'the whole route'; the points without a forecast are said", () => {
  const r = clone();
  r.wind_coverage = 1;            // the optimizer rounds 0.996 to 1.0
  r.wind_uncovered = 1;
  const cov = () => RW.checks(r).find((x) => x.id === "coverage");
  assert.deepEqual([cov().state, cov().text], ["ok", "Forecast covers 99% of the route (1 point without a forecast)."]);
  r.wind_coverage = 0.996; r.wind_uncovered = 3;
  assert.equal(cov().text, "Forecast covers 99% of the route (3 points without a forecast).");
  r.wind_coverage = 0.72; r.wind_uncovered = 40;
  assert.equal(cov().text, "Forecast covers 72% of the route (40 points without a forecast).");
  // an older result with no count: floored, and only 1.0 is the whole route
  delete r.wind_uncovered; r.wind_coverage = 0.996;
  assert.equal(cov().text, "Forecast covers 99% of the route.");
  r.wind_coverage = 1;
  assert.equal(cov().text, "Forecast covers the whole route.");
});

test("real runs carry the count: 0 where the forecast reaches everywhere, more where it doesn't", () => {
  assert.equal(REAL.wind_uncovered, 0);
  assert.equal(RW.checks(REAL).find((x) => x.id === "coverage").text, "Forecast covers the whole route.");
  assert.ok(NOWIND.wind_uncovered > 0);
  assert.match(RW.checks(NOWIND).find((x) => x.id === "coverage").text,
    new RegExp(`\\(${NOWIND.wind_uncovered} points without a forecast\\)`));
});

// ---- #586: one model hides a forecast gap; a split hides behind one model or a gap ----------------
test("one model, part of a leg on fallback wind: the gap is still said", () => {
  const r = JSON.parse(JSON.stringify(NOWIND));
  r.windfield.models = r.windfield.models.slice(0, 1);
  r.legs.forEach((l, i) => { if (i !== 1) l.wind.no_wind = 0; });
  const c = RW.confidence(r);
  assert.equal(c.word, "One model");
  assert.equal(c.text, "One model only. Nothing to check it against.");
  assert.equal(c.more, "No forecast for part of the first run (to M2).");
  // no gap: nothing more to say
  r.legs[1].wind.no_wind = 0;
  assert.equal(RW.confidence(r).more, "");
});

test("a leg split on one part and on one model for the rest says both", () => {
  const r = clone();
  r.legs.forEach((l) => { l.wind.confidence = l.wind.conf_min = 0.9; });
  r.legs[1].wind.models = r.legs[1].wind.runs = 1; r.legs[1].wind.conf_min = 0.3;    // split while both ran, then one model
  let c = RW.confidence(r);
  assert.equal(c.word, "Split");
  assert.equal(c.text, "Models split on the first run (to M2).");
  assert.equal(c.more, "Only one model on part of the first run (to M2). Nothing to check it against.");
  // the same behind a forecast gap
  r.legs[1].wind.models = r.legs[1].wind.runs = 2; r.legs[1].wind.no_wind = 4;
  c = RW.confidence(r);
  assert.equal(c.text, "Models split on the first run (to M2).");
  assert.equal(c.more, "No forecast for part of the first run (to M2). Agreement there is unknown.");
  // partly agreeing behind one model: "Partly", not "One model"
  r.legs[1].wind.no_wind = 0; r.legs[1].wind.models = r.legs[1].wind.runs = 1; r.legs[1].wind.conf_min = 0.5;
  c = RW.confidence(r);
  assert.equal(c.word, "Partly");
  assert.equal(c.text, "Models partly agree on the first run (to M2).");
});

// ---- #587: one forecast has nothing to agree with: the legs table says so -------------------------
test("legs table agreement: a dash with one model, on the route or on the leg", () => {
  assert.deepEqual([RW.legAgreement(REAL, REAL.legs[0]).word, RW.legAgreement(REAL, REAL.legs[0]).cls], ["high", "ok"]);
  assert.deepEqual([RW.legAgreement(REAL, REAL.legs[2]).word, RW.legAgreement(REAL, REAL.legs[2]).cls], ["low", "bad"]);
  // the lowest agreement along the leg, as the pane reads it (the midpoint says 0.72)
  assert.equal(RW.legAgreement(REAL, REAL.legs[1]).word, "low");
  const one = clone();
  one.windfield.models = one.windfield.models.slice(0, 1);
  for (const l of one.legs) {
    assert.deepEqual(RW.legAgreement(one, l), { word: "—", cls: "", notes: [], title: "One model. No agreement check." });
  }
  // GAPS: the last legs on one model only, agreeing where both ran
  assert.deepEqual([RW.legAgreement(GAPS, GAPS.legs[3]).word, RW.legAgreement(GAPS, GAPS.legs[3]).title], ["—", "Only one model."]);
  assert.equal(RW.legAgreement(GAPS, GAPS.legs[0]).word, "high");
  assert.equal(RW.legAgreement(REAL, { wind: null }).word, "—");
});

// ---- #602 review 2: every caveat on its own, the same rule for the table, pane and briefing ------
const CASES = JSON.parse(fs.readFileSync(path.join(here, "fixtures", "leg_agreement_cases.json"), "utf8")).cases;
const routeOf = (ms) => ({ windfield: { models: ms.map(([model, members, loaded]) =>
  ({ model, members, ...(loaded != null ? { members_loaded: loaded } : {}), frames: 10 })) } });

test("legs table: each leg's agreement and caveats (shared cases)", () => {
  for (const k of CASES) {
    const a = RW.legAgreement(routeOf(k.route), { wind: k.wind });
    assert.deepEqual([a.word, a.cls, a.notes], [k.word, k.cls, k.notes], k.name);
    if (k.notes.length) assert.ok(a.title, k.name + ": the caveat is in the title");
  }
});

test("a gap beside agreeing models is never a plain green 'high'", () => {
  const a = RW.legAgreement(REAL, { wind: { models: 2, conf_min: 0.9, no_wind: 3 } });
  assert.equal(a.word, "high");
  assert.equal(a.cls, "warn");
  assert.equal(a.title, "No forecast on part.");
});

test("the pane: a leg with a gap AND one model says both", () => {
  const r = clone();
  r.legs.forEach((l) => { l.wind.confidence = l.wind.conf_min = 0.9; });
  r.legs[1].wind.models = r.legs[1].wind.runs = 1; r.legs[1].wind.no_wind = 2; r.legs[1].wind.conf_min = 1;
  const c = RW.confidence(r);
  assert.equal(c.text, "No forecast for part of the first run (to M2). Agreement there is unknown.");
  assert.equal(c.more, "Models agree on the first beat (to M1), the second beat (to M3) and the second run (to Finish). "
    + "Only one model on the first run (to M2). Nothing to check it against.");
  // and split where both ran: all three
  r.legs[1].wind.conf_min = 0.3;
  const s = RW.confidence(r);
  assert.equal(s.text, "Models split on the first run (to M2).");
  assert.equal(s.more, "No forecast for part of the first run (to M2). Agreement there is unknown. "
    + "Only one model on part of the first run (to M2). Nothing to check it against.");
});


// ---- #602 review 3: one ensemble's runs can disagree; only a single run has nothing to check -------
test("one ensemble: its runs' agreement is said, never 'One model'", () => {
  const r = clone();
  r.windfield.models = [{ model: "gefs", members: 10, frames: 40, cycle: "2027-01-15 00Z" }];
  r.legs.forEach((l) => { l.wind.models = 1; l.wind.runs = 10; l.wind.confidence = l.wind.conf_min = 0.9; });
  assert.deepEqual(RW.confidence(r), { level: "ok", word: "Agree", text: "GEFS runs agree on every leg.", more: "" });
  r.legs[2].wind.conf_min = 0.2;
  const c = RW.confidence(r);
  assert.deepEqual([c.word, c.text], ["Split", "GEFS runs split on the second beat (to M3)."]);
  assert.equal(RW.confidenceClass(r), "warn");
  assert.deepEqual([RW.legAgreement(r, r.legs[2]).word, RW.legAgreement(r, r.legs[2]).title], ["low", ""]);
  // one deterministic run: the dash and "One model" as before
  r.windfield.models = [{ model: "gfs", members: 1, frames: 40 }];
  assert.equal(RW.confidence(r).text, "One model only. Nothing to check it against.");
  assert.equal(RW.legAgreement(r, r.legs[2]).word, "—");
  // an older result without member counts: a model is one run
  r.windfield.models = [{ model: "gfs", frames: 40 }];
  assert.equal(RW.confidenceWord(r), "One model");
});

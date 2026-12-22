// pi/console/dashboard/dataage.js (#391, UX U4): the data age on every tile. Pins: current reads
// show a quiet age, a value the link held past its bar is "old" (why: link), a channel the engine
// calls late is "old" (why: sensor), a dead channel is "dead", nothing at all is "none"; a
// negative engine age counts as 0; the words are short and plain ("40 s old").
// Run: node pi/console/test_dataage.js (no deps).
"use strict";
const DA = require("./dashboard/dataage.js");

let failed = 0;
function test(name, fn) {
  try { fn(); console.log("  ok  " + name); } catch (e) { failed++; console.log("  FAIL " + name + ": " + e.message); }
}
function ok(c, msg) { if (!c) throw new Error(msg); }

test("short words: s, min, h", () => {
  ok(DA.short(3200) === "3 s" && DA.short(40000) === "40 s", "seconds");
  ok(DA.short(5 * 60000) === "5 min" && DA.short(3 * 3600000) === "3 h", "minutes/hours");
  ok(DA.short(-500) === "0 s", "negative");
});

test("current: a quiet age, no 'old'", () => {
  const a = DA.of(2000, false, []);
  ok(a.state === "ok" && a.text === "2 s" && /Updated 2 s ago/.test(a.say), JSON.stringify(a));
});

test("held by the link past its bar: old, why link, '40 s old'", () => {
  const a = DA.of(40000, true, []);
  ok(a.state === "old" && a.why === "link" && a.text === "40 s old", JSON.stringify(a));
});

test("nothing from the engine: none", () => {
  const a = DA.of(Infinity, false, []);
  ok(a.state === "none" && a.text === "no data", JSON.stringify(a));
});

const COND = { available: true, raw: {
  tws: { value: 12, age_s: 1.2, state: "ok" }, twd: { value: 220, age_s: 25, state: "late" },
  twa: { value: 40, age_s: -1, state: "ok" }, lat: { value: 45, age_s: 400, state: "dead" }, lon: { value: -82, age_s: 1, state: "ok" } } };

test("sensor ages come from the engine's /conditions raw, aged by the poll since", () => {
  const s = DA.sensorsFor("wind", COND, 2000);
  ok(s.length === 2 && s[0].ms === 3200 && s[1].ms === 27000 && s[1].state === "late", JSON.stringify(s));
  ok(DA.sensorsFor("sail", COND, 0).find((x) => x.ch === "twa").ms === 0, "negative engine age is 0");
  ok(DA.sensorsFor("ais", COND, 0).length === 0, "a tile with no channels has no sensor clock");
  ok(DA.sensorsFor("wind", null, 0).length === 0, "no answer: nothing to judge per channel");
  ok(DA.sensorsFor("wind", { available: true, tws: 12 }, 0).length === 0, "an engine with no raw: not judged per channel");
  const none = DA.sensorsFor("wind", { available: false }, 0);
  ok(none.length === 2 && none.every((x) => x.missing), "available: false = every channel missing: " + JSON.stringify(none));
});

test("a late channel makes the tile old (why sensor), with the channel's age", () => {
  const a = DA.of(2000, false, DA.sensorsFor("wind", COND, 2000));
  ok(a.state === "old" && a.why === "sensor" && a.text === "27 s old" && /Sensor late/.test(a.say), JSON.stringify(a));
});

test("a dead channel wins: dead, don't trust", () => {
  const a = DA.of(2000, true, DA.sensorsFor("eta", COND, 2000));
  ok(a.state === "dead" && a.why === "sensor" && a.text === "7 min old" && /Sensor not sending/.test(a.say), JSON.stringify(a));
});

test("current channels older than the poll show the channel's age, still ok", () => {
  const a = DA.of(1000, false, [{ ch: "tws", ms: 4000, state: "ok" }]);
  ok(a.state === "ok" && a.text === "4 s", JSON.stringify(a));
});

test("the link held longer than a late sensor: the link's age and why", () => {
  const a = DA.of(60000, true, [{ ch: "twd", ms: 30000, state: "late" }]);
  ok(a.state === "old" && a.why === "link" && a.text === "1 min old", JSON.stringify(a));
});

test("Codex #552: a late channel is old even when a poll age is larger (3 s late GPS, 6 s poll)", () => {
  const a = DA.of(6000, false, [{ ch: "lat", ms: 3000, state: "late" }, { ch: "lon", ms: 1000, state: "ok" }]);
  ok(a.state === "old" && a.why === "sensor" && a.text === "6 s old" && /Sensor late/.test(a.say), JSON.stringify(a));
});

test("a dead channel shows the oldest age it has, not a smaller poll's", () => {
  const a = DA.of(9000, false, [{ ch: "lat", ms: 4000, state: "dead" }]);
  ok(a.state === "dead" && a.text === "9 s old", JSON.stringify(a));
});

test("Codex round 4: the /conditions answer held past its bar makes a sensor tile old, never ok", () => {
  // navigator 1 s old, the held conditions 30 s old, their channels were fresh when answered
  const a = DA.of(1000, false, [{ ch: "lat", ms: 30500, state: "ok" }], { ms: 30000, old: true, gone: false });
  ok(a.state === "old" && a.why === "link" && a.text === "31 s old", JSON.stringify(a));
  const fresh = DA.of(1000, false, [{ ch: "lat", ms: 1500, state: "ok" }], { ms: 1000, old: false, gone: false });
  ok(fresh.state === "ok", "a current conditions answer: " + JSON.stringify(fresh));
});

test("Codex round 4: no /conditions answer at all (dropped or never): old, 'no sensor data'", () => {
  const a = DA.of(1000, false, [], { ms: Infinity, old: false, gone: true });
  ok(a.state === "old" && a.why === "link" && a.text === "no sensor data" && /Sensors not answering/.test(a.say), JSON.stringify(a));
  ok(DA.of(1000, false, []).state === "ok", "a tile with no sensor clock is not judged on conditions");
});

test("Codex round 5: the GPS gone from raw (30+ min silent), other channels fresh: position reads 'no sensor data'", () => {
  const cond = { available: true, raw: { tws: { value: 12, age_s: 1, state: "ok" }, twd: { value: 220, age_s: 1, state: "ok" },
    twa: { value: 40, age_s: 1, state: "ok" } } };                       // no lat, no lon
  const s = DA.sensorsFor("eta", cond, 1000);
  ok(s.length === 2 && s.every((x) => x.missing), "missing channels: " + JSON.stringify(s));
  const a = DA.of(1000, false, s, { ms: 1000, old: false, gone: false });
  ok(a.state === "old" && a.text === "no sensor data" && a.why === "sensor" && /lat, lon not sending/.test(a.say), JSON.stringify(a));
  // the wind tile on the same answer is fine: its channels are there
  ok(DA.of(1000, false, DA.sensorsFor("wind", cond, 1000), { ms: 1000, old: false, gone: false }).state === "ok", "wind tile judged on the GPS");
  // one of two required channels gone is enough
  const half = { available: true, raw: { lat: { value: 45, age_s: 1, state: "ok" } } };
  ok(DA.of(1000, false, DA.sensorsFor("eta", half, 0), { ms: 0, old: false, gone: false }).text === "no sensor data", "lon gone, lat there");
});

test("Codex round 7: a made-good ETA also stands on SOG and COG", () => {
  ok(DA.etaExtra({ next_mark: { eta_basis: "made-good" } }).join() === "sog,cog", "made-good");
  ok(DA.etaExtra({ next_mark: { eta_basis: "polar" } }).join() === "tws,twd", "polar");
  ok(DA.etaExtra(null).length === 0 && DA.etaExtra({ next_mark: {} }).length === 0, "no basis");
  const cond = { available: true, raw: { lat: { age_s: 1, state: "ok" }, lon: { age_s: 1, state: "ok" },
    sog: { age_s: 9, state: "late" }, cog: { age_s: 1, state: "ok" } } };
  const link = { ms: 0, old: false, gone: false };
  ok(DA.of(1000, false, DA.sensorsFor("eta", cond, 0), link).state === "ok", "lat/lon only: ok");
  const a = DA.of(1000, false, DA.sensorsFor("eta", cond, 0, DA.etaExtra({ next_mark: { eta_basis: "made-good" } })), link);
  ok(a.state === "old" && a.why === "sensor" && a.text === "9 s old", "late SOG on a made-good ETA: " + JSON.stringify(a));
});

test("a polar ETA also stands on TWS and TWD: late wind makes Time to Mark old on polar, not on made-good", () => {
  const cond = { available: true, raw: { lat: { age_s: 1, state: "ok" }, lon: { age_s: 1, state: "ok" },
    sog: { age_s: 1, state: "ok" }, cog: { age_s: 1, state: "ok" },
    tws: { age_s: 12, state: "late" }, twd: { age_s: 1, state: "ok" } } };
  const link = { ms: 0, old: false, gone: false };
  const at = (basis) => DA.of(1000, false, DA.sensorsFor("eta", cond, 0, DA.etaExtra({ next_mark: { eta_basis: basis } })), link);
  const polar = at("polar");
  ok(polar.state === "old" && polar.why === "sensor" && polar.text === "12 s old", "polar, late TWS: " + JSON.stringify(polar));
  ok(at("made-good").state === "ok", "made-good judged on the wind: " + JSON.stringify(at("made-good")));
});

test("#593 a slow source that never answered: no data once asked for past its bar, not skipped", () => {
  ok(DA.pollAge(9000, 1000, 10000, 11000) === 1000, "answered: age since the answer");
  ok(DA.pollAge(null, null, 10000, 11000) === undefined, "never asked: not judged");
  ok(DA.pollAge(null, 5000, 10000, 11000) === undefined, "asked 5 s ago, bar 11 s: still waiting");
  ok(DA.pollAge(null, 1000, 20000, 11000) === Infinity, "asked 19 s ago and never answered: gone");
  ok(DA.of(DA.pollAge(null, 1000, 20000, 11000), false, []).text === "no data", "the chip says no data");
});

test("#594 the battery chip uses /power's own reading age and its stale flag", () => {
  ok(DA.powerSensors(null, 0).length === 0 && DA.powerSensors({ available: false }, 0).length === 0, "nothing to judge");
  ok(DA.powerSensors({ available: true, volts: 12.6 }, 0).length === 0, "an engine without age_s: not judged");
  const fresh = DA.of(1000, false, DA.powerSensors({ available: true, age_s: 45, stale: false }, 1000));
  ok(fresh.state === "ok" && fresh.text === "46 s", "a 45 s old reading under a 1 s old answer: " + JSON.stringify(fresh));
  const dead = DA.of(1000, false, DA.powerSensors({ available: true, age_s: 75, stale: true }, 1000));
  ok(dead.state === "dead" && dead.why === "sensor" && dead.text === "1 min old", "stale: " + JSON.stringify(dead));
});

if (failed) { console.log(failed + " failed"); process.exit(1); }
console.log("all passed");

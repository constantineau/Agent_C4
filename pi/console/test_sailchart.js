// pi/console/dashboard/sailchart.js (#501 part 2): the race-locked sail chart on the iPad, the
// sail buttons' lit/dim state, the advice line and the footer. Run: node pi/console/test_sailchart.js
"use strict";
const S = require("./dashboard/sailchart.js");

let failed = 0;
function test(name, fn) {
  try { fn(); console.log("  ok  " + name); } catch (e) { failed++; console.log("  FAIL " + name + ": " + e.message); }
}
function ok(c, msg) { if (!c) throw new Error(msg); }

const SQ = (a0, a1, t0, t1) => [[a0, t0], [a0, t1], [a1, t1], [a1, t0]];
const V = (over) => Object.assign({
  available: true, label: "Chart v3 · locked for Race 1",
  chart: { version: 3, sails: [
    { name: "J1", color: "#4f6bed", polygon: SQ(30, 90, 0, 10) },
    { name: "J2", color: "#3fbf5f", polygon: SQ(30, 90, 8, 16) },
    { name: "J3", color: "#36b9d6", polygon: SQ(30, 90, 16, 24) },
    { name: "A3", color: "#e04a5a", polygon: SQ(90, 180, 0, 20) }] },
  wind: { tws: 12, twa: 45, live: true },
  flying: ["J2"],
  advice: { line: "In J2. J3 from 16 kn. J1 below 10 kn.", level: "ok", lit: ["J2"], set: "J2" },
}, over || {});

test("no chart aboard: nothing new anywhere", () => {
  for (const v of [null, undefined, { available: false, note: "No sail chart aboard." }, { available: true, chart: { sails: [] } }]) {
    ok(!S.has(v), "has() on " + JSON.stringify(v));
    ok(S.chipState(v, "J2") === "", "chip state with no chart");
    ok(S.advice(v).text === "" && S.footer(v) === "" && S.svg(v, null) === "", "text/svg with no chart");
  }
});

test("buttons: lit in range, dim out of range, untouched when not on the chart", () => {
  const v = V();
  ok(S.chipState(v, "J2") === "lit", "J2");
  ok(S.chipState(v, "j2") === "lit", "case");
  ok(S.chipState(v, "J3") === "dim" && S.chipState(v, "A3") === "dim", "J3/A3");
  ok(S.chipState(v, "MAIN") === "", "a sail not on the chart is not judged");
});

test("no live wind: buttons not judged, grey 'No live wind', grey dot at the last place", () => {
  const v = V({ wind: { tws: null, twa: null, live: false, note: "No live wind" },
    advice: { line: "No live wind", level: "none", lit: [], set: "J2" } });
  ok(S.chipState(v, "J2") === "" && S.chipState(v, "J3") === "", "judged without wind");
  const a = S.advice(v);
  ok(a.text === "No live wind" && a.cls === "none", JSON.stringify(a));
  ok(!/sc-live/.test(S.svg(v, null)), "a dot drawn with no wind and no last place");
  const s = S.svg(v, { tws: 12, twa: 45 });
  ok(/class="sc-live stale"/.test(s), "no grey dot at the last place");
  ok(S.windText(v).tws === "—", "header shows a number with no live wind");
});

test("advice line: ok, amber when the set sail is out of range", () => {
  ok(S.advice(V()).cls === "ok" && S.advice(V()).text === "In J2. J3 from 16 kn. J1 below 10 kn.", "ok line");
  const w = S.advice(V({ advice: { line: "J2 is out of range here. Chart says J3.", level: "warn", lit: ["J3"], set: "J2" } }));
  ok(w.cls === "warn" && w.text === "J2 is out of range here. Chart says J3.", JSON.stringify(w));
});

test("footer says which locked chart and that it is view only", () => {
  ok(S.footer(V()) === "Chart v3 · locked for Race 1 · View only. Edit in the Lab.", S.footer(V()));
});

test("chart: set sail strongest and drawn last, lit vs dim, live dot with crosshairs where the wind is", () => {
  const s = S.svg(V(), null);
  const shapes = [...s.matchAll(/<polygon class="sc-shape (\w+)"[^>]*fill="(#[0-9a-f]{6})"/g)];
  ok(shapes.length === 4, "4 shapes, got " + shapes.length);
  ok(shapes[3][1] === "set" && shapes[3][2] === "#3fbf5f", "the set sail is not last/strongest: " + shapes.map((m) => m[1]).join());
  ok(shapes.filter((m) => m[1] === "dim").length === 3, "the others dim");
  const dot = s.match(/<circle class="sc-dot" cx="([\d.]+)" cy="([\d.]+)"/);
  const ax = S.axes(V(), { tws: 12, twa: 45 });
  ok(ax.a0 === 30 && ax.t1 === 40, "a typical chart keeps the 30-180 x 0-40 view: " + JSON.stringify(ax));
  ok(dot && Math.abs(+dot[1] - ax.X(45)) < 0.1 && Math.abs(+dot[2] - ax.Y(12)) < 0.1, "dot not at TWA 45 / 12 kn");
  ok((s.match(/class="sc-cross"/g) || []).length === 2, "crosshairs");
  // an overlap: both lit
  const o = S.svg(V({ wind: { tws: 9, twa: 45, live: true }, advice: { line: "J2 or J1: either is fine.", level: "ok", lit: ["J1", "J2"], set: "J2" } }), null);
  ok(/sc-shape lit"[^>]*fill="#4f6bed"/.test(o), "J1 not lit in the overlap");
});

test("axes widen to the chart's own extent and the wind: nothing clamped flat (Codex on #507)", () => {
  const v = V({ chart: { version: 1, sails: [{ name: "J4", color: "#4f6bed", polygon: [[0, 20], [0, 58], [60, 58], [60, 20]] }] },
    wind: { tws: 50, twa: 20, live: true }, advice: { line: "In J4.", level: "ok", lit: ["J4"], set: "J4" } });
  const ax = S.axes(v, { tws: 50, twa: 20 });
  ok(ax.a0 === 0 && ax.t1 === 60, "axes: " + JSON.stringify({ a0: ax.a0, t1: ax.t1 }));
  const s = S.svg(v, null);
  const dot = s.match(/<circle class="sc-dot" cx="([\d.]+)" cy="([\d.]+)"/);
  ok(Math.abs(+dot[2] - ax.Y(50)) < 0.1 && ax.Y(50) > ax.Y(58), "the 50 kn dot sits on the top line");
  ok(Math.abs(+dot[1] - ax.X(20)) < 0.1 && ax.X(20) > ax.X(0), "the 20 deg dot clamped to the left edge");
  ok(/>0°</.test(s) && />56</.test(s), "axis labels don't cover 0 deg / 56 kn");
  // wind past the chart widens the view too
  ok(S.axes(V(), { tws: 45, twa: 45 }).t1 === 48, "wind at 45 kn not in view");
});

test("names and colours can't inject markup", () => {
  const v = V({ chart: { version: 1, sails: [{ name: "<b>X", color: "red\" onload=\"x", polygon: SQ(30, 60, 0, 10) }] } });
  const s = S.svg(v, null);
  ok(!/<b>X/.test(s) && /&lt;b&gt;X/.test(s), "name not escaped");
  ok(!/onload/.test(s), "colour not checked");
});

test("header wind text: half-knot TWS, whole-degree TWA", () => {
  const t = S.windText(V({ wind: { tws: 12.3, twa: 44.6, live: true } }));
  ok(t.tws === "12.5 kn" && t.twa === "45°", JSON.stringify(t));
});

console.log(failed ? failed + " failed" : "all passed");
process.exit(failed ? 1 : 0);

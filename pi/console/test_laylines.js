// pi/console/dashboard/laylines.js (#390): the laylines fan, plain and current lines on the
// course map, and the legend. Run: node pi/console/test_laylines.js (no deps).
"use strict";
const L = require("./dashboard/laylines.js");

let failed = 0;
function test(name, fn) {
  try { fn(); console.log("  ok  " + name); } catch (e) { failed++; console.log("  FAIL " + name + ": " + e.message); }
}
function ok(c, msg) { if (!c) throw new Error(msg); }
function nums(s) { return s.split(/[ ,]/).map(Number); }

// wind 000, beat 45: starboard sails 315 (line back from the mark at 135), port 045 (225)
const LAY = {
  starboard_course: 315, port_course: 45, starboard_from_mark: 135, port_from_mark: 225,
  bounds: { twd_lo: 352, twd_hi: 8, window_min: 10, pct: 10,
    starboard_from_mark: [127, 143], port_from_mark: [217, 233] },
  current: { set_deg: 90, drift_kn: 1.0, stw_kn: 6, window_min: 5, source: "boat" },
  ground: { starboard_course: 322.6, port_course: 51, starboard_from_mark: 142.6, port_from_mark: 231 },
};

test("plain laylines: dashed, along their bearings from the mark (north-up, y down)", () => {
  const s = L.svg(LAY, [100, 100], 100);
  const lines = [...s.matchAll(/<line class="ll-plain" x1="([\d.-]+)" y1="([\d.-]+)" x2="([\d.-]+)" y2="([\d.-]+)"/g)];
  ok(lines.length === 2, "want 2 plain lines, got " + lines.length);
  // 135 = SE: x grows, y grows
  ok(Math.abs(+lines[0][3] - 170.7) < 0.2 && Math.abs(+lines[0][4] - 170.7) < 0.2, "starboard end: " + lines[0][0]);
  ok(/stroke-dasharray/.test(s), "plain lines not dashed");
});

test("the fan: one shaded wedge per tack between the bound bearings", () => {
  const s = L.svg(LAY, [100, 100], 100);
  const polys = [...s.matchAll(/<polygon class="ll-fan" points="([^"]+)"/g)];
  ok(polys.length === 2, "want 2 wedges, got " + polys.length);
  const p = nums(polys[0][1]);
  ok(p[0] === 100 && p[1] === 100, "wedge not at the mark");
  const a = Math.atan2(p[2] - 100, -(p[3] - 100)) * 180 / Math.PI, c = Math.atan2(p[4] - 100, -(p[5] - 100)) * 180 / Math.PI;
  ok(Math.abs(a - 127) < 0.2 && Math.abs(c - 143) < 0.2, "wedge edges " + a + " " + c);
});

test("current lines: solid, a different colour, along the ground bearings", () => {
  const s = L.svg(LAY, [0, 0], 10);
  const g = [...s.matchAll(/<line class="ll-ground"[^>]*style="([^"]+)"/g)];
  ok(g.length === 2, "want 2 ground lines");
  ok(!/dasharray/.test(g[0][1]) && /--chart-current/.test(g[0][1]), "ground line style: " + g[0][1]);
});

test("no current: no solid lines, the legend says why", () => {
  const lay = Object.assign({}, LAY, { current: null, ground: null, current_note: "No current measured." });
  ok(!/ll-ground/.test(L.svg(lay, [0, 0], 10)), "solid lines without a current");
  const lg = L.legend(lay);
  ok(/No current measured, laylines without current/.test(lg), lg);
  const un = L.legend(Object.assign({}, lay, { current_note: "Current unknown: no heading or water speed." }));
  ok(/Current unknown: no heading or water speed, laylines without current/.test(un), un);
});

test("the legend: short and plain", () => {
  const lg = L.legend(LAY);
  ok(lg === "Shade = wind range, last 10 min · Dashed = laylines · Solid = with current (1.0 kn to 090°)", lg);
  const noFan = L.legend(Object.assign({}, LAY, { bounds: null }));
  ok(!/Shade/.test(noFan), noFan);
});

test("no fan: the legend gives the engine's note (#469)", () => {
  const lg = L.legend(Object.assign({}, LAY, { bounds: null, bounds_note: "No wind range yet." }));
  ok(lg.startsWith("No wind range yet · Dashed = laylines"), lg);
  ok(!/ll-fan/.test(L.svg(Object.assign({}, LAY, { bounds: null }), [100, 100], 100)), "drew a fan");
});

test("a rough current says so (#469)", () => {
  const lg = L.legend(Object.assign({}, LAY, { current: Object.assign({}, LAY.current, { rough: true }) }));
  ok(/Solid = with current \(1\.0 kn to 090°, rough\)/.test(lg), lg);
});

test("nothing to draw: empty", () => {
  ok(L.svg(null, [0, 0], 10) === "" && L.legend(null) === "", "drew without laylines");
  ok(L.svg(LAY, [NaN, 0], 10) === "", "drew at a bad point");
});

test("the current laylines are never red (red only means act, U1)", () => {
  const s = L.svg(LAY, [100, 100], 100);
  ok(/class="ll-ground"[^>]*stroke:var\(--chart-current\)/.test(s) && !/var\(--act\)/.test(s), "current line colour: " + s);
});

console.log(failed ? "FAILED" : "ALL OK");
process.exit(failed ? 1 : 0);

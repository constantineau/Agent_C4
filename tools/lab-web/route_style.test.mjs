// Route line style (#480): dashed on beats and runs, solid on reaches; colour by wind, wind angle
// or sail; colour-blind-safe bands with no red. vps/lab/web/routestyle.js (pure) and its Lab
// wiring routeline.js. Run: node --test tools/lab-web/route_style.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const require = createRequire(import.meta.url);
const RS = require(path.join(web, "routestyle.js"));

test("point of sail: under 60° a beat, over 140° a run, between a reach", () => {
  assert.equal(RS.pointOfSail(0), "beat");
  assert.equal(RS.pointOfSail(59.9), "beat");
  assert.equal(RS.pointOfSail(60), "reach");
  assert.equal(RS.pointOfSail(140), "reach");
  assert.equal(RS.pointOfSail(140.1), "run");
  assert.equal(RS.pointOfSail(180), "run");
  assert.equal(RS.pointOfSail(-45), "beat");          // signed angles: port side
  assert.equal(RS.pointOfSail(315), "beat");          // 0..360 angles
  assert.equal(RS.pointOfSail(null), null);
  assert.equal(RS.dashed(42), true);
  assert.equal(RS.dashed(165), true);
  assert.equal(RS.dashed(95), false);
  assert.equal(RS.dashed(null), false);               // no data: solid
});

test("wind bands follow the map's wind legend; angle bands split at 60/90/140", () => {
  const p = RS.pal("day");
  const c = (tws) => RS.colorOf({ tws }, "tws", "day");
  assert.deepEqual([3, 6, 11.9, 12, 18, 23, 24, 40].map(c),
    [p.tws[0], p.tws[1], p.tws[1], p.tws[2], p.tws[3], p.tws[3], p.tws[4], p.tws[4]]);
  assert.equal(c(null), p.none);
  const a = (twa) => RS.colorOf({ twa }, "twa", "day");
  assert.deepEqual([40, 60, 89, 90, 140, 150, -170].map(a),
    [p.twa[0], p.twa[1], p.twa[1], p.twa[2], p.twa[2], p.twa[3], p.twa[3]]);
});

test("sail colours: in the order the route flies them, any sail names", () => {
  const segs = [{ sail: "Jib" }, { sail: "Kite" }, { sail: "Jib" }, { sail: null }];
  const sails = RS.sailsOf(segs);
  assert.deepEqual(sails, ["Jib", "Kite"]);
  const p = RS.pal("day");
  assert.equal(RS.colorOf(segs[0], "sail", "day", sails), p.sail[0]);
  assert.equal(RS.colorOf(segs[1], "sail", "day", sails), p.sail[1]);
  assert.equal(RS.colorOf(segs[3], "sail", "day", sails), p.none);
});

// ---- the colour rules ----
function rgb(hex) {
  const h = hex.replace("#", "");
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
}
function hsl(hex) {
  const [r, g, b] = rgb(hex), mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2;
  if (mx === mn) return [0, 0, l];
  const d = mx - mn, s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn);
  let h = mx === r ? (g - b) / d + (g < b ? 6 : 0) : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [h * 60, s, l];
}
const lin = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
function luminance(hex) { const [r, g, b] = rgb(hex).map(lin); return 0.2126 * r + 0.7152 * g + 0.0722 * b; }
// deuteranopia / protanopia (Viénot 1999, linear RGB), then distance in linear RGB
const CVD = {
  deutan: [[0.29275, 0.70725, 0], [0.29275, 0.70725, 0], [-0.02234, 0.02234, 1]],
  protan: [[0.11238, 0.88762, 0], [0.11238, 0.88762, 0], [0.00401, -0.00401, 1]],
};
function sim(hex, m) {
  const v = rgb(hex).map(lin);
  return m.map((row) => row[0] * v[0] + row[1] * v[1] + row[2] * v[2]);
}
function dist(a, b) { return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]); }
function isRed(hex) {
  const [h, s] = hsl(hex);
  return s > 0.35 && (h < 20 || h > 340);
}
const allColours = (p) => [...p.tws, ...p.twa, ...p.sail];

test("no red in any band, day or night (red means act)", () => {
  for (const th of ["day", "night"]) {
    for (const c of allColours(RS.pal(th))) assert.ok(!isRed(c), `${th} ${c} reads as red`);
  }
});

test("night: no near-white (that's act at night)", () => {
  for (const c of allColours(RS.pal("night"))) assert.ok(luminance(c) < 0.75, `night ${c} too close to white`);
});

test("wind bands are a lightness ramp, so they order for everyone", () => {
  for (const th of ["day", "night"]) {
    const L = RS.pal(th).tws.map(luminance);
    const up = L.every((v, i) => !i || v > L[i - 1]), down = L.every((v, i) => !i || v < L[i - 1]);
    assert.ok(up || down, `${th} wind bands not monotonic: ${L.map((v) => v.toFixed(3))}`);
    for (let i = 1; i < L.length; i++) {
      const [a, b] = [L[i - 1], L[i]].sort((x, y) => y - x);
      assert.ok((a + 0.05) / (b + 0.05) > 1.25, `${th} wind bands ${i - 1}/${i} too alike`);
    }
  }
});

test("day angle and sail colours stay apart under red-green colour blindness", () => {
  const p = RS.pal("day");
  for (const set of [p.twa, p.sail.slice(0, 5)]) {
    for (const [name, m] of Object.entries(CVD)) {
      for (let i = 0; i < set.length; i++) for (let j = i + 1; j < set.length; j++) {
        assert.ok(dist(sim(set[i], m), sim(set[j], m)) > 0.08, `${name}: ${set[i]} vs ${set[j]}`);
      }
    }
  }
});

// ---- segments ----
const T0 = 1784376000;
test("segments from the route's steps: one per step that moves, the mark repeat skipped", () => {
  const R = {
    path: [], steps: [
      { t: T0, lat: 43.0, lon: -82.0, tws: 12, twa: 40, sail: "J" },
      { t: T0 + 600, lat: 43.1, lon: -82.0, tws: 13, twa: 100, sail: "J" },
      { t: T0 + 600, lat: 43.1, lon: -82.0, tws: 13, twa: 100, sail: "J" },   // mark, repeated
      { t: T0 + 1200, lat: 43.1, lon: -81.9, tws: 14, twa: null, sail: null },
    ],
  };
  const s = RS.segments(R);
  assert.equal(s.length, 2);
  assert.deepEqual(s[0], { a: { lat: 43.0, lon: -82.0 }, b: { lat: 43.1, lon: -82.0 }, t: T0, tws: 12, twa: 40, sail: "J" });
  assert.equal(s[1].twa, 100);
});

test("no steps: wind angle from the course and the wind grid, sail from the sail plan", () => {
  const R = {
    path: [{ lat: 43.0, lon: -82.0, t: T0 }, { lat: 43.1, lon: -82.0, t: T0 + 3600 },
      { lat: 43.1, lon: -81.8, t: T0 + 7200 }, { lat: 43.0, lon: -81.8, t: T0 + 10800 }],
    wind_grid: { times: [T0, T0 + 7200], frames: [
      [{ lat: 43.0, lon: -82.0, tws: 10, twd: 20 }, { lat: 43.1, lon: -81.9, tws: 11, twd: 20 }],
      [{ lat: 43.0, lon: -82.0, tws: 16, twd: 20 }, { lat: 43.1, lon: -81.8, tws: 17, twd: 20 }],
    ] },
    sail_plan: [{ sail: "J", t: T0 }, { sail: "K", t: T0 + 10000 }],
  };
  const s = RS.segments(R);
  assert.equal(s.length, 3);
  assert.equal(s[0].tws, 10);                      // north into a 020° wind: 20° off it
  assert.ok(Math.abs(s[0].twa - 20) < 0.5);
  assert.equal(RS.pointOfSail(s[0].twa), "beat");
  assert.equal(RS.pointOfSail(s[1].twa), "reach"); // east: ~70° off
  assert.equal(s[2].tws, 17);                      // nearest frame in time, nearest point
  assert.ok(Math.abs(s[2].twa - 160) < 0.5);       // south: a run
  assert.equal(RS.pointOfSail(s[2].twa), "run");
  assert.deepEqual(s.map((x) => x.sail), ["J", "J", "J"]);
  assert.equal(RS.segments({ path: R.path }).every((x) => x.twa === null && x.tws === null), true);
  assert.deepEqual(RS.segments(null), []);
});

test("runs: same look joins into one line, a change starts a new one", () => {
  const P = (lat) => ({ lat, lon: 0 });
  const segs = [
    { a: P(0), b: P(1), tws: 8, twa: 40 }, { a: P(1), b: P(2), tws: 9, twa: 45 },     // beat, 6-12
    { a: P(2), b: P(3), tws: 9, twa: 100 },                                            // reach
    { a: P(3), b: P(4), tws: 14, twa: 100 },                                           // windier
  ];
  const r = RS.runs(segs, "tws", "day");
  assert.equal(r.length, 3);
  assert.deepEqual(r[0].pts, [P(0), P(1), P(2)]);
  assert.equal(r[0].dashed, true);
  assert.equal(r[1].dashed, false);
  assert.notEqual(r[1].color, r[2].color);
  assert.equal(RS.runs(segs, "twa", "day").length, 2);   // by angle the last two match
});

test("legend: the picker and a swatch per band, or per sail", () => {
  const segs = [{ sail: "Jib", tws: 8, twa: 40 }, { sail: "Kite", tws: 9, twa: 150 }];
  const h = RS.legendHtml("tws", "day", segs);
  assert.ok(h.includes("data-routecolor") && h.includes('value="tws" selected'));
  assert.equal((h.match(/class="mv-sw"/g) || []).length, 5);
  assert.ok(h.includes("dashed = beat or run"));
  assert.equal((RS.legendHtml("twa", "day", segs).match(/class="mv-sw"/g) || []).length, 4);
  const s = RS.legendHtml("sail", "day", [{ sail: "<b>" }]);
  assert.ok(s.includes("&lt;b&gt;") && !s.includes("<b>"));
  assert.ok(RS.legendBody("sail", "day", []).includes("no sail plan"));
  assert.equal(RS.cleanMode("nope"), "tws");
  assert.equal(RS.cleanMode("sail"), "sail");
});

// ---- the Lab wiring ----
test("the Lab layer: replaces the plain route, draws halo then dashed/solid runs", () => {
  const layers = {};
  const ctx = {
    RouteStyle: RS, localStorage: { getItem: () => "twa", setItem() {} },
    MapView: { addLayer: (id, spec) => { layers[id] = spec; }, redrawLayer() {} },
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(web, "routeline.js"), "utf8"), ctx);
  const L = layers.routeline;
  assert.ok(L && L.replacesRoute && L.label);
  assert.equal(L.when({ path: [{}] }), false);
  const R = { path: [{}, {}], steps: [
    { t: 0, lat: 0, lon: 0, tws: 10, twa: 40 }, { t: 1, lat: 1, lon: 0, tws: 10, twa: 100 },
    { t: 2, lat: 2, lon: 0, tws: 10, twa: 100 }] };
  assert.equal(L.when(R), true);
  assert.ok(L.legend(R).includes('value="twa" selected'));      // the saved choice
  const strokes = [];
  let dash = [];
  const c2d = { beginPath() {}, moveTo() {}, lineTo() {}, setLineDash(d) { dash = d; },
    stroke() { strokes.push({ style: this.strokeStyle, dash: [...dash], w: this.lineWidth }); } };
  L.draw(c2d, (lat, lon) => ({ x: lon, y: lat }), R);
  assert.equal(strokes.length, 4);                                // 2 halo + 2 runs
  assert.equal(strokes[0].style, RS.pal("day").halo);
  assert.deepEqual(strokes[2].dash, RS.DASH);                     // the beat
  assert.deepEqual(strokes[3].dash, []);                          // the reach
  assert.equal(strokes[2].style, RS.pal("day").twa[0]);
});

test("a coverage gap: no wind from far away, grey and solid, and the legend says so", () => {
  const frame = [{ lat: 43.0, lon: -82.0, tws: 10, twd: 0 }, { lat: 43.1, lon: -82.0, tws: 10, twd: 0 }];
  const grid = { times: [T0], frames: [frame], step_deg: 0.1 };
  assert.equal(RS.windAt(grid, 43.04, -82.03, T0).tws, 10);         // inside a cell
  assert.equal(RS.windAt(grid, 43.0, -81.5, T0), null);             // 0.5° away: a gap
  assert.equal(RS.windAt({ times: [T0], frames: [frame] }, 43.0, -81.5, T0), null);   // cell from spacing
  const R = { wind_grid: grid, path: [{ lat: 43.0, lon: -82.0, t: T0 }, { lat: 43.1, lon: -82.0, t: T0 + 600 },
    { lat: 43.1, lon: -81.5, t: T0 + 3600 }, { lat: 43.0, lon: -81.0, t: T0 + 7200 }] };
  const s = RS.segments(R);
  assert.equal(s[0].tws, 10);
  assert.equal(s[2].tws, null);
  assert.equal(s[2].twa, null);
  assert.equal(RS.dashed(s[2].twa), false);
  assert.equal(RS.colorOf(s[2], "tws", "day"), RS.pal("day").none);
  assert.equal(RS.colorOf(s[2], "twa", "day"), RS.pal("day").none);
  assert.ok(RS.legendBody("tws", "day", s).includes("no wind data"));
  assert.ok(RS.legendBody("twa", "day", s).includes("no wind data"));
  assert.ok(!RS.legendBody("tws", "day", s.slice(0, 1)).includes("no wind data"));
  // steps rows win over the grid: they carry the router's own wind
  const st = RS.segments({ ...R, steps: [{ t: T0, lat: 43.1, lon: -81.5, tws: 7, twa: 100 },
    { t: T0 + 60, lat: 43.0, lon: -81.0, tws: 7, twa: 100 }] });
  assert.equal(st[0].tws, 7);
});

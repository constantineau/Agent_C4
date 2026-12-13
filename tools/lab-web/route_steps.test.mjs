// Route steps (#477): the step table, its CSV, the meteogram and tap-to-set-time.
// Run: node --test tools/lab-web/route_steps.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const src = fs.readFileSync(path.join(web, "routesteps.js"), "utf8");

const T0 = Date.UTC(2026, 6, 18, 12, 0) / 1000;
const STEPS = [
  { t: T0, lat: 43.1, lon: -82.4, leg: "M1", hdg: 10, cog: 14, bsp: 6.5, sog: 6.9, target: 6.6, tws: 12, twd: 330,
    twa: 40, tack: "port", aws: 17.8, awa: 26, sail: "J1", cur_set: 90, cur_drift: 0.4, hs: 0.8, conf: 0.9 },
  { t: T0 + 1800, lat: 43.2, lon: -82.4, leg: "M1, North", hdg: 280, cog: 284, bsp: 6.4, sog: 6.5, target: 6.6,
    tws: 13.5, twd: 335, twa: 55, tack: "stbd", aws: 18, awa: 36, sail: "J1", cur_set: 90, cur_drift: 0.3, hs: 1.0, conf: 0.8 },
  { t: T0 + 3600, lat: 43.3, lon: -82.5, leg: "M1, North", hdg: null, cog: null, bsp: null, sog: null, target: null,
    tws: 14, twd: 340, twa: null, tack: null, aws: null, awa: null, sail: null, cur_set: 90, cur_drift: 0.2, hs: 1.1, conf: 0.8 },
];

function lab(result, mapView) {
  const rows = [];
  const ctx = {
    Opt: { result },
    MapView: mapView,
    esc: (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;"),
    document: {
      querySelectorAll: () => [],
      querySelector: (sel) => { const el = { sel, classList: { add: (c) => rows.push([sel, c]) } }; return el; },
    },
  };
  vm.createContext(ctx);
  vm.runInContext(src + "\nthis.__f = { rsSection, rsPick, rsCsv, rsMeteogram, rsNearest, rsStepAt };", ctx);
  return { ...ctx.__f, rows };
}

test("no steps: no section", () => {
  const { rsSection } = lab({});
  assert.equal(rsSection({ legs: [] }), "");
  assert.equal(rsSection({ steps: [] }), "");
});

test("one table row per step, with the columns the crew asked for", () => {
  const { rsSection } = lab({});
  const html = rsSection({ steps: STEPS });
  assert.equal((html.match(/class="legrow rs-row"/g) || []).length, 3);
  for (const h of ["Time", "Hdg", "TWS", "TWD", "TWA", "BSP", "SOG", "Sail", "Tack", "Current", "Waves", "Conf"])
    assert.ok(html.includes(`<th>${h}</th>`), h);
  assert.ok(html.includes("12:00Z") && html.includes("0.4 kn → 90°") && html.includes("0.8 m"));
  assert.ok(html.includes("Steps (3)") && html.includes("rsExportCsv()"));
});

test("CSV: a header and one line per step, ISO times, quoted commas, blanks for none", () => {
  const { rsCsv } = lab({});
  const lines = rsCsv(STEPS).trim().split("\r\n");
  assert.equal(lines.length, 4);
  assert.ok(lines[0].startsWith("time_utc,lat,lon,leg,hdg,cog,bsp,sog,target,tws,twd,twa,tack"));
  assert.ok(lines[1].startsWith("2026-07-18T12:00:00Z,43.1,-82.4,M1,10,"));
  assert.ok(lines[2].includes(',"M1, North",'));
  assert.ok(lines[3].includes(",,,,,14,340,,,"));
});

test("meteogram: a strip per series with data, and it says gust and pressure are missing", () => {
  const { rsMeteogram } = lab({});
  const svg = rsMeteogram(STEPS);
  assert.ok(svg.includes("Wind kn") && svg.includes("Waves m") && svg.includes("Current kn"));
  assert.ok(svg.includes("No gusts or pressure"));
  const windOnly = STEPS.map((s) => ({ ...s, hs: null, cur_drift: null }));
  const w = rsMeteogram(windOnly);
  assert.ok(w.includes("Wind kn") && !w.includes("Waves m") && !w.includes("Current kn"));
  assert.equal(rsMeteogram([STEPS[0]]), "");      // one point: no time span
});

test("tap a step: the slider goes to the nearest frame and the row lights up", () => {
  const got = [];
  const r = { steps: STEPS, wind_grid: { times: [T0 - 3600, T0, T0 + 3600] } };
  const { rsPick, rows } = lab(r, { setFrame: (i) => got.push(i) });
  rsPick(2);
  rsPick(0);
  assert.deepEqual(got, [2, 1]);
  assert.deepEqual(rows, [['.rs-row[data-i="2"]', "on"], ['.rs-row[data-i="0"]', "on"]]);
});

test("the slider moves: the step it's on lights up (map hooks)", () => {
  let fire = null;
  const { rows } = lab({ steps: STEPS }, { onTime: (fn) => { fire = fn; return () => {}; } });
  fire(T0 + 2000, "route");
  fire(T0 + 2000, "replay");             // the Debrief replay cursor isn't this route
  assert.deepEqual(rows, [['.rs-row[data-i="1"]', "on"]]);
  const { rsStepAt } = lab({});
  assert.equal(rsStepAt(STEPS, T0 - 1), -1);
  assert.equal(rsStepAt(STEPS, T0 + 3600), 2);
});

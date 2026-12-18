// Route steps (#477): the step table, its CSV, the meteogram and tap-to-set-time.
// Run: node --test tools/lab-web/route_steps.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import { mapLab } from "./map_fake.mjs";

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
  for (const h of ["Time", "Hdg", "TWS", "TWD", "TWA", "BSP", "SOG", "Sail", "Tack", "Current", "Waves", "Forecasts agree"])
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

// ---- with the real map (maphooks.js + mapview.js on a fake Leaflet) ------------------------
function onMap() {
  const lit = [];
  const doc = {
    querySelectorAll: () => [],
    querySelector: (sel) => ({ classList: { add: (c) => lit.push([sel, c]) } }),
  };
  const R = { steps: STEPS, wind_grid: { times: [T0 - 3600, T0, T0 + 3600], frames: [[], [], []] } };
  const Opt = { result: R };
  const t = mapLab(["routesteps.js"], { Opt, esc: (x) => String(x) }, doc);
  t.MV.render("optMap", R);
  lit.length = 0;
  vm.runInContext("this.__p = rsPick;", t.ctx);
  return { t, lit, rsPick: t.ctx.__p };
}

test("tap a step: the real slider goes to the nearest frame, and the step lights up", () => {
  const { t, lit, rsPick } = onMap();
  rsPick(2);
  assert.deepEqual({ ...t.MV.time() }, { t: T0 + 3600, source: "route" });
  assert.deepEqual(lit.at(-1), ['.rs-row[data-i="2"]', "on"]);
  rsPick(0);
  assert.equal(t.MV.time().t, T0);
  assert.deepEqual(lit.at(-1), ['.rs-row[data-i="0"]', "on"]);
});

test("the real slider moves: the step it's on lights up (MapView.onTime)", () => {
  const { t, lit } = onMap();
  t.MV.setFrame(2);                     // T0 + 3600: the finish row
  assert.deepEqual(lit.at(-1), ['.rs-row[data-i="2"]', "on"]);
  t.MV.setFrame(1);                     // T0: the first step
  assert.deepEqual(lit.at(-1), ['.rs-row[data-i="0"]', "on"]);
  const n = lit.length;
  t.H.setTime(T0 + 2000, "replay");     // the Debrief replay cursor isn't this route
  assert.equal(lit.length, n);
});

test("tap a step between frames: the tapped row stays lit until the slider moves on", () => {
  const { t, lit, rsPick } = onMap();
  rsPick(1);                            // T0 + 1800: the slider snaps to the T0 frame (step 0's)
  assert.equal(t.MV.time().t, T0);
  assert.deepEqual(lit.at(-1), ['.rs-row[data-i="1"]', "on"]);
  t.MV.setFrame(2);
  assert.deepEqual(lit.at(-1), ['.rs-row[data-i="2"]', "on"]);
  t.MV.setFrame(1);                     // back on T0 by the slider: its own step
  assert.deepEqual(lit.at(-1), ['.rs-row[data-i="0"]', "on"]);
});


// ---- U3a: the table follows the slider (scrolls to the lit row), and a row is keyboard-tappable --
// A fake table: rows 44 px tall under a 40 px sticky header, in a 200 px tall scroll box.
function scrollLab(open = true) {
  const box = { scrollTop: 0, clientHeight: 200, open,
    getBoundingClientRect() { return { top: 1000 }; },          // where the box sits on screen
    querySelector: (s) => (s === "thead" ? { offsetHeight: 40 } : null),
    closest(sel) { return sel === "details" ? { open: box.open } : null; } };
  const rows = {};
  const row = (i) => rows[i] = rows[i] || { i, offsetHeight: 44, cls: new Set(),
    classList: { add(c) { rows[i].cls.add(c); }, remove(c) { rows[i].cls.delete(c); } },
    closest: (sel) => (sel === ".rs-scroll" ? box : null),
    // a row's screen top moves up as the box scrolls
    getBoundingClientRect() { return { top: 1000 + 40 + i * 44 - box.scrollTop }; } };
  const doc = {
    querySelectorAll: (sel) => (sel === ".rs-row.on" ? Object.values(rows).filter((r) => r.cls.has("on")) : []),
    querySelector: (sel) => {
      const m = /data-i="(\d+)"/.exec(sel);
      if (m) return row(+m[1]);
      if (sel === ".rs-row.on") return Object.values(rows).find((r) => r.cls.has("on")) || null;
      return null;
    },
  };
  const many = Array.from({ length: 30 }, (_, k) => ({ ...STEPS[0], t: T0 + k * 600 }));
  const times = many.map((s) => s.t);
  const R = { steps: many, wind_grid: { times, frames: times.map(() => []) } };
  const t = mapLab(["routesteps.js"], { Opt: { result: R }, esc: (x) => String(x) }, doc);
  t.MV.render("optMap", R);
  vm.runInContext("this.__p = rsPick; this.__s = rsShowLit;", t.ctx);
  return { t, box, rows, rsPick: t.ctx.__p, rsShowLit: t.ctx.__s };
}

test("the slider moves: the table scrolls so the lit step shows under the header", () => {
  const { t, box, rows } = scrollLab();
  t.MV.setFrame(20);                    // row 20 sits at 40 + 880 px in the table: below the box
  assert.ok(rows[20].cls.has("on"));
  assert.equal(box.scrollTop, 40 + 20 * 44 + 44 - 200);
  t.MV.setFrame(2);                     // back up: the row goes just under the sticky header
  assert.equal(box.scrollTop, 2 * 44);
  t.MV.setFrame(3);                     // already in view: no jump
  assert.equal(box.scrollTop, 2 * 44);
});

test("a tap on a row moves the slider but doesn't scroll the table under the finger", () => {
  const { t, box, rsPick } = scrollLab();
  box.scrollTop = 100;
  rsPick(25);
  assert.equal(t.MV.time().t, T0 + 25 * 600);
  assert.equal(box.scrollTop, 100);
});

test("a closed Steps section isn't scrolled; opening it shows the lit row", () => {
  const { t, box, rsShowLit } = scrollLab(false);
  t.MV.setFrame(20);
  assert.equal(box.scrollTop, 0);
  box.open = true;
  rsShowLit();
  assert.equal(box.scrollTop, 40 + 20 * 44 + 44 - 200);
});

test("a row takes Enter or Space like a tap, and opening the section shows the lit row", () => {
  const { rsSection } = lab({});
  const html = rsSection({ steps: STEPS });
  assert.equal((html.match(/tabindex="0"/g) || []).length, 3);
  assert.match(html, /event\.key==='Enter'\|\|event\.key===' '/);
  assert.match(html, /ontoggle="if\(this\.open\)rsShowLit\(\)"/);
});

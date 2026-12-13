// What the chart reads out (redesign U2 part b, #372): number strip, scale bar, pointer and model
// ages, in vps/lab/web/chartread.js. Run: node --test tools/lab-web/chart_read.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");
function cr() {
  const ctx = {};
  vm.createContext(ctx);
  vm.runInContext(read("chartread.js") + "\nthis.C = ChartRead;", ctx);
  return ctx.C;
}
const near = (a, b, tol, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg}: ${a} vs ${b}`);

// Due north at 6 kn: 0.1° of latitude = 6 nm in an hour. Wind from 045 (stbd, 45° off the bow).
const T0 = 1_800_000_000;
const grid = { step_deg: 0.5, times: [T0, T0 + 3600],
  frames: [[{ lat: 45, lon: -83, tws: 12, twd: 45 }, { lat: 45.5, lon: -83, tws: 14, twd: 50 }],
           [{ lat: 45, lon: -83, tws: 16, twd: 315 }, { lat: 45.5, lon: -83, tws: 18, twd: 320 }]] };
const R = { path: [{ lat: 45, lon: -83, t: T0 }, { lat: 45.1, lon: -83, t: T0 + 3600 }, { lat: 45.2, lon: -83, t: T0 + 7200 }],
  legs: [{ to: "Mark A", eta_epoch: T0 + 3600, sail: "J2" }, { to: "Finish", eta_epoch: T0 + 7200, sail: "A2", reef: 1 }],
  wind_grid: grid };

test("lat/lon in degrees and decimal minutes", () => {
  const C = cr();
  assert.equal(C.fmtLatLon(44.035, -82.5233), "44°02.1′N 082°31.4′W");
  assert.equal(C.fmtLatLon(-33.5, 151.25), "33°30.0′S 151°15.0′E");
  assert.equal(C.fmtLatLon(10.99999, 0), "11°00.0′N 000°00.0′E", "59.99′ rounds up a degree");
  assert.equal(C.fmtLatLon(0, 190), "00°00.0′N 170°00.0′W", "past the dateline");
  assert.equal(C.fmtLatLon(null, 1), "");
});

test("position and segment at a time", () => {
  const C = cr();
  const p = C.posAt(R.path, T0 + 1800);
  near(p.lat, 45.05, 1e-9, "halfway up the first segment");
  assert.equal(C.posAt(R.path, T0 - 100).lat, 45, "before the start: the start");
  assert.equal(C.posAt(R.path, T0 + 99999).lat, 45.2, "after the finish: the finish");
  assert.equal(C.posAt([], T0), null);
});

test("forecast wind at a point: nearest grid point of the frame at or before t", () => {
  const C = cr();
  assert.deepEqual({ ...C.windAt(grid, T0 + 10, 45.1, -83) }, { tws: 12, twd: 45 });
  assert.deepEqual({ ...C.windAt(grid, T0 + 3700, 45.4, -83) }, { tws: 18, twd: 320 });
  assert.equal(C.windAt(grid, T0, 50, -83), null, "off the grid");
  assert.equal(C.windAt(null, T0, 45, -83), null);
});

// #477 route steps: the router's own heading and speed through the water per step
const STEPS = [{ t: T0, hdg: 0, bsp: 6, twa: 45, tack: "stbd" }, { t: T0 + 3600, hdg: 0, bsp: 6, twa: 45, tack: "port" },
  { t: T0 + 7200, hdg: null, bsp: null, twa: null, tack: null }];

test("the number strip: speed, wind, TWA side, sail, next mark", () => {
  const C = cr();
  const RS = { ...R, steps: STEPS };
  const s = C.stripAt(RS, T0 + 1800);
  near(s.sog, 6, 0.01, "speed");
  near(s.cog, 0, 0.01, "course over the ground north");
  assert.equal(s.tws, 12); assert.equal(s.twd, 45);
  near(s.twa, 45, 0.01, "TWA"); assert.equal(s.side, "stbd");
  near(s.vmg, 6 * Math.cos(Math.PI / 4), 0.01, "VMG");
  assert.equal(s.sail, "J2"); assert.equal(s.mark, "Mark A"); assert.equal(s.eta, T0 + 3600);
  near(s.toMarkNm, 3, 0.01, "3 nm to the mark");
  const s2 = C.stripAt(RS, T0 + 5400);
  assert.equal(s2.side, "port"); near(s2.twa, 45, 0.01, "TWA on port");
  assert.equal(s2.sail, "A2 +1"); assert.equal(s2.mark, "Finish");
  assert.equal(C.stripAt({ path: [] }, T0), null, "no route, no strip");
});

test("TWA and VMG come from the router's through-water heading, never the ground track", () => {
  const C = cr();
  // in current: the ground track runs north, but the boat heads 030 through the water at 5 kn
  const RS = { ...R, steps: [{ t: T0, hdg: 30, bsp: 5, twa: 15, tack: "stbd" }, ...STEPS.slice(1)] };
  const s = C.stripAt(RS, T0 + 1800);
  assert.equal(s.twa, 15, "the step's TWA, not 45 from the ground track");
  near(s.vmg, 5 * Math.cos(15 * Math.PI / 180), 0.01, "VMG from speed through the water");
  const none = C.stripAt(R, T0 + 1800);                // a route without steps
  assert.equal(none.twa, null, "no steps: TWA shown as a dash");
  assert.equal(none.vmg, null, "and VMG");
  assert.equal(none.side, null);
  assert.equal(none.tws, 12, "the forecast wind still shows");
});

test("the sail follows mid-leg peels in the sail plan, else the leg's sail", () => {
  const C = cr();
  const RS = { ...R, sail_plan: [{ t: T0, sail: "J1" }, { t: T0 + 2400, sail: "J3" }] };
  assert.equal(C.stripAt(RS, T0 + 1800).sail, "J1", "before the peel");
  assert.equal(C.stripAt(RS, T0 + 3000).sail, "J3", "after the mid-leg peel");
  assert.equal(C.stripAt(RS, T0 + 5400).sail, "J3 +1", "until the next change; the leg's reef");
  assert.equal(C.stripAt({ ...R, sail_plan: [] }, T0 + 1800).sail, "J2", "no plan: the leg's sail");
});

test("scale bar: a round distance no wider than asked", () => {
  const C = cr();
  const sb = C.scaleBar(185.2, 120);                  // 0.1 nm per px -> 12 nm fits, 10 nm is the round one
  assert.equal(sb.label, "10 nm"); assert.equal(sb.px, 100);
  assert.equal(C.scaleBar(9.26, 120).label, "0.5 nm");
  assert.equal(C.scaleBar(0, 120), null);
});

test("model ages: run hour, hours old, newest first; notes and junk skipped", () => {
  const C = cr();
  const now = Date.UTC(2026, 11, 13, 12) / 1000;
  const a = C.modelAges({ windfield: { models: [
    { model: "gfs", cycle: "2026-12-13 00Z" }, { model: "hrrr", cycle: "2026-12-13 11Z" },
    { model: "ecmwf", note: "no data" }, { model: "icon", cycle: "bad" }] } }, now);
  assert.deepEqual(a.map((x) => x.model), ["HRRR", "GFS", "ICON"]);
  assert.equal(a[0].run, "11Z"); near(a[0].hours, 1, 1e-9, "HRRR age");
  assert.equal(a[1].hours, 12);
  assert.equal(a[2].hours, null);
  assert.equal(C.fmtAge(0.5), "under 1 h old");
  assert.equal(C.fmtAge(9.4), "9 h old");
  assert.equal(C.fmtAge(170), "7 days old");
  assert.deepEqual([...C.modelAges({}, now)], []);
});

test("wiring: the chart has the strip, scale, pointer, slider and the map before a route", () => {
  const html = read("index.html");
  for (const id of ["chartStrip", "chartScale", "chartPtr", "topRange", "modelAges", "baseMap"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  assert.ok(html.indexOf('src="/chartread.js"') < html.indexOf('src="/shell.js"'), "chartread.js before shell.js");
  const shell = read("shell.js");
  assert.match(shell, /MapView\.addLayer\("chart-readout"/, "the readout rides the map layer hook");
  assert.match(shell, /MapView\.onTime\(/, "and the time hook");
  assert.match(shell, /MapView\.addMenuItem\("copy-position"/, "and the map menu");
  assert.match(shell, /drawCourseMap\("baseMap"/, "the course before any route");
});

test("review fixes: no readout without a map, no scale from a leftover map, labels kept on the map", () => {
  const sh = read("shell.js"), app = read("app.js"), html = read("index.html");
  assert.match(sh, /function activeMap\(\) \{\s*\n\s*const el = S\.show && \$\(S\.show\);\s*\n\s*if \(!el \|\| !el\.classList\.contains\("on"\)\) return null;/,
    "a map that isn't showing is not the active one");
  assert.match(sh, /bar\.hidden = !map/, "the readout bar hides with no map");
  assert.ok(html.includes('id="chartRead" class="chart-read" hidden'));
  assert.ok(!sh.includes("Move over the chart"), "touch wording");
  assert.match(app, /off the map = clipped/, "course labels that would leave the map count as a collision");
  assert.match(app, /Shell\.syncChart\(\);\s+\/\/ the chart shows the course too/, "Course & Marks edits redraw the chart");
});

test("stale data: the chart's race definition is re-read after a save, tab or race pick", async () => {
  let calls = 0;
  const ctx = { Lab: { editDef: null }, Opt: { def: { race_id: "r1", courses: ["old"] } },
    apiGet: async () => { calls += 1; return { json: async () => ({ race_id: "r1", courses: ["v" + calls] }) }; } };
  vm.createContext(ctx);
  vm.runInContext(read("shell.js") + "\nthis.S = Shell;", ctx);
  const S = ctx.S;
  assert.equal((await S.raceDef("r1")).courses[0], "v1", "fetched, not Gameplan's older copy");
  assert.equal((await S.raceDef("r1")).courses[0], "v1", "kept within a tab");
  S.forgetDefs();                                           // a save (markClean), a tab or a race pick
  assert.equal((await S.raceDef("r1")).courses[0], "v2", "re-read after");
  ctx.Lab.editDef = { race_id: "r1", courses: ["editing"] };
  assert.equal((await S.raceDef("r1")).courses[0], "editing", "the one being edited wins");
  ctx.Lab.editDef = null; S.forgetDefs();
  ctx.apiGet = async () => { throw new Error("offline"); };
  assert.equal((await S.raceDef("r1")).courses[0], "old", "offline: Gameplan's copy");
  const sh = read("shell.js"), app = read("app.js");
  assert.match(sh, /function raceChanged\(id\) \{\s*\n\s*forgetDefs\(\);/);
  assert.match(sh, /forgetDefs\(\);\s+\/\/ the chart's course: fresh per tab/);
  assert.match(app, /function markClean\(snap\) \{[\s\S]{0,200}Shell\.forgetDefs\(\);/);
});

test("stale data: forgetting the cache while a fetch is pending neither throws nor keeps the old copy", async () => {
  let release, calls = 0;
  const ctx = { Lab: { editDef: null }, Opt: { def: null },
    apiGet: async () => { calls += 1; const n = calls;
      if (n === 1) await new Promise((r) => { release = r; });
      return { json: async () => ({ race_id: "r1", courses: ["v" + n] }) }; } };
  vm.createContext(ctx);
  vm.runInContext(read("shell.js") + "\nthis.S = Shell;", ctx);
  const S = ctx.S;
  const pending = S.raceDef("r1");
  await new Promise((r) => setImmediate(r));
  S.forgetDefs();                                           // a tab change or save mid-fetch
  release();
  assert.equal((await pending).courses[0], "v1", "the pending call still returns its race");
  assert.equal((await S.raceDef("r1")).courses[0], "v2", "and the forgotten copy wasn't cached");
  assert.equal((await S.raceDef("r1")).courses[0], "v2", "the new one is");
});

test("dateline: a segment from 179°E to 179°W goes the short way, not through 0°", () => {
  const C = cr();
  const T = 1_800_000_000;
  const path = [{ lat: 10, lon: 179, t: T }, { lat: 10, lon: -179, t: T + 3600 }];
  near(C.posAt(path, T + 1800).lon, 180, 1e-9, "halfway is on the dateline");
  near(C.posAt(path, T + 900).lon, 179.5, 1e-9, "a quarter of the way");
  near(C.posAt(path, T + 2700).lon, -179.5, 1e-9, "three quarters, normalised to the west");
  const s = C.stripAt({ path, legs: [{ to: "X", eta_epoch: T + 3600 }] }, T + 1800);
  near(s.sog, C.distNm(path[0], path[1]), 0.01, "about 118 nm in an hour, not half the world");
  near(s.cog, 90, 0.5, "course east");
  near(s.toMarkNm, C.distNm(path[0], path[1]) / 2, 0.01, "half the short way to go");
  const grid = { step_deg: 0.5, times: [T], frames: [[{ lat: 10, lon: -179.9, tws: 9, twd: 90 }]] };
  assert.equal(C.windAt(grid, T, 10, 179.9).tws, 9, "the grid point across the dateline is the nearest");
  assert.equal(C.wrapLon(190), -170); assert.equal(C.wrapLon(-190), 170); assert.equal(C.wrapLon(180), 180);
});

// A tiny page for shell.js: the chart's course map, race switches and slow race fetches.
function shellPage() {
  const els = {};
  const el = (id) => els[id] || (els[id] = { id, hidden: false, textContent: "", innerHTML: "", style: {},
    dataset: {}, cls: new Set(), classList: { toggle(c, on) { const s = els[id].cls; (on === undefined ? !s.has(c) : on) ? s.add(c) : s.delete(c); },
      contains(c) { return els[id].cls.has(c); }, add(c) { els[id].cls.add(c); } }, querySelector: () => ({ style: {} }) });
  const body = { dataset: { mode: "prep" }, classList: { toggle() {} } };
  const pending = [];
  const drawn = [];
  const ctx = {
    els, drawn, pending, setTimeout: () => 0, Event: function () {},
    document: { body, head: { appendChild() {} }, getElementById: el, createElement: () => el("style" + Math.random()),
      querySelectorAll: (q) => (q === "#chart .chart-map" ? ["baseMap", "optMap", "monMap"].map(el) : []), addEventListener() {} },
    window: { dispatchEvent() {} }, requestAnimationFrame: () => 0,
    Lab: { sel: "a", editDef: null, _courseMaps: {} }, Opt: { result: null, def: null }, Mon: null,
    apiGet: (url) => new Promise((res) => pending.push({ url, res })),
    drawCourseMap: (id, c) => { drawn.push(c.id); ctx.Lab._courseMaps[id] = { on() {}, getSize: () => null }; },
  };
  vm.createContext(ctx);
  vm.runInContext(read("chartread.js") + read("shell.js") + "\nthis.S = Shell;", ctx);
  const def = (race, course) => ({ json: async () => ({ race_id: race, courses: [{ id: course, start: { lat: 45, lon: -83 } }] }) });
  const tick = () => new Promise((r) => setImmediate(r));
  return { ctx, S: ctx.S, def, tick, on: () => el("baseMap").cls.has("on") };
}

test("stale data: switching race hides the last race's course until the new one is drawn", async () => {
  const P = shellPage();
  P.S.syncChart();
  P.ctx.pending.shift().res(P.def("a", "course-a")); await P.tick(); await P.tick();
  assert.ok(P.on(), "race A drawn and shown");
  P.ctx.Lab.sel = "b"; P.S.forgetDefs(); P.S.syncChart();
  assert.equal(P.on(), false, "A's map is hidden while B loads");
  P.ctx.pending.shift().res(P.def("b", "course-b")); await P.tick(); await P.tick();
  assert.ok(P.on(), "B shown once drawn");
  assert.deepEqual([...P.ctx.drawn], ["course-a", "course-b"]);
});

test("stale data: a slow race fetch can't overwrite a newer drawing", async () => {
  const P = shellPage();
  P.S.syncChart();                                          // request 1 (slow)
  P.S.forgetDefs(); P.S.syncChart();                        // a save or tab change: request 2
  P.ctx.pending[1].res(P.def("a", "new")); await P.tick(); await P.tick();
  P.ctx.pending[0].res(P.def("a", "old")); await P.tick(); await P.tick();
  assert.deepEqual([...P.ctx.drawn], ["new"], "the late, older answer is dropped");
  assert.ok(P.on());
});

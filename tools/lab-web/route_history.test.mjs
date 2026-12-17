// Earlier route runs (#478): the Route rail's list, the one-line difference, pin/unpin.
// Run: node --test tools/lab-web/route_history.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const src = fs.readFileSync(path.join(web, "routehistory.js"), "utf8");

const RUNS = [
  { run_id: "r3", name: "GFS 12Z · Bravo", saved_at: 1800003600, finish_epoch: 1800020000, total_sailed_nm: 51.2, pinned: false },
  { run_id: "r2", name: "GFS 06Z · Bravo", saved_at: 1800000000, finish_epoch: 1800018500, total_sailed_nm: 50.1, pinned: true },
  { run_id: "r0", name: "GFS 18Z · Bravo", saved_at: 1799980000, finish_epoch: 1800010000, complete: false, pinned: false },
  { run_id: "r1", name: "GFS 00Z · Bravo", saved_at: 1799990000, finish_epoch: null, pinned: false, course_changed: true, label: "course changed" },
];

function lab(runs = RUNS, extra = {}) {
  const got = [], posted = [], el = { innerHTML: "" };
  const ctx = { ...extra,
    document: { getElementById: (id) => (id === "rhBody" ? el : null) },
    setTimeout: () => {}, optTz: () => "UTC", encodeURIComponent, Intl, Date,
    apiGet: async (u) => {
      got.push(u);
      if (u.includes("/compare")) return { json: async () => ({ text: "ETA 25 min later. Splits at M2." }) };
      if (/route-runs\/r\d$/.test(u)) return { json: async () => ({ path: [[45, 0, 1], [45.5, 0, 2], [45.5, 0.5, 3]] }) };
      return { json: async () => ({ runs }) };
    },
    apiPost: async (u, b) => { posted.push([u, b]); return { json: async () => ({}) }; },
  };
  vm.createContext(ctx);
  vm.runInContext(src + "\nthis.__f = { RH, rhPanel, rhLoad, rhPick, rhPin, rhBodyHtml, rhWhen, rhDraw, rhTimeDiff, rhLegendText };", ctx);
  return { ...ctx.__f, got, posted, el };
}

test("times read in the race's zone", () => {
  const { rhWhen } = lab();
  assert.equal(rhWhen(1800000000, "UTC"), "15 Jan 08:00");
  assert.equal(rhWhen(null, "UTC"), "");
});

test("the list: this run, earlier runs, pins, course changed; opens on the run before", async () => {
  const f = lab();
  const html = f.rhPanel({ race_id: "race 1", course_id: "c1", run_id: "r3" });
  assert.match(html, /Earlier runs/);
  await f.rhLoad();
  assert.equal(f.got[0], "/api/races/race%201/route-runs?course_id=c1");
  // the newest earlier run is compared at once, against the run on screen
  assert.ok(f.got.includes("/api/races/race%201/route-runs/compare?a=r2&b=r3"));
  const body = f.el.innerHTML;
  assert.match(body, /This run: GFS 12Z/);
  assert.match(body, /ETA 25 min later\. Splits at M2\./);
  assert.match(body, /course changed/);
  assert.match(body, /No finish/);
  // a run that stopped short shows no ETA (its finish_epoch is where it stopped)
  const r0 = body.slice(body.indexOf("GFS 18Z"), body.indexOf("GFS 00Z"));
  assert.match(r0, /No finish/);
  assert.doesNotMatch(r0, /ETA/);
  assert.match(body, />Unpin</);                       // r2 is pinned
  assert.equal((body.match(/>Pin</g) || []).length, 3);
});

test("pin posts and reloads; a tap on another run compares that one", async () => {
  const f = lab();
  f.rhPanel({ race_id: "r", course_id: "c1", run_id: "r3" });
  await f.rhLoad();
  await f.rhPick("r1");
  assert.ok(f.got.includes("/api/races/r/route-runs/compare?a=r1&b=r3"));
  await f.rhPin("r1", true);
  assert.deepEqual(JSON.parse(JSON.stringify(f.posted)), [["/api/races/r/route-runs/r1/pin", { pinned: true }]]);
  assert.equal(f.got.filter((u) => u.endsWith("route-runs?course_id=c1")).length, 2);
});

test("no earlier runs says so", async () => {
  const f = lab([]);
  f.rhPanel({ race_id: "r", course_id: "c1", run_id: null });
  await f.rhLoad();
  assert.match(f.el.innerHTML, /No earlier runs yet/);
  assert.equal(f.rhPanel(null), "");
});

test("the tapped run is drawn faint on the map through the map hooks", async () => {
  const added = {}, redrawn = [];
  const MapView = { addLayer: (id, spec) => { added[id] = spec; }, redrawLayer: (id) => redrawn.push(id) };
  const f = lab(RUNS, { MapView });
  const spec = added["earlier-run"];
  assert.ok(spec && spec.label === "Earlier run" && spec.pane === "under");
  const R = { race_id: "r", course_id: "c1", run_id: "r3", available: true };
  assert.ok(spec.when(R));
  f.rhPanel(R);
  await f.rhLoad();                                   // opens on r2: its line is fetched
  await new Promise((res) => setImmediate(res));
  assert.ok(redrawn.includes("earlier-run"));
  const ops = [];
  const c = { save() {}, restore() {}, setLineDash() {}, beginPath() {}, stroke: () => ops.push("stroke"),
    moveTo: (x, y) => ops.push(["m", x, y]), lineTo: (x, y) => ops.push(["l", x, y]) };
  spec.draw(c, (lat, lon) => ({ x: lon * 100, y: lat * 100 }), R);
  assert.deepEqual(ops[0], ["m", 0, 4500]);
  assert.equal(ops.filter((o) => o === "stroke").length, 1);
  // over another route (not the one compared): nothing drawn
  ops.length = 0;
  spec.draw(c, (lat, lon) => ({ x: lon, y: lat }), { ...R, run_id: "other" });
  assert.equal(ops.length, 0);
});

test("without the map hooks nothing is registered and nothing breaks", () => {
  const f = lab();
  assert.equal(typeof f.rhDraw, "function");
});

// ---- U3a: the earlier run on the chart says which run it is and how its time compares ---------
test("time difference: elapsed time against the run on screen, in plain words", () => {
  const { rhTimeDiff } = lab();
  const cur = { start_epoch: 1000, finish_epoch: 1000 + 3 * 3600 };
  assert.equal(rhTimeDiff({ start_epoch: 1000, finish_epoch: cur.finish_epoch + 25 * 60 }, cur), "25 min slower");
  assert.equal(rhTimeDiff({ start_epoch: 1000, finish_epoch: cur.finish_epoch - 75 * 60 }, cur), "1 h 15 min faster");
  // a later start that finishes later by the same amount took the same time
  assert.equal(rhTimeDiff({ start_epoch: 4600, finish_epoch: cur.finish_epoch + 3600 }, cur), "same time");
  assert.equal(rhTimeDiff({ finish_epoch: 9000, complete: false }, cur), "didn't finish");
  assert.equal(rhTimeDiff({ finish_epoch: 9000 }, { complete: false, finish_epoch: 1 }), "");
  assert.equal(rhTimeDiff(null, cur), "");
});

test("the map legend: the picked run, its time against this one; nothing when none is drawn", async () => {
  const added = {};
  const MapView = { addLayer: (id, spec) => { added[id] = spec; }, redrawLayer: () => {} };
  const runs = RUNS.map((x) => ({ ...x, start_epoch: 1799999000 }));
  const f = lab(runs, { MapView });
  const spec = added["earlier-run"];
  assert.equal(typeof spec.legend, "function");
  assert.ok(!spec.replacesRoute, "the earlier run never replaces the route line");
  const R = { race_id: "r", course_id: "c1", run_id: "r3", available: true };
  assert.equal(spec.legend(R), '<span class="mv-sw rh-legend"></span>');
  f.rhPanel(R);
  await f.rhLoad();                                   // opens on r2 and fetches its line
  await new Promise((res) => setImmediate(res));
  // r2 finished 1800018500, r3 1800020000 (same start): r2 was 25 min faster
  assert.equal(f.rhLegendText(), '<i class="rh-dash"></i>Run of 15 Jan 08:00: 25 min faster');
  assert.match(spec.legend(R), /Run of 15 Jan 08:00: 25 min faster/);
  await f.rhPick("r2");                               // tap again: off the map, legend empty
  assert.equal(f.rhLegendText(), "");
});

test("the line takes the theme's muted colour, never a fixed one", () => {
  const src2 = src.replace(/\/\/[^\n]*/g, "");
  assert.doesNotMatch(src2, /strokeStyle\s*=\s*["'#]/);
  assert.match(src, /getPropertyValue\("--muted"\)/);
  assert.match(src, /"c4-theme"/);
});

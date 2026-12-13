// Chart-first Lab shell (redesign U2, #372): every old tab sits in one of four modes, old deep
// links still land, and the route and Monitor maps live on the chart. Run:
// node --test tools/lab-web/shell.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");
const html = read("index.html");
const app = read("app.js");

function shell() {
  const ctx = {};
  vm.createContext(ctx);
  vm.runInContext(read("shell.js") + "\nthis.S = Shell;", ctx);
  return ctx.S;
}
// the sections route() in app.js renders
const routed = [...app.matchAll(/if \(sec === "([a-z]+)"\) return render/g)].map((m) => m[1]);
// the pane's tab links: [hash, data-mode]
const tabLinks = [...html.slice(html.indexOf('id="tabs"'), html.indexOf("</nav>", html.indexOf('id="tabs"')))
  .matchAll(/<a href="#([a-z]+)"[^>]*data-mode="([a-z]+)"/g)].map((m) => [m[1], m[2]]);

test("every routed tab is in exactly one mode", () => {
  const S = shell();
  assert.ok(routed.length >= 13, "found the router's sections");
  const all = S.MODES.flatMap((m) => m.tabs);
  assert.equal(new Set(all).size, all.length, "no tab in two modes");
  assert.deepEqual([...all].sort(), [...routed].sort(), "the modes hold exactly the routed tabs");
  for (const sec of routed) assert.ok(S.modeOf(sec), sec + " has a mode");
});

test("the four modes, in order", () => {
  assert.deepEqual([...shell().MODES.map((m) => m.label)], ["Prep", "Route", "Live", "Debrief"]);
  const modeLinks = [...html.matchAll(/<a href="#([a-z]+)" data-mode="([a-z]+)">(\w+)<\/a>/g)];
  assert.deepEqual(modeLinks.map((m) => m[3]), ["Prep", "Route", "Live", "Debrief"]);
});

test("the mapping the PR states", () => {
  const S = shell();
  for (const t of ["races", "venue", "course", "rules", "fleet", "learnings", "sailchart"]) assert.equal(S.modeOf(t), "prep", t);
  for (const t of ["gameplan", "deploy"]) assert.equal(S.modeOf(t), "route", t);
  assert.equal(S.modeOf("monitor"), "live");
  for (const t of ["debrief", "polar", "router"]) assert.equal(S.modeOf(t), "debrief", t);
  assert.equal(S.modeOf("nope"), null);
});

test("every tab link is in the pane, tagged with its mode (deep links land in the right mode)", () => {
  const S = shell();
  assert.deepEqual(tabLinks.map((l) => l[0]).sort(), [...routed].sort(), "a link for every tab");
  for (const [sec, mode] of tabLinks) assert.equal(mode, S.modeOf(sec), sec);
});

test("a mode opens its last tab, else its first", () => {
  const S = shell();
  assert.equal(S.tabFor("prep", {}), "races");
  assert.equal(S.tabFor("prep", { prep: "fleet" }), "fleet");
  assert.equal(S.tabFor("prep", { prep: "gameplan" }), "races", "a tab from another mode is ignored");
  assert.equal(S.tabFor("route", null), "gameplan");
  assert.equal(S.tabFor("debrief", { debrief: "polar" }), "polar");
});

test("the chart shows the Monitor map in Live, the route map elsewhere", () => {
  const S = shell();
  assert.equal(S.chartFor("live"), "monMap");
  for (const m of ["prep", "route", "debrief"]) assert.equal(S.chartFor(m), "optMap");
});

test("pane width: map companions start narrow, the button's pick wins", () => {
  const S = shell();
  assert.equal(S.paneWide("gameplan", {}), false);
  assert.equal(S.paneWide("monitor", {}), false);
  assert.equal(S.paneWide("races", {}), true);
  assert.equal(S.paneWide("races", { races: false }), false);
  assert.equal(S.paneWide("gameplan", { gameplan: true }), true);
});

test("the maps live on the chart, once", () => {
  const chart = html.slice(html.indexOf('id="chart"'), html.indexOf('id="pane"'));
  for (const id of ["optMap", "monMap"]) {
    assert.ok(chart.includes(`id="${id}"`), id + " on the chart");
    assert.equal(html.split(`id="${id}"`).length - 1, 1, id + " once in the page");
    assert.ok(!app.includes(`id="${id}"`), id + " no longer drawn inside its tab");
  }
  assert.ok(html.includes('<main id="view">'), "the tab view is still #view");
});

test("wiring: shell.js after app.js, route() and rememberRace() call it", () => {
  assert.ok(html.indexOf('src="/shell.js"') > html.indexOf('src="/app.js"'));
  assert.match(app, /Shell\.onSection\(sec\)/);
  assert.match(app, /Shell\.raceChanged\(id\)/);
});

test("hidden tabs stay hidden: no display rule beats [hidden] on the pane's tab links", () => {
  const css = read("styles.css");
  assert.match(css, /\.tabs a\[hidden\]\s*\{\s*display:\s*none\s*!important;?\s*\}/);
});

test("one race picker: each tab's own picker hides in the pane, and the top bar calls its handler", () => {
  const css = read("styles.css"), sh = read("shell.js");
  assert.match(css, /\.pane label:has\(> select\[onchange\*="PickRace\("\]\)\s*\{\s*display:\s*none/);
  const pickers = [...(app + read("sailchart.js")).matchAll(/<label>Race\s*<select[^>]*onchange="(\w+PickRace)\(this\.value\)"/g)].map((m) => m[1]);
  assert.ok(pickers.length >= 7, "found the tab pickers");
  for (const p of pickers) assert.ok(sh.includes(`"${p}"`), p + " is called by the top-bar picker");
  assert.ok(sh.includes('"optPickRace"') && app.includes('onchange="optPickRace(this.value)"'), "Gameplan's too");
});

test("stale data: a failed route takes the last good one off the chart", () => {
  const fn = app.slice(app.indexOf("function renderOptResult("), app.indexOf("const conf = r.route_confidence;"));
  assert.match(fn, /if \(!r\.available\) \{[\s\S]*Shell\.syncChart\(\);[^\n]*\n\s*return;\s*\n\s*\}/, "syncChart before the early return");
});

test("stale data: the Monitor map shows only once it holds the picked race's boats", () => {
  const S = shell();
  assert.equal(S.monShown({ map: {}, mapRace: "a" }, "a"), true);
  assert.equal(S.monShown({ map: {}, mapRace: "a" }, "b"), false, "race A's boats while B loads");
  assert.equal(S.monShown({ map: null, mapRace: "b" }, "b"), false, "B failed: no map");
  assert.equal(S.monShown({ map: {}, mapRace: null }, "b"), false);
  assert.equal(S.monShown(null, "b"), false);
  assert.match(app, /initMonitorMap\(\);\s*\n\s*Mon\.mapRace = Mon\.map \? Mon\.raceId : null;[^\n]*\n\s*if \(typeof Shell !== "undefined"\) Shell\.syncChart\(\);/);
  assert.match(read("shell.js"), /show === "monMap" && !monShown\(/);
});

test("stale data: the top picker can fill from a tab's list, and tab pickers stay until it works", () => {
  const S = shell();
  const A = [{ race_id: "a" }], B = [{ race_id: "b" }];
  assert.equal(S.raceList(A, B), A, "its own list first");
  assert.equal(S.raceList(null, null, B), B, "its own request failed: a tab's list");
  assert.equal(S.raceList([], false, B), B);
  assert.equal(S.raceList(null, null, null), null);
  const css = read("styles.css"), sh = read("shell.js");
  assert.match(css, /body\.shell-picker \.pane label:has\(> select\[onchange\*="PickRace\("\]\)\s*\{\s*display:\s*none/,
    "tab pickers hide only while the top picker has races");
  assert.ok(!/\n\.pane label:has\(> select\[onchange/.test(css), "no unconditional hide");
  assert.match(sh, /classList\.toggle\("shell-picker", list\.length > 0\)/);
  assert.match(sh, /setTimeout\(loadRaces,/, "a failed race list is retried");
  assert.match(sh, /function onSection\(sec\) \{[\s\S]{0,200}\n\s*loadRaces\(\);/, "and again on the next tab");
});

test("stale data: the top picker re-reads the race library on every tab and when a tab refreshes it", async () => {
  let calls = 0;
  const ctx = { apiGet: async () => { calls += 1; return { json: async () => ({ races: [{ race_id: "r" + calls }] }) }; },
    setTimeout };
  vm.createContext(ctx);
  vm.runInContext(read("shell.js") + "\nthis.S = Shell;", ctx);
  await ctx.S.loadRaces();
  await ctx.S.loadRaces();
  assert.equal(calls, 2, "each call asks the server again (no list kept forever)");
  const refresh = app.slice(app.indexOf("async function refreshRaceList("), app.indexOf("/* ---------- Course & Marks review"));
  assert.match(refresh, /Shell\.loadRaces\(\)/, "a tab refreshing the library refreshes the top picker");
});

test("stale data: a failed route run takes the last route off the chart", () => {
  const run = app.slice(app.indexOf("async function runOptimize("), app.indexOf("function renderOptResult("));
  assert.match(run, /catch \(e\) \{[\s\S]{0,120}Opt\.result = null;[^\n]*\n\s*if \(typeof Shell !== "undefined"\) Shell\.syncChart\(\);/);
});

test("stale data: Course & Marks shows only the race still picked (A then B fast, A lands last)", async () => {
  const src = app.slice(app.indexOf("async function renderCourse("), app.indexOf("/* Render the Course & Marks view"));
  const waits = [];
  const view = { innerHTML: "" };
  const ctx = { Lab: { races: [{ race_id: "a" }, { race_id: "b" }], sel: "a", editDef: null }, painted: [],
    document: { getElementById: () => view }, noRaceYet: () => "", pickRace: () => null, stale: () => false,
    markClean() {}, apiGet: (url) => new Promise((res) => waits.push({ url, res })) };
  ctx.paintCourse = () => ctx.painted.push(ctx.Lab.editDef.race_id);
  vm.createContext(ctx);
  vm.runInContext(src + "\nthis.renderCourse = renderCourse;", ctx);
  const ra = ctx.renderCourse();
  await new Promise((r) => setImmediate(r));
  ctx.Lab.sel = "b";
  const rb = ctx.renderCourse();
  await new Promise((r) => setImmediate(r));
  const def = (id) => ({ json: async () => ({ race_id: id }) });
  waits[1].res(def("b")); await rb;
  waits[0].res(def("a")); await ra;
  assert.deepEqual([...ctx.painted], ["b"], "A's late answer is dropped");
  assert.equal(ctx.Lab.editDef.race_id, "b", "and never becomes the race being edited");
});

test("stale data: a pick from the top bar gives tabs the fresh race list first (no snap back)", async () => {
  const ctx = { Lab: { races: [{ race_id: "a" }] }, Opt: { races: [{ race_id: "a" }] }, Dep: { races: null },
    SCs: { races: [{ race_id: "a" }, { race_id: "b" }] }, setTimeout,
    apiGet: async () => ({ json: async () => ({ races: [{ race_id: "a" }, { race_id: "b" }] }) }) };
  vm.createContext(ctx);
  vm.runInContext(read("shell.js") + "\nthis.S = Shell;", ctx);
  await ctx.S.loadRaces();
  ctx.S.syncTabLists("b");
  for (const k of ["Lab", "Opt"]) assert.ok(ctx[k].races.some((r) => r.race_id === "b"), k + " knows the new race");
  assert.equal(ctx.Dep.races, null, "a tab with no list yet loads its own");
  assert.equal(ctx.SCs.races.length, 2, "a tab that knows it keeps its list");
  ctx.S.syncTabLists("zzz");
  assert.ok(ctx.Lab.races.some((r) => r.race_id === "b"), "an unknown race changes nothing");
  assert.match(read("shell.js"), /async function pickRace\(id\) \{\s*\n\s*if \(!id \|\| id === Lab\.sel\) return;\s*\n\s*syncTabLists\(id\);/);
});

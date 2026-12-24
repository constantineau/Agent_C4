// Chart-first Lab shell (redesign U2, #372) and its menus: Plan · Route · Race · Review for the
// race's work, one Boat area, All races from the race picker. Every old tab id still lands, in its
// new area; the route and Monitor maps live on the chart. Run:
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
const paneNav = html.slice(html.indexOf('id="tabs"'), html.indexOf("</nav>", html.indexOf('id="tabs"')));
const tabLinks = [...paneNav
  .matchAll(/<a href="#([a-z]+)"[^>]*data-mode="([a-z]+)"/g)].map((m) => [m[1], m[2]]);

test("every routed tab is in exactly one area", () => {
  const S = shell();
  assert.ok(routed.length >= 14, "found the router's sections");
  const all = S.AREAS.flatMap((m) => m.tabs);
  assert.equal(new Set(all).size, all.length, "no tab in two areas");
  assert.deepEqual([...all].sort(), [...routed].sort(), "the areas hold exactly the routed tabs");
  for (const sec of routed) assert.ok(S.modeOf(sec), sec + " has an area");
  for (const sec of routed) assert.ok(S.LABELS[sec], sec + " has a name");
});

test("the top bar: race picker, Plan · Route · Race · Review, Boat, settings", () => {
  assert.deepEqual([...shell().MODES.map((m) => m.label)], ["Plan", "Route", "Race", "Review"]);
  const nav = html.slice(html.indexOf('id="modes"'), html.indexOf("</nav>", html.indexOf('id="modes"')));
  const modeLinks = [...nav.matchAll(/<a href="#([a-z]+)" data-mode="([a-z]+)">(\w+)<\/a>/g)];
  assert.deepEqual(modeLinks.map((m) => m[3]), ["Plan", "Route", "Race", "Review"]);
  const top = html.slice(html.indexOf('<header class="topbar">'), html.indexOf("</header>"));
  const at = (s) => { const i = top.indexOf(s); assert.ok(i >= 0, s); return i; };
  assert.ok(at('id="shellRace"') < at('id="modes"') && at('id="modes"') < at('id="boatLink"')
    && at('id="boatLink"') < at('id="shellBoat"') && at('id="shellBoat"') < at('id="gear"'), "in the sketch's order");
  assert.match(top, /<a id="boatLink" href="#boat">Boat<\/a>/);
  assert.ok(top.indexOf('id="themeBtn"') > at('id="gear"') && top.indexOf("logout()") > at('id="gear"'), "theme and sign out under the gear");
});

// The redirect map: every tab of the old top row (before these menus), the area its old hash now
// lands in, and what it is called there. The hash is still the tab id, so nothing else redirects.
const OLD = {
  races: ["races", "All races"], venue: ["plan", "Venue & weather"], course: ["plan", "Course & marks"],
  rules: ["plan", "Rules & checklist"], fleet: ["plan", "Fleet"], learnings: ["boat", "Sail settings"],
  sailchart: ["boat", "Sail chart"], gameplan: ["route", "Find route"], deploy: ["route", "Lock in & send to boat"],
  monitor: ["race", "Monitor"], debrief: ["review", "Debrief"], polar: ["boat", "Polar"], router: ["review", "Route vs real races"],
};

test("every old tab id is still routed and lands in its new area, under its new name", () => {
  const S = shell();
  assert.deepEqual(Object.keys(OLD).sort(), Object.keys(S.OLD_NAMES).sort(), "the old top row, all of it");
  for (const [sec, [area, label]] of Object.entries(OLD)) {
    assert.ok(routed.includes(sec), "#" + sec + " is still routed");
    assert.equal(S.modeOf(sec), area, "#" + sec + " area");
    assert.equal(S.LABELS[sec], label, "#" + sec + " name");
    const link = tabLinks.find((l) => l[0] === sec);
    assert.ok(link && link[1] === area, "#" + sec + " has a pane link in its area");
    const shown = paneNav.match(new RegExp(`<a href="#${sec}" data-mode="[a-z]+">([^<]+)</a>`));
    assert.equal(shown[1].replace(/&amp;/g, "&"), label, "#" + sec + " pane link text");
  }
  assert.equal(S.modeOf("boat"), "boat", "the new Profile & limits tab");
  assert.equal(S.modeOf("nope"), null);
});

test("the Boat area: the boat's own pages, the same for every race", () => {
  const S = shell();
  assert.deepEqual([...S.tabsOf("boat")], ["boat", "polar", "sailchart", "learnings"]);
  assert.deepEqual([...S.tabsOf("races")], ["races"]);
  for (const m of S.MODES) for (const t of m.tabs) assert.ok(!S.tabsOf("boat").includes(t));
});

test("every tab link is in the pane, tagged with its mode (deep links land in the right mode)", () => {
  const S = shell();
  assert.deepEqual(tabLinks.map((l) => l[0]).sort(), [...routed].sort(), "a link for every tab");
  for (const [sec, mode] of tabLinks) assert.equal(mode, S.modeOf(sec), sec);
});

test("a mode opens its last tab, else its first", () => {
  const S = shell();
  assert.equal(S.tabFor("plan", {}), "course");
  assert.equal(S.tabFor("plan", { plan: "fleet" }), "fleet");
  assert.equal(S.tabFor("plan", { plan: "gameplan" }), "course", "a tab from another mode is ignored");
  assert.equal(S.tabFor("route", null), "gameplan");
  assert.equal(S.tabFor("review", { review: "router" }), "router");
  assert.equal(S.tabFor("boat", {}), "boat");
  assert.equal(S.tabFor("boat", { boat: "polar" }), "polar");
});

test("the chart shows the Monitor map in Race, the route map elsewhere", () => {
  const S = shell();
  assert.equal(S.chartFor("race"), "monMap");
  for (const m of ["plan", "route", "review", "boat", "races"]) assert.equal(S.chartFor(m), "optMap");
});

test("#563 tabs with nothing to map fold the chart away; map tabs keep it", () => {
  const S = shell();
  for (const sec of ["rules", "fleet", "router", "boat", "polar", "sailchart", "learnings"])
    assert.equal(S.chartOff(sec), true, sec + " folds the chart");
  for (const sec of ["course", "venue", "gameplan", "deploy", "monitor", "debrief", "races"])
    assert.equal(S.chartOff(sec), false, sec + " keeps the chart");
  const css = read("styles.css"), sh = read("shell.js");
  assert.match(css, /body\[data-chart="off"\] \.chart, body\[data-chart="off"\] #paneWide \{ display: none; \}/);
  assert.match(css, /body\[data-chart="off"\] \.pane, body\[data-chart="off"\] \.pane\.wide \{ width: 100%/);
  assert.match(sh, /let show = chartOff\(S\.sec\) \? null : chartFor\(mode\);/, "a folded chart draws no map into a hidden box");
  assert.match(sh, /if \(off !== wasOff\) resized\(\);/, "the maps re-measure when the chart comes back");
});

test("#573 the empty chart's message is one inline run, so 'yet. Find' keeps its space", () => {
  assert.match(read("shell.js"), /empty\.innerHTML = "<span>" \+ html \+ "<\/span>";/);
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

// A fake page for the top-bar pickers: the selects, the hash, the race list fetch.
function page(races, boats) {
  const els = { shellRace: { hidden: true, innerHTML: "", selectedIndex: 0 }, shellBoat: { hidden: true, innerHTML: "", selectedIndex: 0 },
    ingUrl: { scrollIntoView() {}, focus() { els.ingUrl.focused = true; } } };
  const ctx = {
    document: { getElementById: (id) => els[id] || null, querySelectorAll: () => [], body: { dataset: {}, classList: { toggle() {} } } },
    location: { hash: "#course" }, setTimeout, Lab: { sel: races[0] ? races[0].race_id : null },
    Opt: { boats, activeBoat: boats[0] ? boats[0].boat_id : null },
    esc: (s) => String(s).replace(/</g, "&lt;"),
    apiGet: async () => ({ json: async () => ({ races }) }),
  };
  vm.createContext(ctx);
  vm.runInContext(read("shell.js") + "\nthis.S = Shell;", ctx);
  return { S: ctx.S, els, ctx };
}

test("the race picker: the races, then All races and New race (also with no race yet)", async () => {
  const p = page([{ race_id: "a", name: "Race A" }], []);
  await p.S.loadRaces();
  assert.equal(p.els.shellRace.hidden, false);
  assert.match(p.els.shellRace.innerHTML, /Race A<\/option>.*All races<\/option>.*\+ New race<\/option>/s);
  await p.S.pickRace("__all_races");
  assert.equal(p.ctx.location.hash, "#races", "All races opens the race list");
  p.ctx.location.hash = "#course";
  await p.S.pickRace("__new");
  assert.equal(p.ctx.location.hash, "#races", "New race opens the race list's Add a race");

  const e = page([], []);
  await e.S.loadRaces();
  assert.equal(e.els.shellRace.hidden, false, "shown with no race, so New race is reachable");
  assert.match(e.els.shellRace.innerHTML, /No race yet.*\+ New race/s);
});

test("#566 the race picker is never a blank box: no race picked yet takes the remembered one", async () => {
  const races = [{ race_id: "a", name: "Race A" }, { race_id: "b", name: "Race B" }];
  const p = page(races, []);
  p.ctx.Lab.sel = null;                                     // a Boat page: no tab picked a race
  p.ctx.window = { pickRace: (list) => { p.ctx.Lab.sel = list[1].race_id; p.ctx.picked = true; p.S.raceChanged(p.ctx.Lab.sel); } };
  await p.S.loadRaces();
  assert.ok(p.ctx.picked, "app.js pickRace chose the race (remembered, else first)");
  assert.match(p.els.shellRace.innerHTML, /value="b" selected>Race B/);
  assert.equal(p.els.shellRace.title, "Race B", "the whole name, if the box cuts it");

  const q = page(races, []);
  q.ctx.Lab.sel = "gone";                                   // a race the list doesn't have (yet)
  await q.S.loadRaces();
  assert.match(q.els.shellRace.innerHTML, /^<option value="" disabled>Pick a race<\/option>/);
  assert.equal(q.els.shellRace.selectedIndex, 0);
  assert.equal(q.S.pickerHead(0, false), '<option value="" disabled>No race yet</option>');
  assert.equal(q.S.pickerHead(2, true), "");
});

test("#566 iPad upright: the race picker gets the first row of the top bar", () => {
  const css = read("styles.css");
  const m = css.match(/@media \(max-width: 899px\) \{\s*\.topbar-gap \{ display: none; \}([\s\S]*?)\n\}/);
  assert.ok(m, "the upright top bar rule");
  assert.match(m[1], /\.race-pick \{ order: 1; flex: 1 1 calc\(100% - 140px\); max-width: none; \}/);
  assert.match(m[1], /\.modes \{ order: 3; \}/);
});

test("the Boat picker: the boats and New boat; a pick opens Profile & limits", async () => {
  const p = page([], [{ boat_id: "b1", name: "One" }, { boat_id: "b2", name: "Two" }]);
  p.S.boatsChanged();
  assert.equal(p.els.shellBoat.hidden, false);
  assert.match(p.els.shellBoat.innerHTML, /value="b1" selected>One<.*Two<.*\+ New boat/s);
  await p.S.pickBoatTop("b2");
  assert.equal(p.ctx.location.hash, "#boat");
});

test("Boat area: a top-bar pick that is turned down (Stay) leaves the open tab alone", async () => {
  const p = page([], [{ boat_id: "b1", name: "One" }, { boat_id: "b2", name: "Two" }]);
  let routed = 0, ok = false;
  p.ctx.route = () => { routed++; };
  p.ctx.pickBoat = async () => ok;
  Object.assign(p.ctx.document, { createElement: () => ({}), head: { appendChild() {} } });   // the chart's course css
  p.S.onSection("sailchart");                              // Sail chart, with edits on it
  await p.S.pickBoatTop("b2");
  assert.equal(routed, 0, "Stay: no reload over the chart's edits");
  ok = true;
  await p.S.pickBoatTop("b2");
  assert.equal(routed, 1, "switched: the tab re-reads the boat");
});

// pull one top-level function out of a source file by name
function fnOf(src, name) {
  const m = src.match(new RegExp(`^(async )?function ${name}\\(`, "m"));
  assert.ok(m, name);
  let depth = 0;
  for (let j = src.indexOf("{", m.index); j < src.length; j++) {
    if (src[j] === "{") depth++;
    else if (src[j] === "}" && --depth === 0) return src.slice(m.index, j + 1);
  }
  throw new Error("unbalanced " + name);
}

test("pickBoat says whether it switched: Stay is false, a saved switch is true", async () => {
  const run = async (guard, post) => {
    const ctx = { Lab: {}, Opt: { activeBoat: "b1" }, activeSec: "sailchart", boatWrite: Promise.resolve(),
      boatGuard: async () => guard, repaintBoatPage: () => {}, reloadBoats: async () => {}, syncDirty: () => {},
      apiPost: async () => post, apiGet: async () => ({ json: async () => ({}) }), bmLoaded: () => {}, alert: () => {} };
    vm.createContext(ctx);
    vm.runInContext([fnOf(app, "fillToken"), fnOf(app, "pickBoat")].join("\n") + "\nthis.f = pickBoat;", ctx);
    return { r: await ctx.f("b2"), ctx };
  };
  const stay = await run(false, { ok: true });
  assert.equal(stay.r, false); assert.equal(stay.ctx.Opt.activeBoat, "b1");
  assert.equal((await run(true, { ok: false })).r, false, "the server kept the old boat");
  const done = await run(true, { ok: true });
  assert.equal(done.r, true); assert.equal(done.ctx.Opt.activeBoat, "b2");
});

test("a boat change repaints only a page that shows the boat (not Course before Find route loaded)", () => {
  const calls = [];
  const ctx = { renderGameplan: () => calls.push("gameplan"), renderBoatProfile: () => calls.push("boat") };
  vm.createContext(ctx);
  vm.runInContext(fnOf(read("boatpage.js"), "renderBoatFields") + "\nthis.f = renderBoatFields;", ctx);
  for (const sec of ["course", "sailchart", "monitor", "races"]) { ctx.activeSec = sec; ctx.f(); }
  assert.deepEqual(calls, [], "other pages untouched");
  ctx.activeSec = "boat"; ctx.f(); ctx.activeSec = "gameplan"; ctx.f();
  assert.deepEqual(calls, ["boat", "gameplan"]);
  assert.match(app, /const repaintBoatPage = \(\) => \(activeSec === "fleet" \? [^\n]*: renderBoatFields\(\)\);/);
});

test("a top-bar boat pick from a dirty tab, then Stay: no later switch on Profile & limits", async () => {
  const mk = () => {
    const p = page([], [{ boat_id: "b1", name: "One" }, { boat_id: "b2", name: "Two" }]);
    p.picked = [];
    p.ctx.pickBoat = async (id) => { p.picked.push(id); return true; };
    Object.assign(p.ctx.document, { createElement: () => ({}), head: { appendChild() {} } });
    return p;
  };
  const tick = () => new Promise((r) => setTimeout(r, 5));
  const ok = mk();                                          // the visit goes ahead: B is switched to
  await ok.S.pickBoatTop("b2");
  ok.S.onSection("boat"); await tick();
  assert.deepEqual(ok.picked, ["b2"]);
  const stay = mk();                                        // Stay: route() says so, the pick is dropped
  await stay.S.pickBoatTop("b2");
  stay.S.leaveCancelled();
  stay.S.onSection("boat"); await tick();
  assert.deepEqual(stay.picked, [], "a later visit does not switch boats");
  assert.match(app, /if \(!ok\) \{[^}]*Shell\.leaveCancelled\(\)/, "route() reports the Stay");
});

test("Profile & limits picks the race from a fresh list, not Gameplan's cached one", async () => {
  const optPicked = [];
  const ctx = {
    document: { getElementById: () => ({ innerHTML: "" }) }, Lab: { sel: "new" },
    Opt: { races: [{ race_id: "old" }], raceId: "old" },
    reloadBoats: async () => {}, reloadBoatsSettled: async () => {}, stale: () => true, localStorage: { getItem: () => null }, RACE_KEY: "k",
    rememberRace: (id) => { ctx.Lab.sel = id; },
    apiGet: async () => ({ json: async () => ({ races: [{ race_id: "old" }, { race_id: "new" }] }) }),
    optPickRace: async (id) => { optPicked.push(id); },
  };
  vm.createContext(ctx);
  vm.runInContext([fnOf(app, "pickRace"), fnOf(read("boatpage.js"), "renderBoatProfile")].join("\n")
    + "\nthis.f = renderBoatProfile;", ctx);
  await ctx.f();
  assert.deepEqual(optPicked, ["new"], "the race picked now, so This race limits land on it");
  assert.equal(ctx.Lab.sel, "new");
});

test("a New boat made and picked while on Sail chart: the tab re-reads the new boat", () => {
  const p = page([], [{ boat_id: "b1", name: "One" }]);
  let routed = 0;
  p.ctx.route = () => { routed++; };
  Object.assign(p.ctx.document, { createElement: () => ({}), head: { appendChild() {} } });
  p.S.onSection("sailchart"); p.S.boatSwitched();
  assert.equal(routed, 1, "Sail chart reloads for the new boat");
  p.S.onSection("boat"); p.S.boatSwitched();
  assert.equal(routed, 1, "Profile & limits: pickBoat already repainted it");
  p.S.onSection("course"); p.S.boatSwitched();
  assert.equal(routed, 1, "outside the Boat area nothing reloads");
  // the New boat dialog calls it only after a switch that happened (pickBoat true)
  const nb = fnOf(app, "newBoatFromCert");
  assert.match(nb, /c === "yes" && \(await pickBoat\(j\.boat_id\)\) && typeof Shell !== "undefined"\) Shell\.boatSwitched\(\)/);
  assert.match(read("shell.js"), /const switched = await pickBoat\(id\);[^\n]*\n\s*paintBoats\(\);\n\s*if \(switched\) boatSwitched\(\);/);
});

test("Profile & limits: a boat list read that lands after a newer switch is dropped", async () => {
  let answer;
  const ctx = {
    Lab: { ownFillGen: 0 }, Opt: { activeBoat: "A" }, boatWrite: Promise.resolve(),
    apiGet: () => new Promise((r) => { answer = r; }),
  };
  vm.createContext(ctx);
  vm.runInContext([fnOf(app, "reloadBoats"), fnOf(read("boatpage.js"), "reloadBoatsSettled")].join("\n")
    + "\nthis.f = reloadBoatsSettled;", ctx);
  const late = ctx.f();
  await new Promise((r) => setTimeout(r, 0));               // the read is out
  ctx.Lab.ownFillGen++; ctx.Opt.activeBoat = "B";           // the top-bar pick switches to B
  answer({ json: async () => ({ boats: [{ boat_id: "A" }, { boat_id: "B" }], active: "A" }) });
  assert.equal(await late, false, "dropped");
  assert.equal(ctx.Opt.activeBoat, "B", "saves still go to B");

  const fresh = ctx.f();                                    // no newer switch: the read is used
  await new Promise((r) => setTimeout(r, 0));
  answer({ json: async () => ({ boats: [{ boat_id: "B" }], active: "B" }) });
  await fresh;
  assert.equal(ctx.Opt.activeBoat, "B");
  assert.deepEqual(ctx.Opt.boats.map((b) => b.boat_id), ["B"]);
  assert.match(read("boatpage.js"), /try \{\s*await reloadBoatsSettled\(\);/, "the page uses it");
});

// A fake API whose answers the test releases in any order: get(url) waits until answer(url, body).
function lateApi() {
  const waiting = {};
  return {
    get: (url) => new Promise((r) => { (waiting[url] = waiting[url] || []).push(r); }),
    answer: (url, body, last = false) => {
      const q = waiting[url] || [], r = last ? q.pop() : q.shift();
      assert.ok(r, "a request for " + url); r({ ok: true, json: async () => body });
    },
  };
}
const flush = () => new Promise((r) => setTimeout(r, 0));

test("late answers: race A's definition landing after race B was picked is dropped", async () => {
  const api = lateApi();
  const ctx = { Opt: {}, Pb: {}, rememberRace: () => {}, renderGameplan: () => {}, encodeURIComponent, apiGet: api.get };
  vm.createContext(ctx);
  vm.runInContext(fnOf(app, "optPickRace") + "\nthis.f = optPickRace;", ctx);
  const a = ctx.f("A", false), b = ctx.f("B", false);
  await flush();
  api.answer("/api/races/B", { race_id: "B" }); await b;
  api.answer("/api/races/A", { race_id: "A" }); await a;
  assert.equal(ctx.Opt.def.race_id, "B", "This race limits edit race B");
});

test("late answers: an older boat's sail chart never replaces the new boat's", async () => {
  const api = lateApi();
  let painted = 0;
  const ctx = { SCs: { ov: {} }, stale: () => false, scPaint: () => { painted++; }, encodeURIComponent, apiGet: api.get,
    document: { getElementById: () => ({}) } };
  vm.createContext(ctx);
  vm.runInContext(fnOf(read("sailchart.js"), "scLoad") + "\nthis.f = scLoad;", ctx);
  const a = ctx.f("A"), b = ctx.f("B");
  await flush();
  api.answer("/api/boats/B/sail-chart", { chart: { sails: [{ name: "B1" }] } }); await b;
  api.answer("/api/boats/A/sail-chart", { chart: { sails: [{ name: "A1" }] } }); await a;
  assert.equal(ctx.SCs.bid, "B");
  assert.equal(ctx.SCs.work.sails[0].name, "B1", "the editor holds B's chart");
  assert.equal(JSON.parse(ctx.SCs.clean).sails[0].name, "B1", "and B's baseline");
  assert.equal(painted, 1);
});

test("late answers: Sail settings drops an older boat's model", async () => {
  const api = lateApi();
  const loaded = [];
  const ctx = { Lab: { races: [], sel: null }, Opt: {}, apiGet: api.get, reloadBoatsSettled: async () => {},
    bmLoaded: (m) => loaded.push(m.boat_id), pickRace: () => null, learnReload: async () => {}, stale: () => false,
    raceDirty: () => false, markClean: () => {}, paintLearnings: () => {}, document: { getElementById: () => ({}) } };
  vm.createContext(ctx);
  vm.runInContext(fnOf(app, "renderLearnings") + "\nthis.f = renderLearnings;", ctx);
  const a = ctx.f(); await flush();                       // boat A's load is out
  const b = ctx.f(); await flush();                       // the switch to B reloads the tab
  api.answer("/api/boat-model", { boat_id: "A" });
  api.answer("/api/boat-model", { boat_id: "B" }); await flush();
  api.answer("/api/polars", {}); await flush();           // A's second read comes back after B's first
  api.answer("/api/polars", {});
  await Promise.all([a, b]);
  assert.deepEqual(loaded, ["B"], "only B's model is the form's baseline");
});

test("late answers: Polar reloads for another boat, and an older load is dropped", async () => {
  const api = lateApi();
  const ctx = { Opt: { activeBoat: "A" }, Pol: { data: { boat_id: "A", tws_buckets: [], cells: [] }, boat: "A" },
    ChartSails: { load: async () => [] }, apiGet: api.get, stale: () => false, paintPolar: () => {}, polUseKey: (r) => r, document: { getElementById: () => ({}) } };
  vm.createContext(ctx);
  vm.runInContext(fnOf(app, "renderPolar") + "\nthis.f = renderPolar;", ctx);
  ctx.Opt.activeBoat = "B";                               // switched: A's cached polar must go
  const first = ctx.f(); await flush();
  const second = ctx.f(); await flush();
  const obs = (id) => ({ boat_id: id, tws_buckets: [], cells: [] });
  api.answer("/api/polar/observed", obs("B-new"), true); await flush();   // the second load's answer first
  api.answer("/api/polars", {}); await flush();
  for (const u of ["/api/learning/proposals", "/api/learning/bin-sources", "/api/learning/rescore/latest"]) { api.answer(u, {}); await flush(); }
  await second;
  api.answer("/api/polar/observed", obs("B-old"));          // the first load's, late
  await first;
  assert.equal(ctx.Pol.data.boat_id, "B-new", "the last load's polar");
  assert.equal(ctx.Pol.boat, "B");
});

test("Find route keeps one boat line; the boat's fields are on Profile & limits", () => {
  const gp = app.slice(app.indexOf("async function renderGameplan()"), app.indexOf("updateEnsembleControl();", app.indexOf("async function renderGameplan()")));
  assert.ok(gp.includes("${optBoatSummary()}") && !gp.includes("optBoatControls()"), "summary, not the controls");
  assert.ok(gp.includes("${optChartControls()}"), "the charts choice stays with the route");
  const bp = read("boatpage.js");
  assert.match(bp, /optBoatControls\(\)/);
  assert.match(bp, /<a href="#boat">Change in Boat<\/a>/);
  assert.match(app, /if \(sec === "boat"\) return renderBoatProfile\(\);/);
  assert.ok(html.indexOf('src="/boatpage.js"') > html.indexOf('src="/app.js"'));
  for (const f of ["peelcost.js", "mastheight.js", "routelimits.js"]) assert.ok(!read(f).includes("renderGameplan"), f + " repaints the boat's page");
});

test("one sail chart: the Sail settings card has no sail-choice bands, jib or Code 0 editors", () => {
  const card = app.slice(app.indexOf("function boatModelCard("), app.indexOf("function bmFormFrom("));
  for (const gone of ["xo-zone", "jibT1", "c0Tws", "renderJibCrossovers", "/api/boats/jib-crossovers"]) assert.ok(!card.includes(gone), gone);
  assert.ok(!app.includes("/api/boats/jib-crossovers"), "the jib editor's save is gone too");
  assert.match(card, /href="#sailchart"/);
  assert.match(card, /r1Tws/);
  assert.ok(!app.includes("function toggleBoatModel"), "no Gameplan boat model panel");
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
  assert.match(read("shell.js"), /async function pickRace\(id\) \{[\s\S]*?if \(!id \|\| id === Lab\.sel\) return;\s*\n\s*syncTabLists\(id\);/);
});

// ---- #577: a race with no placed marks still gets a chart, so waypoints can be added ----------
test("a bare chart for a race with no marks, around what the race already has", () => {
  const S = shell();
  const shellSrc = read("shell.js");
  assert.match(shellSrc, /const bare = !ok && !!d;/, "no study needed for a bare chart");
  assert.match(shellSrc, /const around = ok \? null : barePoints\(d\);/);
  assert.match(shellSrc, /drawCourseMap\("baseMap", ok \? c : \{\}, st, false, bare, around\)/);
  // the cache key holds the bare points: a new waypoint or another course's marks re-frame it
  assert.match(shellSrc, /const key = id \+ "\|" \+ \(ok \? JSON\.stringify\(c\) : "bare" \+ JSON\.stringify\(around\)\)/);
  assert.match(app, /function drawCourseMap\(id, course, stations, fitStations, quiet, around\)/);
  assert.match(app, /else if \(around && around\.length\) map\.fitBounds\(around/);
  const plain = (x) => JSON.parse(JSON.stringify(x));
  // nothing anywhere: no points (the chart shows the whole world)
  assert.deepEqual(plain(S.barePoints({ courses: [{ id: "a", marks: [{ name: "M1" }] }] })), []);
  assert.deepEqual(plain(S.barePoints(null)), []);
  // another course's marks, a gate's far end and finish points, and the race's waypoints
  const d = { courses: [{ id: "a", marks: [{ name: "M1" }] },
    { id: "b", start: { lat: 44, lon: -82 }, marks: [{ type: "gate", lat: 44.1, lon: -82.1, lat2: 44.2, lon2: -82.2 }],
      finish: { points: [{ lat: 44.3, lon: -82.3 }, { lat: null, lon: 1 }] } }],
    waypoints: [{ name: "W1", lat: 45, lon: -83 }],
    stations: { picked: [{ id: "S1", lat: 46, lon: -84 }] } };
  assert.deepEqual(plain(S.barePoints(d)), [[44, -82], [44.1, -82.1], [44.2, -82.2], [44.3, -82.3], [45, -83]]);
  // only weather stations picked: look there
  assert.deepEqual(plain(S.barePoints({ courses: [{ id: "a" }], stations: { picked: [{ id: "S1", lat: 46, lon: -84 }] } })),
    [[46, -84]]);
});

test("a bare chart keeps the user's view while its points are in sight (#602 review)", () => {
  const S = shell();
  const v = { s: 43, w: -84, n: 45, e: -81 };
  assert.equal(S.inView(v, [[44, -82], [44.5, -83]]), true, "a new waypoint inside the view: keep it");
  assert.equal(S.inView(v, [[44, -82], [46, -82]]), false, "one outside: re-frame");
  assert.equal(S.inView(v, []), false, "nothing to look at: the default framing");
  assert.equal(S.inView({ s: -40, w: 170, n: -30, e: 190 }, [[-35, -175]]), true, "across the date line");
  const src = read("shell.js");
  assert.match(src, /if \(bare && S\.bareRace === id && prev\)/, "only the same race's bare chart keeps its view");
  assert.match(src, /if \(keep && drawn\) drawn\.setView\(keep\.center, keep\.zoom, \{ animate: false \}\)/);
});

// Chart tools (U3 part B, #388): measure, drag marks with a confirm, the race's waypoints, and
// studies drawn on the chart. The plain logic runs as is; the page part runs on a fake Leaflet.
// Run: node --test tools/lab-web/chart_tools.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");

// ---------- the plain logic ----------
function plain() {
  const ctx = {};
  vm.createContext(ctx);
  vm.runInContext(read("chartread.js") + "\n" + read("charttools.js") + "\nthis.CT = ChartTools;", ctx);
  return ctx.CT;
}
const near = (a, b, tol, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg || ""} ${a} vs ${b}`);
const plainObj = (o) => JSON.parse(JSON.stringify(o));

test("measure: nm and true bearing; the short way across 180°", () => {
  const CT = plain();
  const north = CT.measure({ lat: 45, lon: -82 }, { lat: 45 + 1 / 60, lon: -82 });
  near(north.nm, 1, 0.01, "one minute of latitude");
  near(north.brg, 0, 0.01);
  assert.equal(north.text, "1.00 nm · 000°T");
  const east = CT.measure({ lat: 0, lon: 10 }, { lat: 0, lon: 11 });
  near(east.nm, 60, 0.2); near(east.brg, 90, 0.01);
  assert.equal(east.text, "60.0 nm · 090°T");
  const dl = CT.measure({ lat: 0, lon: 179.9 }, { lat: 0, lon: -179.9 });
  near(dl.nm, 12, 0.1, "across the dateline, not round the world"); near(dl.brg, 90, 0.01);
  const dl2 = CT.measure({ lat: 0, lon: 179.9 }, { lat: 0, lon: 180.1 });   // a map panned past 180
  near(dl2.nm, 12, 0.1); near(dl2.brg, 90, 0.01);
  assert.equal(CT.measure({ lat: 1, lon: 1 }, { lat: 1, lon: 1 }).text, "0.00 nm", "no bearing for one point");
  assert.equal(CT.measure({ lat: 1, lon: 1 }, { lat: null, lon: 1 }), null);
  assert.equal(CT.fmtNm(123.4), "123 nm");
  assert.equal(CT.nearLon(179, -179), 181, "the line is drawn the short way");
});

function course() {
  return {
    id: "c1",
    start: { lat: 45, lon: -82.5, coords_source: "si" },
    marks: [
      { seq: 1, name: "Alpha", type: "buoy", rounding: "port", lat: 45.2, lon: -82.4, coords_source: "si" },
      { seq: 2, name: "Gate", type: "gate", rounding: "gate", lat: 45.3, lon: -82.2, lat2: 45.31, lon2: -82.19, coords_source: "si" },
      { seq: 3, name: "Alpha", type: "buoy", rounding: "starboard", lat: 45.2, lon: -82.4, coords_source: "si" },
      { seq: 4, name: "Unplaced", type: "buoy", rounding: "port", lat: null, lon: null, coords_source: "needs_review" },
    ],
    finish: { type: "line", coords_source: "si", points: [{ name: "Finish", lat: 45.01, lon: -82.51 }, { name: "F2", lat: 45.02, lon: -82.5 }] },
  };
}

test("drag targets: a mark rounded twice is one place with both sides; gate ends, finish; unplaced left out", () => {
  const CT = plain();
  const t = CT.dragTargets(course());
  assert.deepEqual(plainObj(t.map((x) => x.label)), ["Start", "Alpha", "Gate", "Gate (end 2)", "Finish", "Finish (2)"]);
  const alpha = t.find((x) => x.label === "Alpha");
  assert.equal(alpha.refs.length, 2);
  assert.deepEqual(plainObj(alpha.sides), ["port", "starboard"]);
  assert.equal(CT.dragTargets(null).length, 0);
});

test("a move: every rounding moves, each keeps its side; undo puts back exactly; lon wraps at 180°", () => {
  const CT = plain();
  const c = course(), before = plainObj(c);
  const alpha = CT.dragTargets(c).find((x) => x.label === "Alpha");
  const undo = CT.applyMove(c, alpha, 45.25, -82.35);
  assert.equal(c.marks[0].lat, 45.25); assert.equal(c.marks[2].lat, 45.25);
  assert.equal(c.marks[0].lon, -82.35); assert.equal(c.marks[2].lon, -82.35);
  assert.deepEqual([c.marks[0].rounding, c.marks[2].rounding], ["port", "starboard"]);
  assert.equal(c.marks[0].coords_source, "approx", "placed by hand");
  assert.deepEqual(plainObj(c.marks[1]), before.marks[1], "other marks untouched");
  CT.undoMove(c, undo);
  assert.deepEqual(plainObj(c), before);

  const gate2 = CT.dragTargets(c).find((x) => x.label === "Gate (end 2)");
  CT.applyMove(c, gate2, 10, 190);
  assert.equal(c.marks[1].lon2, -170, "past the dateline: wrapped");
  assert.equal(c.marks[1].lat, 45.3, "end 1 stays");
  const fin = CT.dragTargets(c).find((x) => x.label === "Finish (2)");
  const u2 = CT.applyMove(c, fin, 45.5, -82);
  assert.equal(c.finish.points[1].lat, 45.5); assert.equal(c.finish.coords_source, "approx");
  CT.undoMove(c, u2);
  assert.equal(c.finish.coords_source, "si");
});

test("undo puts back a missing coords_source as missing; stillMoved sees a later edit", () => {
  const CT = plain();
  const c = course();
  delete c.start.coords_source;
  delete c.marks[0].coords_source;                      // Alpha's first rounding has none, its second has one
  const before = plainObj(c);
  const start = CT.dragTargets(c)[0];
  const u1 = CT.applyMove(c, start, 44.9, -82.6);
  assert.equal(c.start.coords_source, "approx");
  assert.ok(CT.stillMoved(c, u1));
  CT.undoMove(c, u1);
  assert.ok(!("coords_source" in c.start), "no field before, no field after");
  const alpha = CT.dragTargets(c).find((x) => x.label === "Alpha");
  const u2 = CT.applyMove(c, alpha, 45.25, -82.35);
  CT.undoMove(c, u2);
  assert.deepEqual(plainObj(c), before, "each rounding back exactly, field or no field");
  const u3 = CT.applyMove(c, alpha, 45.25, -82.35);
  c.marks[2].lat = 45.26;                               // typed in the form after the drag
  assert.equal(CT.stillMoved(c, u3), false, "one rounding edited since");
  assert.equal(CT.stillMoved(c, null), false);
});

test("snap: the nearest named point within 20 px; names in the readout", () => {
  const CT = plain();
  const pts = [{ name: "Start", lat: 45, lon: -82.5 }, { name: "M1", lat: 45.2, lon: -82.4 }, { name: "No pos", lat: null, lon: null }];
  const proj = (lat, lon) => ({ x: lon * 1000, y: -lat * 1000 });
  assert.equal(CT.snapPoint({ x: -82500 + 12, y: -45000 - 9 }, pts, proj).name, "Start", "15 px away: snaps");
  assert.equal(CT.snapPoint({ x: -82500 + 25, y: -45000 }, pts, proj), null, "25 px away: a free point");
  assert.equal(CT.snapPoint({ x: -82450, y: -45100 }, pts, proj, 200).name, "M1", "the nearer one wins");
  const t = CT.measureText({ name: "Start", lat: 45, lon: -82.5 }, { name: "M1", lat: 45 + 1 / 60, lon: -82.5 });
  assert.equal(t, "Start → M1: 1.00 nm · 000°T");
  assert.equal(CT.measureText({ lat: 45, lon: -82.5 }, { lat: 45 + 1 / 60, lon: -82.5 }), "1.00 nm · 000°T", "free points: no names");
});

test("the confirm text: distance, bearing, new position, both roundings, other edits", () => {
  const CT = plain();
  const c = course();
  const alpha = CT.dragTargets(c).find((x) => x.label === "Alpha");
  const t = CT.moveText(alpha, { lat: 45.2, lon: -82.4 }, { lat: 45.2 + 1 / 60, lon: -82.4 }, true);
  assert.equal(t.title, "Move Alpha?");
  assert.match(t.html, /Move <b>Alpha<\/b> 1\.00 nm · 000°T\./);
  assert.match(t.html, /New position 45°13\.0′N 082°24\.0′W\./);
  assert.match(t.html, /rounds it 2 times\. All move\. Each keeps its side \(port, then starboard\)/);
  assert.match(t.html, /other course changes save too/);
  const start = CT.dragTargets(c)[0];
  const t2 = CT.moveText(start, { lat: 45, lon: -82.5 }, { lat: 45, lon: -82.4 }, false);
  assert.doesNotMatch(t2.html, /rounds it|other course/);
  const evil = { label: "<img>", refs: [{}], sides: [] };
  assert.doesNotMatch(CT.moveText(evil, { lat: 1, lon: 1 }, { lat: 1, lon: 2 }).html, /<img>/, "names are escaped");
});

test("waypoint names: the next free WP n, cleaned and cut to 40", () => {
  const CT = plain();
  assert.equal(CT.wpNextName([]), "WP 1");
  assert.equal(CT.wpNextName([{ name: "WP 2" }]), "WP 3");
  assert.equal(CT.wpCleanName("  Shoal   check "), "Shoal check");
  assert.equal(CT.wpCleanName("x".repeat(60)).length, 40);
});

const STUDY = {
  key: "k", name: "Fort Lauderdale", lat: 26.1, lon: -80.05, radius_nm: 40,
  stations: [{ id: "KFLL", name: "Ft Lauderdale", lat: 26.08, lon: -80.16 }, { id: "LKWF1", name: "Lake Worth", lat: 26.61, lon: -80.03 },
    { id: "NOPOS", name: "no position" }],
  result: { verdict: "ICON was closest.", climate: [{ station: "KFLL", line: "Mostly E. 11 kn on average.",
    rose: [{ dir: "N", pct: 5 }, { dir: "NE", pct: 10 }, { dir: "E", pct: 40 }, { dir: "SE", pct: 20 }, { dir: "S", pct: 5 }, { dir: "SW", pct: 0 }, { dir: "W", pct: 0 }, { dir: "NW", pct: 2 }] }] },
};

test("venue study on the chart: the area, its stations, each station's usual wind", () => {
  const CT = plain();
  const L = CT.venueLayer(STUDY);
  assert.equal(L.id, "study-venue");
  assert.equal(L.title, "Venue: Fort Lauderdale");
  assert.equal(L.note, "ICON was closest.");
  const area = L.items.find((i) => i.t === "area");
  near(area.radius_m, 40 * 1852, 1);
  assert.deepEqual(plainObj(L.items.filter((i) => i.t === "dot").map((i) => i.label)), ["KFLL", "LKWF1"], "no position, no dot");
  const rose = L.items.filter((i) => i.t === "rose");
  assert.equal(rose.length, 1, "a rose only where there was measured wind");
  const e = rose[0].petals.find((p) => p.deg === 90);
  assert.equal(e.f, 1, "the biggest share is the longest petal");
  assert.match(L.items.find((i) => i.label === "KFLL").tip, /Mostly E/);
  assert.match(L.items.find((i) => i.label === "LKWF1").tip, /No measured wind/);
  const [[s, w], [n, ea]] = L.bounds;
  assert.ok(s < 26.1 - 0.6 && n > 26.61 + 0.6 && w < -80.16 && ea > -80.03, "the whole area is in view");
  assert.ok(L.legend.some((k) => /40 nm/.test(k.text)));
  assert.equal(CT.venueLayer({ name: "x" }), null, "no place, no layer");
});

test("tacks and gybes on the chart: a dot each, bigger = more lost, hollow = not counted", () => {
  const CT = plain();
  const d = { available: true, maneuvers: [
    { type: "tack", t: 1800000000, lat: 45, lon: -82, loss_s: 12, counted: true },
    { type: "gybe", t: 1800000600, lat: 45.1, lon: -82.1, loss_s: 3, counted: false },
    { type: "tack", t: 1800001200, lat: null, lon: null, loss_s: 5, counted: true },
    { type: "tack", t: 1800001800, lat: 45.2, lon: -82.2, loss_s: null, counted: false },
  ] };
  const L = CT.manLayer(d);
  assert.equal(L.items.length, 3, "a turn with no position is left out");
  const [a, b, c] = L.items;
  assert.ok(a.r > b.r, "more time lost = bigger");
  assert.equal(a.tone, "ok"); assert.equal(b.tone, "watch");
  assert.equal(a.hollow, false); assert.equal(b.hollow, true);
  assert.match(a.tip, /^Tack 08:00:00Z · lost 12 s$/);
  assert.match(c.tip, /Not measured/);
  assert.ok(!L.items.some((i) => i.tone === "act"), "red means act, not a turn");
  assert.equal(CT.manLayer({ maneuvers: [{ lat: null }] }), null);
});

// ---------- the page part, on a fake Leaflet ----------
function fakeL() {
  const made = [];
  const layer = (kind, ll, opts) => {
    const o = { kind, ll, opts: opts || {}, handlers: {}, tip: null, popup: null,
      on(t, fn) { this.handlers[t] = fn; return this; },
      bindTooltip(t) { this.tip = t; return this; }, bindPopup(p) { this.popup = p; return this; },
      getLatLng() { return { lat: this.ll[0], lng: this.ll[1] }; },
      setLatLng(v) { this.ll = Array.isArray(v) ? v : [v.lat, v.lng]; this.moved = (this.moved || 0) + 1; return this; },
      addTo(m) { m.addLayer(this); return this; } };
    made.push(o); return o;
  };
  return { made,
    marker: (ll, o) => layer("marker", ll, o), circleMarker: (ll, o) => layer("dot", ll, o),
    circle: (ll, o) => layer("circle", ll, o), polyline: (ll, o) => layer("line", ll, o),
    divIcon: (o) => o, DomEvent: { disableClickPropagation() {} },
    popup: (o) => { const pp = { kind: "popup", opts: o, setLatLng(ll) { pp.ll = ll; return pp; }, setContent(c) { pp.content = c; return pp; },
      openOn() { pp.open = true; return pp; } }; made.push(pp); return pp; },
    layerGroup: (items) => ({ kind: "group", items, addTo(m) { m.addLayer(this); return this; } }) };
}
function fakeMap(id) {
  const on = {}, layers = new Set();
  const box = { id, addEventListener() {}, getBoundingClientRect: () => ({ left: 0, top: 0 }) };
  return { _mapPane: {}, on(t, fn) { for (const k of t.split(" ")) on[k] = fn; return this; }, fire(t, e) { if (on[t]) on[t](e); },
    addLayer(l) { layers.add(l); }, removeLayer(l) { layers.delete(l); }, layers, getContainer: () => box,
    latLngToContainerPoint: ([lat, lon]) => ({ x: lon * 1000, y: -lat * 1000 }),   // 1 px = 0.001°
    getCenter: () => ({ lat: 45, lng: -82 }), getZoom: () => 9, setView() {}, fitBounds(b) { this.fitted = b; }, closePopup() {} };
}
// A fake Lab server holding the stored races; its waypoint route applies one edit, as the real one.
function fakeServer(waypoints) {
  const races = { r1: { race_id: "r1", name: "Race", courses: [course()] }, r2: { race_id: "r2", name: "Race 2", courses: [course()] } };
  if (waypoints) races.r1.waypoints = waypoints;
  let n = 0;
  return { races,
    edit(rid, b) {
      const d = races[rid], wps = (d.waypoints || []).slice();
      if (b.op === "add") { const w = { id: b.id && !wps.some((x) => x.id === b.id) ? b.id : "s" + (++n), name: b.name || "WP", lat: b.lat, lon: b.lon };
        if (Number.isInteger(b.at)) wps.splice(b.at, 0, w); else wps.push(w); d.waypoints = wps; return { saved: true, waypoint: w, waypoints: wps }; }
      const hit = wps.find((x) => x.id === b.id);
      if (!hit) return { detail: "That waypoint is gone.", waypoints: wps };
      if (b.op === "delete") d.waypoints = wps.filter((x) => x !== hit); else hit.name = b.name;
      return { saved: true, waypoint: hit, waypoints: d.waypoints };
    } };
}
function page(opts = {}) {
  const Lf = fakeL();
  const map = fakeMap("baseMap");
  const server = opts.server || fakeServer(opts.waypoints);
  const def = JSON.parse(JSON.stringify(server.races.r1));
  const calls = { saves: 0, paints: 0, posts: [], gets: [], toasts: [], modals: [], pending: [] };
  const els = {};
  const el = (id) => (els[id] = els[id] || { id, hidden: true, innerHTML: "", attrs: {}, classList: { toggle() {} },
    setAttribute(k, v) { this.attrs[k] = v; }, addEventListener() {}, getBoundingClientRect: () => ({ bottom: 500 }), scrollIntoView() {} });
  const answer = (status, body) => ({ ok: status < 400, status, json: async () => JSON.parse(JSON.stringify(body)) });
  // opts.read: "error" (a 500), "other" (200 but not a race), "slow" (held until calls.release())
  const reply = (u) => {
    const rid = decodeURIComponent(u.split("/").pop());
    if (opts.read === "error") return answer(500, { detail: "Internal Server Error" });
    if (opts.read === "other") return answer(200, { detail: "not found" });
    return answer(server.races[rid] ? 200 : 404, server.races[rid] || { detail: "not found" });
  };
  const ctx = {
    L: Lf, console, setTimeout: (fn) => fn(), clearTimeout() {}, requestAnimationFrame: (fn) => fn(), Promise, JSON, Math, Date, Set, Map, WeakMap,
    encodeURIComponent, getComputedStyle: () => ({ getPropertyValue: () => "#123456" }),
    document: { getElementById: (id) => el(id), documentElement: {}, addEventListener() {}, querySelector: () => null,
      body: { appendChild(n) { calls.modal = n; } },
      createElement: () => {
        const n = { listeners: {}, set innerHTML(h) { this._h = h; }, get innerHTML() { return this._h; },
          addEventListener(t, fn) { this.listeners[t] = fn; }, remove() { this.removed = true; },
          querySelector(s) { if (s === "form") return n.form; if (s === "#ctName") return n.input; return null; } };
        n.form = { addEventListener(t, fn) { n.submit = fn; } };
        n.input = { value: "", focus() {}, select() {} };
        return n;
      } },
    Lab: { sel: "r1", editDef: def, cleanDef: JSON.stringify(def) },
    activeSec: "course",
    Shell: { activeMap: () => map, forgetDefs() { calls.forgot = (calls.forgot || 0) + 1; }, syncChart() {} },
    raceDirty: () => false,
    askModal: async (title, html) => { calls.modals.push({ title, html }); return opts.pick || "save"; },
    paintCourse: () => { calls.paints++; },
    saveCourse: async () => { calls.saves++; calls.saved = plainObj(def.courses[0]); return opts.saveOk !== false; },
    undoToast: (text, fn) => calls.toasts.push({ text, fn }),
    syncDirty() {},
    apiGet: (u) => { calls.gets.push(u);
      if (opts.hold && opts.hold.get) return new Promise((ok) => calls.pending.push(() => ok(reply(u))));
      return Promise.resolve(reply(u)); },
    apiPost: (u, body) => { calls.posts.push([u, plainObj(body)]);
      const run = () => { const rid = u.split("/")[3];
        if (opts.postFail) return answer(422, { detail: "nope" });
        const r = server.edit(rid, plainObj(body)); return answer(r.saved ? 200 : 404, r); };
      if (opts.hold && opts.hold.post) return new Promise((ok) => calls.pending.push(() => ok(run())));
      return Promise.resolve(run()); },
  };
  calls.release = () => { const f = calls.pending.shift(); if (f) f(); };
  vm.createContext(ctx);
  // the real map hooks (menu items) load first, as on the page
  vm.runInContext(read("maphooks.js") + "\n" + read("chartread.js") + "\n" + read("charttools.js")
    + "\nthis.CT = ChartTools; this.MH = MapHooks;", ctx);
  return { CT: ctx.CT, MH: ctx.MH, ctx, map, def, calls, Lf, els, server, opts };
}
async function addVia(p, lat, lon, name) {
  p.MH.runMenuItem("add-waypoint", lat, lon, null);
  await tick();
  p.calls.modal.input.value = name;
  p.calls.modal.submit({ preventDefault() {} });
  for (let i = 0; i < 6; i++) await tick();
}
const handles = (Lf) => Lf.made.filter((o) => o.kind === "marker" && o.opts.draggable);
const tick = () => new Promise((r) => setImmediate(r));

test("move marks: only on Course & marks, a handle per place, 44 px", async () => {
  const p = page();
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  assert.equal(p.els.ctMove.hidden, false, "the Move marks button shows on Course & marks");
  p.CT.setMove(true);
  const hs = handles(p.Lf);
  assert.equal(hs.length, 6);
  assert.deepEqual(plainObj(hs[0].opts.icon.iconSize), [44, 44]);
  p.ctx.activeSec = "gameplan";
  p.CT.sync();
  assert.equal(p.els.ctMove.hidden, true, "not on another tab");
});

test("drag + Cancel: the pin goes back, nothing changes or saves", async () => {
  const p = page({ pick: "cancel" });
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.CT.setMove(true);
  const before = plainObj(p.def);
  const h = handles(p.Lf).find((m) => m.opts.title === "Move Alpha");
  h.setLatLng([45.3, -82.3]);
  h.handlers.dragend();
  await tick();
  assert.equal(p.calls.modals.length, 1, "asked first");
  assert.equal(p.calls.modals[0].title, "Move Alpha?");
  assert.deepEqual(plainObj(h.ll), [45.2, -82.4], "back where it was");
  assert.deepEqual(plainObj(p.def), before);
  assert.equal(p.calls.saves, 0);
});

test("drag + Save: both roundings move through the course save; Undo moves them back and saves", async () => {
  const p = page();
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.CT.setMove(true);
  const h = handles(p.Lf).find((m) => m.opts.title === "Move Alpha");
  h.setLatLng([45.3, -82.3]);
  h.handlers.dragend();
  await tick(); await tick();
  assert.equal(p.calls.saves, 1, "saved with saveCourse");
  assert.equal(p.calls.saved.marks[0].lat, 45.3);
  assert.equal(p.calls.saved.marks[2].lat, 45.3);
  assert.deepEqual([p.calls.saved.marks[0].rounding, p.calls.saved.marks[2].rounding], ["port", "starboard"]);
  assert.equal(p.calls.toasts.length, 1);
  assert.equal(p.calls.toasts[0].text, "Moved Alpha.");
  await p.calls.toasts[0].fn();
  assert.equal(p.calls.saves, 2, "Undo saves again");
  assert.equal(p.def.courses[0].marks[0].lat, 45.2);
  assert.equal(p.def.courses[0].marks[0].coords_source, "si");
});

test("drag + Save, then the mark is typed in the form: Undo refuses and keeps the newer position", async () => {
  const p = page();
  p.els.courseMsg = { textContent: "" };
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.CT.setMove(true);
  const h = handles(p.Lf).find((m) => m.opts.title === "Move Alpha");
  h.setLatLng([45.3, -82.3]);
  h.handlers.dragend();
  await tick(); await tick();
  assert.equal(p.calls.saves, 1);
  p.def.courses[0].marks[0].lat = 45.31;               // the user edits it in the form
  await p.calls.toasts[0].fn();
  assert.equal(p.calls.saves, 1, "no save");
  assert.equal(p.def.courses[0].marks[0].lat, 45.31, "the newer edit stays");
  assert.equal(p.def.courses[0].marks[2].lat, 45.3);
  assert.match(p.els.courseMsg.textContent, /Alpha changed since\. Not undone\./);
});

test("drag + Save that fails after the mark was typed meanwhile: the newer edit stays", async () => {
  const p = page({ saveOk: false });
  p.els.courseMsg = { textContent: "" };
  let typed = false;
  p.ctx.saveCourse = async () => { p.def.courses[0].marks[0].lat = 45.31; typed = true; return false; };   // typed while it saved
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.CT.setMove(true);
  const h = handles(p.Lf).find((m) => m.opts.title === "Move Alpha");
  h.setLatLng([45.3, -82.3]);
  h.handlers.dragend();
  await tick(); await tick();
  assert.ok(typed);
  assert.equal(p.def.courses[0].marks[0].lat, 45.31, "the newer edit stays");
  assert.match(p.els.courseMsg.textContent, /Not saved\. Alpha changed since; check it\./);
});

test("drag + Save that fails: the mark goes back, the page says so", async () => {
  const p = page({ saveOk: false });
  p.els.courseMsg = { textContent: "" };
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.CT.setMove(true);
  const h = handles(p.Lf).find((m) => m.opts.title === "Move Start");
  h.setLatLng([44, -82]);
  h.handlers.dragend();
  await tick(); await tick();
  assert.equal(p.def.courses[0].start.lat, 45);
  assert.match(p.els.courseMsg.textContent, /Not saved/);
  assert.equal(p.calls.toasts.length, 0);
});

test("measure: two taps on the chart show nm and °T; a third starts again", () => {
  const p = page();
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.CT.setMeasure(true);
  assert.equal(p.els.ctMeasure.attrs["aria-pressed"], "true");
  p.map.fire("click", { latlng: { lat: 45, lng: -82 } });
  assert.match(p.els.ctRead.innerHTML, /second point/);
  p.map.fire("click", { latlng: { lat: 45 + 1 / 60, lng: -82 } });
  assert.match(p.els.ctRead.innerHTML, /<b>1\.00 nm · 000°T<\/b>/);
  assert.match(p.els.ctRead.innerHTML, /Bearing is true/);
  const line = p.Lf.made.filter((o) => o.kind === "line").pop();
  assert.ok(line, "a line on the chart");
  p.map.fire("click", { latlng: { lat: 46, lng: -82 } });
  assert.match(p.els.ctRead.innerHTML, /second point/, "a third tap is a new first point");
  p.CT.setMeasure(false);
  assert.equal(p.els.ctRead.hidden, true);
});

test("measure snaps to marks: a tap near Start then near Alpha reads Start → Alpha", () => {
  const p = page();
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.CT.setMeasure(true);
  p.map.fire("click", { latlng: { lat: 44.995, lng: -82.495 } });      // ~7 px from Start (21 from Finish)
  assert.match(p.els.ctRead.innerHTML, /From Start\. Tap the second point/);
  p.map.fire("click", { latlng: { lat: 45.195, lng: -82.41 } });       // ~11 px from Alpha
  assert.match(p.els.ctRead.innerHTML, /<b>Start → Alpha: [0-9.]+ nm · \d{3}°T<\/b>/);
  const m = p.CT.measure({ lat: 45, lon: -82.5 }, { lat: 45.2, lon: -82.4 });
  assert.ok(p.els.ctRead.innerHTML.includes(m.text), "measured mark to mark, not tap to tap");
  p.map.fire("click", { latlng: { lat: 44, lng: -81 } });              // far from everything
  p.map.fire("click", { latlng: { lat: 44.1, lng: -81 } });
  assert.doesNotMatch(p.els.ctRead.innerHTML, /→/, "free points: no names");
});

test("a tap on a mark: a box with Measure from here", () => {
  const p = page();
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.map.fire("click", { latlng: { lat: 45.305, lng: -82.205 } });      // near the Gate
  const pop = p.Lf.made.filter((o) => o.kind === "popup").pop();
  assert.ok(pop && pop.open, "a box opens");
  assert.match(pop.content, /<b>Gate<\/b>/);
  assert.match(pop.content, /ChartTools\.measureFromTapped\(\)">Measure from here</);
  p.CT.measureFromTapped();
  assert.equal(p.els.ctMeasure.attrs["aria-pressed"], "true");
  assert.match(p.els.ctRead.innerHTML, /From Gate\./);
  const n = p.Lf.made.filter((o) => o.kind === "popup").length;
  p.CT.setMeasure(false);
  p.map.fire("click", { latlng: { lat: 40, lng: -80 } });              // open water: no box
  assert.equal(p.Lf.made.filter((o) => o.kind === "popup").length, n);
});

test("the map menu: Measure from here and Add waypoint here", () => {
  const p = page();
  const ids = p.MH.menuItems(null).map((m) => m.id);
  assert.ok(ids.includes("measure-from") && ids.includes("add-waypoint"));
  p.ctx.Lab.sel = null;
  assert.ok(!p.MH.menuItems(null).some((m) => m.id === "add-waypoint"), "no race, no waypoint");
});

test("waypoints: add (named), delete with Undo; each is one edit on the race's own route", async () => {
  const p = page();
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  await tick(); await tick();
  p.MH.runMenuItem("add-waypoint", 45.05, -82.05, null);
  await tick();
  assert.match(p.calls.modal.innerHTML, /New waypoint/);
  assert.match(p.calls.modal.innerHTML, /value="WP 1"/);
  p.calls.modal.input.value = "Shoal";
  p.calls.modal.submit({ preventDefault() {} });
  for (let i = 0; i < 6; i++) await tick();
  assert.equal(p.calls.posts.length, 1);
  const [url, body] = p.calls.posts[0];
  assert.equal(url, "/api/races/r1/waypoints");
  assert.deepEqual(body, { op: "add", name: "Shoal", lat: 45.05, lon: -82.05 });
  assert.deepEqual(plainObj(p.def.waypoints).map((w) => w.name), ["Shoal"], "the editor holds them");
  assert.equal(JSON.stringify(p.def), p.ctx.Lab.cleanDef, "and they don't look unsaved");
  assert.ok(p.Lf.made.some((o) => o.kind === "marker" && o.opts.alt === "Waypoint Shoal"), "drawn on the chart");
  const wid = p.server.races.r1.waypoints[0].id;
  await p.CT.deleteWp(wid);
  assert.deepEqual(p.calls.posts[1][1], { op: "delete", id: wid });
  assert.equal(p.server.races.r1.waypoints.length, 0);
  const t = p.calls.toasts.pop();
  assert.equal(t.text, "Deleted Shoal.");
  t.fn();
  for (let i = 0; i < 6; i++) await tick();
  assert.deepEqual(p.calls.posts[2][1], { op: "add", id: wid, at: 0, name: "Shoal", lat: 45.05, lon: -82.05 }, "Undo puts it back as it was");
  assert.equal(p.server.races.r1.waypoints[0].id, wid);
});

test("waypoints: two people add at once, from old copies of the list: both points stay", async () => {
  const server = fakeServer([{ id: "wp1", name: "A", lat: 1, lon: 1 }]);
  const ann = page({ server }), bob = page({ server });
  for (const p of [ann, bob]) { p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 }); await tick(); await tick(); }
  await addVia(ann, 2, 2, "From Ann");
  await addVia(bob, 3, 3, "From Bob");                 // Bob's list is from before Ann's add
  assert.deepEqual(server.races.r1.waypoints.map((w) => w.name), ["A", "From Ann", "From Bob"]);
  assert.deepEqual(bob.CT._T.wp.list.map((w) => w.name), ["A", "From Ann", "From Bob"], "Bob now sees Ann's too");
});

test("waypoints: a failed or wrong read of the race blocks every write", async () => {
  for (const read of ["error", "other"]) {
    const p = page({ read, waypoints: [{ id: "wp1", name: "A", lat: 1, lon: 1 }] });
    p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
    await tick(); await tick();
    await addVia(p, 2, 2, "B");
    assert.equal(p.calls.posts.length, 0, read + ": nothing sent");
    assert.match(p.els.ctRead.innerHTML, /Couldn't read this race's waypoints/, read);
    assert.ok(p.calls.gets.length >= 2, read + ": the read was tried again first");
  }
});

test("waypoints: a write while the race is still loading waits for the read", async () => {
  const p = page({ waypoints: [{ id: "wp1", name: "A", lat: 1, lon: 1 }], hold: { get: true } });
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.MH.runMenuItem("add-waypoint", 2, 2, null);
  await tick();
  p.calls.modal.input.value = "B";
  p.calls.modal.submit({ preventDefault() {} });
  await tick();
  assert.equal(p.calls.posts.length, 0, "not sent before the race is read");
  p.calls.release();
  for (let i = 0; i < 6; i++) await tick();
  assert.equal(p.calls.posts.length, 1);
  assert.deepEqual(p.server.races.r1.waypoints.map((w) => w.name), ["A", "B"]);
});

test("waypoints: a save for race A landing after a switch to B leaves B's read alone", async () => {
  const server = fakeServer([{ id: "wp1", name: "A1", lat: 1, lon: 1 }]);
  server.races.r2.waypoints = [{ id: "wp1", name: "B1", lat: 2, lon: 2 }];
  const p = page({ server, hold: { post: true } });
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  await tick(); await tick();
  p.CT.deleteWp("wp1");                                 // A's delete, held at the server
  for (let i = 0; i < 4; i++) await tick();
  p.ctx.Lab.sel = "r2"; p.CT.raceChanged("r2");
  p.opts.hold.get = true;
  p.CT.sync();                                          // B's read starts, held
  assert.equal(p.calls.pending.length, 2, "A's save and B's read both in flight");
  p.calls.release();                                    // A's save lands first
  for (let i = 0; i < 4; i++) await tick();
  p.calls.release();                                    // ...then B's read
  for (let i = 0; i < 6; i++) await tick();
  assert.deepEqual(p.CT._T.wp.list.map((w) => w.name), ["B1"], "B's waypoints show");
  assert.equal(p.CT._T.wp.raceId, "r2");
  assert.equal(server.races.r1.waypoints.length, 0, "A's delete still saved");
});

test("waypoints: a refused write says why", async () => {
  const p = page({ waypoints: [{ id: "wp1", name: "A", lat: 1, lon: 1 }], postFail: true });
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  await tick(); await tick();
  await p.CT.deleteWp("wp1");
  assert.equal(p.server.races.r1.waypoints.length, 1);
  assert.match(p.els.ctRead.innerHTML, /Waypoint not saved\. nope/);
});

test("studies: Show on chart draws the layer, fits it, lists it with Hide; a race switch clears it", () => {
  const p = page();
  p.CT.baseDrawn(p.map, { raceId: "r1", ci: 0 });
  p.CT.showStudy(p.CT.venueLayer(STUDY));
  assert.ok(p.map.fitted, "the chart goes to the study");
  assert.ok(p.Lf.made.some((o) => o.kind === "circle"), "the area");
  assert.ok(p.Lf.made.some((o) => o.kind === "marker" && o.opts.icon && o.opts.icon.className === "ct-rose"), "a rose");
  assert.match(p.els.ctLayers.innerHTML, /Venue: Fort Lauderdale/);
  assert.match(p.els.ctLayers.innerHTML, /ChartTools\.hideStudy\('study-venue'\)/);
  assert.equal(p.els.ctLayers.hidden, false);
  assert.ok(!/#[0-9a-f]{3,6}/i.test(p.els.ctLayers.innerHTML), "the legend uses tokens, not colours");
  p.CT.hideStudy("study-venue");
  assert.equal(p.els.ctLayers.hidden, true);
  p.CT.showStudy(p.CT.venueLayer(STUDY));
  p.CT.raceChanged("r2");
  assert.equal(p.els.ctLayers.hidden, true, "another race: gone");
  assert.equal(p.CT.showStudy(null), false, "nothing with a position: says so");
  assert.match(p.els.ctRead.innerHTML, /Nothing in this result has a position/);
});

// ---------- the wiring, in the page source ----------
test("wiring: the shell, the page, the study buttons", () => {
  const shell = read("shell.js"), html = read("index.html"), app = read("app.js");
  assert.match(shell, /show === "optMap" && \(!routeShown\(\) \|\| S\.sec === "course"\)\) show = "baseMap"/, "Course & marks shows the course being edited");
  assert.match(shell, /ChartTools\.baseDrawn\(/);
  assert.match(shell, /ChartTools\.raceChanged\(id\)/);
  assert.match(shell, /ChartTools\.sync\(\)/);
  assert.match(shell, /const bare = !ok && !!d;/, "a race with no marks gets a bare chart, study or not (#577)");
  assert.ok(html.indexOf("/shell.js") < html.indexOf("/charttools.js") && html.indexOf("/mapview.js") < html.indexOf("/charttools.js"));
  for (const id of ["chartTools", "ctMeasure", "ctMove", "ctRead", "ctLayers"]) assert.match(html, new RegExp(`id="${id}"`));
  assert.match(app, /if \(Lab\.editDef\.waypoints\) b\.waypoints = Lab\.editDef\.waypoints; else delete b\.waypoints;/, "a save in flight doesn't undo a waypoint");
  assert.match(read("venuestudy.js"), /onclick="vsShowOnChart\(\)">Show on chart</);
  assert.match(read("maneuvers.js"), /onclick="manShowOnChart\(this\)">Show on chart</);
  const ct = read("charttools.js");
  assert.match(ct, /askModal\(txt\.title/, "a drag asks before it saves");
  assert.match(ct, /await saveCourse\(\)/, "and saves through the course's own save");
  assert.doesNotMatch(ct, /\b(Pi|Orin|copilot|Helm %)\b/, "plain words");
});

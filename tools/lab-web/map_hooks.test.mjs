// Map hooks (#372 batch 2 groundwork): layers, the map menu and the time slider, in
// vps/lab/web/maphooks.js and wired by mapview.js. The time-loss band (criticality.js) is the
// first layer on the hook. Run: node --test tools/lab-web/map_hooks.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");

function hooks() {
  const ctx = { console: { error() {} }, setTimeout, clearTimeout };
  vm.createContext(ctx);
  vm.runInContext(read("maphooks.js") + "\nthis.H = MapHooks;", ctx);
  return ctx.H;
}

// ---- the plain hooks ------------------------------------------------------------------------
test("a layer needs an id and draw or build; re-registering keeps the user's toggle", () => {
  const H = hooks();
  assert.throws(() => H.addLayer("x", { label: "X" }));
  assert.throws(() => H.addLayer("", { draw() {} }));
  H.addLayer("a", { label: "A", draw() {} });
  assert.equal(H.getLayer("a").on, true);
  assert.equal(H.getLayer("a").pane, "over");
  H.setOn("a", false);
  H.addLayer("a", { label: "A2", draw() {} });
  assert.equal(H.getLayer("a").on, false);
  assert.equal(H.addLayer("b", { draw() {}, on: false, pane: "under" }).on, false);
  assert.deepEqual([...H.layerList("under").map((h) => h.id)], ["b"]);
  H.removeLayer("b");
  assert.equal(H.getLayer("b"), null);
});

test("toggles and legends only for layers the result has data for", () => {
  const H = hooks();
  H.addLayer("runs", { label: (R) => `Runs (${R.n})`, when: (R) => R.n > 0, draw() {}, legend: () => "<i>runs</i>" });
  H.addLayer("quiet", { draw() {} });                               // no label: no checkbox
  H.addLayer("bad", { label: "Bad", when: () => { throw new Error("x"); }, draw() {} });
  assert.deepEqual([...H.toggles({ n: 2 }).map((h) => H.labelOf(h, { n: 2 }))], ["Runs (2)"]);
  assert.equal(H.toggles({ n: 0 }).length, 0);
  assert.equal(H.legends({ n: 2 }), "<i>runs</i>");
  assert.equal(H.legends({ n: 0 }), "");
  assert.equal(H.shown(H.getLayer("quiet"), {}), true);
  H.setOn("runs", false);
  assert.equal(H.shown(H.getLayer("runs"), { n: 2 }), false);
});

test("menu: empty by default, `when` filters, run gets lat/lon, a throwing item is contained", () => {
  const H = hooks();
  assert.equal(H.menuItems({}).length, 0);
  assert.throws(() => H.addMenuItem("x", { label: "X" }));
  const got = [];
  H.addMenuItem("met", { label: "Meteogram here", run: (lat, lon, R) => got.push([lat, lon, R.id]) });
  H.addMenuItem("rank", { label: "Rank", when: (R) => !!R.fleet, run() { throw new Error("boom"); } });
  assert.deepEqual([...H.menuItems({ id: 1 }).map((m) => m.id)], ["met"]);
  assert.deepEqual([...H.menuItems({ fleet: [] }).map((m) => m.label)], ["Meteogram here", "Rank"]);
  assert.equal(H.runMenuItem("met", 45.1, -82.5, { id: 7 }), true);
  assert.deepEqual(got, [[45.1, -82.5, 7]]);
  assert.equal(H.runMenuItem("rank", 0, 0, {}), true);             // error logged, no throw
  assert.equal(H.runMenuItem("nope", 0, 0, {}), false);
  H.removeMenuItem("met");
  assert.equal(H.menuItems({}).length, 0);
});

test("time: subscribers get t and source, unsubscribe works, one failing doesn't stop the rest", () => {
  const H = hooks();
  const a = [], b = [];
  H.onTime(() => { throw new Error("x"); });
  const off = H.onTime((t, s) => a.push([t, s]));
  H.onTime((t, s) => b.push([t, s]));
  assert.equal(H.time(), null);
  H.setTime(1000, "route");
  H.setTime(null, "route");                                         // ignored
  off();
  H.setTime(2000, "replay");
  assert.deepEqual(a, [[1000, "route"]]);
  assert.deepEqual(b, [[1000, "route"], [2000, "replay"]]);
  assert.deepEqual({ ...H.time() }, { t: 2000, source: "replay" });
});

test("press and hold fires after the delay, not on a move, a lift or two fingers", () => {
  const H = hooks();
  let pending = null;
  const timers = { setTimeout: (fn) => { pending = fn; return 1; }, clearTimeout: () => { pending = null; } };
  const fired = [];
  const lp = H.longPress((x, y) => fired.push([x, y]), timers);
  lp.start(10, 20, 1); lp.move(14, 22); pending && pending();     // small wobble: still a hold
  assert.deepEqual(fired, [[10, 20]]);
  lp.start(10, 20, 1); lp.move(40, 20); assert.equal(pending, null); // a pan
  lp.start(10, 20, 1); lp.end(); assert.equal(pending, null);        // a tap
  lp.start(10, 20, 2); assert.equal(pending, null);                  // a pinch
  assert.equal(fired.length, 1);
});

test("the menu stays inside the map", () => {
  const H = hooks();
  assert.deepEqual({ ...H.placeMenu(10, 10, 150, 80, 600, 400) }, { left: 10, top: 10 });
  assert.deepEqual({ ...H.placeMenu(590, 390, 150, 80, 600, 400) }, { left: 450, top: 320 });
});

// ---- wired into the map (fake Leaflet + DOM) -----------------------------------------------
function fakeEl(tag) {
  const el = {
    tagName: tag, className: "", style: {}, dataset: {}, children: [], listeners: {}, _html: "",
    offsetWidth: 150, offsetHeight: 60, parent: null,
    set innerHTML(h) { this._html = h; this._kids = null; this._q = null; }, get innerHTML() { return this._html; },
    setAttribute() {}, appendChild(c) { c.parent = this; this.children.push(c); },
    remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); this.removed = true; },
    contains(x) { return x === this || (this._kids || []).includes(x); },
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); },
    getBoundingClientRect() { return { left: 0, top: 0 }; },
    classList: { toggle() {}, contains() { return false; } },
    querySelector(sel) { return sel === ".cc-collapse" ? fakeEl("button") : null; },
    querySelectorAll(sel) {
      const attr = sel === "button" ? "data-id" : (sel.match(/\[(data-[a-z]+)\]$/) || [])[1];
      if (!attr) return [];
      this._q = this._q && this._q.html === this._html ? this._q : { html: this._html };
      if (this._q[sel]) return this._q[sel];
      this._kids = this._kids || [];
      const out = this._q[sel] = [];
      for (const m of this._html.matchAll(new RegExp(`${attr}="([^"]*)"`, "g"))) {
        const k = fakeEl(sel === "button" ? "button" : "input");
        k.dataset[attr.slice(5)] = m[1];
        k.checked = new RegExp(`${attr}="${m[1]}" checked`).test(this._html);
        this._kids.push(k); out.push(k);
      }
      return out;
    },
    fire(t, e) { for (const fn of this.listeners[t] || []) fn(e); },
  };
  return el;
}

// opts.files: more feature files to load after mapview.js; opts.canvas: extra canvas methods
// (to record drawing); opts.globals: more page globals (apiGet...)
function lab(opts = {}) {
  const box = fakeEl("div");
  const docListeners = {};
  const added = [];                                   // layers on the map, in z order
  const timers = [];
  let control = null;
  const map = {
    on() { return map; }, off() {}, addLayer(l) { added.push(l); if (l.onAdd) l.onAdd(map); return map; },
    removeLayer(l) { const i = added.indexOf(l); if (i >= 0) added.splice(i, 1); if (l.onRemove) l.onRemove(map); },
    getPanes: () => ({ overlayPane: fakeEl("div") }), getSize: () => ({ x: 600, y: 400 }),
    containerPointToLayerPoint: () => ({ x: 0, y: 0 }), getZoom: () => 8,
    latLngToContainerPoint: ([lat, lon]) => ({ x: lon, y: lat }),
    containerPointToLatLng: ([x, y]) => ({ lat: 45 - y / 100, lng: -83 + x / 100 }),
    setView() {}, fitBounds() {}, invalidateSize() {}, remove() {}, getContainer: () => box,
    addControl(c) { control = c.onAdd(map); },
  };
  const extend = (proto) => function (...a) { Object.assign(this, proto); if (this.initialize) this.initialize(...a);
    this.addTo = (m) => { m.addLayer(this); return this; }; };
  const L = {
    Layer: { extend }, Control: { extend },
    DomUtil: { create: (t, cls, parent) => { const e = fakeEl(t); e.className = cls; if (parent) parent.appendChild(e); return e; },
      remove() {}, setPosition() {} },
    DomEvent: { disableClickPropagation() {}, disableScrollPropagation() {} },
    map: () => map,
    tileLayer: () => ({ addTo() {} }),
    latLngBounds: () => ({ getCenter: () => [45, -83] }),
  };
  const canvasCtx = { clearRect() {}, beginPath() {}, fill() {}, rect() {}, fillRect() {}, ...(opts.canvas || {}) };
  const document = {
    getElementById: (id) => (id === "optMap" ? box : null),
    createElement: (t) => Object.assign(fakeEl(t), { getContext: () => canvasCtx }),
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener(t, fn) { docListeners[t] = (docListeners[t] || []).filter((f) => f !== fn); },
  };
  L.DomUtil.create = ((orig) => (t, cls, parent) => { const e = orig(t, cls, parent); if (t === "canvas") e.getContext = () => canvasCtx; return e; })(L.DomUtil.create);
  const ctx = { L, document, console: { error() {} }, setTimeout: (fn) => { timers.push(fn); return 1; }, clearTimeout() {},
    Date, Math, Object, String, Number, Array, Map, Set, isFinite, ...(opts.globals || {}) };
  vm.createContext(ctx);
  vm.runInContext([read("maphooks.js"), read("mapview.js"), read("criticality.js"),
    ...(opts.files || []).map(read)].join("\n") + "\nthis.MV = MapView; this.H = MapHooks;", ctx);
  return { ...ctx, box, added, docListeners, timers, control: () => control };
}

const CRIT = { criticality: { legs: [{ to: "M1", nx: 1, ny: 1, lat0: 45, lon0: -83, dlat: 0.1, dlon: 0.1, loss_min: [3] }] } };
const R = (extra) => ({ wind_grid: { times: [1000, 4600, 8200], frames: [[], [], []] }, ...extra });

test("the time-loss band is now a hook layer: same checkbox, legend and stack spot", () => {
  const t = lab();
  t.MV.render("optMap", R(CRIT));
  const html = t.control().innerHTML;
  assert.match(html, /data-hook="crit" checked> Time lost/);
  assert.match(html, /Time lost<\/span>/);                            // its legend
  // under the explore/wind/current layers: 3 canvases (scrim, waves, chart) then the band
  const canvases = t.added.filter((l) => l._draw);
  assert.equal(canvases.length, 7);
  assert.equal(canvases.indexOf(t.added.find((l) => l._draw && String(l._draw).includes("MapHooks.shown"))), 3);
  t.MV.render("optMap", R());                                         // no band in this result
  assert.doesNotMatch(t.control().innerHTML, /Time lost/);
});

test("a registered layer draws with R and the route time, follows the slider, toggles, clears", () => {
  const t = lab();
  const calls = [], cleared = [];
  t.MV.addLayer("prev", { label: "Earlier runs", followTime: true, legend: () => "<b>prev</b>",
    draw: (ctx, project, RR, info) => calls.push([RR.id, info.t, info.zoom]), clear: () => cleared.push(1) });
  t.MV.render("optMap", R({ id: "r1" }));
  assert.deepEqual(calls.at(-1), ["r1", 1000, 8]);
  assert.match(t.control().innerHTML, /data-hook="prev" checked> Earlier runs/);
  assert.match(t.control().innerHTML, /<b>prev<\/b>/);
  t.MV.setFrame(2);
  assert.deepEqual(calls.at(-1), ["r1", 8200, 8]);
  // the checkbox turns it off: redrawn, draws nothing
  const box = t.control().querySelectorAll('input[type="checkbox"][data-hook]').find((b) => b.dataset.hook === "prev");
  const n = calls.length;
  box.checked = false; box.fire("change");
  t.MV.setFrame(1);
  assert.equal(calls.length, n);
  t.MV.removeLayer("prev");
  assert.equal(cleared.length, 1);
});

test("a Leaflet-object layer: build is called and its layer removed on rebuild", () => {
  const t = lab();
  const built = [];
  t.MV.addLayer("pins", { build: (map, RR, info) => { const l = { onAdd() {}, onRemove() {}, addTo(m) { m.addLayer(this); return this; } }; built.push([l, info.t]); return l; }, followTime: true });
  t.MV.render("optMap", R());
  t.MV.setFrame(1);
  assert.equal(built.length, 2);
  assert.equal(built[1][1], 4600);
  assert.ok(!t.added.includes(built[0][0]));
  assert.ok(t.added.includes(built[1][0]));
});

test("onTime hears the slider (route) and the Debrief replay feeds the same hook", () => {
  const t = lab();
  const heard = [];
  t.MV.onTime((tt, src) => heard.push([tt, src]));
  t.MV.render("optMap", R());
  t.MV.setFrame(1);
  t.MV.focusLeg(0);                                                     // no legs: nothing
  assert.deepEqual(heard, [[1000, "route"], [4600, "route"]]);
  assert.deepEqual({ ...t.MV.time() }, { t: 4600, source: "route" });
  assert.match(read("replay.js"), /MapHooks\.setTime\(S\.t, "replay"\)/);
});

test("right-click: browser menu when nothing is registered, our menu when something is", () => {
  const t = lab();
  t.MV.render("optMap", R());
  let prevented = false;
  const ev = { clientX: 100, clientY: 200, target: t.box, preventDefault: () => { prevented = true; } };
  t.box.fire("contextmenu", ev);
  assert.equal(prevented, false);
  assert.equal(t.box.children.filter((c) => c.className === "mv-menu").length, 0);

  const ran = [];
  t.MV.addMenuItem("met", { label: "Meteogram here", run: (lat, lon) => ran.push([lat, lon]) });
  t.box.fire("contextmenu", ev);
  assert.equal(prevented, true);
  const menu = t.box.children.find((c) => c.className === "mv-menu");
  assert.match(menu.innerHTML, /Meteogram here/);
  menu.querySelectorAll("button")[0].fire("click");
  assert.deepEqual(ran, [[43, -82]]);                                   // fake projection: 45-200/100, -83+100/100
  assert.ok(menu.removed);
});

test("press and hold opens the menu on touch", () => {
  const t = lab();
  t.MV.addMenuItem("met", { label: "Meteogram here", run() {} });
  t.MV.render("optMap", R());
  t.box.fire("touchstart", { touches: [{ clientX: 50, clientY: 60 }], target: t.box });
  assert.equal(t.box.children.filter((c) => c.className === "mv-menu").length, 0);
  t.timers.at(-1)();                                                    // the hold delay passes
  assert.equal(t.box.children.filter((c) => c.className === "mv-menu").length, 1);
});

test("the page loads maphooks.js before mapview.js and criticality.js", () => {
  const html = read("index.html");
  const i = (f) => html.indexOf(`<script src="/${f}"></script>`);
  assert.ok(i("maphooks.js") >= 0 && i("maphooks.js") < i("mapview.js") && i("mapview.js") < i("criticality.js"));
});

test("Monitor auto refresh is on by default and restarts when the tab paints", () => {
  const app = read("app.js");
  assert.match(app, /const Mon = \{[^}]*auto: true/);
  // started before the fetch, so a newer request winning can't leave it off
  const body = app.slice(app.indexOf("async function renderMonitor"), app.indexOf("async function monFetch"));
  assert.ok(body.indexOf("monToggleAuto(Mon.auto)") > 0 && body.indexOf("monToggleAuto(Mon.auto)") < body.indexOf("await monFetch()"));
});

test("earlier route runs (#478): the tapped run draws faint through the real map hook", async () => {
  const ops = [];
  const rec = (name) => (...a) => ops.push([name, ...a]);
  const OLD = [[45.0, -83.0, 1], [45.2, -82.9, 2], [45.4, -83.0, 3]];
  const t = lab({
    files: ["routehistory.js"],
    canvas: { save: rec("save"), restore: rec("restore"), setLineDash: rec("dash"), moveTo: rec("m"),
      lineTo: rec("l"), stroke: rec("stroke") },
    globals: { encodeURIComponent, Intl, apiPost: async () => ({}),
      apiGet: async (u) => ({ json: async () => (u.includes("/compare") ? { text: "Same line." }
        : /route-runs\/old$/.test(u) ? { path: OLD } : { runs: [{ run_id: "new" }, { run_id: "old" }] }) }) },
  });
  assert.ok(t.H.getLayer("earlier-run"), "registered at file load");
  const RR = R({ available: true, race_id: "race", course_id: "c1", run_id: "new" });
  t.MV.render("optMap", RR);
  assert.match(t.control().innerHTML, /data-hook="earlier-run" checked> Earlier run/);
  assert.equal(ops.filter((o) => o[0] === "stroke").length, 0);       // nothing tapped yet
  assert.equal(typeof t.rhPanel, "function");
  t.rhPanel(RR);
  await t.rhPick("old");
  for (let i = 0; i < 5; i++) await new Promise((res) => setImmediate(res));
  // the fake map projects [lat, lon] to {x: lon, y: lat}
  const line = ops.filter((o) => o[0] === "m" || o[0] === "l").map((o) => [o[1], o[2]]);
  assert.deepEqual(line.slice(-3), [[-83.0, 45.0], [-82.9, 45.2], [-83.0, 45.4]]);
  assert.ok(ops.some((o) => o[0] === "dash"));
  // unticked in Layers: redrawn without it
  const box = t.control().querySelectorAll('input[type="checkbox"][data-hook]').find((b) => b.dataset.hook === "earlier-run");
  const n = ops.length;
  box.checked = false; box.fire("change");
  assert.equal(ops.filter((o, i) => i >= n && o[0] === "stroke").length, 0);
});

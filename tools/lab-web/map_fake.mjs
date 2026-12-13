// A fake Leaflet + DOM that runs the real maphooks.js + mapview.js (copied from
// map_hooks.test.mjs), for feature files that hook the map. `extra` = more web files loaded
// after mapview.js in the same context; `globals` = more context names (e.g. Opt).
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");

export function fakeEl(tag) {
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

export function mapLab(extra = [], globals = {}, doc = {}) {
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
  const canvasCtx = { clearRect() {}, beginPath() {}, fill() {}, rect() {}, fillRect() {} };
  const document = {
    getElementById: (id) => (id === "optMap" ? box : null),
    createElement: (t) => Object.assign(fakeEl(t), { getContext: () => canvasCtx }),
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener(t, fn) { docListeners[t] = (docListeners[t] || []).filter((f) => f !== fn); },
    ...doc,
  };
  L.DomUtil.create = ((orig) => (t, cls, parent) => { const e = orig(t, cls, parent); if (t === "canvas") e.getContext = () => canvasCtx; return e; })(L.DomUtil.create);
  const ctx = { L, document, console: { error() {} }, setTimeout: (fn) => { timers.push(fn); return 1; }, clearTimeout() {},
    Date, Math, Object, String, Number, Array, Map, Set, isFinite, ...globals };
  vm.createContext(ctx);
  vm.runInContext(read("maphooks.js") + "\n" + read("mapview.js") + "\n" +
    extra.map(read).join("\n") + "\nthis.MV = MapView; this.H = MapHooks;", ctx);
  return { ...ctx, ctx, box, added, docListeners, timers, control: () => control };
}


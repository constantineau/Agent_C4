/* maphooks.js — extension points for the Gameplan route map (groundwork for #477-#480, #372).

   A feature file adds to the map without editing mapview.js again. Three hooks, all reached
   through MapView (mapview.js wires them to Leaflet); this file holds the plain state and logic,
   no Leaflet, no DOM, so node tests can load it (tools/lab-web/map_hooks.test.mjs).

   1. Layers  — MapView.addLayer(id, spec)
        spec.draw(ctx, project, R, info)   canvas drawing; project(lat, lon) -> {x, y};
                                           info = {zoom, size, t}. Redrawn on pan/zoom.
        spec.build(map, R, info) -> L.Layer|null   Leaflet objects (markers, tooltips). The map
                                           removes what it returns when the layer is cleared.
        spec.clear()                       optional: called after the layer is taken off the map.
        spec.label                         string or fn(R): a checkbox in "Layers". No label = no
                                           checkbox, always on.
        spec.on                            starting state of the checkbox (default true).
        spec.when(R) -> bool               only for results that have the data (default always).
        spec.legend(R) -> html             appended to the legend while the layer can show.
        spec.pane                          "under" = below the route exploration, wind and current
                                           (where the time-loss band sits); "over" (default) = on top.
        spec.followTime                    redraw when the route time slider moves (info.t).
        spec.replacesRoute                 while shown, the plain route line goes invisible (its
                                           hover tip stays): the layer draws the route (#480).
      Register before the map renders (at file load) so the checkbox and pane order apply.

   2. Map menu — MapView.addMenuItem(id, {label, run(lat, lon, R), when(R)?})
        Right-click, or press and hold on touch. No items = no menu (the browser's stays).

   3. Time    — MapView.onTime(fn) -> unsubscribe;  fn(t, source)
        t = epoch seconds; source "route" (Gameplan time slider) or "replay" (Debrief replay cursor).
        MapView.time() -> {t, source} | null, the last one sent. */
"use strict";

const MapHooks = (function () {
  const layers = new Map();       // id -> spec (+ .on state)
  const menu = new Map();         // id -> {label, run, when}
  const subs = new Set();         // time subscribers
  let now = null;                 // {t, source}

  function report(where, e) {
    if (typeof console !== "undefined") console.error("map hook " + where + ":", e);
  }

  // ---- layers ----
  function addLayer(id, spec) {
    if (!id || !spec || (typeof spec.draw !== "function" && typeof spec.build !== "function")) {
      throw new Error("addLayer needs an id and a draw or build function");
    }
    const prev = layers.get(id);
    const on = prev ? prev.on : spec.on !== false;          // re-register keeps the user's toggle
    layers.set(id, Object.assign({}, spec, { id, on, pane: spec.pane === "under" ? "under" : "over" }));
    return layers.get(id);
  }
  function removeLayer(id) { const h = layers.get(id); layers.delete(id); return h || null; }
  function getLayer(id) { return layers.get(id) || null; }
  function layerList(pane) {
    return [...layers.values()].filter((h) => !pane || h.pane === pane);
  }
  // does the result carry this layer's data? (a throwing `when` counts as no)
  function available(h, R) {
    if (!h || typeof h.when !== "function") return !!h;
    try { return !!h.when(R); } catch (e) { report(h.id + ".when", e); return false; }
  }
  function shown(h, R) { return !!h && h.on && available(h, R); }
  function setOn(id, on) { const h = layers.get(id); if (h) h.on = !!on; return h || null; }
  function labelOf(h, R) {
    if (!h || h.label == null) return null;
    try { return typeof h.label === "function" ? h.label(R) : String(h.label); }
    catch (e) { report(h.id + ".label", e); return null; }
  }
  // layers that get a checkbox for this result, in registration order
  function toggles(R) { return layerList().filter((h) => h.label != null && available(h, R)); }
  function legends(R) {
    let out = "";
    for (const h of layerList()) {
      if (typeof h.legend !== "function" || !available(h, R)) continue;
      try { out += h.legend(R) || ""; } catch (e) { report(h.id + ".legend", e); }
    }
    return out;
  }

  // ---- the map menu ----
  function addMenuItem(id, item) {
    if (!id || !item || !item.label || typeof item.run !== "function") {
      throw new Error("addMenuItem needs an id, a label and a run function");
    }
    menu.set(id, Object.assign({}, item, { id }));
  }
  function removeMenuItem(id) { return menu.delete(id); }
  // items to show for this result; an empty list = no menu at all
  function menuItems(R) {
    return [...menu.values()].filter((m) => {
      if (typeof m.when !== "function") return true;
      try { return !!m.when(R); } catch (e) { report(m.id + ".when", e); return false; }
    }).map((m) => ({ id: m.id, label: typeof m.label === "function" ? m.label(R) : String(m.label) }));
  }
  function runMenuItem(id, lat, lon, R) {
    const m = menu.get(id);
    if (!m) return false;
    try { m.run(lat, lon, R); } catch (e) { report(id + ".run", e); }
    return true;
  }

  // ---- time ----
  function onTime(fn) {
    if (typeof fn !== "function") throw new Error("onTime needs a function");
    subs.add(fn);
    return () => subs.delete(fn);
  }
  // one subscriber failing doesn't stop the others (or the slider)
  function setTime(t, source) {
    if (t == null || !isFinite(t)) return;
    now = { t: +t, source: source || "route" };
    for (const fn of [...subs]) { try { fn(now.t, now.source); } catch (e) { report("onTime", e); } }
  }
  function time() { return now ? { t: now.t, source: now.source } : null; }

  // ---- press and hold (touch has no right-click) ----
  // A small state machine; the caller feeds it touch points and gets fire(x, y) after `ms` if the
  // finger stayed within `tol` px. Two fingers, a move or a lift cancels it. Timers are injectable.
  function longPress(fire, opts) {
    const o = Object.assign({ ms: 550, tol: 10, setTimeout, clearTimeout }, opts || {});
    let timer = null, x0 = 0, y0 = 0;
    function cancel() { if (timer != null) { o.clearTimeout(timer); timer = null; } }
    return {
      start(x, y, fingers) {
        cancel();
        if (fingers && fingers > 1) return;
        x0 = x; y0 = y;
        timer = o.setTimeout(() => { timer = null; fire(x0, y0); }, o.ms);
      },
      move(x, y) { if (timer != null && Math.hypot(x - x0, y - y0) > o.tol) cancel(); },
      end: cancel,
      pending() { return timer != null; },
    };
  }

  // keep a menu of w x h inside a w0 x h0 box, opening at (x, y) when it fits
  function placeMenu(x, y, w, h, w0, h0) {
    return { left: Math.max(0, Math.min(x, w0 - w)), top: Math.max(0, Math.min(y, h0 - h)) };
  }

  function _reset() { layers.clear(); menu.clear(); subs.clear(); now = null; }

  return { addLayer, removeLayer, getLayer, layerList, available, shown, setOn, labelOf, toggles,
    legends, addMenuItem, removeMenuItem, menuItems, runMenuItem, onTime, setTime, time, longPress,
    placeMenu, _reset };
})();

if (typeof module !== "undefined" && module.exports) module.exports = MapHooks;

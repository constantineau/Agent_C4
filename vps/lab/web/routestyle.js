/* routestyle.js — how the route line looks (#480): dashed where the boat beats or runs, solid on
   reaches; coloured by wind speed (default), wind angle or sail.

   Pure: no Leaflet, no DOM. The Lab map loads it (routeline.js draws it through the map layer
   hook) and the iPad chart (#391) can load the same file later, the way the Lab takes plume.js.
   Node tests: tools/lab-web/route_style.test.mjs.

   Per-segment data: the route's `steps` rows (#477, one per path point, the step leaving it) when
   the result has them; else worked out from the path, the wind grid and the sail plan (the wind
   angle is then against the course over the ground, so it ignores current and leeway). Where the
   grid has no point within one cell (a coverage gap) the segment has no wind: grey, solid, and
   the legend says "no wind data".

   Colours: colour-blind safe (a lightness ramp for wind, Okabe-Ito hues for angle and sail) and
   never red; red means "act" only (design tokens, #514). The dash carries beat/run too, so colour
   is never the only channel. Night: amber steps by brightness, no red, no near-white (night act). */
"use strict";

const RouteStyle = (function () {
  const BEAT_MAX = 60;      // TWA under this: a beat (dashed)
  const RUN_MIN = 140;      // TWA over this: a run (dashed)
  const MODES = [["tws", "wind"], ["twa", "wind angle"], ["sail", "sail"]];
  const DASH = [9, 6];      // px on, px off

  // [upper bound (exclusive), label]; the last band has no bound
  const TWS_BANDS = [[6, "<6"], [12, "6–12"], [18, "12–18"], [24, "18–24"], [null, "24+"]];
  const TWA_BANDS = [[BEAT_MAX, "<60° beat"], [90, "60–90°"], [RUN_MIN, "90–140°"], [null, "140°+ run"]];

  const PAL = {
    day: {
      // viridis steps (light → dark = light → strong wind), skipping its pale yellow end
      tws: ["#6ece58", "#22a884", "#2a788e", "#3e4989", "#440154"],
      twa: ["#0072b2", "#009e73", "#e69f00", "#cc79a7"],
      sail: ["#0072b2", "#e69f00", "#009e73", "#cc79a7", "#56b4e9", "#8c6d1f", "#7a7a7a"],
      none: "#8794a1",
      halo: "rgba(255,255,255,0.85)",
    },
    night: {
      // one amber hue, brighter = more; no red, and nothing near-white (that's "act" at night)
      tws: ["#6b4a12", "#946818", "#c08a1e", "#e6aa3a", "#ffc870"],
      twa: ["#7a5416", "#a8741e", "#d8982c", "#ffc060"],
      sail: ["#7a5416", "#ffc060", "#a8741e", "#e6aa3a", "#946818", "#d8982c"],
      none: "#5a4a3a",
      halo: "rgba(0,0,0,0.8)",
    },
  };
  function pal(theme) { return theme === "night" ? PAL.night : PAL.day; }

  // ---- point of sail ----
  function pointOfSail(twa) {
    if (twa == null || !isFinite(twa)) return null;
    const a = Math.abs(wrap180(+twa));                    // any angle -> 0..180
    return a < BEAT_MAX ? "beat" : a > RUN_MIN ? "run" : "reach";
  }
  function dashed(twa) { const p = pointOfSail(twa); return p === "beat" || p === "run"; }

  // ---- colour bands ----
  function bandIndex(bands, v) {
    if (v == null || !isFinite(v)) return -1;
    for (let k = 0; k < bands.length; k++) if (bands[k][0] == null || v < bands[k][0]) return k;
    return bands.length - 1;
  }
  // the route's sails in the order it first flies them (any boat's names)
  function sailsOf(segs) {
    const out = [];
    for (const s of segs || []) if (s.sail && out.indexOf(s.sail) < 0) out.push(s.sail);
    return out;
  }
  function colorOf(seg, mode, theme, sails) {
    const p = pal(theme);
    if (mode === "sail") {
      const i = (sails || []).indexOf(seg.sail);
      return i < 0 ? p.none : p.sail[i % p.sail.length];
    }
    if (mode === "twa") {
      const pos = pointOfSail(seg.twa);                // the same split as the dashes
      if (!pos) return p.none;
      const a = Math.abs(wrap180(+seg.twa));
      return p.twa[pos === "beat" ? 0 : pos === "run" ? 3 : a < 90 ? 1 : 2];
    }
    const k = bandIndex(TWS_BANDS, seg.tws);
    return k < 0 ? p.none : p.tws[k];
  }

  // ---- segments ----
  function wrap180(d) { return ((d + 180) % 360 + 360) % 360 - 180; }
  function bearing(a, b) {                      // flat earth over one router step: fine
    const k = Math.cos(a.lat * Math.PI / 180);
    const x = (b.lon - a.lon) * k, y = b.lat - a.lat;
    if (x === 0 && y === 0) return null;
    return (Math.atan2(x, y) * 180 / Math.PI + 360) % 360;
  }
  // the forecast at (lat, lon, t) from the map's wind grid: nearest frame, nearest point
  function windAt(grid, lat, lon, t) {
    const times = (grid && grid.times) || [], frames = (grid && grid.frames) || [];
    if (!times.length || !frames.length) return null;
    let fi = 0;
    for (let i = 1; i < times.length; i++) if (Math.abs(times[i] - t) < Math.abs(times[fi] - t)) fi = i;
    const frame = frames[fi] || [];
    const k = Math.cos(lat * Math.PI / 180);
    let best = null, bd = Infinity;
    for (const p of frame) {
      if (p == null || p.tws == null || p.twd == null) continue;
      const d = (p.lat - lat) * (p.lat - lat) + (p.lon - lon) * k * (p.lon - lon) * k;
      if (d < bd) { bd = d; best = p; }
    }
    if (!best) return null;
    // a point more than one grid cell away is someone else's wind: no data here (a coverage gap)
    const cell = cellOf(grid, frame);
    if (cell > 0 && (Math.abs(best.lat - lat) > cell || Math.abs(best.lon - lon) > cell)) return null;
    return { tws: best.tws, twd: best.twd };
  }
  // the grid's cell size, degrees: its step_deg, else the smallest spacing between frame points
  function cellOf(grid, frame) {
    if (grid && grid.step_deg > 0) return +grid.step_deg;
    let m = Infinity;
    const xs = [...new Set(frame.map((p) => p.lat))].sort((a, b) => a - b);
    const ys = [...new Set(frame.map((p) => p.lon))].sort((a, b) => a - b);
    for (const v of [xs, ys]) for (let i = 1; i < v.length; i++) if (v[i] - v[i - 1] > 1e-9) m = Math.min(m, v[i] - v[i - 1]);
    return isFinite(m) ? m : 0;
  }
  function sailAt(plan, t) {
    let sail = null;
    for (const s of plan || []) if (s && s.t != null && s.sail && s.t <= t + 1) sail = s.sail;
    return sail;
  }

  // [{a: {lat, lon}, b: {lat, lon}, t, tws, twa, sail}] — one per router step that moves
  function segments(R) {
    const out = [];
    if (!R) return out;
    const st = R.steps;
    if (st && st.length > 1) {
      for (let k = 0; k + 1 < st.length; k++) {
        const s = st[k], q = st[k + 1];
        if (s.lat === q.lat && s.lon === q.lon) continue;          // a mark repeated between legs
        out.push({ a: { lat: s.lat, lon: s.lon }, b: { lat: q.lat, lon: q.lon }, t: s.t,
          tws: s.tws == null ? null : s.tws, twa: s.twa == null ? null : s.twa, sail: s.sail || null });
      }
      return out;
    }
    const path = R.path || [];
    for (let k = 0; k + 1 < path.length; k++) {
      const p = path[k], q = path[k + 1];
      const cog = bearing(p, q);
      if (cog == null) continue;
      const w = windAt(R.wind_grid, p.lat, p.lon, p.t);
      out.push({ a: { lat: p.lat, lon: p.lon }, b: { lat: q.lat, lon: q.lon }, t: p.t,
        tws: w ? w.tws : null, twa: w ? Math.abs(wrap180(w.twd - cog)) : null,
        sail: sailAt(R.sail_plan, p.t) });
    }
    return out;
  }

  // consecutive segments that look the same, joined into one line each (so dashes run on):
  // [{pts: [{lat, lon}...], color, dashed}]
  function runs(segs, mode, theme) {
    const sails = sailsOf(segs), out = [];
    let cur = null;
    for (const s of segs || []) {
      const color = colorOf(s, mode, theme, sails), dash = dashed(s.twa);
      const last = cur && cur.pts[cur.pts.length - 1];
      if (cur && cur.color === color && cur.dashed === dash && last.lat === s.a.lat && last.lon === s.a.lon) {
        cur.pts.push(s.b);
      } else {
        cur = { pts: [s.a, s.b], color, dashed: dash };
        out.push(cur);
      }
    }
    return out;
  }

  // ---- legend ----
  function esc(t) {
    return String(t == null ? "" : t).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }
  function legendItems(mode, theme, segs) {
    const p = pal(theme);
    if (mode === "sail") {
      const sails = sailsOf(segs);
      return sails.map((s, i) => [p.sail[i % p.sail.length], s]);
    }
    const gap = (segs || []).some((s) => (mode === "twa" ? s.twa : s.tws) == null)
      ? [[p.none, "no wind data"]] : [];
    if (mode === "twa") return TWA_BANDS.map((b, i) => [p.twa[i], b[1]]).concat(gap);
    return TWS_BANDS.map((b, i) => [p.tws[i], b[1] + (i === 0 ? " kn" : "")]).concat(gap);
  }
  function legendBody(mode, theme, segs) {
    const items = legendItems(mode, theme, segs);
    const sw = items.length ? items.map(([c, l]) =>
      `<span class="mv-sw"><i style="background:${c}"></i>${esc(l)}</span>`).join(" ")
      : `<span class="mv-legnote">no sail plan</span>`;
    return sw + ` <span class="mv-legnote">dashed = beat or run</span>`;
  }
  function modeSelect(mode) {
    return `<select data-routecolor title="Colour the route by">` + MODES.map(([v, l]) =>
      `<option value="${v}"${v === mode ? " selected" : ""}>${l}</option>`).join("") + `</select>`;
  }
  function legendHtml(mode, theme, segs) {
    return `<span class="cc-sep"></span><span class="cc-lbl">Route by</span>${modeSelect(mode)}` +
      `<span class="rs-legbody">${legendBody(mode, theme, segs)}</span>`;
  }
  function cleanMode(m) { return MODES.some(([v]) => v === m) ? m : "tws"; }

  return { BEAT_MAX, RUN_MIN, MODES, DASH, TWS_BANDS, TWA_BANDS, PAL, pal, pointOfSail, dashed,
    bandIndex, sailsOf, colorOf, windAt, segments, runs, legendItems, legendBody, legendHtml,
    cleanMode };
})();

if (typeof module !== "undefined" && module.exports) module.exports = RouteStyle;

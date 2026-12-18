/* mapview.js — Leaflet route map for the Gameplan optimizer ([C], GRIB-on-ENC overlay).

   Replaces the hand-drawn schematic canvas with a real slippy map = a LAYER STACK:
     1. OSM basemap (geographic context) + optional OpenSeaMap seamark overlay;
     2. ENC obstacle overlay — OUR OWN draft-aware extraction (shoals < safety depth, rocks /
        obstructions, real land), drawn on a canvas so thousands of polygons stay fast;
     3. GRIB wind overlay — arrows rotated by TWD, coloured by TWS, FADED BY CONFIDENCE
        (low model agreement = faint = the fuzzy-adherence signal);
     4. the optimized route + marks;
     5. the race's picked weather stations (small purple dots, labelled by id).
   Feature files add their own layers, map-menu items and time followers through the hooks in
   maphooks.js (MapView.addLayer / addMenuItem / onTime), not by editing this file.
   A forecast TIME SLIDER scrubs the embedded multi-time wind frames; a marker shows where the boat
   is on the route at the selected time (time-synced wind = what the boat will actually meet).

   The map auto-aligns lat/lon (GRIB) onto Web-Mercator (tiles) — the reason to drop the canvas. */
const MapView = (function () {
  let map = null;
  let chartLayer = null, windLayer = null, currentLayer = null, waveLayer = null, exploreLayer = null, routeGroup = null, seamarks = null;
  let scrimLayer = null, stationGroup = null;
  let hookLive = {};            // registered layers on the current map: id -> {canvas, obj}
  let ST = [];                  // the race's picked weather stations [{id, kind, lat, lon, name}]
  const SCRIM_OPACITY = 0.7;    // white mask over the basemap so wind/current arrows read clearly
  let boatMarker = null, legHighlight = null;
  let R = null;                 // current optimize result
  let frameIdx = 0;
  let playTimer = null;         // forecast animation (▶/⏸)
  let windMode = "arrows";      // wind overlay style: arrows | barbs | shaded (2.4)
  let followScrub = true;       // Tier 3.3: pan the map to the projected boat position while scrubbing
  const show = { wind: true, current: true, waves: false, shoals: true, rocks: true, land: false,
                 sea: false, iso: false, laylines: true, models: true, scrim: true, stations: true };

  // a stable colour per weather model for the per-model candidate-route fan (PR-4)
  const MODEL_COLORS = { gfs: "#1f77b4", hrrr: "#d62728", rrfs: "#2ca02c", gefs: "#9467bd",
    ecmwf: "#ff7f0e", "ecmwf-ens": "#8c564b", icon: "#e377c2", gem: "#bcbd22" };
  function modelColor(m) { return MODEL_COLORS[m] || "#7a7a7a"; }

  // ---- a generic canvas overlay: positions a full-map canvas + calls draw(ctx) on move/zoom ----
  const CanvasOverlay = L.Layer.extend({
    initialize: function (drawFn) { this._draw = drawFn; },
    onAdd: function (m) {
      this._map = m;
      this._c = L.DomUtil.create("canvas", "mv-canvas");
      this._c.style.position = "absolute";
      this._c.style.pointerEvents = "none";
      m.getPanes().overlayPane.appendChild(this._c);
      m.on("moveend zoomend resize viewreset zoomanim", this._reset, this);
      this._reset();
    },
    onRemove: function (m) {
      m.off("moveend zoomend resize viewreset zoomanim", this._reset, this);
      L.DomUtil.remove(this._c);
    },
    redraw: function () { if (this._map) this._reset(); return this; },
    _reset: function () {
      const m = this._map, size = m.getSize();
      const tl = m.containerPointToLayerPoint([0, 0]);
      L.DomUtil.setPosition(this._c, tl);
      this._c.width = size.x; this._c.height = size.y;
      const ctx = this._c.getContext("2d");
      ctx.clearRect(0, 0, size.x, size.y);
      this._draw(ctx, function (lat, lon) { return m.latLngToContainerPoint([lat, lon]); }, m.getZoom(), size);
    },
  });

  // a white scrim over the basemap tiles (sits UNDER all data overlays) — mutes the busy nautical
  // chart so the wind/current arrows + route read clearly. Toggle: "Dim chart".
  function drawScrim(ctx, project, zoom, size) {
    if (!show.scrim) return;
    ctx.fillStyle = "rgba(255,255,255," + SCRIM_OPACITY + ")";
    ctx.fillRect(0, 0, size.x, size.y);
  }

  function twsColor(tws) {
    return tws < 6 ? "#4aa3ff" : tws < 12 ? "#43c463" : tws < 18 ? "#f5c542"
      : tws < 24 ? "#ef8a3a" : "#e0524a";
  }

  // sea-state colour ramp by significant wave height (m): calm teal → building → rough red.
  function hsColor(hs) {
    return hs < 0.5 ? "#2a9d8f" : hs < 1 ? "#7bc47f" : hs < 1.5 ? "#e9c46a"
      : hs < 2.5 ? "#e8924a" : "#d1495b";
  }

  function drawArrow(ctx, x, y, tws, twd, conf) {
    // wind FROM twd → blows toward twd+180. screen bearing: dx=sin, dy=-cos.
    const th = (twd + 180) * Math.PI / 180;
    const dx = Math.sin(th), dy = -Math.cos(th);
    const len = 9 + Math.min(20, tws * 0.9);
    const hx = x + dx * len, hy = y + dy * len;
    ctx.globalAlpha = 0.30 + 0.70 * (conf == null ? 0.6 : conf);
    ctx.strokeStyle = twsColor(tws); ctx.fillStyle = ctx.strokeStyle;
    ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(hx, hy); ctx.stroke();
    // arrowhead
    const a = 0.5, hs = 5;
    ctx.beginPath();
    ctx.moveTo(hx, hy);
    ctx.lineTo(hx - hs * (dx * Math.cos(a) - dy * Math.sin(a)), hy - hs * (dy * Math.cos(a) + dx * Math.sin(a)));
    ctx.lineTo(hx - hs * (dx * Math.cos(-a) - dy * Math.sin(-a)), hy - hs * (dy * Math.cos(-a) + dx * Math.sin(-a)));
    ctx.closePath(); ctx.fill();
    ctx.globalAlpha = 1;
  }

  // standard meteorological wind barb (the offshore convention): a shaft pointing toward the wind's
  // SOURCE, with half-barbs (5 kn), full barbs (10 kn) and pennants (50 kn) at the upwind end. Calm = ○.
  function drawBarb(ctx, x, y, tws, twd, conf) {
    ctx.globalAlpha = 0.30 + 0.70 * (conf == null ? 0.6 : conf);
    ctx.strokeStyle = twsColor(tws); ctx.fillStyle = ctx.strokeStyle; ctx.lineWidth = 1.6;
    if (tws < 2.5) { ctx.beginPath(); ctx.arc(x, y, 3, 0, 2 * Math.PI); ctx.stroke(); ctx.globalAlpha = 1; return; }
    const th = twd * Math.PI / 180;            // shaft points toward where the wind comes FROM
    const ux = Math.sin(th), uy = -Math.cos(th);
    const px = -uy, py = ux;                    // perpendicular (barbs to one side)
    const L = 24, step = 4.5, full = 9, half = 5;
    ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + ux * L, y + uy * L); ctx.stroke();
    let kt = Math.round(tws / 5) * 5, d = L;
    while (kt >= 50) {                          // pennants (filled triangles)
      const b1x = x + ux * d, b1y = y + uy * d, b2x = x + ux * (d - step * 1.4), b2y = y + uy * (d - step * 1.4);
      ctx.beginPath(); ctx.moveTo(b1x, b1y); ctx.lineTo(b1x + px * full, b1y + py * full); ctx.lineTo(b2x, b2y);
      ctx.closePath(); ctx.fill(); kt -= 50; d -= step * 1.6;
    }
    while (kt >= 10) {                          // full barbs
      ctx.beginPath(); ctx.moveTo(x + ux * d, y + uy * d); ctx.lineTo(x + ux * d + px * full, y + uy * d + py * full); ctx.stroke();
      kt -= 10; d -= step;
    }
    if (kt >= 5) {                              // a lone half-barb sits in from the tip (convention)
      if (d === L) d -= step;
      ctx.beginPath(); ctx.moveTo(x + ux * d, y + uy * d); ctx.lineTo(x + ux * d + px * half, y + uy * d + py * half); ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }

  // shaded TWS field — fill each grid cell by wind speed (Orca-style heatmap; the "contour" option).
  function drawShaded(ctx, project, size) {
    const frame = (R.wind_grid.frames || [])[frameIdx] || [];
    const b = R.wind_grid.bbox;                 // [n, s, w, e]
    if (!frame.length || !b) return;
    const aspect = (b[3] - b[2]) / Math.max(1e-6, (b[0] - b[1]));
    const cols = Math.max(2, Math.round(Math.sqrt(frame.length * aspect)));
    const dlon = (b[3] - b[2]) / cols, dlat = dlon;   // ~square cells
    for (const p of frame) {
      const a = project(p.lat + dlat / 2, p.lon - dlon / 2);
      const c = project(p.lat - dlat / 2, p.lon + dlon / 2);
      if (Math.max(a.x, c.x) < -20 || Math.max(a.y, c.y) < -20 || Math.min(a.x, c.x) > size.x + 20 || Math.min(a.y, c.y) > size.y + 20) continue;
      ctx.globalAlpha = 0.30 * (p.confidence == null ? 0.7 : 0.4 + 0.6 * p.confidence);
      ctx.fillStyle = twsColor(p.tws);
      ctx.fillRect(Math.min(a.x, c.x), Math.min(a.y, c.y), Math.abs(c.x - a.x) + 1, Math.abs(c.y - a.y) + 1);
    }
    ctx.globalAlpha = 1;
  }

  function drawWind(ctx, project, zoom, size) {
    if (!show.wind || !R || !R.wind_grid) return;
    if (windMode === "shaded") { drawShaded(ctx, project, size); return; }
    const frame = (R.wind_grid.frames || [])[frameIdx] || [];
    const draw = windMode === "barbs" ? drawBarb : drawArrow;
    const minSpace = windMode === "barbs" ? 32 : 26;   // px; barbs are wider → thin a bit more
    const drawn = [];
    for (const p of frame) {
      const pt = project(p.lat, p.lon);
      if (pt.x < -20 || pt.y < -20 || pt.x > size.x + 20 || pt.y > size.y + 20) continue;
      let ok = true;
      for (const d of drawn) { if (Math.abs(d.x - pt.x) < minSpace && Math.abs(d.y - pt.y) < minSpace) { ok = false; break; } }
      if (!ok) continue;
      drawn.push(pt);
      draw(ctx, pt.x, pt.y, p.tws, p.twd, p.confidence);
    }
  }

  // a CURRENT vector — teal, double-stroked so it reads distinctly from the wind arrows. `set` = where
  // the water flows TO (drift kn). Length scales harder than wind (currents are slow, ~0–2 kn).
  function drawCurrentArrow(ctx, x, y, set, drift) {
    const th = set * Math.PI / 180;                 // flows TOWARD set
    const dx = Math.sin(th), dy = -Math.cos(th);
    const len = 8 + Math.min(22, drift * 16);
    const hx = x + dx * len, hy = y + dy * len;
    ctx.globalAlpha = 0.85;
    ctx.strokeStyle = "#1bb9c4"; ctx.fillStyle = "#1bb9c4"; ctx.lineWidth = 2.4;
    ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(hx, hy); ctx.stroke();
    const a = 0.55, hs = 6;
    ctx.beginPath();
    ctx.moveTo(hx, hy);
    ctx.lineTo(hx - hs * (dx * Math.cos(a) - dy * Math.sin(a)), hy - hs * (dy * Math.cos(a) + dx * Math.sin(a)));
    ctx.lineTo(hx - hs * (dx * Math.cos(-a) - dy * Math.sin(-a)), hy - hs * (dy * Math.cos(-a) + dx * Math.sin(-a)));
    ctx.closePath(); ctx.fill();
    ctx.globalAlpha = 1;
  }

  function drawCurrent(ctx, project, zoom, size) {
    if (!show.current || !R || !R.current_grid) return;
    const frame = (R.current_grid.frames || [])[frameIdx] || [];
    const drawn = [];
    for (const p of frame) {
      if ((p.drift || 0) < 0.05) continue;          // calm cell — no arrow
      const pt = project(p.lat, p.lon);
      if (pt.x < -20 || pt.y < -20 || pt.x > size.x + 20 || pt.y > size.y + 20) continue;
      let ok = true;
      for (const d of drawn) { if (Math.abs(d.x - pt.x) < 26 && Math.abs(d.y - pt.y) < 26) { ok = false; break; } }
      if (!ok) continue;
      drawn.push(pt);
      drawCurrentArrow(ctx, pt.x, pt.y, p.set, p.drift);
    }
  }

  // SEA-STATE heatmap — fill each grid cell by significant wave height (Hs). Waves are a SCALAR field
  // (unlike the wind/current vectors), so a shaded contour reads better than arrows. Low opacity so the
  // route + wind stay legible; mirrors the wind "shaded" cell-fill geometry.
  function drawWaves(ctx, project, zoom, size) {
    if (!show.waves || !R || !R.wave_grid) return;
    const frame = (R.wave_grid.frames || [])[frameIdx] || [];
    const b = R.wave_grid.bbox;                 // [n, s, w, e]
    if (!frame.length || !b) return;
    const aspect = (b[3] - b[2]) / Math.max(1e-6, (b[0] - b[1]));
    const cols = Math.max(2, Math.round(Math.sqrt(frame.length * aspect)));
    const dlon = (b[3] - b[2]) / cols, dlat = dlon;   // ~square cells
    for (const p of frame) {
      if ((p.hs || 0) < 0.1) continue;               // flat cell — draw nothing
      const a = project(p.lat + dlat / 2, p.lon - dlon / 2);
      const c = project(p.lat - dlat / 2, p.lon + dlon / 2);
      if (Math.max(a.x, c.x) < -20 || Math.max(a.y, c.y) < -20 || Math.min(a.x, c.x) > size.x + 20 || Math.min(a.y, c.y) > size.y + 20) continue;
      ctx.globalAlpha = 0.28;
      ctx.fillStyle = hsColor(p.hs);
      ctx.fillRect(Math.min(a.x, c.x), Math.min(a.y, c.y), Math.abs(c.x - a.x) + 1, Math.abs(c.y - a.y) + 1);
    }
    ctx.globalAlpha = 1;
  }

  function fillRings(ctx, project, rings, fill, stroke, alpha) {
    if (!rings || !rings.length) return;
    ctx.globalAlpha = alpha;
    ctx.fillStyle = fill; ctx.strokeStyle = stroke; ctx.lineWidth = 1;
    for (const ring of rings) {
      if (!ring || ring.length < 2) continue;
      ctx.beginPath();
      for (let i = 0; i < ring.length; i++) {
        const pt = project(ring[i][0], ring[i][1]);   // ring pts are [lat,lon]
        if (i === 0) ctx.moveTo(pt.x, pt.y); else ctx.lineTo(pt.x, pt.y);
      }
      ctx.closePath();
      if (fill) ctx.fill();
      if (stroke) ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }

  function drawChart(ctx, project) {
    if (!R || !R.obstacles || !R.obstacles.geometry) return;
    const g = R.obstacles.geometry;
    if (show.land) fillRings(ctx, project, g.land_rings, "#cfc6ad", "#9a8f73", 0.35);
    if (show.shoals) fillRings(ctx, project, g.shoal_rings, "#d9534f", "#c9302c", 0.20);
    if (show.rocks) fillRings(ctx, project, g.obstruction_rings, "#a01b1b", "#a01b1b", 0.55);
    // race zones (exclusion/hazard/tss) always shown
    for (const z of g.zones || []) fillRings(ctx, project, [z.ring], "#7a5cff", "#5a3fd6", 0.18);
    // island ROUNDING-SIDE marks (leave-to-port/starboard) — a marker at the island + a tick pointing
    // to the LEGAL side the route is forced onto. Only present for islands that are marks of the race.
    for (const b of g.rounding_barriers || []) {
      const p = project(b.lat, b.lon); if (!p) continue;
      const legal = (b.side === "port" ? b.transit_brg + 90 : b.transit_brg - 90) * Math.PI / 180;
      ctx.save();
      ctx.strokeStyle = "#ff9f1c"; ctx.fillStyle = "#ff9f1c"; ctx.lineWidth = 2; ctx.globalAlpha = 0.9;
      ctx.beginPath(); ctx.arc(p.x, p.y, 5, 0, 2 * Math.PI); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(p.x, p.y);
      ctx.lineTo(p.x + 16 * Math.sin(legal), p.y - 16 * Math.cos(legal)); ctx.stroke();
      ctx.font = "10px sans-serif"; ctx.textAlign = "center";
      ctx.fillText(b.side === "port" ? "P" : "S", p.x, p.y - 9);
      ctx.restore();
    }
  }

  // route-EXPLORATION overlay: the isochrone frontier (equal-time-from-start arcs the optimizer
  // explored — "here's WHY the line") + laylines into each beat/run mark (the VMG approach corridor).
  function drawExplore(ctx, project, zoom, size) {
    if (!R) return;
    // per-model candidate routes (PR-4) — the fan the blended route's confidence summarizes; tight =
    // models agree (high confidence), spread = they disagree. Drawn under the isochrones + chosen route.
    if (show.models && R.candidate_paths && R.candidate_paths.length) {
      ctx.lineWidth = 2; ctx.globalAlpha = 0.55;
      for (const cp of R.candidate_paths) {
        if (!cp.path || cp.path.length < 2) continue;
        ctx.strokeStyle = cp.color || modelColor(cp.model);           // a study run brings its own (#378)
        ctx.beginPath();
        for (let i = 0; i < cp.path.length; i++) {
          const pt = project(cp.path[i][0], cp.path[i][1]);
          if (i === 0) ctx.moveTo(pt.x, pt.y); else ctx.lineTo(pt.x, pt.y);
        }
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }
    if (show.iso && R.isochrones && R.isochrones.length) {
      ctx.globalAlpha = 0.45; ctx.strokeStyle = "#36b3ff"; ctx.lineWidth = 1;
      for (const poly of R.isochrones) {
        if (!poly || poly.length < 2) continue;
        ctx.beginPath();
        for (let i = 0; i < poly.length; i++) {
          const pt = project(poly[i][0], poly[i][1]);
          if (i === 0) ctx.moveTo(pt.x, pt.y); else ctx.lineTo(pt.x, pt.y);
        }
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }
    if (show.laylines && R.laylines && R.laylines.length) {
      ctx.save();
      ctx.lineWidth = 1.5; ctx.globalAlpha = 0.75;
      for (const ll of R.laylines) {
        if (!ll.pts || ll.pts.length < 2) continue;
        // #390: blue dashed = through the water; orange solid = over the ground, with the current
        const ground = ll.frame === "ground";
        ctx.setLineDash(ground ? [] : [6, 5]); ctx.strokeStyle = ground ? "#c04018" : "#0b5bd3";
        const a = project(ll.pts[0][0], ll.pts[0][1]), b = project(ll.pts[1][0], ll.pts[1][1]);
        ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
      }
      ctx.restore(); ctx.globalAlpha = 1;
    }
  }

  function buildRoute() {
    if (routeGroup) { map.removeLayer(routeGroup); routeGroup = null; }
    if (!R || !R.path || R.path.length < 2) return;
    const items = [];

    // rhumb (direct) lines between the real marks — the geometric course, dashed, under the route
    const marks = (R.marks && R.marks.length) ? R.marks : null;
    if (marks) {
      items.push(L.polyline(marks.map((m) => [m.lat, m.lon]),
        { color: "#444", weight: 1.5, opacity: 0.8, dashArray: "7,7" })
        .bindTooltip("Direct course", { sticky: true }));
    }

    // the optimized (sailed) route on top; a styled route layer (#480, routeline.js) draws it
    // instead, and this one stays invisible for its hover tip
    const styled = MapHooks.layerList().some((h) => h.replacesRoute && MapHooks.shown(h, R));
    items.push(L.polyline(R.path.map((p) => [p.lat, p.lon]),
      { color: "#111", weight: styled ? 8 : 3, opacity: styled ? 0 : 0.9 }).bindTooltip("Best route", { sticky: true }));

    // sail-change chips ON the track — the 2g sail_plan carries the real peel points ({sail,lat,lon,t});
    // the per-leg fallback form has no positions and simply draws nothing here.
    const sp = (R.sail_plan || []).filter((s) => s.lat != null && s.lon != null);
    sp.forEach((s, i) => {
      const when = s.t != null ? " @ " + fmtTime(s.t) : "";
      const label = i === 0 ? "Start under the " + s.sail + when
        : "Peel " + sp[i - 1].sail + " → " + s.sail + when;
      items.push(L.marker([s.lat, s.lon], {
        icon: L.divIcon({ className: "mv-sailchip-wrap",
          html: `<span class="sail sail-${s.sail} mv-sailchip">${s.sail}</span>`,
          iconSize: null, iconAnchor: [-6, 18] }),
      }).bindTooltip(label, { sticky: true }));
    });

    // mark markers at their REAL positions (start green, finish gold, marks blue)
    const list = marks || [{ name: "Start", lat: R.path[0].lat, lon: R.path[0].lon }];
    list.forEach((m, i) => {
      const isStart = i === 0, isFinish = i === list.length - 1 && list.length > 1;
      const color = isStart ? "#1a7f37" : isFinish ? "#d9a400" : "#0b5bd3";
      items.push(L.circleMarker([m.lat, m.lon],
        { radius: 6, color: "#fff", weight: 1.5, fillColor: color, fillOpacity: 1 })
        .bindTooltip(m.name || (isStart ? "Start" : isFinish ? "Finish" : "Mark"),
          { permanent: false }));
    });
    routeGroup = L.layerGroup(items).addTo(map);
  }

  // the race's picked weather stations: small dots with the id, distinct from the marks
  function buildStations() {
    if (stationGroup) { map.removeLayer(stationGroup); stationGroup = null; }
    const pts = (ST || []).filter((s) => s && s.lat != null && s.lon != null);
    if (!show.stations || !pts.length) return;
    stationGroup = L.layerGroup(pts.map((s) => L.circleMarker([s.lat, s.lon],
      { radius: 4, color: "#5b2bb5", weight: 1.5, fillColor: "#b48cff", fillOpacity: 1 })
      .bindTooltip(esc(s.id), { permanent: true, direction: "right", className: "mv-station" })
      .bindPopup(`${esc(s.id)} · ${esc(s.name || "")}`))).addTo(map);
  }
  function esc(t) {
    return String(t == null ? "" : t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  function nearestPathByT(t) {
    if (!R || !R.path) return null;
    let best = null, bd = Infinity;
    for (const p of R.path) { const d = Math.abs((p.t || 0) - t); if (d < bd) { bd = d; best = p; } }
    return best;
  }

  // the sail the route is carrying at epoch t (last sail_plan change at/before t) + the
  // active leg's reef — drives the live chip next to the scrubber while the track plays
  function sailAt(t) {
    if (!R || t == null) return null;
    let sail = null;
    for (const s of R.sail_plan || []) { if (s.t != null && s.t <= t + 1) sail = s.sail; }
    if (!sail) return null;
    let reef = null;
    for (const l of R.legs || []) { if (l.eta_epoch != null && t <= l.eta_epoch) { reef = l.reef || null; break; } }
    return { sail, reef };
  }

  function updateBoatMarker() {
    if (boatMarker) { map.removeLayer(boatMarker); boatMarker = null; }
    if (!R || !R.wind_grid) return;
    const t = (R.wind_grid.times || [])[frameIdx];
    const p = nearestPathByT(t);
    if (!p) return;
    const sa = sailAt(t);
    boatMarker = L.circleMarker([p.lat, p.lon],
      { radius: 7, color: "#fff", weight: 2, fillColor: "#111", fillOpacity: 1 })
      .bindTooltip("boat @ " + fmtTime(t) + (sa ? " · under the " + sa.sail + (sa.reef ? " +" + sa.reef : "") : ""),
        { permanent: false }).addTo(map);
  }

  function fmtTime(epoch) {
    try { return new Date(epoch * 1000).toUTCString().replace(":00 GMT", " UTC").replace("GMT", "UTC"); }
    catch (e) { return String(epoch); }
  }
  function frameLabel(i) {
    const times = (R && R.wind_grid && R.wind_grid.times) || [];
    if (!times.length) return "";
    const h = Math.round((times[i] - times[0]) / 3600);
    return fmtTime(times[i]) + "  (T+" + h + "h)";
  }

  // ---- ONE consolidated Control Center (Tier 3.1) — Orca-style docked panel: forecast scrubber +
  //      layer toggles + wind-mode + follow + the legend, all in a single collapsible bottom bar. ----
  function addControls() {
    const hasIso = R && R.isochrones && R.isochrones.length;
    const hasLay = R && R.laylines && R.laylines.length;
    const hasModels = R && R.candidate_paths && R.candidate_paths.length;
    const hasFrames = R && R.wind_grid && (R.wind_grid.times || []).length > 1;
    const hasWind = R && R.wind_grid && (R.wind_grid.frames || []).length;

    const scrub = hasFrames ? `<div class="cc-grp cc-scrub">
        <button id="mvPlay" class="mv-play" title="Play / pause">▶</button>
        <input type="range" id="mvRange" min="0" max="${R.wind_grid.times.length - 1}" value="${frameIdx}" step="1">
        <span id="mvTime">${frameLabel(frameIdx)}</span>
        ${(() => { const sa = sailAt(R.wind_grid.times[frameIdx]);
          return `<span id="mvSail" title="Sail at this time (+ reef)"
            class="${sa ? `sail sail-${sa.sail} mv-sailchip` : ""}">${sa ? sa.sail + (sa.reef ? " +" + sa.reef : "") : ""}</span>`; })()}</div>` : "";

    const windSel = hasWind ? `<label class="mv-windmode">Wind <select data-windmode>
        <option value="arrows"${windMode === "arrows" ? " selected" : ""}>arrows</option>
        <option value="barbs"${windMode === "barbs" ? " selected" : ""}>barbs</option>
        <option value="shaded"${windMode === "shaded" ? " selected" : ""}>shaded</option></select></label>` : "";
    const followChk = hasFrames ? `<label class="mv-chk" title="Keep the boat in view while playing">
        <input type="checkbox" data-follow ${followScrub ? "checked" : ""}> Follow</label>` : "";
    const hasCurrent = R && R.current_grid && (R.current_grid.frames || []).length;
    const hasWaves = R && R.wave_grid && (R.wave_grid.frames || []).length;
    const layers = `<div class="cc-grp cc-layers"><span class="cc-lbl">Layers</span>
        ${chk("wind", "Wind")}${hasCurrent ? chk("current", "Current") : ""}${hasWaves ? chk("waves", "Waves") : ""}${chk("shoals", "Shoals")}${chk("rocks", "Rocks")}${chk("land", "Chart land")}${chk("sea", "Seamarks")}${chk("scrim", "Dim chart")}` +
        (hasModels ? chk("models", R.fan_label || "Route per forecast") : "") +
        (hasIso ? chk("iso", '<span title="Lines of where the boat can be in X hours">Isochrones</span>') : "") + (hasLay ? chk("laylines", R.laylines.some((l) => l.frame === "ground")
          ? "Laylines <span class=\"mv-lay\" title=\"Dashed: no current. Solid: with the current.\">(solid = with current)</span>"
          : "Laylines") : "") +
        MapHooks.toggles(R).map((h) => hookChk(h)).join("") +
        ((ST || []).length ? chk("stations", "Stations") : "") +
        windSel + followChk + `</div>`;

    const stops = [[3, "<6"], [9, "6–12"], [15, "12–18"], [21, "18–24"], [27, "24+"]];
    const sw = stops.map(([v, lbl]) => `<span class="mv-sw"><i style="background:${twsColor(v)}"></i>${lbl}</span>`).join("");
    const modelLeg = hasModels ? `<span class="cc-sep"></span><span class="cc-lbl">${esc(R.fan_label || "Route per forecast")}</span>` +
        R.candidate_paths.map((cp) => `<span class="mv-sw"><i style="background:${cp.color || modelColor(cp.model)}"></i>${esc(cp.label || cp.model.toUpperCase())}` +
          `${cp.total_hours != null ? " " + cp.total_hours + "h" : ""} <small>${cp.favored_side || ""}</small></span>`).join("") : "";
    const curLeg = hasCurrent ? `<span class="cc-sep"></span><span class="mv-sw"><i style="background:#1bb9c4"></i>current${R.current_grid.peak_drift_kn ? ` (peak ${R.current_grid.peak_drift_kn} kts)` : ""}</span>` : "";
    const hsStops = [[0.3, "<0.5"], [0.75, "0.5–1"], [1.25, "1–1.5"], [2, "1.5–2.5"], [3, "2.5+"]];
    const waveLeg = hasWaves ? `<span class="cc-sep"></span><span class="cc-lbl">Waves m${R.wave_grid.peak_hs_m ? ` (peak ${R.wave_grid.peak_hs_m})` : ""}</span>` +
        hsStops.map(([v, lbl]) => `<span class="mv-sw"><i style="background:${hsColor(v)}"></i>${lbl}</span>`).join("") : "";
    const legend = `<div class="cc-grp cc-legend"><span class="cc-lbl">Wind kts</span>${sw}
        <span class="mv-legnote">faint = forecasts disagree</span>${curLeg}${waveLeg}${modelLeg}${MapHooks.legends(R)}</div>`;

    const CC = L.Control.extend({
      options: { position: "bottomleft" },
      onAdd: function () {
        const d = L.DomUtil.create("div", "mv-ctl mv-cc");
        d.innerHTML = `<div class="cc-head"><b>Map controls</b>
            <button class="cc-collapse" title="Collapse / expand">▾</button></div>
          <div class="cc-body">${scrub}${layers}${legend}</div>`;
        L.DomEvent.disableClickPropagation(d);
        L.DomEvent.disableScrollPropagation(d);
        d.querySelectorAll('input[type="checkbox"][data-k]').forEach((el) =>
          el.addEventListener("change", () => toggle(el.dataset.k, el.checked)));
        d.querySelectorAll('input[type="checkbox"][data-hook]').forEach((el) =>
          el.addEventListener("change", () => {
            const h = MapHooks.setOn(el.dataset.hook, el.checked);
            refreshHook(el.dataset.hook);
            if (h && h.replacesRoute) buildRoute();
          }));
        const ws = d.querySelector("[data-windmode]");
        if (ws) ws.addEventListener("change", () => { windMode = ws.value; windLayer.redraw(); });
        const fl = d.querySelector("[data-follow]");
        if (fl) fl.addEventListener("change", () => { followScrub = fl.checked; if (followScrub) setFrame(frameIdx); });
        const rng = d.querySelector("#mvRange");
        if (rng) rng.addEventListener("input", (e) => { stopPlay(); const b = d.querySelector("#mvPlay"); if (b) b.textContent = "▶"; setFrame(parseInt(e.target.value, 10)); });
        const pl = d.querySelector("#mvPlay");
        if (pl) pl.addEventListener("click", togglePlay);
        d.querySelector(".cc-collapse").addEventListener("click", (e) => {
          d.classList.toggle("cc-collapsed");
          e.currentTarget.textContent = d.classList.contains("cc-collapsed") ? "▸" : "▾";
        });
        return d;
      },
    });
    map.addControl(new CC());
  }
  function chk(k, label) {
    return `<label class="mv-chk"><input type="checkbox" data-k="${k}" ${show[k] ? "checked" : ""}> ${label}</label>`;
  }
  function hookChk(h) {
    return `<label class="mv-chk"><input type="checkbox" data-hook="${esc(h.id)}" ${h.on ? "checked" : ""}> ${MapHooks.labelOf(h, R)}</label>`;
  }
  function toggle(k, on) {
    show[k] = on;
    if (k === "sea") { if (on) seamarks.addTo(map); else map.removeLayer(seamarks); return; }
    if (k === "stations") { buildStations(); return; }
    if (k === "iso" || k === "laylines" || k === "models") { exploreLayer.redraw(); return; }
    if (k === "current") { currentLayer.redraw(); return; }
    if (k === "waves") { waveLayer.redraw(); return; }
    if (k === "scrim") { scrimLayer.redraw(); return; }
    chartLayer.redraw(); windLayer.redraw();
  }
  function setFrame(i) {
    frameIdx = i;
    const lab = document.getElementById("mvTime");
    if (lab && R.wind_grid) lab.textContent = frameLabel(i);
    const sc = document.getElementById("mvSail");    // live sail chip rides the scrubber
    if (sc) {
      const sa = sailAt(((R.wind_grid || {}).times || [])[i]);
      sc.className = sa ? `sail sail-${sa.sail} mv-sailchip` : "";
      sc.textContent = sa ? sa.sail + (sa.reef ? " +" + sa.reef : "") : "";
    }
    const rng = document.getElementById("mvRange");      // keep the thumb in sync during auto-play
    if (rng && +rng.value !== i) rng.value = i;
    windLayer.redraw(); currentLayer.redraw(); waveLayer.redraw(); updateBoatMarker();
    for (const h of MapHooks.layerList()) if (h.followTime) refreshHook(h.id);
    MapHooks.setTime(routeTime(), "route");
    // Tier 3.3: ride along — keep the projected boat position in view as the timeline scrubs/plays
    if (followScrub && boatMarker && map) map.panTo(boatMarker.getLatLng(), { animate: false });
  }
  function frameCount() {
    return ((R && R.wind_grid && R.wind_grid.times) || []).length;
  }
  function togglePlay() {
    const btn = document.getElementById("mvPlay");
    if (playTimer) {
      clearInterval(playTimer); playTimer = null;
      if (btn) btn.textContent = "▶";
      return;
    }
    const n = frameCount();
    if (n <= 1) return;
    if (btn) btn.textContent = "⏸";
    playTimer = setInterval(() => setFrame((frameIdx + 1) % n), 700);
  }
  function stopPlay() {
    if (playTimer) { clearInterval(playTimer); playTimer = null; }
  }

  // snap the forecast time slider to the frame nearest an epoch (used by leg-row linking)
  function snapToTime(epoch) {
    const times = (R && R.wind_grid && R.wind_grid.times) || [];
    if (!times.length) return;
    let bi = 0, bd = Infinity;
    for (let i = 0; i < times.length; i++) { const d = Math.abs(times[i] - epoch); if (d < bd) { bd = d; bi = i; } }
    stopPlay(); const b = document.getElementById("mvPlay"); if (b) b.textContent = "▶";
    setFrame(bi);
  }

  // leg-row ↔ map ↔ time linking: highlight a leg's path segment, fit to it, snap the slider to its ETA.
  function focusLeg(i) {
    if (!map || !R || !R.legs || !R.legs[i] || !R.path) return;
    const end = R.legs[i].eta_epoch;
    const startT = i > 0 ? R.legs[i - 1].eta_epoch : (R.start_epoch != null ? R.start_epoch : R.path[0].t);
    const seg = R.path.filter((p) => p.t >= startT - 1 && p.t <= end + 1).map((p) => [p.lat, p.lon]);
    if (legHighlight) { map.removeLayer(legHighlight); legHighlight = null; }
    if (seg.length >= 2) {
      // explicit SVG renderer so the highlight stays crisp + on top of the canvas route/wind layers
      // (the map runs preferCanvas) and survives their redraws.
      legHighlight = L.polyline(seg, { color: "#ff8c1a", weight: 6, opacity: 0.85, renderer: L.svg() })
        .bindTooltip("Leg to " + (R.legs[i].to || "mark"), { sticky: true }).addTo(map);
      map.fitBounds(legHighlight.getBounds(), { padding: [40, 40], maxZoom: 11 });
    }
    snapToTime(end);
  }

  // ---- registered layers (maphooks.js) ----
  function routeTime() { const t = ((R && R.wind_grid && R.wind_grid.times) || [])[frameIdx]; return t == null ? null : t; }
  function hookInfo(extra) { return Object.assign({ t: routeTime() }, extra); }
  function mountHook(h) {
    unmountHook(h.id);
    const live = hookLive[h.id] = { canvas: null, obj: null };
    if (h.draw) {
      live.canvas = new CanvasOverlay(function (ctx, project, zoom, size) {
        if (!MapHooks.shown(h, R)) return;
        try { h.draw(ctx, project, R, hookInfo({ zoom, size })); }
        catch (e) { console.error("map layer " + h.id + ":", e); }
        ctx.globalAlpha = 1;
      }).addTo(map);
    }
    buildHook(h);
  }
  function buildHook(h) {
    const live = hookLive[h.id];
    if (!live || !h.build) return;
    if (live.obj) { map.removeLayer(live.obj); live.obj = null; }
    if (!MapHooks.shown(h, R)) return;
    try { const o = h.build(map, R, hookInfo()); if (o) live.obj = o.addTo(map); }
    catch (e) { console.error("map layer " + h.id + ":", e); }
  }
  function unmountHook(id) {
    const live = hookLive[id];
    if (!live) return;
    delete hookLive[id];
    if (map && live.canvas) map.removeLayer(live.canvas);
    if (map && live.obj) map.removeLayer(live.obj);
    const h = MapHooks.getLayer(id);
    if (h && h.clear) { try { h.clear(); } catch (e) { console.error("map layer " + id + ":", e); } }
  }
  function refreshHook(id) {
    const live = hookLive[id], h = MapHooks.getLayer(id);
    if (!live || !h) return;
    if (live.canvas) live.canvas.redraw();
    buildHook(h);
  }
  function mountHooks(pane) { for (const h of MapHooks.layerList(pane)) mountHook(h); }
  // after the map is up: a layer registered late goes on top; one removed comes off now
  function addLayer(id, spec) { unmountHook(id); const h = MapHooks.addLayer(id, spec); if (map) mountHook(h); }   // old spec's clear() runs first
  function removeLayer(id) { unmountHook(id); MapHooks.removeLayer(id); }

  // ---- the map menu: right-click, or press and hold on touch. No items = no menu. ----
  let menuEl = null, heldAt = 0;     // heldAt: when press-and-hold last opened it
  function closeMenu() {
    if (menuEl) { menuEl.remove(); menuEl = null; }
    document.removeEventListener("pointerdown", outsideMenu, true);
    document.removeEventListener("keydown", escMenu, true);
  }
  function outsideMenu(e) { if (menuEl && !menuEl.contains(e.target)) closeMenu(); }
  function escMenu(e) { if (e.key === "Escape") closeMenu(); }
  function openMenu(x, y) {
    closeMenu();
    const items = MapHooks.menuItems(R);
    if (!items.length || !map) return false;
    const ll = map.containerPointToLatLng([x, y]);
    const box = map.getContainer();
    menuEl = L.DomUtil.create("div", "mv-menu", box);
    menuEl.setAttribute("role", "menu");
    menuEl.innerHTML = items.map((it) => `<button type="button" role="menuitem" data-id="${esc(it.id)}">${esc(it.label)}</button>`).join("");
    L.DomEvent.disableClickPropagation(menuEl);
    L.DomEvent.disableScrollPropagation(menuEl);
    menuEl.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      closeMenu(); MapHooks.runMenuItem(b.dataset.id, ll.lat, ll.lng, R);
    }));
    const size = map.getSize();
    const p = MapHooks.placeMenu(x, y, menuEl.offsetWidth, menuEl.offsetHeight, size.x, size.y);
    menuEl.style.left = p.left + "px"; menuEl.style.top = p.top + "px";
    setTimeout(() => {
      document.addEventListener("pointerdown", outsideMenu, true);
      document.addEventListener("keydown", escMenu, true);
    }, 0);
    return true;
  }
  function bindMenu() {
    const box = map.getContainer();
    if (box._mvMenuBound) return;   // the same element can host many renders: bind its listeners once
    box._mvMenuBound = true;
    const rel = (cx, cy) => { const r = box.getBoundingClientRect(); return [cx - r.left, cy - r.top]; };
    box.addEventListener("contextmenu", (e) => {
      if (!MapHooks.menuItems(R).length) return;              // nothing registered: browser menu
      if (menuEl && menuEl.contains(e.target)) { e.preventDefault(); return; }
      e.preventDefault();
      if (Date.now() - heldAt < 1000) return;                 // the hold already opened it
      const [x, y] = rel(e.clientX, e.clientY);
      openMenu(x, y);
    });
    const lp = MapHooks.longPress((x, y) => { if (openMenu(x, y)) heldAt = Date.now(); });
    box.addEventListener("touchstart", (e) => {
      if (!MapHooks.menuItems(R).length || (menuEl && menuEl.contains(e.target))) return;
      const t = e.touches[0]; const [x, y] = rel(t.clientX, t.clientY);
      lp.start(x, y, e.touches.length);
    }, { passive: true });
    box.addEventListener("touchmove", (e) => { const t = e.touches[0]; if (t) { const [x, y] = rel(t.clientX, t.clientY); lp.move(x, y); } }, { passive: true });
    box.addEventListener("touchend", lp.end, { passive: true });
    box.addEventListener("touchcancel", lp.end, { passive: true });
  }

  function resultBounds() {
    if (R && R.path && R.path.length) return L.latLngBounds(R.path.map((p) => [p.lat, p.lon]));
    if (R && R.wind_grid && R.wind_grid.bbox) {
      const b = R.wind_grid.bbox; return L.latLngBounds([[b[1], b[2]], [b[0], b[3]]]);
    }
    return null;
  }

  // opts.stations: the race's picked weather stations, drawn as small labelled dots
  function render(id, result, opts) {
    stopPlay();
    R = result; frameIdx = 0;
    ST = (opts && opts.stations) || [];
    const el = document.getElementById(id);
    if (!el) return;
    closeMenu();
    for (const id of Object.keys(hookLive)) unmountHook(id);
    if (map) { map.remove(); map = null; }
    el.innerHTML = "";
    // tapHold off: the map menu has its own press-and-hold (Leaflet's only fires on phones)
    map = L.map(id, { zoomControl: true, attributionControl: true, preferCanvas: true, tapHold: false });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      { maxZoom: 18, attribution: "© OpenStreetMap" }).addTo(map);
    seamarks = L.tileLayer("https://tiles.openseamap.org/seamark/{z}/{x}/{y}.png",
      { maxZoom: 18, opacity: 0.9, attribution: "© OpenSeaMap" });
    if (show.sea) seamarks.addTo(map);

    // set a view FIRST (center+zoom, size-independent) so vector/overlay layers have a valid
    // pixel origin when added — adding a polyline before any view set throws in Leaflet.
    const b = resultBounds();
    if (b) map.setView(b.getCenter(), 7); else map.setView([45, -83], 6);

    scrimLayer = new CanvasOverlay(drawScrim).addTo(map);   // white mask over the basemap, UNDER all data
    waveLayer = new CanvasOverlay(drawWaves).addTo(map);    // sea-state wash sits UNDER everything
    chartLayer = new CanvasOverlay(drawChart).addTo(map);
    mountHooks("under");                                    // e.g. #379 time-loss band (criticality.js)
    exploreLayer = new CanvasOverlay(drawExplore).addTo(map);
    windLayer = new CanvasOverlay(drawWind).addTo(map);
    currentLayer = new CanvasOverlay(drawCurrent).addTo(map);
    mountHooks("over");
    legHighlight = null;
    buildRoute();
    buildStations();
    updateBoatMarker();
    addControls();
    bindMenu();
    map.on("movestart zoomstart", closeMenu);
    MapHooks.setTime(routeTime(), "route");

    setTimeout(() => {                              // container just appeared → recalc size + fit
      map.invalidateSize();
      if (b) map.fitBounds(b, { padding: [30, 30] });
    }, 80);
  }

  return { render, setFrame, focusLeg,
    // hooks for feature files (see maphooks.js)
    addLayer, removeLayer, redrawLayer: refreshHook,
    addMenuItem: MapHooks.addMenuItem, removeMenuItem: MapHooks.removeMenuItem,
    onTime: MapHooks.onTime, time: MapHooks.time };
})();

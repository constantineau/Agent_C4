/* charttools.js — chart tools (redesign U3 part B, #388).

   On whichever map the chart shows (the course before a route, the route map, the Monitor map):
   - Measure: tap two points; the chart says the distance (nm) and the bearing (°T). The Lab has no
     magnetic variation (monitor-geo.js), so bearings are true only. "Measure from here" is on the
     map menu (right-click, or press and hold).
   - Move marks (Course & marks only): drag the start, a mark, a gate end or a finish point. A box
     asks before it saves; Save goes through the course's own save (saveCourse, POST /api/races,
     the server's checks); Cancel puts the pin back; Undo after a save moves it back and saves
     again. A mark the course rounds twice moves as one place; each rounding keeps its own side
     (#447). Longitudes past the dateline are wrapped to -180..180 (#438).
   - Waypoints: the race's own points ("Add waypoint here" on the map menu, tap one to rename or
     delete). Kept per race in the race definition (`waypoints`). POST /api/races/{rid}/waypoints
     makes one edit at a time (add / rename / delete by id), so two people editing at once both
     keep theirs; no other save changes them (server: race_waypoints_edit / _write_race). They are not course marks: the router and the boat
     never read them.
   - Studies on the chart: a study's "Show on chart" draws its result as a layer, with a legend
     and a Hide button here (venue study: the area, its stations and each station's usual wind;
     tacks and gybes: each turn, sized by the time it lost).

   The top part is plain logic with no DOM or Leaflet, so node tests can load it
   (tools/lab-web/chart_tools.test.mjs). Needs chartread.js (ChartRead). */
"use strict";

const ChartTools = (function () {
  const NM = 1852;
  const h = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const wrapLon = (lon) => ChartRead.wrapLon(lon);
  const r6 = (v) => Math.round(v * 1e6) / 1e6;
  const placed = (p) => !!p && p.lat != null && p.lon != null && isFinite(p.lat) && isFinite(p.lon);

  // ---------------- measure ----------------
  function fmtNm(nm) {
    if (nm == null || !isFinite(nm)) return "";
    return (nm < 10 ? nm.toFixed(2) : nm < 100 ? nm.toFixed(1) : String(Math.round(nm))) + " nm";
  }
  // a -> b: {nm, brg (true), text}. Longitudes either side of 180° measure the short way.
  function measure(a, b) {
    if (!placed(a) || !placed(b)) return null;
    const A = { lat: a.lat, lon: wrapLon(a.lon) }, B = { lat: b.lat, lon: wrapLon(b.lon) };
    const nm = ChartRead.distNm(A, B);
    const brg = nm > 1e-6 ? ChartRead.bearing(A, B) : null;
    return { nm, brg, text: fmtNm(nm) + (brg == null ? "" : " · " + ChartRead.fmtDeg(brg) + "T") };
  }
  // The named point nearest px (screen {x, y}) within tolPx, else null. pts: [{name, lat, lon}];
  // project(lat, lon) -> {x, y}. Measure snaps its ends to marks and waypoints with it.
  const SNAP_PX = 20;
  function snapPoint(px, pts, project, tolPx) {
    let best = null, bd = (tolPx == null ? SNAP_PX : tolPx);
    for (const p of pts || []) {
      if (!placed(p)) continue;
      const q = project(p.lat, p.lon);
      const d = Math.hypot(q.x - px.x, q.y - px.y);
      if (d <= bd) { bd = d; best = p; }
    }
    return best;
  }
  // "Start → M1: 4.20 nm · 215°T" when an end is a named point
  function measureText(a, b) {
    const m = measure(a, b);
    if (!m) return null;
    const names = a.name || b.name ? `${a.name || "Point"} → ${b.name || "point"}: ` : "";
    return names + m.text;
  }
  // b's longitude moved by whole turns so a line from a takes the short way across 180°
  function nearLon(aLon, bLon) { return aLon + ChartRead.dLon(aLon, bLon); }

  // ---------------- moving marks ----------------
  // ref = {kind: "start"} | {kind: "mark", mi, end: 1|2} | {kind: "finish", k}
  function getRef(course, ref) {
    if (ref.kind === "start") return course.start || null;
    if (ref.kind === "finish") return (((course.finish || {}).points) || [])[ref.k] || null;
    const m = (course.marks || [])[ref.mi];
    if (!m) return null;
    return ref.end === 2 ? { lat: m.lat2, lon: m.lon2 } : m;
  }
  // the object that holds a ref's coords_source (the finish keeps one for both points)
  function srcHolder(course, ref) {
    if (ref.kind === "start") return course.start || null;
    if (ref.kind === "finish") return course.finish || null;
    return course.marks[ref.mi] || null;
  }
  function setRef(course, ref, lat, lon) {
    if (ref.kind === "start") {
      course.start = course.start || {};
      course.start.lat = lat; course.start.lon = lon;
    } else if (ref.kind === "finish") {
      const p = course.finish.points[ref.k];
      p.lat = lat; p.lon = lon;
    } else {
      const m = course.marks[ref.mi];
      if (ref.end === 2) { m.lat2 = lat; m.lon2 = lon; } else { m.lat = lat; m.lon = lon; }
    }
  }
  // src: {had, v} as read before the move; a field that wasn't there goes away again
  function setSrc(course, ref, src) {
    const o = srcHolder(course, ref);
    if (!o) return;
    if (src.had) o.coords_source = src.v; else delete o.coords_source;
  }
  function srcOf(course, ref) {
    const o = srcHolder(course, ref);
    return { had: !!o && Object.prototype.hasOwnProperty.call(o, "coords_source"), v: o ? o.coords_source : undefined };
  }
  // Every point of the course that can be dragged. A mark the course rounds more than once (same
  // name, same place) is ONE target with each rounding's ref and side, so it moves as one place.
  function dragTargets(course) {
    if (!course) return [];
    const out = [], byKey = {};
    const add = (key, label, p, ref, side) => {
      if (!placed(p)) return;
      let t = byKey[key];
      if (!t) { t = byKey[key] = { key, label, lat: +p.lat, lon: +p.lon, refs: [], sides: [] }; out.push(t); }
      t.refs.push(ref);
      if (side) t.sides.push(side);
    };
    if (course.start) add("start", "Start", course.start, { kind: "start" });
    (course.marks || []).forEach((m, mi) => {
      if (!m) return;
      const name = m.name || "Mark " + (m.seq != null ? m.seq : mi + 1);
      const side = m.rounding && m.rounding !== "none" ? m.rounding : "";
      add("m|" + name + "|" + m.lat + "|" + m.lon, name, m, { kind: "mark", mi, end: 1 }, side);
      if (m.type === "gate") add("g|" + name + "|" + m.lat2 + "|" + m.lon2, name + " (end 2)",
        { lat: m.lat2, lon: m.lon2 }, { kind: "mark", mi, end: 2 });
    });
    const fin = (course.finish && Array.isArray(course.finish.points)) ? course.finish.points : [];
    fin.forEach((p, k) => add("f" + k, k === 0 ? "Finish" : "Finish (2)", p, { kind: "finish", k }));
    return out;
  }
  // Move a target to (lat, lon) on the course. Returns what Undo needs.
  function applyMove(course, target, lat, lon) {
    const was = target.refs.map((ref) => {
      const p = getRef(course, ref) || {};
      return { ref, lat: p.lat, lon: p.lon, src: srcOf(course, ref) };
    });
    const la = r6(Math.max(-90, Math.min(90, lat))), lo = r6(wrapLon(lon));
    target.refs.forEach((ref) => { setRef(course, ref, la, lo); setSrc(course, ref, { had: true, v: "approx" }); });   // placed by hand, like a typed fix
    return { was, lat: la, lon: lo };
  }
  function undoMove(course, undo) {
    const was = (undo && undo.was) || [];
    was.forEach((w) => setRef(course, w.ref, w.lat, w.lon));
    was.forEach((w) => setSrc(course, w.ref, w.src));       // after all points: the finish's source is shared
  }
  // Is every point still where the move put it? An edit made since (the form, another drag) means
  // Undo would throw that edit away.
  function stillMoved(course, undo) {
    return !!undo && (undo.was || []).every((w) => {
      const p = getRef(course, w.ref);
      return !!p && p.lat === undo.lat && p.lon === undo.lon;
    });
  }
  // The confirm box: {title, html}. otherEdits: the course has other unsaved changes (they save too).
  function moveText(target, from, to, otherEdits) {
    const m = measure(from, to);
    const lines = [`Move <b>${h(target.label)}</b> ${h(m ? m.text : "")}.`,
      "New position " + h(ChartRead.fmtLatLon(to.lat, wrapLon(to.lon))) + "."];
    if (target.refs.length > 1) {
      lines.push(target.sides.length > 1
        ? `The course rounds it ${target.refs.length} times. All move. Each keeps its side (${h(target.sides.join(", then "))}).`
        : `The course rounds it ${target.refs.length} times. All move.`);
    }
    if (otherEdits) lines.push("Your other course changes save too.");
    return { title: "Move " + target.label + "?", html: lines.join("<br>") };
  }

  // ---------------- waypoints (the race's own) ----------------
  const WP_NAME_MAX = 40;
  function wpCleanName(name) { return String(name == null ? "" : name).replace(/\s+/g, " ").trim().slice(0, WP_NAME_MAX); }
  function wpNextName(list) {
    const used = new Set((list || []).map((w) => w.name));
    let n = (list || []).length + 1;
    while (used.has("WP " + n)) n++;
    return "WP " + n;
  }
  // ---------------- studies as chart layers ----------------
  // A layer: {id, title, note, bounds: [[s, w], [n, e]], items, legend: [{tone, text, hollow}]}.
  // items: {t: "area", lat, lon, radius_m, tone} | {t: "dot", lat, lon, r, tone, hollow, tip, label}
  //        | {t: "rose", lat, lon, petals: [{deg, f}]} (f = share of hours / the biggest share). tone = a token name (ok, watch, accent).
  const DIR_DEG = { N: 0, NE: 45, E: 90, SE: 135, S: 180, SW: 225, W: 270, NW: 315 };
  function boundsOf(pts, padNm) {
    const ok = pts.filter(placed);
    if (!ok.length) return null;
    const lat0 = ok[0].lat, lon0 = ok[0].lon;
    let s = 90, n = -90, w = Infinity, e = -Infinity;
    for (const p of ok) {
      const lo = nearLon(lon0, p.lon);                  // one axis round the first point (dateline)
      s = Math.min(s, p.lat); n = Math.max(n, p.lat); w = Math.min(w, lo); e = Math.max(e, lo);
    }
    const dLat = (padNm || 0) / 60, dLon = dLat / Math.max(0.1, Math.cos((lat0 * Math.PI) / 180));
    return [[Math.max(-89, s - dLat), w - dLon], [Math.min(89, n + dLat), e + dLon]];
  }
  function venueLayer(study) {
    if (!study || !placed(study)) return null;
    const r = study.result || {};
    const clim = {};
    (r.climate || []).forEach((c) => { if (c && c.station) clim[c.station] = c; });
    const items = [];
    const rad = Number(study.radius_nm) || 0;
    if (rad > 0) items.push({ t: "area", lat: +study.lat, lon: +study.lon, radius_m: rad * NM, tone: "accent" });
    let roses = 0;
    (study.stations || []).forEach((s) => {
      if (!placed(s)) return;
      const c = clim[s.id];
      if (c && Array.isArray(c.rose) && c.rose.length) {
        const max = Math.max(1, ...c.rose.map((x) => x.pct || 0));
        items.push({ t: "rose", lat: +s.lat, lon: +s.lon,
          petals: c.rose.filter((x) => DIR_DEG[x.dir] != null).map((x) => ({ deg: DIR_DEG[x.dir], f: Math.max(0, (x.pct || 0) / max) })) });
        roses++;
      }
      items.push({ t: "dot", lat: +s.lat, lon: +s.lon, r: 5, tone: "ok", label: s.id,
        tip: `${s.id} ${s.name || ""}`.trim() + (c ? ": " + (c.line || "") : ". No measured wind in the window.") });
    });
    const legend = [];
    if (rad > 0) legend.push({ tone: "accent", hollow: true, text: `Study area, ${rad} nm` });
    legend.push({ tone: "ok", text: "Station" });
    if (roses) legend.push({ tone: "ok", rose: true, text: "Usual wind: longer petal = more hours from there" });
    return { id: "study-venue", title: "Venue: " + (study.name || "study"), note: r.verdict || "",
      bounds: boundsOf([{ lat: +study.lat, lon: +study.lon }].concat(study.stations || []), rad || 2), items, legend };
  }
  // tacks and gybes: a dot per turn, bigger = more time lost, hollow = not in the averages
  function manLayer(d, title) {
    const ms = ((d && d.maneuvers) || []).filter(placed);
    if (!ms.length) return null;
    const maxLoss = Math.max(1, ...ms.map((m) => (m.loss_s > 0 ? m.loss_s : 0)));
    const clock = (t) => (t == null ? "" : new Date(t * 1000).toISOString().slice(11, 19) + "Z");
    const items = ms.map((m) => {
      const loss = m.loss_s > 0 ? m.loss_s : 0;
      return { t: "dot", lat: +m.lat, lon: +m.lon, r: 5 + Math.round(9 * Math.sqrt(loss / maxLoss)),
        tone: m.type === "gybe" ? "watch" : "ok", hollow: !m.counted,
        tip: `${m.type === "gybe" ? "Gybe" : "Tack"} ${clock(m.t)}` + (m.loss_s == null ? ". Not measured." : ` · lost ${Math.round(m.loss_s)} s`) };
    });
    return { id: "study-turns", title: title || "Tacks and gybes", note: "",
      bounds: boundsOf(ms, 0.3), items,
      legend: [{ tone: "ok", text: "Tack" }, { tone: "watch", text: "Gybe" },
        { tone: "muted", text: "Bigger = more time lost" }, { tone: "muted", hollow: true, text: "Hollow = not in the averages" }] };
  }

  // ===================== the page (browser only) =====================
  const T = {
    maps: new Set(), per: typeof WeakMap !== "undefined" ? new WeakMap() : null,   // map -> {group, mgroup}
    overlays: new Map(), fit: null, base: null, view: null, lastRace: undefined,
    measure: { on: false, a: null, b: null, map: null, raf: 0 },
    move: { on: false },
    wp: { raceId: null, list: [], ok: false, loading: null, gen: 0, chain: Promise.resolve() },
  };
  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);
  const hasL = () => typeof L !== "undefined";
  function activeMap() { return typeof Shell !== "undefined" && Shell.activeMap ? Shell.activeMap() : null; }
  function tok(name, fb) {
    try { return getComputedStyle(document.documentElement).getPropertyValue("--" + name).trim() || fb; }
    catch (e) { return fb; }
  }
  function per(map) {
    let p = T.per.get(map);
    if (!p) { p = { group: null, mgroup: null }; T.per.set(map, p); }
    return p;
  }
  function alive(map) { return !!(map && map._mapPane); }          // Leaflet drops _mapPane on remove()

  // a map the chart shows: draw our layers on it and listen to taps (once per map)
  function attach(map) {
    if (!map || !hasL() || !T.per) return;
    const fresh = !T.maps.has(map);
    if (fresh) {
      T.maps.add(map);
      map.on("click", (e) => onTap(map, e));
      map.on("mousemove", (e) => onHover(map, e));
      map.on("unload", () => { T.maps.delete(map); if (T.measure.map === map) T.measure.map = null; });
      const box = map.getContainer();
      box._ctMap = map;
      if (box.id !== "optMap") bindMenu(box);           // MapView has its own menu on the route map
    }
    if (T.wp.raceId !== curRace()) wpLoad();
    if (fresh) draw(map);                    // a map we know is redrawn when something changes, not on every sync
    if (T.fit && map === activeMap()) fitTo(map, T.fit);
  }
  function curRace() { return typeof Lab !== "undefined" ? Lab.sel || null : null; }

  function draw(map) {
    if (!alive(map)) { T.maps.delete(map); return; }
    const p = per(map);
    if (p.group) { try { map.removeLayer(p.group); } catch (e) { /* map gone */ } p.group = null; }
    const layers = [];
    for (const ov of T.overlays.values()) for (const it of ov.items) { const l = item(it); if (l) layers.push(l); }
    if (T.wp.raceId === curRace()) for (const w of T.wp.list) layers.push(wpMarker(w));
    if (T.move.on && T.base && map === T.base.map) layers.push(...handles(map));
    if (!layers.length) return;
    try { p.group = L.layerGroup(layers).addTo(map); } catch (e) { p.group = null; }
  }
  function redrawAll() { for (const m of [...T.maps]) draw(m); }

  function item(it) {
    const c = tok(it.tone, "#2a9d8f"), edge = tok("bg", "#ffffff");
    if (it.t === "area") return L.circle([it.lat, it.lon], { radius: it.radius_m, color: c, weight: 2, dashArray: "6 6",
      fill: true, fillOpacity: 0.05, interactive: false });
    if (it.t === "dot") {
      const mk = L.circleMarker([it.lat, it.lon], { radius: it.r || 5, color: it.hollow ? c : edge, weight: 2,
        fillColor: c, fillOpacity: it.hollow ? 0 : 0.9 });
      if (it.tip || it.label) mk.bindTooltip(h(it.label || it.tip), { permanent: !!it.label, direction: "right", className: "ct-tip" });
      if (it.label && it.tip) mk.bindPopup(h(it.tip));
      return mk;
    }
    if (it.t === "rose") {
      const R = 30, cx = 36, half = (19 * Math.PI) / 180;
      const paths = it.petals.filter((p) => p.f > 0.02).map((p) => {
        const a = (p.deg * Math.PI) / 180, r = 6 + (R - 6) * Math.sqrt(p.f);
        const pt = (ang, rr) => (cx + rr * Math.sin(ang)).toFixed(1) + "," + (cx - rr * Math.cos(ang)).toFixed(1);
        return `<path d="M${cx},${cx} L${pt(a - half, r)} A${r.toFixed(1)},${r.toFixed(1)} 0 0 1 ${pt(a + half, r)} Z"/>`;
      }).join("");
      return L.marker([it.lat, it.lon], { interactive: false, keyboard: false,
        icon: L.divIcon({ className: "ct-rose", iconSize: [72, 72], iconAnchor: [36, 36],
          html: `<svg viewBox="0 0 72 72" width="72" height="72" aria-hidden="true">${paths}</svg>` }) });
    }
    return null;
  }

  // ---------- the bar on the chart: Measure, Move marks, the readout, the study legends ----------
  function bar() { return $("chartTools"); }
  function setRead(html) {
    const el = $("ctRead");
    if (!el) return;
    el.hidden = !html;
    el.innerHTML = html || "";
  }
  function sync() {
    const box = bar();
    if (!box) return;
    const map = activeMap();
    box.hidden = !map;
    if (T.measure.map && T.measure.map !== map) clearMeasure();
    if (map) attach(map);
    const mv = $("ctMove"), can = moveAllowed();
    if (mv) mv.hidden = !can;
    if (!can && T.move.on) setMove(false);
    paintLegend();
  }
  function paintLegend() {
    const el = $("ctLayers");
    if (!el) return;
    const list = [...T.overlays.values()];
    el.hidden = !list.length;
    if (document.body && document.body.classList) {
      const was = document.body.classList.contains("ct-has-layers");
      document.body.classList.toggle("ct-has-layers", list.length > 0);
      if (was !== list.length > 0 && typeof window !== "undefined") requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
    }
    el.innerHTML = list.map((ov) => `<div class="ct-lay">
      <div class="ct-lay-head"><b>${h(ov.title)}</b>
        <button type="button" class="ct-btn ct-hide" onclick="ChartTools.hideStudy('${h(ov.id)}')">Hide</button></div>
      ${ov.note ? `<div class="ct-note">${h(ov.note)}</div>` : ""}
      ${(ov.legend || []).map((k) => `<div class="ct-key"><i class="${k.hollow ? "hollow" : ""}${k.rose ? " rose" : ""}" style="color:var(--${h(k.tone)});background:var(--${h(k.tone)})"></i>${h(k.text)}</div>`).join("")}
    </div>`).join("");
  }

  // ---------- measure ----------
  function setMeasure(on) {
    T.measure.on = !!on;
    const b = $("ctMeasure");
    if (b) b.setAttribute("aria-pressed", String(T.measure.on));
    const chart = $("chart");
    if (chart) chart.classList.toggle("ct-measuring", T.measure.on);
    if (T.measure.on) { if (T.move.on) setMove(false); setRead("Tap the first point."); }
    else { clearMeasure(); setRead(""); }
  }
  function clearMeasure() {
    const m = T.measure.map;
    if (m && T.per) { const p = per(m); if (p.mgroup) { try { m.removeLayer(p.mgroup); } catch (e) { /* gone */ } p.mgroup = null; } }
    T.measure.a = T.measure.b = null; T.measure.map = null;
  }
  // The named points on this map that Measure snaps to: the course's start, marks, gate ends and
  // finish points (the course drawn, else the route's marks), and the race's waypoints.
  function snapPoints(map) {
    const out = [];
    let course = null;
    if (T.base && map === T.base.map) course = baseCourse() || T.base.course || null;
    if (course) dragTargets(course).forEach((t) => out.push({ name: t.label, lat: t.lat, lon: t.lon }));
    else {
      const R = typeof Opt !== "undefined" ? Opt.result : null;
      if (R && Array.isArray(R.marks) && (!R.race_id || R.race_id === curRace())) {
        R.marks.forEach((m, i) => { if (placed(m)) out.push({ name: m.name || (i === 0 ? "Start" : "Mark"), lat: m.lat, lon: m.lon }); });
      }
    }
    if (T.wp.raceId === curRace()) T.wp.list.forEach((w) => out.push({ name: w.name, lat: w.lat, lon: w.lon }));
    return out;
  }
  function snapAt(map, lat, lon) {
    try {
      const px = map.latLngToContainerPoint([lat, lon]);
      const hit = snapPoint(px, snapPoints(map), (la, lo) => map.latLngToContainerPoint([la, nearLon(lon, lo)]));
      if (hit) return { lat: hit.lat, lon: nearLon(lon, hit.lon), name: hit.name };
    } catch (e) { /* no projection yet */ }
    return { lat, lon };
  }
  function startAt(map, lat, lon) {
    if (!T.measure.on) setMeasure(true);
    clearMeasure();
    T.measure.map = map; T.measure.a = snapAt(map, lat, lon);
    drawMeasure(null);
    setRead(T.measure.a.name ? h(`From ${T.measure.a.name}. Tap the second point.`) : "Tap the second point.");
  }
  function onTap(map, e) {
    if (map !== activeMap() || !e || !e.latlng) return;
    const ll = { lat: e.latlng.lat, lon: e.latlng.lng };
    if (!T.measure.on) { if (!T.move.on) markMenu(map, ll); return; }
    if (!T.measure.a || T.measure.b || T.measure.map !== map) { startAt(map, ll.lat, ll.lon); return; }
    T.measure.b = snapAt(map, ll.lat, ll.lon);
    drawMeasure(null);
  }
  // A tap on a course mark (not a waypoint: it has its own box): a small box with Measure from here.
  function markMenu(map, ll) {
    const pts = snapPoints(map).filter((p) => !T.wp.list.some((w) => w.name === p.name && w.lat === p.lat && w.lon === p.lon));
    let hit = null;
    try { hit = snapPoint(map.latLngToContainerPoint([ll.lat, ll.lon]), pts, (la, lo) => map.latLngToContainerPoint([la, nearLon(ll.lon, lo)])); }
    catch (e) { hit = null; }
    if (!hit || !L.popup) return;
    T.tapped = hit;
    try {
      L.popup({ className: "ct-popup" }).setLatLng([hit.lat, nearLon(ll.lon, hit.lon)])
        .setContent(`<div class="ct-pop"><b>${h(hit.name)}</b><div class="ct-pop-btns">
          <button type="button" class="ghost" onclick="ChartTools.measureFromTapped()">Measure from here</button></div></div>`)
        .openOn(map);
    } catch (e) { /* map gone */ }
  }
  function onHover(map, e) {
    if (!T.measure.on || !T.measure.a || T.measure.b || T.measure.map !== map || !e || !e.latlng) return;
    const ll = { lat: e.latlng.lat, lon: e.latlng.lng };
    if (T.measure.raf) return;
    T.measure.raf = requestAnimationFrame(() => { T.measure.raf = 0; if (!T.measure.b) drawMeasure(ll); });
  }
  function drawMeasure(hover) {
    const map = T.measure.map, a = T.measure.a, b = T.measure.b || hover;
    if (!map || !a || !alive(map)) return;
    const p = per(map);
    if (p.mgroup) { try { map.removeLayer(p.mgroup); } catch (e) { /* gone */ } }
    const c = tok("accent", "#2a9d8f"), edge = tok("bg", "#ffffff");
    const pts = [L.circleMarker([a.lat, a.lon], { radius: 5, color: edge, weight: 2, fillColor: c, fillOpacity: 1, interactive: false })];
    if (b) {
      const bl = nearLon(a.lon, b.lon), m = measure(a, b), txt = measureText(a, b);
      pts.push(L.polyline([[a.lat, a.lon], [b.lat, bl]], { color: c, weight: 3, dashArray: "8 6", interactive: false }));
      const end = L.circleMarker([b.lat, bl], { radius: 5, color: edge, weight: 2, fillColor: c, fillOpacity: 1, interactive: false });
      if (m) end.bindTooltip(h(m.text), { permanent: true, direction: "right", className: "ct-tip" });
      pts.push(end);
      if (T.measure.b && m) setRead(`<b>${h(txt)}</b><span class="ct-note">Bearing is true. Tap again for a new line.</span>`);
    }
    p.mgroup = L.layerGroup(pts).addTo(map);
  }

  // ---------- move marks (Course & marks) ----------
  // the course the chart draws now, when it is the one being edited
  function baseCourse() {
    if (!T.base || T.base.ci < 0 || typeof Lab === "undefined" || !Lab.editDef) return null;
    if (Lab.editDef.race_id !== T.base.raceId || Lab.sel !== T.base.raceId) return null;
    return (Lab.editDef.courses || [])[T.base.ci] || null;
  }
  function moveAllowed() {
    if (typeof activeSec === "undefined" || activeSec !== "course") return false;
    if (!T.base || activeMap() !== T.base.map) return false;
    return dragTargets(baseCourse()).length > 0;
  }
  function setMove(on) {
    T.move.on = !!on && moveAllowed();
    const b = $("ctMove");
    if (b) b.setAttribute("aria-pressed", String(T.move.on));
    if (T.move.on) { if (T.measure.on) setMeasure(false); setRead("Drag a mark. You confirm before it saves."); }
    else if (!T.measure.on) setRead("");
    if (T.base && T.base.map) draw(T.base.map);
  }
  function handles(map) {
    const course = baseCourse();
    return dragTargets(course).map((tg) => {
      const mk = L.marker([tg.lat, tg.lon], { draggable: true, autoPan: true, keyboard: true,
        title: "Move " + tg.label, alt: "Move " + tg.label,
        icon: L.divIcon({ className: "ct-handle", iconSize: [44, 44], iconAnchor: [22, 22] }) });
      mk.on("dragend", () => confirmMove(tg, mk, T.base.ci, map));
      return mk;
    });
  }
  function keepView(map) {
    try { if (alive(map)) T.view = { center: map.getCenter(), zoom: map.getZoom() }; } catch (e) { T.view = null; }
  }
  async function confirmMove(tg, mk, ci, map) {
    const ll = mk.getLatLng();
    const to = { lat: ll.lat, lon: ll.lng }, from = { lat: tg.lat, lon: tg.lon };
    const back = () => { try { mk.setLatLng([from.lat, from.lon]); } catch (e) { /* map gone */ } };
    const def = typeof Lab !== "undefined" ? Lab.editDef : null;
    const course = baseCourse();
    if (!course || !def) { back(); return; }
    const other = typeof raceDirty === "function" && raceDirty();
    const txt = moveText(tg, from, to, other);
    const pick = await askModal(txt.title, txt.html, [
      { c: "cancel", label: "Cancel", cls: "ghost" }, { c: "save", label: "Save", cls: "primary" }], "save", "cancel");
    if (pick !== "save" || Lab.editDef !== def || activeSec !== "course" || def.courses[ci] !== course) { back(); return; }
    keepView(map);
    const undo = applyMove(course, tg, to.lat, to.lon);
    paintCourse();
    const ok = await saveCourse();
    if (!ok) {
      if (Lab.editDef === def && activeSec === "course") {
        const msg = $("courseMsg");
        if (def.courses[ci] !== course || !stillMoved(course, undo)) {   // edited while it saved: keep that
          if (msg) msg.textContent = `Not saved. ${tg.label} changed since; check it.`;
          return;
        }
        keepView(T.base && T.base.map);
        undoMove(course, undo); paintCourse();
        if (msg) msg.textContent = "Not saved. The mark is back where it was.";
      }
      return;
    }
    undoToast(`Moved ${tg.label}.`, async () => {
      if (Lab.editDef !== def || activeSec !== "course") return;      // another race or tab now
      if (def.courses[ci] !== course || !stillMoved(course, undo)) {  // edited since: keep that edit
        const msg = $("courseMsg"); if (msg) msg.textContent = `${tg.label} changed since. Not undone.`;
        setRead(h(`${tg.label} changed since. Not undone.`));
        return;
      }
      keepView(T.base && T.base.map);
      undoMove(course, undo); paintCourse();
      await saveCourse();
    });
  }

  // Shell.drawBase calls this after it draws the course before a route. ci = the course drawn
  // (-1: no course, a bare chart for a study).
  function baseDrawn(map, info) {
    T.base = { map, raceId: info ? info.raceId : null, ci: info && info.ci != null ? info.ci : -1,
      course: (info && info.course) || null };
    if (T.view && map) {
      const v = T.view; T.view = null;
      setTimeout(() => { try { if (alive(map)) map.setView(v.center, v.zoom, { animate: false }); } catch (e) { /* gone */ } }, 120);
    }
    sync();
  }

  // ---------- waypoints ----------
  function wpAllowed() { return !!curRace(); }
  // The race as stored, or null: a failed read, an error answer or anything that isn't this race's
  // definition. No write happens until a read succeeds.
  async function readRace(id) {
    try {
      const res = await apiGet("/api/races/" + encodeURIComponent(id));
      if (!res || res.ok === false) return null;
      const d = await res.json();
      return d && d.race_id === id && Array.isArray(d.courses) ? d : null;
    } catch (e) { return null; }
  }
  function wpLoad() {
    const id = curRace(), gen = ++T.wp.gen;
    T.wp.raceId = id; T.wp.list = []; T.wp.ok = false;
    T.wp.loading = (async () => {
      if (!id) return;
      const d = await readRace(id);
      if (gen !== T.wp.gen || T.wp.raceId !== id) return;              // a newer race or write meanwhile
      T.wp.ok = !!d;
      T.wp.list = (d && Array.isArray(d.waypoints)) ? d.waypoints : [];
      redrawAll();
    })();
    return T.wp.loading;
  }
  // Writes only once this race's stored list has been read. A read that failed is tried once more.
  async function wpReady(id) {
    if (T.wp.raceId !== id) await wpLoad();
    else if (T.wp.loading) await T.wp.loading;
    if (!T.wp.ok && curRace() === id) await wpLoad();
    return T.wp.ok && T.wp.raceId === id;
  }
  // every copy of the race the Lab holds takes the saved list, so no later save looks unsaved
  function wpShare(id, list) {
    const set = (d) => { if (d && d.race_id === id) { if (list.length) d.waypoints = list; else delete d.waypoints; } };
    if (typeof Lab !== "undefined") {
      set(Lab.editDef);
      if (Lab.cleanDef && Lab.editDef && Lab.editDef.race_id === id) {
        try { const c = JSON.parse(Lab.cleanDef); set(c); Lab.cleanDef = JSON.stringify(c); } catch (e) { /* keep */ }
      }
    }
    if (typeof Opt !== "undefined") set(Opt.def);
    if (typeof Shell !== "undefined" && Shell.forgetDefs) Shell.forgetDefs();
    if (typeof syncDirty === "function") syncDirty();
  }
  // One edit (add / rename / delete one waypoint) applied by the server to the list as stored, so two
  // people editing at once both keep their change. One at a time, in order. The answer is the
  // whole list as stored now. A save for a race no longer shown touches only that race's copies.
  function wpWrite(edit) {
    const id = curRace();
    if (!id) return Promise.resolve(false);
    const p = T.wp.chain.then(async () => {
      if (!(await wpReady(id))) { setRead("Couldn't read this race's waypoints. Try again."); return false; }
      let r;
      try { r = await (await apiPost("/api/races/" + encodeURIComponent(id) + "/waypoints", edit)).json(); }
      catch (e) { r = { detail: "Could not reach the Lab." }; }
      const list = r && Array.isArray(r.waypoints) ? r.waypoints : null;
      if (list) {
        wpShare(id, list);
        if (T.wp.raceId === id) {                                      // only this race's read is old now
          T.wp.gen++; T.wp.list = list; T.wp.ok = true; T.wp.loading = null; redrawAll();
        }
      }
      if (!r || !r.saved) { setRead(h("Waypoint not saved. " + ((r && r.detail) || ""))); return false; }
      return r.waypoint || true;
    });
    T.wp.chain = p.catch(() => false);
    return p;
  }

  function askName(title, value) {
    return new Promise((resolve) => {
      const el = document.createElement("div");
      el.className = "modal-back";
      el.innerHTML = `<form class="modal" role="dialog" aria-modal="true" aria-labelledby="ctNameH">
        <h3 id="ctNameH">${h(title)}</h3>
        <p><input id="ctName" class="ein ct-name" maxlength="${WP_NAME_MAX}" value="${h(value)}" aria-label="Name" autocomplete="off" enterkeyhint="done"></p>
        <div class="modal-btns"><button type="button" class="ghost" data-c="cancel">Cancel</button>
          <button type="submit" class="primary">Save</button></div></form>`;
      const done = (v) => { el.remove(); resolve(v); };
      el.addEventListener("click", (e) => { if (e.target === el || (e.target.dataset && e.target.dataset.c === "cancel")) done(null); });
      el.querySelector("form").addEventListener("submit", (e) => { e.preventDefault(); done(el.querySelector("#ctName").value); });
      document.body.appendChild(el);
      const inp = el.querySelector("#ctName"); inp.focus(); inp.select();
    });
  }
  async function wpAddAt(lat, lon) {
    if (!wpAllowed()) return;
    const id = curRace();
    const name = await askName("New waypoint", wpNextName(T.wp.list));
    if (name == null || curRace() !== id) return;
    await wpWrite({ op: "add", name: wpCleanName(name), lat: r6(lat), lon: r6(wrapLon(lon)) });
  }
  async function wpRenameId(wid) {
    const w = T.wp.list.find((x) => x.id === wid);
    if (!w) return;
    const id = curRace();
    const name = await askName("Rename waypoint", w.name);
    if (name == null || !wpCleanName(name) || curRace() !== id) return;
    await wpWrite({ op: "rename", id: wid, name: wpCleanName(name) });
  }
  async function wpDeleteId(wid) {
    const at = T.wp.list.findIndex((x) => x.id === wid);
    if (at < 0) return;
    const w = T.wp.list[at], id = curRace();
    const ok = await wpWrite({ op: "delete", id: wid });
    if (ok && typeof undoToast === "function") undoToast(`Deleted ${w.name}.`, () => {
      if (curRace() === id) wpWrite({ op: "add", id: w.id, at, name: w.name, lat: w.lat, lon: w.lon });
    });
  }
  function wpMarker(w) {
    const mk = L.marker([w.lat, w.lon], { keyboard: true, title: w.name, alt: "Waypoint " + w.name,
      icon: L.divIcon({ className: "ct-wp", iconSize: [44, 44], iconAnchor: [22, 22] }) });
    mk.bindTooltip(h(w.name), { permanent: true, direction: "right", offset: [10, 0], className: "ct-tip" });
    const wid = h(w.id);
    mk.bindPopup(`<div class="ct-pop"><b>${h(w.name)}</b><div class="ct-note">${h(ChartRead.fmtLatLon(w.lat, w.lon))}</div>
      <div class="ct-pop-btns"><button type="button" class="ghost" onclick="ChartTools.renameWp('${wid}')">Rename</button>
      <button type="button" class="ghost" onclick="ChartTools.measureFromWp('${wid}')">Measure from here</button>
      <button type="button" class="ghost" onclick="ChartTools.deleteWp('${wid}')">Delete</button></div></div>`);
    return mk;
  }
  function closePopups() { for (const m of T.maps) { try { m.closePopup(); } catch (e) { /* gone */ } } }

  // ---------- studies ----------
  function fitTo(map, b) {
    T.fit = null;
    try { map.fitBounds(b, { padding: [40, 40], maxZoom: 11 }); } catch (e) { /* no size yet */ }
  }
  function showStudy(spec) {
    if (!spec) { setRead("Nothing in this result has a position."); return false; }
    T.overlays.set(spec.id, spec);
    T.fit = spec.bounds || null;
    const map = activeMap();
    if (!map && typeof Shell !== "undefined") Shell.syncChart();     // no map yet: the course (or a bare chart) comes up
    redrawAll();
    const m = activeMap();
    if (m) attach(m);
    paintLegend();
    const chart = $("chart");
    if (chart && chart.getBoundingClientRect && chart.getBoundingClientRect().bottom < 60) chart.scrollIntoView({ block: "start" });
    return true;
  }
  function hideStudy(id) {
    T.overlays.delete(id); redrawAll(); paintLegend();
    if (!T.overlays.size && typeof Shell !== "undefined") Shell.syncChart();   // a bare chart drawn for it goes
  }
  function wantsChart() { return T.overlays.size > 0; }

  // a race switch: the study layers and the measure line belonged to the last one
  function raceChanged(id) {
    if (id === T.lastRace) return;                                    // the same race picked again
    T.lastRace = id;
    T.overlays.clear(); T.fit = null; clearMeasure();
    if (T.measure.on) setRead("Tap the first point.");
    T.wp.raceId = null; T.wp.list = []; T.wp.ok = false; T.wp.loading = null; T.wp.gen++;
    redrawAll(); paintLegend();
  }

  // ---------- the map menu on maps MapView doesn't own (the course, the Monitor) ----------
  let menuEl = null;
  function closeMenu() {
    if (menuEl) { menuEl.remove(); menuEl = null; }
    document.removeEventListener("pointerdown", outside, true);
    document.removeEventListener("keydown", escMenu, true);
  }
  function outside(e) { if (menuEl && !menuEl.contains(e.target)) closeMenu(); }
  function escMenu(e) { if (e.key === "Escape") closeMenu(); }
  function openMenu(box, x, y) {
    closeMenu();
    const map = box._ctMap;
    const items = MapHooks.menuItems(null);
    if (!items.length || !alive(map)) return false;
    const ll = map.containerPointToLatLng([x, y]);
    menuEl = document.createElement("div");
    menuEl.className = "mv-menu"; menuEl.setAttribute("role", "menu");
    menuEl.innerHTML = items.map((it) => `<button type="button" role="menuitem" data-id="${h(it.id)}">${h(it.label)}</button>`).join("");
    box.appendChild(menuEl);
    L.DomEvent.disableClickPropagation(menuEl);
    menuEl.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      closeMenu(); MapHooks.runMenuItem(b.dataset.id, ll.lat, ll.lng, null);
    }));
    const size = map.getSize();
    const p = MapHooks.placeMenu(x, y, menuEl.offsetWidth, menuEl.offsetHeight, size.x, size.y);
    menuEl.style.left = p.left + "px"; menuEl.style.top = p.top + "px";
    setTimeout(() => {
      document.addEventListener("pointerdown", outside, true);
      document.addEventListener("keydown", escMenu, true);
    }, 0);
    return true;
  }
  function bindMenu(box) {
    if (box._ctMenuBound || typeof MapHooks === "undefined") return;
    box._ctMenuBound = true;
    let heldAt = 0;
    const rel = (cx, cy) => { const r = box.getBoundingClientRect(); return [cx - r.left, cy - r.top]; };
    box.addEventListener("contextmenu", (e) => {
      if (!MapHooks.menuItems(null).length) return;
      e.preventDefault();
      if (menuEl && menuEl.contains(e.target)) return;
      if (Date.now() - heldAt < 1000) return;
      const [x, y] = rel(e.clientX, e.clientY);
      openMenu(box, x, y);
    });
    const lp = MapHooks.longPress((x, y) => { if (openMenu(box, x, y)) heldAt = Date.now(); });
    box.addEventListener("touchstart", (e) => {
      if (menuEl && menuEl.contains(e.target)) return;
      if (e.target.closest && e.target.closest(".ct-handle")) return;   // a drag, not a hold
      const t = e.touches[0]; const [x, y] = rel(t.clientX, t.clientY);
      lp.start(x, y, e.touches.length);
    }, { passive: true });
    box.addEventListener("touchmove", (e) => { const t = e.touches[0]; if (t) { const [x, y] = rel(t.clientX, t.clientY); lp.move(x, y); } }, { passive: true });
    box.addEventListener("touchend", lp.end, { passive: true });
    box.addEventListener("touchcancel", lp.end, { passive: true });
    if (hasL()) box.addEventListener("wheel", closeMenu, { passive: true });
  }

  // ---------- wiring ----------
  if (typeof MapView !== "undefined") {
    // no label: always on; it hands us the route map each time it is drawn
    MapView.addLayer("chart-tools", { build(map) { attach(map); return null; } });
  }
  if (typeof MapHooks !== "undefined") {
    MapHooks.addMenuItem("measure-from", { label: "Measure from here",
      run(lat, lon) { const m = activeMap(); if (m) startAt(m, lat, lon); } });
    MapHooks.addMenuItem("add-waypoint", { label: "Add waypoint here", when: () => wpAllowed(),
      run(lat, lon) { wpAddAt(lat, lon); } });
  }
  if (typeof document !== "undefined" && document.addEventListener) {
    document.addEventListener("DOMContentLoaded", () => {
      const m = $("ctMeasure"), mv = $("ctMove");
      if (m) m.addEventListener("click", () => setMeasure(!T.measure.on));
      if (mv) mv.addEventListener("click", () => setMove(!T.move.on));
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && T.measure.on && !document.querySelector(".modal-back")) setMeasure(false);
    });
    document.addEventListener("c4-theme", () => { redrawAll(); if (T.measure.a) drawMeasure(null); });   // map colours follow the theme
  }

  return {
    // plain logic (tests)
    fmtNm, measure, measureText, snapPoint, nearLon, dragTargets, applyMove, undoMove, stillMoved, moveText, getRef,
    wpNextName, wpCleanName, venueLayer, manLayer, boundsOf,
    // the page
    sync, attach, baseDrawn, raceChanged, showStudy, hideStudy, wantsChart, setMeasure, setMove,
    renameWp: (id) => { closePopups(); return wpRenameId(id); },
    deleteWp: (id) => { closePopups(); return wpDeleteId(id); },
    measureFromWp(id) {
      closePopups();
      const w = T.wp.list.find((x) => x.id === id), m = activeMap();
      if (w && m) startAt(m, w.lat, w.lon);
    },
    measureFromTapped() {
      closePopups();
      const p = T.tapped, m = activeMap();
      if (p && m) startAt(m, p.lat, p.lon);
    },
    _T: T,
  };
})();

if (typeof module !== "undefined" && module.exports) module.exports = ChartTools;

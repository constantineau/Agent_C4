/* shell.js — the chart-first Lab shell (redesign U2, #372).

   The Lab is one full-bleed chart with a pane on the right. The top bar (Lab menus, #372):
     [Race ▾ (races, All races, New race)]  Plan · Route · Race · Review  [Boat ▾]
   Plan, Route, Race and Review are the race's work, in order. Boat is the boat's own pages, the
   same for every race. "All races" (the race list and details) opens from the race picker. Each
   tab shows in the pane, unchanged; the pane's own tab row lists the tabs of the current area.
   The hash is still the tab id (#gameplan, #learnings, ...), so every old link and bookmark lands
   on its tab, now in its new area (AREAS); OLD_NAMES says what each old tab is called now.

   The route map (MapView, #optMap) and the Monitor map (#monMap) now draw on the chart instead of
   inside their tab. The chart shows the Monitor map in Live and the route map in the other modes;
   before any route it shows the race's course (#baseMap, drawn like Course & Marks).

   Under the chart: a scale bar, the pointer (lat/lon, and the forecast wind there on a route) and
   the number strip (the boat on the route at the route time). In the top bar: the forecast time
   slider and how old each weather model run is. The numbers come from chartread.js.

   The top part (MODES .. paneWide) is plain logic with no DOM, so node tests can load it
   (tools/lab-web/shell.test.mjs). */
"use strict";

const Shell = (function () {
  // The race's work, in order: the four buttons in the top bar.
  const MODES = [
    { id: "plan", label: "Plan", tabs: ["course", "rules", "fleet", "venue"] },
    { id: "route", label: "Route", tabs: ["gameplan", "deploy"] },
    { id: "race", label: "Race", tabs: ["monitor"] },
    { id: "review", label: "Review", tabs: ["debrief", "router"] },
  ];
  // Every area the pane shows: the modes, the boat's pages (from the Boat picker) and the race list
  // (from the race picker). A tab missing here would be unreachable.
  const AREAS = MODES.concat([
    { id: "boat", label: "Boat", tabs: ["boat", "polar", "sailchart", "learnings"] },
    { id: "races", label: "All races", tabs: ["races"] },
  ]);
  // Each tab's name in the pane. The ids are the old hashes, kept so old links still land.
  const LABELS = {
    course: "Course & marks", rules: "Rules & checklist", fleet: "Fleet", venue: "Venue & weather",
    gameplan: "Find route", deploy: "Lock in & send to boat", monitor: "Monitor",
    debrief: "Debrief", router: "Route vs real races",
    boat: "Profile & limits", polar: "Polar", sailchart: "Sail chart", learnings: "Sail settings",
    races: "All races",
  };
  // The old tab names (before #372's menus), for the redirect test and anyone looking for them.
  const OLD_NAMES = {
    races: "Races", venue: "Venue study", course: "Course & Marks", rules: "Rules & Checklist",
    fleet: "Fleet", learnings: "Learnings", sailchart: "Sail chart", gameplan: "Gameplan",
    deploy: "Lock-in & Deploy", monitor: "Monitor", debrief: "Debrief", polar: "Polar",
    router: "Router check",
  };
  // Tabs whose content is mostly the map's companion start with a narrow pane, so the chart has
  // room. The rest are long forms and tables: they start wide. The pane button flips it per tab.
  const NARROW_FIRST = new Set(["gameplan", "deploy", "monitor"]);
  // Tabs with nothing to put on the chart (#563): the chart folds away and the pane takes the
  // whole width. Every other tab keeps the chart (Course, Find route, Monitor, Debrief, Venue...).
  const NO_CHART = new Set(["rules", "fleet", "router", "boat", "polar", "sailchart", "learnings"]);
  const MODE_KEY = "c4lab.modeTab", WIDE_KEY = "c4lab.paneWide";

  // The area a tab is in (a mode, "boat" or "races").
  function modeOf(sec) {
    const m = AREAS.find((x) => x.tabs.includes(sec));
    return m ? m.id : null;
  }
  function tabsOf(mode) { const m = AREAS.find((x) => x.id === mode); return m ? m.tabs.slice() : []; }
  // The tab a mode button opens: the one last used in that mode, else its first tab.
  function tabFor(mode, last) {
    const tabs = tabsOf(mode);
    return last && tabs.includes(last[mode]) ? last[mode] : tabs[0] || null;
  }
  // Which map the chart shows in a mode.
  function chartFor(mode) { return mode === "race" ? "monMap" : "optMap"; }
  // The Monitor map shows only once it holds the picked race's boats (not the last race's).
  function monShown(mon, sel) { return !!(mon && mon.map && mon.mapRace && mon.mapRace === sel); }
  // The top picker's races: its own list, else one a tab already loaded (if its own request failed).
  function raceList(own, ...fromTabs) {
    if (own && own.length) return own;
    return fromTabs.find((l) => Array.isArray(l) && l.length) || own || null;
  }
  // Does this tab fold the chart away?
  function chartOff(sec) { return NO_CHART.has(sec); }
  // The race picker's first line when it shows no race of the list: never a blank box (#566).
  function pickerHead(n, has) {
    if (!n) return '<option value="" disabled>No race yet</option>';
    return has ? "" : '<option value="" disabled>Pick a race</option>';
  }
  // Is the pane wide for this tab? prefs = {tab: true|false} from the pane button.
  function paneWide(sec, prefs) {
    if (prefs && typeof prefs[sec] === "boolean") return prefs[sec];
    return !NARROW_FIRST.has(sec);
  }

  // ---- the page (browser only) ----
  const S = { sec: null, races: null, loading: null, show: null, baseKey: null, defs: null, pendingBoat: null };

  function load(key) {
    try { return JSON.parse(localStorage.getItem(key) || "{}") || {}; } catch (e) { return {}; }
  }
  function save(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch (e) { /* private window */ } }
  const $ = (id) => document.getElementById(id);

  // Leaflet sizes a map from its box; tell every map on the page when the chart's box changes.
  function resized() {
    if (typeof window === "undefined") return;
    requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  }

  // route() in app.js calls this once it has really entered a tab (after any unsaved-edits prompt).
  function onSection(sec) {
    const mode = modeOf(sec);
    if (!mode) return;
    S.sec = sec;
    loadRaces();                                             // the race library may have changed (or failed before)
    forgetDefs();                                            // the chart's course: fresh per tab
    const last = load(MODE_KEY); last[mode] = sec; save(MODE_KEY, last);
    document.body.dataset.mode = mode;
    document.body.dataset.sec = sec;
    const off = chartOff(sec), wasOff = document.body.dataset.chart === "off";
    document.body.dataset.chart = off ? "off" : "on";
    if (off !== wasOff) resized();                          // the maps' box came back (or went)
    document.querySelectorAll("#modes a").forEach((a) => {
      const m = a.dataset.mode, on = m === mode;
      a.classList.toggle("active", on);
      if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
      a.setAttribute("href", "#" + tabFor(m, last));
    });
    const boatLink = $("boatLink");
    if (boatLink) {
      boatLink.classList.toggle("active", mode === "boat");
      if (mode === "boat") boatLink.setAttribute("aria-current", "page"); else boatLink.removeAttribute("aria-current");
      boatLink.setAttribute("href", "#" + tabFor("boat", last));
    }
    document.querySelectorAll("#tabs a").forEach((a) => { a.hidden = a.dataset.mode !== mode; });
    const tabs = $("tabs"); if (tabs) tabs.classList.toggle("one", tabsOf(mode).length < 2);
    // a boat picked in the top bar from another area: switch to it once its page is open
    if (sec === "boat" && S.pendingBoat && typeof pickBoat === "function") {
      const id = S.pendingBoat;
      setTimeout(() => pickBoat(id), 0);
    }
    S.pendingBoat = null;
    setWide(paneWide(sec, load(WIDE_KEY)));
    syncChart();
    const pane = $("pane"); if (pane) pane.scrollTop = 0;
    paintRaces();
  }

  // Show the mode's map on the chart. The route map only while it is a route for the race picked
  // now: a race switch or a failed run leaves the placeholder, not another race's route.
  function routeShown() {
    const r = typeof Opt !== "undefined" ? Opt.result : null;
    const sel = typeof Lab !== "undefined" ? Lab.sel : null;
    return !!(r && r.available !== false && (!r.race_id || !sel || r.race_id === sel));
  }
  function syncChart() {
    const mode = document.body.dataset.mode;
    if (!mode) return;
    let show = chartOff(S.sec) ? null : chartFor(mode);   // a folded chart draws nothing (#563)
    // Course & marks shows the course being edited (marks are moved there, #388), route or not
    if (show === "optMap" && (!routeShown() || S.sec === "course")) show = "baseMap";
    if (show === "monMap" && !monShown(typeof Mon !== "undefined" ? Mon : null, typeof Lab !== "undefined" ? Lab.sel : null)) show = null;
    S.show = show;
    // the course map shows only once it holds the picked race (not the last race's, while this one loads)
    const baseReady = S.baseRace != null && typeof Lab !== "undefined" && S.baseRace === Lab.sel;
    document.querySelectorAll("#chart .chart-map").forEach((el) =>
      el.classList.toggle("on", el.id === show && (el.id !== "baseMap" || baseReady)));
    paintEmpty();
    if (show === "baseMap") drawBase(); else hideCardMap(-1);
    paintTop(); paintStrip(); paintScale(); pointer(null);
    if (typeof ChartTools !== "undefined") ChartTools.sync();   // measure, waypoints, study layers (#388)
  }

  // ---- the map before any route: the picked race's course ----
  // The race as the Lab has it now: the one being edited, else a fresh copy from the server. A copy
  // is kept only until the next tab, race pick or save (forgetDefs), so a saved course edit shows.
  // Gameplan's loaded copy is the last resort, when the server can't be reached.
  async function raceDef(id) {
    if (typeof Lab !== "undefined" && Lab.editDef && Lab.editDef.race_id === id) return Lab.editDef;
    const cache = S.defs = S.defs || {};          // this generation's cache: forgetDefs() swaps in a new one
    if (cache[id]) return cache[id];
    let d;
    try { d = await (await apiGet("/api/races/" + encodeURIComponent(id))).json(); }
    catch (e) {
      return typeof Opt !== "undefined" && Opt.def && Opt.def.race_id === id ? Opt.def : null;
    }
    if (S.defs === cache) cache[id] = d;          // forgotten meanwhile (a save): don't keep it, still draw it
    return d;
  }
  function forgetDefs() { S.defs = null; }
  function hasPositions(c) {
    const fin = ((c.finish || {}).points || []).some((p) => p && p.lat != null);
    return !!((c.start && c.start.lat != null) || (c.marks || []).some((m) => m.lat != null) || fin);
  }
  // Where a bare chart looks (#577): any position the race already has, as [lat, lon] pairs. Its
  // other courses' marks, its own waypoints, then its picked weather stations; [] when none.
  function barePoints(d) {
    const ll = (p) => (p && p.lat != null && p.lon != null && isFinite(p.lat) && isFinite(p.lon) ? [+p.lat, +p.lon] : null);
    const pts = [];
    for (const c of (d && d.courses) || []) {
      pts.push(ll(c.start));
      for (const m of c.marks || []) { pts.push(ll(m)); pts.push(m && m.lat2 != null ? ll({ lat: m.lat2, lon: m.lon2 }) : null); }
      for (const f of ((c.finish || {}).points || [])) pts.push(ll(f));
    }
    for (const w of (d && Array.isArray(d.waypoints) ? d.waypoints : [])) pts.push(ll(w));
    let out = pts.filter(Boolean);
    if (!out.length) out = ((d && d.stations && Array.isArray(d.stations.picked)) ? d.stations.picked : []).map(ll).filter(Boolean);
    return out;
  }
  // Are all these [lat, lon] points inside the view {s, w, n, e}? (a lon may be shifted by 360°
  // when the view crosses the date line)
  function inView(v, pts) {
    if (!v || !(pts || []).length) return false;
    return pts.every(([lat, lon]) => lat >= v.s && lat <= v.n
      && [lon, lon - 360, lon + 360].some((x) => x >= v.w && x <= v.e));
  }
  async function drawBase() {
    const gen = S.baseGen = (S.baseGen || 0) + 1;            // only the newest request may draw
    const id = typeof Lab !== "undefined" ? Lab.sel : null;
    const d = id ? await raceDef(id) : null;
    if (gen !== S.baseGen || S.show !== "baseMap" || (typeof Lab !== "undefined" && Lab.sel !== id)) return;   // moved on meanwhile
    const cs = (d && d.courses) || [];
    const want = typeof Opt !== "undefined" && Opt.def && Opt.def.race_id === id ? Opt.courseId : null;
    const c = cs.find((x) => x.id === want) || cs[0] || null;
    const ok = !!(c && hasPositions(c));
    // no marks placed: a bare chart anyway, so waypoints can be added and a study drawn (#388,
    // #577), around what the race already has (barePoints), else the whole world
    const bare = !ok && !!d;
    const el = $("baseMap");
    if (el) el.classList.toggle("on", ok || bare);
    S.baseRace = ok || bare ? id : null;
    // Course & Marks: the chart shows this course, so its own map in the card steps aside
    const onCourse = S.sec === "course";
    hideCardMap(ok && onCourse ? cs.indexOf(c) : -1);
    if (!ok && !bare) { paintScale(); pointer(null); return; }    // the race couldn't be read
    const st = onCourse && typeof stationPicks === "function" ? stationPicks(d) || [] : [];
    const around = ok ? null : barePoints(d);
    // a bare chart re-frames when what it looks at changes (a waypoint, another course's marks)
    const key = id + "|" + (ok ? JSON.stringify(c) : "bare" + JSON.stringify(around)) + "|" + JSON.stringify(st);
    if (key === S.baseKey && Lab._courseMaps && Lab._courseMaps.baseMap) { paintScale(); pointer(null); return; }
    S.baseKey = key;
    // the same race's bare chart, redrawn for a new point: keep the user's view while every point
    // it frames is still in sight (placing waypoints one by one doesn't make the chart jump)
    const prev = Lab._courseMaps && Lab._courseMaps.baseMap;
    let keep = null;
    if (bare && S.bareRace === id && prev) {
      try {
        const b = prev.getBounds();
        if (inView({ s: b.getSouth(), w: b.getWest(), n: b.getNorth(), e: b.getEast() }, around)) {
          keep = { center: prev.getCenter(), zoom: prev.getZoom() };
        }
      } catch (e) { keep = null; }                // gone: frame it afresh
    }
    drawCourseMap("baseMap", ok ? c : {}, st, false, bare, around);  // app.js: the Course & Marks drawing
    S.bareRace = bare ? id : null;
    const drawn = Lab._courseMaps && Lab._courseMaps.baseMap;
    if (keep && drawn) drawn.setView(keep.center, keep.zoom, { animate: false });
    bindMap(drawn);
    if (typeof ChartTools !== "undefined") ChartTools.baseDrawn(Lab._courseMaps && Lab._courseMaps.baseMap, { raceId: id, ci: ok ? cs.indexOf(c) : -1, course: ok ? c : null });
    pointer(null);
    setTimeout(paintScale, 120);
  }

  function hideCardMap(ci) {
    let tag = $("chartCourseCss");
    if (!tag) { tag = document.createElement("style"); tag.id = "chartCourseCss"; document.head.appendChild(tag); }
    tag.textContent = ci >= 0 ? `#map${ci}.coursemap { display: none; }` : "";
  }

  // ---- what the chart reads out (chartread.js) ----
  const Read = { routeMap: null, R: null, t: null, bound: typeof WeakSet !== "undefined" ? new WeakSet() : null };
  // The map the chart is showing now; null when it shows none (no leftover map from another race).
  function activeMap() {
    const el = S.show && $(S.show);
    if (!el || !el.classList.contains("on")) return null;
    if (S.show === "optMap") return Read.routeMap;
    if (S.show === "baseMap") return (typeof Lab !== "undefined" && Lab._courseMaps && Lab._courseMaps.baseMap) || null;
    if (S.show === "monMap") return (typeof Mon !== "undefined" && Mon.map) || null;
    return null;
  }
  function bindMap(map) {
    if (!map || !Read.bound || Read.bound.has(map)) return;
    Read.bound.add(map);
    map.on("mousemove click", (e) => { if (map === activeMap()) pointer(e.latlng); });
    map.on("mouseout", () => { if (map === activeMap()) pointer(null); });
    map.on("zoomend moveend resize", () => { if (map === activeMap()) paintScale(); });
  }
  // The race's own clock when it has a time zone, else this browser's.
  function fmtT(t) {
    if (t == null) return "";
    const tz = typeof optTz === "function" ? optTz() : "";
    const o = { weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false };
    try { return new Intl.DateTimeFormat([], tz ? Object.assign({ timeZone: tz }, o) : o).format(new Date(t * 1000)); }
    catch (e) { return new Intl.DateTimeFormat([], o).format(new Date(t * 1000)); }
  }
  const kn = (v) => (v == null ? "–" : v.toFixed(1) + " kn");
  function pointer(ll) {
    const el = $("chartPtr");
    if (!el) return;
    if (!ll) { el.textContent = activeMap() ? "Tap for position" : ""; return; }
    let txt = ChartRead.fmtLatLon(ll.lat, ll.lng);
    if (S.show === "optMap" && Read.R && Read.R.wind_grid) {
      const w = ChartRead.windAt(Read.R.wind_grid, Read.t, ll.lat, ll.lng);
      if (w) txt += " · wind " + Math.round(w.tws) + " kn " + ChartRead.fmtDeg(w.twd) + (Read.t != null ? " at " + fmtT(Read.t) : "");
    }
    el.textContent = txt;
  }
  function paintScale() {
    const box = $("chartScale"), map = activeMap(), bar = $("chartRead");
    if (bar) bar.hidden = !map;                              // no map, no readout bar
    if (!box) return;
    let sb = null;
    try {
      const size = map && map.getSize();
      if (size && size.x > 0) {
        const y = size.y / 2, x0 = Math.max(0, size.x / 2 - 50);
        const m = map.distance(map.containerPointToLatLng([x0, y]), map.containerPointToLatLng([x0 + 100, y])) / 100;
        sb = ChartRead.scaleBar(m, 120);
      }
    } catch (e) { sb = null; }
    box.hidden = !sb;
    if (sb) { box.querySelector("i").style.width = sb.px + "px"; box.querySelector("span").textContent = sb.label; }
  }
  // The number strip: the boat on the route at the route time.
  function paintStrip() {
    const el = $("chartStrip");
    if (!el) return;
    const st = S.show === "optMap" && Read.R && Read.t != null ? ChartRead.stripAt(Read.R, Read.t) : null;
    el.hidden = !st;
    if (!st) { el.innerHTML = ""; return; }
    const cell = (k, v) => `<div class="cs-cell"><span>${esc(k)}</span><b>${esc(v == null || v === "" ? "–" : v)}</b></div>`;
    el.innerHTML = cell("On the route", fmtT(st.t)) + cell("Speed", kn(st.sog)) + cell("TWS", kn(st.tws))
      + cell("TWD", st.twd == null ? null : ChartRead.fmtDeg(st.twd))
      + cell("TWA", st.twa == null ? null : Math.round(st.twa) + "°" + (st.side ? " " + st.side : ""))
      + cell("VMG", kn(st.vmg)) + cell("Sail", st.sail)
      + cell(st.mark ? "To " + st.mark : "To mark", st.toMarkNm == null ? null : st.toMarkNm.toFixed(1) + " nm")
      + cell("At mark", fmtT(st.eta));
  }
  // The top bar: forecast time slider and model ages, while the chart shows a route.
  function paintTop() {
    const on = S.show === "optMap" && Read.R;
    const times = on ? ((Read.R.wind_grid || {}).times || []) : [];
    const box = $("topTime"), rng = $("topRange"), lbl = $("topTimeLbl");
    if (box) box.hidden = times.length < 2;
    if (rng && times.length >= 2) {
      rng.max = String(times.length - 1);
      const k = Read.t == null ? 0 : ChartRead.frameAt(Read.R.wind_grid, Read.t);
      if (+rng.value !== k) rng.value = String(k);
      if (lbl) lbl.textContent = fmtT(times[k]);
    }
    const ages = $("modelAges");
    if (!ages) return;
    const list = on ? ChartRead.modelAges(Read.R, Date.now() / 1000) : [];
    ages.hidden = !list.length;
    // the forecast's plain name (US detail, European…), with the model + run one hover away
    const plain = (m) => (typeof modelPlain === "function" && modelPlain(m)) || m;
    ages.innerHTML = list.map((a) => `<span class="age${a.hours != null && a.hours > 12 ? " old" : ""}" title="${esc(a.model + " " + a.run + " run")}"><i></i>${esc(plain(a.model))} · ${esc(ChartRead.fmtAge(a.hours))}</span>`).join("");
  }
  function setFrame(v) { if (typeof MapView !== "undefined") MapView.setFrame(+v); }

  if (typeof MapView !== "undefined") {
    // No label: always on, no checkbox. It draws nothing; it hands the readout the map and result.
    MapView.addLayer("chart-readout", { build(map, R, info) {
      Read.routeMap = map; Read.R = R; Read.t = info ? info.t : null;
      bindMap(map); paintTop(); paintStrip(); setTimeout(paintScale, 120);
      return null;
    } });
    MapView.onTime((t, source) => {
      if (source !== "route") return;
      Read.t = t; paintTop(); paintStrip();
    });
    MapView.addMenuItem("copy-position", { label: "Copy position", run(lat, lon) {
      const txt = ChartRead.fmtLatLon(lat, lon);
      try { navigator.clipboard.writeText(txt); } catch (e) { /* no clipboard: the readout shows it */ }
      pointer({ lat, lng: lon });
    } });
  }

  // One message on an empty chart, with a link to where to fix it.
  function paintEmpty(html) {
    const empty = $("chartEmpty");
    if (!empty) return;
    const mode = document.body.dataset.mode;
    if (html == null) {
      if (S.races && !S.races.length) html = 'No race yet. <a href="#races">Add one in All races</a>.';
      else if (mode === "race") html = "No live picture yet.";
      else html = 'No route yet. <a href="#gameplan">Find one in Route</a>.';
    }
    // one inline run: a bare text node next to the link in the flex box lost its space ("yet.Find", #573)
    empty.innerHTML = "<span>" + html + "</span>";
  }

  function setWide(wide) {
    const pane = $("pane"), b = $("paneWide");
    if (!pane) return;
    const was = pane.classList.contains("wide");
    pane.classList.toggle("wide", wide);
    if (b) { b.textContent = wide ? "Narrower" : "Wider"; b.setAttribute("aria-pressed", String(wide)); }
    if (was !== wide) resized();
  }
  function toggleWide() {
    if (!S.sec) return;
    const prefs = load(WIDE_KEY);
    const wide = !paneWide(S.sec, prefs);
    prefs[S.sec] = wide; save(WIDE_KEY, prefs);
    setWide(wide);
  }

  // ---- the race picker in the top bar ----
  const ALL = "__all_races", NEW = "__new";                 // its menu items (and the Boat picker's New)
  async function loadRaces() {
    if (S.loading) return S.loading;
    S.loading = (async () => {
      try { S.races = (await (await apiGet("/api/races")).json()).races || []; S.tries = 0; }
      catch (e) {                                            // keep the last list; try again, a few times
        S.tries = (S.tries || 0) + 1;
        if (S.tries < 4) setTimeout(loadRaces, 2000 * S.tries);
      }
      S.loading = null;
      paintRaces();
      if (typeof document !== "undefined" && document.body && document.body.dataset.mode) syncChart();
    })();
    return S.loading;
  }
  function paintRaces() {
    if (typeof document === "undefined") return;
    const sel = $("shellRace");
    if (!sel) return;
    const list = raceList(S.races, typeof Lab !== "undefined" && Lab.races, typeof Opt !== "undefined" && Opt.races);
    if (!list) return;                                       // not loaded yet: stays hidden
    sel.hidden = false;                                      // also with no race: New race is in it
    document.body.classList.toggle("shell-picker", list.length > 0);   // tab pickers hide only now
    // A tab that never picks a race (the Boat pages) left the picker blank (#566): take the race
    // every other tab would show (app.js pickRace: the remembered one, else the first).
    if (typeof Lab !== "undefined" && !Lab.sel && list.length && typeof window !== "undefined"
      && typeof window.pickRace === "function") { window.pickRace(list); return; }   // repaints via raceChanged
    const cur = (typeof Lab !== "undefined" && Lab.sel) || null;
    const has = !!cur && list.some((r) => r.race_id === cur);
    sel.innerHTML = pickerHead(list.length, has)
      + list.map((r) => `<option value="${esc(r.race_id)}"${r.race_id === cur ? " selected" : ""}>${esc(r.name || r.race_id)}</option>`).join("")
      + `<option disabled>──────────</option><option value="${ALL}">All races</option><option value="${NEW}">+ New race</option>`;
    if (!has) sel.selectedIndex = 0;
    const r = has ? list.find((x) => x.race_id === cur) : null;
    sel.title = r ? r.name || r.race_id : "";                 // the whole name, if the box cuts it
  }
  // "New race": the race list, with the Add a race box in view and its first field focused.
  function newRace() {
    if (location.hash !== "#races") location.hash = "#races";
    let n = 0;
    const tick = () => {
      const el = $("ingUrl");
      if (el && S.sec === "races") {
        el.scrollIntoView({ block: "start" });
        try { el.focus({ preventScroll: true }); } catch (e) { el.focus(); }
        return;
      }
      if (++n < 40) setTimeout(tick, 100);                    // the list renders after its fetch
    };
    tick();
  }
  // rememberRace() in app.js calls this: a race picked anywhere shows here; a new one reloads the list.
  function raceChanged(id) {
    forgetDefs();
    if (typeof ChartTools !== "undefined") ChartTools.raceChanged(id);
    if (id && (!S.races || !S.races.some((r) => r.race_id === id))) loadRaces();
    else paintRaces();
    if (typeof document !== "undefined" && document.body) syncChart();
  }
  // Picking a race up here does what the tab's own race picker does, so each tab keeps its rules
  // (unsaved-edits prompt, what it clears). A tab without one just shows the new race.
  const PICKERS = {
    races: "selectRace", gameplan: "optPickRace", deploy: "depPickRace", fleet: "fleetPickRace",
    rules: "rulesPickRace", monitor: "monPickRace", debrief: "debPickRace", learnings: "learnPickRace",
    sailchart: "scPickRace",
  };
  // A race the top picker knows but a tab's cached list doesn't: give the tabs the fresh list, so
  // the tab's picker takes the pick instead of snapping back to a race it knows.
  function syncTabLists(id) {
    const fresh = S.races && S.races.some((r) => r.race_id === id) ? S.races : null;
    if (!fresh) return;
    const lack = (l) => Array.isArray(l) && !l.some((r) => r.race_id === id);
    if (typeof Lab !== "undefined" && (!Lab.races || lack(Lab.races))) Lab.races = fresh;
    if (typeof Opt !== "undefined" && lack(Opt.races)) Opt.races = fresh;
    if (typeof Dep !== "undefined" && lack(Dep.races)) Dep.races = fresh;
    if (typeof SCs !== "undefined" && lack(SCs.races)) SCs.races = fresh;
  }
  async function pickRace(id) {
    if (id === ALL || id === NEW) {
      paintRaces();                                         // the picker keeps showing the race
      if (id === NEW) newRace(); else location.hash = "#races";
      return;
    }
    if (!id || id === Lab.sel) return;
    syncTabLists(id);
    const fn = PICKERS[S.sec] && window[PICKERS[S.sec]];
    if (typeof fn === "function") { await fn(id); paintRaces(); return; }
    if (!(await confirmLeave())) { paintRaces(); return; }
    rememberRace(id); Lab.editDef = null;
    route();
  }

  // ---- the Boat picker in the top bar: the boat's own pages ----
  function paintBoats() {
    const sel = $("shellBoat");
    if (!sel || typeof Opt === "undefined" || !Opt.boats) return;
    sel.hidden = false;
    sel.innerHTML = Opt.boats.map((b) => `<option value="${esc(b.boat_id)}"${b.boat_id === Opt.activeBoat ? " selected" : ""}>${esc(b.name || b.boat_id)}</option>`).join("")
      + `<option disabled>──────────</option><option value="${NEW}">+ New boat</option>`;
    if (!Opt.boats.some((b) => b.boat_id === Opt.activeBoat)) sel.selectedIndex = -1;
  }
  // reloadBoats() in app.js calls this.
  function boatsChanged() { paintBoats(); }
  // Picking a boat opens its Profile & limits (the page of the boat's own fields) and makes it the
  // Lab's boat, through the same pickBoat as the page's own picker. In the Boat area it stays on
  // the tab and shows the new boat there.
  async function pickBoatTop(id) {
    if (id === NEW) { paintBoats(); if (typeof newBoatFromCert === "function") newBoatFromCert(); return; }
    if (!id) return;
    if (modeOf(S.sec) === "boat") {
      if (id === Opt.activeBoat) return;
      const switched = await pickBoat(id);                  // false: Stay (unsaved edits), or overtaken
      paintBoats();
      if (switched) boatSwitched();
      return;
    }
    S.pendingBoat = id === Opt.activeBoat ? null : id;
    paintBoats();                                           // until the switch lands
    location.hash = "#boat";
  }

  // The Lab's boat changed (top picker, or a New boat made and picked): an open Boat tab other than
  // Profile & limits (pickBoat repaints that one) re-reads the boat, so its edits and saves are the
  // new boat's. Call only after a switch that happened.
  function boatSwitched() {
    paintBoats();
    if (modeOf(S.sec) === "boat" && S.sec !== "boat" && typeof route === "function") route();
  }
  // route() in app.js calls this when Stay keeps the user on the tab: a boat picked in the top bar
  // for that visit is not switched later, on some other visit to Profile & limits.
  function leaveCancelled() {
    S.pendingBoat = null;
    paintBoats();
  }

  function start() {
    loadRaces();
    // guarded like Profile & limits: a startup read that lands after a boat switch is dropped
    if (typeof reloadBoatsSettled === "function") reloadBoatsSettled().catch(() => {});
    else if (typeof reloadBoats === "function") reloadBoats().catch(() => {});
    // the Monitor redraws its map every 30 s: pick up the new one for the readout and scale
    const chart = $("chart");
    if (chart) chart.addEventListener("pointermove", () => { const m = activeMap(); if (m) bindMap(m); }, { passive: true });
    setInterval(() => {
      if (document.hidden || S.show !== "monMap") return;
      bindMap(activeMap()); paintScale();
      if (typeof ChartTools !== "undefined") ChartTools.sync();   // the Monitor's new map gets the tools too
    }, 3000);
    // Gameplan's course picker changes which course the chart shows before a route
    document.addEventListener("change", (e) => { if (e.target && e.target.id === "optCourse") syncChart(); });
  }

  return { chartOff, pickerHead, barePoints, inView, syncTabLists, MODES, AREAS, LABELS, OLD_NAMES, modeOf, tabsOf, tabFor, chartFor, paneWide, monShown, raceList,
    onSection, syncChart, toggleWide, activeMap, pickRace, raceChanged, loadRaces, setFrame, start, raceDef, forgetDefs,
    boatsChanged, pickBoatTop, newRace, leaveCancelled, boatSwitched };
})();

if (typeof module !== "undefined" && module.exports) module.exports = Shell;

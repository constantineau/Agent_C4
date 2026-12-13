/* shell.js — the chart-first Lab shell (redesign U2, #372).

   The Lab is one full-bleed chart with a pane on the right. The top bar has the race picker and
   four modes: Prep, Route, Live, Debrief. Each of the old tabs now lives in one mode and shows in
   the pane, unchanged; the pane's own tab row lists the tabs of the current mode. Routing is still
   the hash (#gameplan etc.), so every old link and bookmark lands in the right mode and pane.

   The route map (MapView, #optMap) and the Monitor map (#monMap) now draw on the chart instead of
   inside their tab. The chart shows the Monitor map in Live and the route map in the other modes.

   The top part (MODES .. paneWide) is plain logic with no DOM, so node tests can load it
   (tools/lab-web/shell.test.mjs). */
"use strict";

const Shell = (function () {
  // Every tab of the old top row, in its mode. A tab missing here would be unreachable.
  const MODES = [
    { id: "prep", label: "Prep", tabs: ["races", "venue", "course", "rules", "fleet", "learnings", "sailchart"] },
    { id: "route", label: "Route", tabs: ["gameplan", "deploy"] },
    { id: "live", label: "Live", tabs: ["monitor"] },
    { id: "debrief", label: "Debrief", tabs: ["debrief", "polar", "router"] },
  ];
  // Tabs whose content is mostly the map's companion start with a narrow pane, so the chart has
  // room. The rest are long forms and tables: they start wide. The pane button flips it per tab.
  const NARROW_FIRST = new Set(["gameplan", "deploy", "monitor"]);
  const MODE_KEY = "c4lab.modeTab", WIDE_KEY = "c4lab.paneWide";

  function modeOf(sec) {
    const m = MODES.find((x) => x.tabs.includes(sec));
    return m ? m.id : null;
  }
  function tabsOf(mode) { const m = MODES.find((x) => x.id === mode); return m ? m.tabs.slice() : []; }
  // The tab a mode button opens: the one last used in that mode, else its first tab.
  function tabFor(mode, last) {
    const tabs = tabsOf(mode);
    return last && tabs.includes(last[mode]) ? last[mode] : tabs[0] || null;
  }
  // Which map the chart shows in a mode.
  function chartFor(mode) { return mode === "live" ? "monMap" : "optMap"; }
  // The Monitor map shows only once it holds the picked race's boats (not the last race's).
  function monShown(mon, sel) { return !!(mon && mon.map && mon.mapRace && mon.mapRace === sel); }
  // The top picker's races: its own list, else one a tab already loaded (if its own request failed).
  function raceList(own, ...fromTabs) {
    if (own && own.length) return own;
    return fromTabs.find((l) => Array.isArray(l) && l.length) || own || null;
  }
  // Is the pane wide for this tab? prefs = {tab: true|false} from the pane button.
  function paneWide(sec, prefs) {
    if (prefs && typeof prefs[sec] === "boolean") return prefs[sec];
    return !NARROW_FIRST.has(sec);
  }

  // ---- the page (browser only) ----
  const S = { sec: null, races: null, loading: null };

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
    const last = load(MODE_KEY); last[mode] = sec; save(MODE_KEY, last);
    document.body.dataset.mode = mode;
    document.body.dataset.sec = sec;
    document.querySelectorAll("#modes a").forEach((a) => {
      const m = a.dataset.mode, on = m === mode;
      a.classList.toggle("active", on);
      if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
      a.setAttribute("href", "#" + tabFor(m, last));
    });
    document.querySelectorAll("#tabs a").forEach((a) => { a.hidden = a.dataset.mode !== mode; });
    const tabs = $("tabs"); if (tabs) tabs.classList.toggle("one", tabsOf(mode).length < 2);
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
    let show = chartFor(mode);
    if (show === "optMap" && !routeShown()) show = null;
    if (show === "monMap" && !monShown(typeof Mon !== "undefined" ? Mon : null, typeof Lab !== "undefined" ? Lab.sel : null)) show = null;
    document.querySelectorAll("#chart .chart-map").forEach((el) => el.classList.toggle("on", el.id === show));
    paintEmpty();
  }

  // One message on an empty chart, with a link to where to fix it.
  function paintEmpty(html) {
    const empty = $("chartEmpty");
    if (!empty) return;
    const mode = document.body.dataset.mode;
    if (html == null) {
      if (S.races && !S.races.length) html = 'No race yet. <a href="#races">Add one in Races</a>.';
      else if (mode === "live") html = "No live picture yet.";
      else html = 'No route yet. <a href="#gameplan">Find one in Gameplan</a>.';
    }
    empty.innerHTML = html;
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
    const list = raceList(S.races, typeof Lab !== "undefined" && Lab.races, typeof Opt !== "undefined" && Opt.races) || [];
    sel.hidden = !list.length;
    document.body.classList.toggle("shell-picker", list.length > 0);   // tab pickers hide only now
    const cur = (typeof Lab !== "undefined" && Lab.sel) || null;
    sel.innerHTML = list.map((r) => `<option value="${esc(r.race_id)}"${r.race_id === cur ? " selected" : ""}>${esc(r.name || r.race_id)}</option>`).join("");
    if (cur && !list.some((r) => r.race_id === cur)) sel.selectedIndex = -1;
  }
  // rememberRace() in app.js calls this: a race picked anywhere shows here; a new one reloads the list.
  function raceChanged(id) {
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
    if (!id || id === Lab.sel) return;
    syncTabLists(id);
    const fn = PICKERS[S.sec] && window[PICKERS[S.sec]];
    if (typeof fn === "function") { await fn(id); paintRaces(); return; }
    if (!(await confirmLeave())) { paintRaces(); return; }
    rememberRace(id); Lab.editDef = null;
    route();
  }

  function start() { loadRaces(); }

  return { syncTabLists, MODES, modeOf, tabsOf, tabFor, chartFor, paneWide, monShown, raceList, onSection, syncChart, toggleWide,
    pickRace, raceChanged, loadRaces, start };
})();

if (typeof module !== "undefined" && module.exports) module.exports = Shell;

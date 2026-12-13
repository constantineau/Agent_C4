/* C4 Performance Lab shell — shared team login, hash-routed sections, the Races library +
   RaceDefinition review view + dual-input ingestion (URL / paste-link / upload → Opus → review →
   save). Vanilla JS, no build. */
"use strict";

const Lab = { token: sessionStorage.getItem("c4lab.token") || null,
  races: null, sel: null, sources: [], draft: null,
  editDef: null, editVal: null, isDraft: false };

/* ---------- editable-field binding (the review form writes straight into Lab.editDef) ----------
   Text/select/checkbox edits write in place via eset() with NO repaint, so focus + scroll are
   never lost mid-type; only structural changes (add/remove a row) or Save/Approve repaint. */
const REQ_CATEGORIES = ["safety", "structural", "crew_safety", "navigation", "communications",
  "registration", "procedure", "reporting", "environmental", "rules"];
const REQ_PHASES = ["pre_entry", "pre_start", "start", "in_race", "at_gate", "at_finish", "post_race"];
const TRIGGER_TYPES = ["none", "time", "event", "location"];

function eset(path, value) {
  const parts = path.split(".");
  let o = Lab.editDef;
  for (let i = 0; i < parts.length - 1 && o != null; i++) {
    const k = parts[i]; o = o[/^\d+$/.test(k) ? +k : k];
  }
  if (o != null) o[parts[parts.length - 1]] = value;
}
function esetNum(path, raw) {
  const t = String(raw).trim();
  if (t === "") return eset(path, null);
  const v = Number(t); if (!Number.isNaN(v)) eset(path, v);
}
const attr = (s) => esc(s).replace(/'/g, "&#39;");
function ein(path, val, ph, cls) {
  return `<input class="ein${cls ? " " + cls : ""}" value="${attr(val == null ? "" : val)}" placeholder="${attr(ph || "")}"
    oninput="eset('${path}', this.value)">`;
}
function enm(path, val, ph) {
  return `<input class="ein num" value="${esc(val)}" placeholder="${attr(ph || "")}"
    inputmode="decimal" oninput="esetNum('${path}', this.value)">`;
}
function etxt(path, val, ph) {
  return `<textarea class="ein ta" placeholder="${attr(ph || "")}"
    oninput="eset('${path}', this.value); growTa(this)">${esc(val == null ? "" : val)}</textarea>`;
}
// Grow a review textarea to fit its text, so nothing is cut off (#105 G46). Skips hidden ones
// (scrollHeight 0) so they don't collapse.
function growTa(el) {
  el.style.height = "auto";
  if (el.scrollHeight) el.style.height = (el.scrollHeight + el.offsetHeight - el.clientHeight) + "px";
}
function growAllTa() { document.querySelectorAll("textarea.ein.ta").forEach(growTa); }
window.addEventListener("resize", () => requestAnimationFrame(growAllTa));
function esel(path, val, opts) {
  return `<select class="esel" onchange="eset('${path}', this.value)">` +
    opts.map((o) => `<option ${o === val ? "selected" : ""} value="${attr(o)}">${esc(o)}</option>`).join("") +
    `</select>`;
}
function etri(path, val) {   /* yes / no / unknown tri-state for tracker_permitted etc. */
  const cur = val === true ? "yes" : val === false ? "no" : "unknown";
  return `<select class="esel" onchange="eset('${path}', this.value==='yes'?true:this.value==='no'?false:null)">` +
    ["unknown", "yes", "no"].map((o) => `<option ${o === cur ? "selected" : ""}>${o}</option>`).join("") + `</select>`;
}
function echk(path, val, label) {
  return `<label class="echk"><input type="checkbox" ${val ? "checked" : ""}
    onchange="eset('${path}', this.checked)"> ${esc(label)}</label>`;
}

const PHASE_ORDER = ["pre_entry", "pre_start", "start", "in_race", "at_gate", "at_finish", "post_race"];
const PHASE_LABEL = {
  pre_entry: "Before entry", pre_start: "Pre-start / registration", start: "Start",
  in_race: "While racing", at_gate: "At the gate", at_finish: "At the finish", post_race: "Post-race",
};
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
/* "?" toggle: keeps a hint short and puts the how-it-works detail one tap away. `html` is trusted
   markup written in this file (never data). The button is a 44px touch target; preventDefault so a
   tap inside a <summary> doesn't also open/close the <details>. Not for use inside a <label>. */
function qhelp(html) {
  return `<span class="qh"><button type="button" class="ghost qh-btn" aria-expanded="false" aria-label="More detail"
    onclick="qhToggle(event, this)"><span aria-hidden="true">?</span></button><span class="qh-txt" hidden>${html}</span></span>`;
}
function qhToggle(ev, b) {
  ev.preventDefault(); ev.stopPropagation();
  const t = b.nextElementSibling, open = t.hidden;
  t.hidden = !open; b.setAttribute("aria-expanded", String(open));
}

/* ---------- auth + api ---------- */
async function unlock() {
  const err = document.getElementById("gateErr");
  const pw = document.getElementById("pw").value.trim();
  if (!pw) { err.textContent = "Enter the team password."; return; }
  err.textContent = "Checking…";
  try {
    const res = await fetch("/api/auth", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: pw }) });
    if (!res.ok) { err.textContent = "Wrong team password."; return; }
    Lab.token = (await res.json()).token;
    sessionStorage.setItem("c4lab.token", Lab.token);
    document.getElementById("gate").style.display = "none";
    start();
  } catch (e) { err.textContent = "Can't reach the Lab. Try again."; }
}
function logout() { sessionStorage.removeItem("c4lab.token"); Lab.token = null; location.reload(); }

/* One race for every tab: picking a race anywhere makes it the race on Races, Fleet, Rules,
   Gameplan, Deploy, Monitor, Debrief and Learnings, and a reload keeps it (this browser only). */
const RACE_KEY = "c4lab.race";
function rememberRace(id) {
  Lab.sel = id;
  try { if (id) localStorage.setItem(RACE_KEY, id); } catch (e) { /* private window: this visit only */ }
}
// The race a tab should show from `list`: the one picked anywhere, else the remembered one, else the
// tab's own, else the first.
function pickRace(list, own) {
  const has = (id) => !!id && (list || []).some((r) => r.race_id === id);
  let saved = null;
  try { saved = localStorage.getItem(RACE_KEY); } catch (e) { saved = null; }
  const id = [Lab.sel, saved, own].find(has) || ((list || [])[0] || {}).race_id || null;
  if (id && id !== Lab.sel) rememberRace(id);
  return id;
}
/* Show / Hide the typed password (#106 G99): easy to mistype on an iPad keyboard. */
function pwToggle() {
  const pw = document.getElementById("pw"), b = document.getElementById("pwShow");
  const show = pw.type === "password";
  pw.type = show ? "text" : "password";
  b.textContent = show ? "Hide" : "Show";
  b.setAttribute("aria-pressed", String(show));
  pw.focus();
}
async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers, Lab.token ? { Authorization: "Bearer " + Lab.token } : {});
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  if (res.status === 401) { logout(); throw new Error("unauthorized"); }
  return res;
}
const apiGet = (p) => api(p);
const apiPost = (p, body) => api(p, { method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body) });
/* Parse a response as JSON, but turn an HTML error page (a gateway 502/504 timeout — what you get
   when a long route/weather download outlives the proxy) into a clear message instead of a raw
   "Unexpected token '<'" JSON SyntaxError. */
async function jsonOrFriendly(res) {
  const txt = await res.text();
  try { return JSON.parse(txt); } catch (e) {
    if (res.status === 502 || res.status === 504 || /^\s*</.test(txt))
      throw new Error("timed out. A weather source is slow. Uncheck ECMWF and try again.");
    throw new Error(`server error ${res.status}${res.statusText ? " " + res.statusText : ""}`);
  }
}
function boot() {
  watchWebVersion();
  if (Lab.token) { document.getElementById("gate").style.display = "none"; start(); }
}
window.addEventListener("DOMContentLoaded", boot);

/* ---------- new version after a deploy (#325) ----------
   The Lab's /api/health says which web build it serves. A tab notes it when it loads (the shell is
   no-cache, so what loaded is what the server had), checks again every 5 min and when the tab comes
   back, and shows "New version. Reload" once it changes. Not while a route or playbook is running:
   the bar waits until it's done. */
const WebVer = { loaded: null };
function webVersionStep(loaded, now, busy) {
  if (!now) return { loaded, show: false };
  if (!loaded) return { loaded: now, show: false };
  return { loaded, show: now !== loaded && !busy };
}
async function checkWebVersion() {
  let now = null;
  try { now = (await (await fetch("/api/health", { cache: "no-store" })).json()).web || null; } catch (e) { return; }
  const busy = !!(Opt.running || Pb.running);
  const st = webVersionStep(WebVer.loaded, now, busy);
  WebVer.loaded = st.loaded;
  const bar = document.getElementById("verbar");
  // hidden again while a route or playbook runs (a click would drop it), back on the next check
  if (bar) bar.hidden = !st.show;
}
// a route or playbook job starts: no reload bar while it runs; it ends: look again at once
function jobWebVersion(running) {
  const bar = document.getElementById("verbar");
  if (running) { if (bar) bar.hidden = true; } else checkWebVersion();
}
function watchWebVersion() {
  checkWebVersion();
  setInterval(checkWebVersion, 5 * 60 * 1000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) checkWebVersion(); });
  window.addEventListener("focus", checkWebVersion);
}

/* ---------- router ---------- */
function start() { window.addEventListener("hashchange", route); route(); }
// The section currently being viewed. Async renderers fetch then paint #view; if the user switched
// tabs mid-fetch the late paint would land in the wrong tab — so each renderer checks stale() after
// its awaits before writing.
let activeSec = "";
const stale = (s) => activeSec !== s;
let routeHash = "", routeAsking = false;   // the hash being shown; true while the unsaved prompt is up
async function route() {
  if (!location.hash) history.replaceState(null, "", "#races");   // so a later click on Races is a no-op, not a reload
  const target = location.hash;
  // Leaving a tab with unsaved edits: put the old hash back (replaceState fires no hashchange) and ask
  // first — Save / Discard / Stay — instead of the next renderer silently refetching over them.
  if (routeAsking) { history.replaceState(null, "", routeHash); return; }   // Back/Forward under the prompt
  if (routeHash && target !== routeHash) {
    routeAsking = true;
    history.replaceState(null, "", routeHash);
    const ok = await confirmLeave();   // settles pending saves first; asks only if still dirty
    routeAsking = false;
    if (!ok) { history.replaceState(null, "", routeHash); return; }
    history.replaceState(null, "", target);
  }
  // The Undo toast belongs to the tab it was offered on: hide it once we really leave, not when
  // a click is answered with Stay (#270).
  if (target !== routeHash) hideUndoToast();
  routeHash = target;
  const sec = target.slice(1);
  activeSec = sec;
  syncDirty();   // the bar + markers belong to the tab being entered
  document.querySelectorAll("#tabs a").forEach((a) =>
    a.classList.toggle("active", a.getAttribute("href") === "#" + sec));
  keepTabVisible(document.querySelector("#tabs a.active"));
  if (sec === "races") return renderRaces();
  if (sec === "course") return renderCourse();
  if (sec === "gameplan") return renderGameplan();
  if (sec === "deploy") return renderDeploy();
  if (sec === "fleet") return renderFleet();
  if (sec === "rules") return renderRules();
  if (sec === "learnings") return renderLearnings();
  if (sec === "monitor") return renderMonitor();
  if (sec === "debrief") return renderDebrief();
  if (sec === "polar") return renderPolar();
  if (sec === "venue") return renderVenueStudy();
  if (sec === "router") return renderValsuite();     // #418 router check (valsuite.js)
  if (sec === "sailchart") return renderSailChart();  // #501 sail chart (sailchart.js)
  location.hash = "#races";          // unknown route → the library
}
// The tab row scrolls sideways when it doesn't fit (iPad upright): bring the selected tab into view.
// Scrolls only the row itself (not scrollIntoView, which can also move the page).
function keepTabVisible(a) {
  const row = a && a.parentElement;
  if (!row || row.scrollWidth <= row.clientWidth) return;
  const r = row.getBoundingClientRect(), t = a.getBoundingClientRect(), pad = 24;
  if (t.left < r.left) row.scrollLeft -= r.left - t.left + pad;
  else if (t.right > r.right) row.scrollLeft += t.right - r.right + pad;
}
window.addEventListener("resize", () => keepTabVisible(document.querySelector("#tabs a.active")));
const clone = (o) => JSON.parse(JSON.stringify(o));

/* ---------- unsaved edits — ONE mechanism for every form that holds edits (DIRTY_SOURCES) ----------
   Races, Course, Rules, Fleet and Learnings all edit the same in-memory RaceDefinition. markClean()
   snapshots it right after a load or a successful save; it is dirty when it no longer matches the
   snapshot (or is an unsaved ingest draft). While dirty: a fixed Save bar sits at the bottom of the
   screen (no scrolling to the end of a long page), the tab gets a ● marker, and leaving the tab,
   switching race or closing the page asks first. EDIT_SAVE maps each editing tab to its own save (so
   its normalisation + messages still apply); every save returns true/false and calls markClean(). */
const EDIT_SAVE = {
  races: () => (Lab.isDraft ? saveDraft() : detailSave()),
  course: () => saveCourse(),
  rules: () => rulesSave(),
  fleet: () => fleetSave(),
  learnings: () => learnSaveNotes(),
};
// snap = the JSON a save actually sent (taken before the await), so an edit typed while the request
// is in flight stays dirty; omitted = the editor as it is now (right after a load).
function markClean(snap) {
  Lab.cleanDef = snap !== undefined ? withOverrides(snap) : (Lab.editDef ? JSON.stringify(Lab.editDef) : null);
  syncDirty();
}
// Chart overrides are the server's (only its chart-override route changes them; every other save
// keeps the stored ones, #242): a save sent before an override landed mustn't make it look unsaved.
function withOverrides(snap) {
  if (!snap || !Lab.editDef) return snap;
  try {
    const b = JSON.parse(snap);
    if (b.race_id !== Lab.editDef.race_id) return snap;
    const have = {};
    for (const c of Lab.editDef.courses || []) have[c.id] = c.chart_overrides;
    for (const c of b.courses || []) {
      if (!(c.id in have)) continue;
      if (have[c.id]) c.chart_overrides = have[c.id]; else delete c.chart_overrides;
    }
    // the weather-station picks are the server's too (only their own route changes them)
    if (Lab.editDef.stations) b.stations = Lab.editDef.stations; else delete b.stations;
    return JSON.stringify(b);
  } catch (e) { return snap; }
}
// After a save resolves: only re-baseline if the same definition is still in the editor (the user
// may have switched race or discarded while the request was in flight).
// A save may clear imported ratings that no longer match their boat's column (#311, server side).
// The fixes belong to what was SENT: the baseline is the sent copy with them applied, and the editor
// takes a fixed number only where that boat's number is unchanged since the send, so an edit made
// while the save was in flight survives (and still shows as unsaved).
// each number moves with its column tag: if either changed since the send, both are kept
const _RATING_PAIRS = [["rating", "rating_col"], ["tod_allowance", "tod_col"]];
function _takeRatingFix(cur, sent, fixed) {
  if (!cur || !sent || !fixed) return;
  _RATING_PAIRS.forEach((pair) => {
    if (pair.some((k) => JSON.stringify(cur[k]) !== JSON.stringify(sent[k]))) return;   // edited: keep
    pair.forEach((k) => { if (fixed[k] === undefined) delete cur[k]; else cur[k] = fixed[k]; });
  });
}
function markSaved(snap, ed) {
  const fix = Lab.ratingFix; Lab.ratingFix = null;
  if (Lab.editDef !== ed) return;
  if (fix) {
    const sent = JSON.parse(snap);
    const fixedSent = Object.assign({}, sent, { fleet: fix.fleet, own: fix.own });
    const sameBoat = (a, b) => a && b && (a.boat || "") === (b.boat || "") && (a.sail || "") === (b.sail || "");
    (ed.fleet || []).forEach((e, i) => {
      const s = (sent.fleet || [])[i], f = (fix.fleet || [])[i];
      if (sameBoat(e, s) && sameBoat(s, f)) _takeRatingFix(e, s, f);
    });
    if (ed.own) _takeRatingFix(ed.own, sent.own || {}, fix.own || {});
    snap = JSON.stringify(fixedSent);
  }
  markClean(snap);
}
// Every RaceDefinition write goes through one queue: two overlapping saves (bar + in-page button)
// then persist and resolve in the order they were sent, so the last baseline set is what's on disk.
let saveChain = Promise.resolve();
function queueDef(fn) {
  const p = saveChain.then(fn);
  saveChain = p.catch(() => {});
  return p;
}
const postDef = (path, body) => queueDef(() => apiPost(path, body).then((r) => r.json()).then((r) => {
  Lab.ratingFix = (r && r.rating_fixes) || null;   // applied by the caller's markSaved
  return r;
}));
// Wait out any save still in flight (and its handler's repaint) before leaving or discarding, so a
// late response can't repaint another tab or persist edits the user just threw away.
async function settleSaves() {
  let c;
  do { c = saveChain; await c; await new Promise((r) => setTimeout(r, 0)); } while (c !== saveChain);
}
// The race definition as a dirty source: edited on the EDIT_SAVE tabs, saved by that tab's own save.
function raceDirty() {
  if (!EDIT_SAVE[activeSec] || !Lab.editDef) return false;
  return Lab.isDraft || JSON.stringify(Lab.editDef) !== Lab.cleanDef;
}
function discardRaceEdits() {
  if (Lab.isDraft) { Lab.draft = null; Lab.isDraft = false; Lab.editDef = null; Lab.editVal = null; }
  else Lab.editDef = Lab.cleanDef ? JSON.parse(Lab.cleanDef) : null;
  markClean();
}
// Everything on a tab that can hold unsaved edits. Each source: the tabs it lives on, dirty(), a label
// for the bar/prompt, save() → true/false (its own normalisation + messages), discard(). The Save bar,
// the ● marker, the leave prompt and beforeunload are driven by ALL of them — the bar's Save saves every
// dirty one, Discard drops every dirty one, so no form's edits are silently left behind.
const DIRTY_SOURCES = [
  { tabs: Object.keys(EDIT_SAVE), dirty: raceDirty,
    label: () => (Lab.editDef && (Lab.editDef.name || Lab.editDef.race_id)) || "this race",
    save: () => EDIT_SAVE[activeSec](), discard: discardRaceEdits },
  // the boat model's crew thresholds (jib change-downs, Code 0, reefs) — not part of any race
  { tabs: ["learnings", "gameplan"], dirty: () => bmDirty(), label: () => "boat model",
    save: () => saveBoatModel(), discard: () => bmDiscard() },
  // the boat's sail chart shapes (#501, sailchart.js), saved by their own route
  { tabs: ["sailchart"], dirty: () => scDirty(), label: () => "sail chart",
    save: () => scSave(), discard: () => scDiscard() },
  // the race's weather-station ticks (Races > Weather stations), saved by their own route
  { tabs: ["races"], dirty: () => stDirty(), label: () => "weather stations",
    save: () => stSave(false), discard: () => stDiscard() },
];
const dirtySources = () => DIRTY_SOURCES.filter((s) => s.tabs.includes(activeSec) && s.dirty());
function editDirty() { return dirtySources().length > 0; }
// Save every dirty source in turn; stop at the first failure (its message is on the page).
async function saveDirty() {
  for (const s of dirtySources()) { if ((await s.save()) !== true) return false; }
  return true;
}
function discardEdits() { dirtySources().forEach((s) => s.discard()); syncDirty(); }
// "Fastnet" / "Fastnet and boat model" — what the bar and the leave prompt name.
const dirtyLabels = (srcs) => srcs.map((s) => s.label());
const onlyDraft = (srcs) => Lab.isDraft && srcs.length === 1 && srcs[0].dirty === raceDirty;
// → true when it's OK to replace/drop the edits (clean, saved, or discarded); false = stay put.
async function confirmLeave() {
  await settleSaves();
  if (!editDirty()) return true;
  const choice = await askUnsaved();
  if (choice === "save") {
    if ((await saveDirty()) !== true) return false;
    return editDirty() ? confirmLeave() : true;   // edited again while the save ran → ask again
  }
  if (choice === "discard") { discardEdits(); return true; }
  return false;
}
// A small in-page dialog (big touch targets — native confirm() is tiny on an iPad). buttons =
// [{c, label, cls}]; resolves with the clicked c, or `dismiss` for a tap outside the box.
function askModal(title, bodyHtml, buttons, focus, dismiss) {
  return new Promise((resolve) => {
    const el = document.createElement("div");
    el.className = "modal-back";
    el.innerHTML = `<div class="modal" role="alertdialog" aria-modal="true" aria-labelledby="modalH">
      <h3 id="modalH">${esc(title)}</h3><p>${bodyHtml}</p>
      <div class="modal-btns">${buttons.map((b) =>
        `<button class="${b.cls}" data-c="${b.c}">${esc(b.label)}</button>`).join("")}</div></div>`;
    el.addEventListener("click", (e) => {
      const c = e.target.dataset ? e.target.dataset.c : null;
      if (!c && e.target !== el) return;
      el.remove(); resolve(c || dismiss);
    });
    document.body.appendChild(el);
    el.querySelector(`[data-c=${focus}]`).focus();
  });
}
// "Removed X · Undo" for one-tap ✕ removals (#96 G19, #105 G50). undo() puts the item back; the
// caller checks it still applies. The toast closes after 8 s or when the tab changes.
let undoTimer = 0;
function undoToast(text, undo) {
  let el = document.getElementById("undoToast");
  if (!el) {
    el = document.createElement("div");
    el.id = "undoToast"; el.className = "undo-toast"; el.setAttribute("role", "status");
    document.body.appendChild(el);
  }
  el.innerHTML = `<span>${esc(text)}</span><button type="button" class="ghost">Undo</button>`;
  el.hidden = false;
  clearTimeout(undoTimer);
  undoTimer = setTimeout(() => { el.hidden = true; }, 8000);
  el.querySelector("button").onclick = () => { el.hidden = true; clearTimeout(undoTimer); undo(); };
}
function hideUndoToast() {
  const el = document.getElementById("undoToast");
  if (el) el.hidden = true;
  clearTimeout(undoTimer);
}
// Empty state for the tabs that need a race: links to Races (#96 G60, #97 G66, #104 G94).
function noRaceYet() { return '<div class="placeholder">No race yet. <a href="#races">Add one in Races</a>.</div>'; }
function askUnsaved() {
  const srcs = dirtySources(), names = dirtyLabels(srcs).map((n) => `<b>${esc(n)}</b>`).join(" and ");
  const body = onlyDraft(srcs) ? `The draft ${names} is not saved.`
    : `Your changes to ${names} are not saved.`;
  return askModal("Unsaved changes", body, [
    { c: "stay", label: "Stay here", cls: "ghost" },
    { c: "discard", label: "Discard", cls: "ghost danger" },
    { c: "save", label: "Save", cls: "primary" }], "save", "stay");
}
// Repaint the Save bar + the tab marker. Cheap enough to run after every input (rAF-coalesced).
let dirtyRaf = 0, savebarNote = "", savebarTimer = 0;
function syncDirty() {
  const bar = document.getElementById("savebar");
  if (!bar) return;
  const srcs = dirtySources(), dirty = srcs.length > 0;
  const show = dirty || !!savebarNote;
  bar.hidden = !show;
  bar.classList.toggle("ok", !dirty && !!savebarNote);
  document.body.classList.toggle("has-savebar", show);
  document.body.classList.toggle("is-dirty", dirty);   // drives the in-page .if-dirty / .if-clean markers
  document.querySelectorAll("#tabs a").forEach((a) =>
    a.classList.toggle("dirty", dirty && a.getAttribute("href") === "#" + activeSec));
  document.getElementById("savebarText").textContent = dirty
    ? (onlyDraft(srcs) ? "Draft not saved" : "Unsaved changes") + " — " + dirtyLabels(srcs).join(" + ")
    : savebarNote;
  document.getElementById("savebarBtns").hidden = !dirty;
}
function queueSyncDirty() { if (!dirtyRaf) dirtyRaf = requestAnimationFrame(() => { dirtyRaf = 0; syncDirty(); }); }
["input", "change", "click"].forEach((t) => document.addEventListener(t, queueSyncDirty, true));
window.addEventListener("beforeunload", (e) => { if (editDirty()) { e.preventDefault(); e.returnValue = ""; } });
function flashSavebar(note) {
  savebarNote = note; clearTimeout(savebarTimer);
  savebarTimer = setTimeout(() => { savebarNote = ""; syncDirty(); }, 2500);
  syncDirty();
}
async function savebarSave() {
  const btn = document.getElementById("savebarSave");
  if (!editDirty()) return;
  btn.disabled = true; btn.textContent = "Saving…";
  let ok = false;
  try { ok = (await saveDirty()) === true; } catch (e) { ok = false; }
  btn.disabled = false; btn.textContent = "Save";
  if (ok) flashSavebar("Saved ✓");
  else { document.getElementById("savebarText").textContent = "Save failed. See the message on the page."; }
}
async function savebarDiscard() {
  if (!confirm("Throw away your unsaved changes?")) return;
  await settleSaves();
  discardEdits();
  route();   // repaint the tab from the restored (or reloaded) definition
}

/* ---------- Races ---------- */
async function renderRaces() {
  const view = document.getElementById("view");
  if (!Lab.races) {
    view.innerHTML = '<div class="loading">Loading race library…</div>';
    try { Lab.races = (await (await apiGet("/api/races")).json()).races || []; }
    catch (e) { view.innerHTML = '<div class="placeholder">Failed to load races.</div>'; return; }
  }
  if (!Lab.sel) pickRace(Lab.races, null);
  if (stale("races")) return;
  view.innerHTML = `<div class="races">
    <div>
      ${ingestCard()}
      <div class="card"><h3>Race library</h3>
        <div class="racelist" id="racelist">${Lab.races.map(raceItem).join("") ||
          '<div class="muted">No races yet. Add one above.</div>'}</div></div>
    </div>
    <div id="raceDetail" class="detail">${raceDetailEmpty()}</div>
  </div>`;
  renderSources();
  if (Lab.sel) loadRace(Lab.sel);
}
// Nothing open on the right: say what to do (#104 G94). An empty library has nothing to select.
function raceDetailEmpty() {
  return (Lab.races || []).length ? '<div class="placeholder">Pick a race from the library.</div>'
    : '<div class="placeholder">No race yet. Add one with <b>Add a race</b>.</div>';
}
function raceItem(r) {
  const rev = r.reviewed ? `<span class="pill ok">✓ approved</span>`
    : r.errors ? `<span class="pill bad">${r.errors} errors</span>`
    : (r.warnings ? `<span class="pill warn">${r.warnings} to review</span>`
      : `<span class="pill warn">not approved</span>`);
  return `<div class="raceitem ${r.race_id === Lab.sel ? "sel" : ""}" data-id="${esc(r.race_id)}"
      onclick="selectRace('${esc(r.race_id)}')">
    <div class="nm">${esc(r.name)}</div>
    <div class="meta">${esc(r.region || "")} · ${esc(r.start_date || r.year)}</div>
    <div class="pills"><span class="pill">${r.courses} courses</span>
      <span class="pill">${r.requirements} checklist</span>
      <span class="pill">${r.ipad_items} to iPad</span>${rev}</div></div>`;
}
async function selectRace(id) {
  if (!(await confirmLeave())) return;
  rememberRace(id); Lab.draft = null; Lab.isDraft = false;
  document.querySelectorAll(".raceitem").forEach((el) =>
    el.classList.toggle("sel", el.dataset.id === id));
  loadRace(id);
}

async function loadRace(id) {
  const box = document.getElementById("raceDetail");
  if (!box) return;
  box.innerHTML = '<div class="loading">Loading…</div>';
  try {
    const d = await (await apiGet("/api/races/" + encodeURIComponent(id))).json();
    const v = await (await apiGet("/api/races/" + encodeURIComponent(id) + "/validate")).json();
    Lab.editDef = d; Lab.editVal = v; Lab.isDraft = false;
    paintDetail(); markClean();   // after the paint: detailWatchCard fills in an empty watch_plan
  } catch (e) { box.innerHTML = '<div class="placeholder">Failed to load race.</div>'; }
}

/* ---------- ingestion ---------- */
function ingestCard() {
  return `<div class="card"><h3>Add a race</h3>
    <div class="ing-row"><input id="ingUrl" placeholder="Race website or document link">
      <button class="mini" onclick="discover()">Find docs</button></div>
    <div id="ingCands" class="ing-cands"></div>
    <div class="ing-row"><input id="ingLink" placeholder="Or paste a PDF link">
      <button class="mini" onclick="addLink()">Add</button></div>
    <ul id="ingList" class="ing-list"></ul>
    <div class="ing-row"><label class="muted" style="font-size:12px">Or upload PDFs:</label>
      <input type="file" id="ingFiles" multiple accept="application/pdf"></div>
    <button onclick="extractDraft()" id="ingBtn">Read documents →</button>
    <div id="ingMsg" class="muted" style="font-size:12px;margin-top:8px"></div></div>`;
}
function renderSources() {
  const el = document.getElementById("ingList"); if (!el) return;
  el.innerHTML = Lab.sources.map((u, i) =>
    `<li>${esc(u)} <span class="rm" onclick="rmSource(${i})">✕</span></li>`).join("");
}
function addSource(u) { if (u && !Lab.sources.includes(u)) { Lab.sources.push(u); renderSources(); } }
function rmSource(i) { Lab.sources.splice(i, 1); renderSources(); }
function addLink() {
  const inp = document.getElementById("ingLink"); addSource(inp.value.trim()); inp.value = "";
}
async function discover() {
  const url = document.getElementById("ingUrl").value.trim();
  const cands = document.getElementById("ingCands");
  if (!url) return;
  cands.innerHTML = '<div class="muted" style="font-size:12px">Searching…</div>';
  try {
    const r = await (await apiPost("/api/ingest/discover", { url })).json();
    const list = r.candidates || [];
    cands.innerHTML = list.length
      ? list.slice(0, 12).map((c) =>
        `<div class="cand"><span>${esc(c.label)}</span>
         <button class="mini" onclick="addSource('${esc(c.url)}')">Add</button></div>`).join("")
      : '<div class="muted" style="font-size:12px">No PDFs found. Paste a link or upload one.</div>';
  } catch (e) { cands.innerHTML = '<div class="muted" style="font-size:12px">Search failed.</div>'; }
}
async function extractDraft() {
  const msg = document.getElementById("ingMsg");
  const btn = document.getElementById("ingBtn");
  const files = document.getElementById("ingFiles").files;
  const setMsg = (t, color) => {
    msg.textContent = t; msg.style.color = color || "";
    msg.style.fontWeight = color ? "600" : ""; msg.style.fontSize = "13px";
  };
  if (!Lab.sources.length && !files.length) { setMsg("Add a document URL or upload a PDF first.", "var(--warn)"); return; }
  if (!(await confirmLeave())) return;   // a new draft replaces whatever is in the editor
  btn.disabled = true; btn.textContent = "Reading…";
  setMsg("⏳ Reading the documents. Takes 1 to 3 min.", "var(--accent)");
  const fail = (t) => { setMsg("✕ " + t, "var(--bad)"); btn.disabled = false; btn.textContent = "Read documents →"; };
  try {
    // a background job (POST starts it, then poll its status) — a big set outlasts one request
    let res;
    if (files.length) {
      const fd = new FormData();
      for (const f of files) fd.append("files", f);
      res = await api("/api/ingest/run/upload", { method: "POST", body: fd });
    } else {
      res = await apiPost("/api/ingest/run", { urls: Lab.sources });
    }
    let start;
    try { start = await res.json(); } catch (e) { return fail("Couldn't start reading (server error " + res.status + ")."); }
    if (!start.ok) return fail(start.detail || start.note || "Couldn't start reading.");
    let resp = null, misses = 0;
    for (let i = 0; i < 600 && !resp; i++) {          // ~25 min ceiling, 2.5 s apart
      await new Promise((r) => setTimeout(r, 2500));
      let st;
      try { st = await (await api("/api/ingest/run/status?job_id=" + encodeURIComponent(start.job_id))).json(); misses = 0; }
      catch (e) { if (++misses >= 8) return fail("Lost contact with the Lab. Run it again."); continue; }
      if (st.state === "running") {
        const p = st.progress || [];
        setMsg("⏳ " + (p.length ? p[p.length - 1] : "Reading the documents…") + " Keep this tab open.", "var(--accent)");
      } else if (st.state === "error") return fail(st.error || "Ingest was interrupted. Run it again.");
      else if (st.state === "done") resp = st.result || {};
    }
    if (!resp) return fail("Still not done after 25 min. Run it again.");
    if (resp.detail) return fail(resp.detail);   // already one plain sentence (what failed, what to do)
    draftMatchSetup(resp);
    Lab.draft = resp; Lab.editDef = resp.definition;
    Lab.editVal = { errors: resp.errors || [], warnings: resp.warnings || [] }; Lab.isDraft = true;
    const nm = (resp.definition && resp.definition.name) || "the race";
    const nwarn = (resp.warnings || []).length, nerr = (resp.errors || []).length;
    setMsg("✓ Draft ready for “" + nm + "”. Check it on the right."
      + (nwarn ? " " + nwarn + " to check." : "")
      + (nerr ? " " + nerr + " error" + (nerr > 1 ? "s" : "") + " to fix." : "")
      + " Not saved yet. Click Save to keep it.", "var(--accent2)");
    paintDetail();
  } catch (e) { setMsg("✕ Couldn't read the documents: " + (e && e.message ? e.message : e), "var(--bad)"); }
  btn.disabled = false; btn.textContent = "Read documents →";
}
async function saveDraft() {
  if (!Lab.editDef) return false;
  const sent = JSON.stringify(Lab.editDef), ed = Lab.editDef;
  try {
    // draft: true → the server keeps the stored prep fields (roster, notes, watch plan…) that a
    // fresh extraction sends empty; an ordinary save stores exactly what it sends.
    const r = await postDef("/api/races", { definition: JSON.parse(sent), draft: true });
    if (!r.saved) { alert("Save failed: " + (r.detail || "unknown")); return false; }
    Lab.races = null;
    if (Lab.editDef !== ed) { refreshRaceList(); return true; }   // draft discarded/replaced mid-save
    // Re-read what the server stored: a re-ingest keeps fields the draft lacks (fleet, notes…). Queued
    // like a save, so leaving the tab waits for it and it can't land on another tab's edits.
    let stored = null;
    try { stored = await queueDef(() => apiGet("/api/races/" + encodeURIComponent(r.race_id)).then((x) => x.json())); }
    catch (e) {}
    if (Lab.editDef !== ed) { refreshRaceList(); return true; }
    let clean = null;   // null = take the editor as it stands after the paint (nothing pending)
    if (stored && stored.race_id === r.race_id) {
      // The stored copy is the truth; overlay only what was edited while the save ran.
      const was = JSON.parse(sent), storedJSON = JSON.stringify(stored);
      let changed = false;
      for (const k of Object.keys(ed)) {
        if (k === "race_id" || JSON.stringify(ed[k]) === JSON.stringify(was[k])) continue;
        stored[k] = ed[k]; changed = true;
      }
      Lab.editDef = stored;
      if (changed) clean = storedJSON;
    } else {
      // Saved, but the stored copy didn't come back: stay a draft (its empty roster/notes would
      // otherwise read as real values, and the next ordinary save would clear the stored ones).
      ed.race_id = r.race_id; rememberRace(r.race_id); refreshRaceList();
      const m = document.getElementById("ingMsg");
      if (m) { m.textContent = "Saved, but couldn't reload it. Click Save again."; m.style.color = "var(--warn)"; }
      return false;
    }
    rememberRace(r.race_id); Lab.draft = null; Lab.sources = []; Lab.isDraft = false;
    Lab.editVal = { errors: r.errors || [], warnings: r.warnings || [] };
    if (activeSec === "races") paintDetail();
    if (clean === null) markClean(); else markClean(clean);   // after the paint, as loadRace does
    if (activeSec === "races") {
      renderSources();
      const m = document.getElementById("ingMsg"); if (m) { m.textContent = "✓ Saved to the library."; m.style.color = "var(--accent2)"; }
    }
    refreshRaceList();
    return true;
  } catch (e) { alert("Save failed."); return false; }
}

/* ---------- detail rendering (editable review form, bound to Lab.editDef) ----------
   Text/select/checkbox edits write in place (eset, no repaint → focus preserved); only structural
   changes (add/remove a row) and Save/Approve repaint. Field paths address into Lab.editDef. */
function paintDetail() {
  const box = document.getElementById("raceDetail");
  if (!box) return;
  const d = Lab.editDef, v = Lab.editVal || {};
  if (!d) { box.innerHTML = raceDetailEmpty(); return; }
  box.innerHTML = detailActions(d, v) + detailMatch() + detailBanner(v) + detailHead(d) +
    (d.courses || []).map((c, i) => detailCourseCard(c, i)).join("") +
    detailStationsCard(d) +
    detailDelegated(d) +
    detailWatchCard(d) +
    detailProvenance(d.provenance || {});
  growAllTa();
  stDrawMap();
  syncDirty();
}
// A re-read that looks like a race already saved (the SIs landing in race week) saves over it, so
// its fleet, boat, rating pick and notes stay. The AI names the id from name + year and can name it
// differently the second time; unticking saves it as a new race under the id it came with. Ticked by
// default only when the server is sure (both start dates known and close); otherwise offered unticked.
function draftMatchSetup(resp) {
  const m = resp && resp.match;
  if (!m || !resp.definition) return;
  resp.ownId = resp.definition.race_id;
  if (!m.same_id && m.sure) resp.definition.race_id = m.race_id;
}
function draftUseMatch(on) {
  const m = Lab.draft && Lab.draft.match;
  if (!m || !Lab.editDef || !Lab.isDraft) return;
  Lab.editDef.race_id = on ? m.race_id : Lab.draft.ownId;
  paintDetail();
}
function detailMatch() {
  const m = Lab.isDraft && Lab.draft && Lab.draft.match;
  if (!m || !Lab.editDef) return "";
  const keeps = "Its fleet, boat, rating pick and notes stay.";
  if (m.same_id) return `<div class="banner ok">Saving updates “${esc(m.name)}”. ${keeps}</div>`;
  const on = Lab.editDef.race_id === m.race_id;
  return `<div class="banner review"><label><input type="checkbox" id="draftMatch" ${on ? "checked" : ""}
    onchange="draftUseMatch(this.checked)"> Update “${esc(m.name)}”, already saved. ${keeps}</label>
    ${on ? "" : `<div class="muted">Unticked: Save makes a new race.${m.sure ? "" : " Tick it if this is the same race."}</div>`}</div>`;
}
function detailBanner(v) {
  const errs = (v.errors || []), warns = (v.warnings || []);
  return errs.length
    ? `<div class="banner review"><b>${errs.length} errors</b>: ${errs.map((m) => plainCheck(m, Lab.editDef)).join(" · ")}</div>`
    : warns.length
      ? `<div class="banner review"><b>Check these (${warns.length}):</b> ${warns.map((m) => plainCheck(m, Lab.editDef)).join(" · ")}</div>`
      : `<div class="banner ok">No problems found. Ready to approve.</div>`;
}
// The validator (shared/race_def.py) speaks in field paths and ids; the banner says the same thing
// in plain words with a link to the tab that fixes it (#104 G96). Anything not listed shows as is.
const PYS = String.raw`('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|None)`;   // one Python repr'd value
const pyUnq = (v) => (v === "None" || v == null ? "?" : v.slice(1, -1).replace(/\\(.)/g, "$1"));
const CHECK_WORDS = [   // [pattern, what the first value names, (values) => [plain text, tab]]
  [/^rules_profile\.tracker_permitted unset/, "", () => ["Tracker allowed on board? Not set. Check the SI.", "rules"]],
  [/^no requirements\/checklist items/, "", () => ["No checklist items yet.", "rules"]],
  [`^requirement ${PYS} is delivered to the iPad but has no trigger`, "req",
    (r) => [`Checklist item ${r} goes to the iPad but has no "when".`, "rules"]],
  [`^requirement ${PYS}: bad (category|phase|trigger_type) ${PYS}`, "req",
    (r, f, v) => [`Checklist item ${r}: unknown ${f === "trigger_type" ? "trigger" : f} "${v}".`, "rules"]],
  [`^mark ${PYS} \\(\\w+\\) has no coordinates`, "mark", (m) => [`Mark ${m} has no position.`, "course"]],
  [`^mark ${PYS}: coords need review`, "mark", (m) => [`Mark ${m}: check its position.`, "course"]],
  [`^mark ${PYS}: coord out of range`, "mark", (m) => [`Mark ${m}: position is out of range.`, "course"]],
  [`^mark ${PYS}: bad (rounding|type) ${PYS}`, "mark", (m, f, v) => [`Mark ${m}: unknown ${f} "${v}".`, "course"]],
  [`^course ${PYS} has no finish defined`, "course", (c) => [`Course ${c}: no finish.`, "course"]],
  [`^course ${PYS}: finish has no points`, "course", (c) => [`Course ${c}: finish has no position.`, "course"]],
  [`^course ${PYS}: finish coords need review`, "course", (c) => [`Course ${c}: check the finish position.`, "course"]],
  [`^course ${PYS}: finish point (\\d+) has no coordinates`, "course", (c, k) => [`Course ${c}: finish point ${k} has no position.`, "course"]],
  [/^tracker block has no provider/, "", () => ["Tracker: no provider set.", "fleet"]],
  [/^tracker is permitted but not fetchable/, "", () => ["Tracker allowed, but no race id or link, so no fleet.", "fleet"]],
  [`^tracker provider ${PYS} not fetchable`, "name", (t) => [`Tracker ${t}: no race id or link.`, "fleet"]],
].map(([re, kind, say]) => [typeof re === "string" ? new RegExp(re) : re, kind, say]);
const CHECK_TAB = { rules: "Rules", course: "Course", fleet: "Fleet" };
function plainCheck(msg, d) {
  d = d || {};
  for (const [re, kind, say] of CHECK_WORDS) {
    const m = re.exec(String(msg));
    if (!m) continue;
    const vals = m.slice(1).map((v) => (/^(?:'[^]*'|"[^]*"|None)$/.test(v) ? pyUnq(v) : v));
    if (kind === "req") {   // name the item by its text, not its id
      const r = (d.requirements || []).find((x) => x.id === vals[0]);
      vals[0] = `"${r && r.text ? r.text : vals[0]}"`;
    } else if (kind === "course") {
      const c = (d.courses || []).find((x) => x.id === vals[0]);
      vals[0] = `"${c && c.name ? c.name : vals[0]}"`;
    } else if (kind) vals[0] = `"${vals[0]}"`;
    const [text, tab] = say(...vals);
    return `${esc(text)} <a href="#${tab}">${CHECK_TAB[tab]} →</a>`;
  }
  return esc(msg);
}
function detailActions(d, v) {
  if (Lab.isDraft) {
    return `<div class="banner draft"><b>Draft read from the documents. Check it.</b>
      Fix anything below, then save.
      <button class="mini" onclick="saveDraft()">Save to library</button></div>`;
  }
  const hasErrs = (v.errors || []).length > 0;
  const sign = d.reviewed
    ? `<span class="pill ok">✓ Approved${d.reviewed_at ? " · " + esc(d.reviewed_at) : ""}</span>
       <button class="mini" onclick="detailApprove(false)">Un-approve</button>`
    : `<button class="mini" onclick="detailApprove(true)"${hasErrs ? " disabled title='fix the errors first'" : ""}>Approve</button>`;
  return `<div class="dactions">
    <button id="detailSaveBtn" onclick="detailSave()">Save edits</button>
    ${sign}<span id="detailMsg" class="muted" style="font-size:12px"></span></div>`;
}
function detailHead(d) {
  return `<div class="dhead"><h2>${ein("name", d.name, "Race name")}</h2>
      <div class="dmeta">${ein("organizing_authority", d.organizing_authority, "organizer", "wide")}<br>
        Start ${ein("start_date", d.start_date, "YYYY-MM-DD")} ·
        Time zone ${ein("timezone", d.timezone, "e.g. Europe/London")} ·
        ${ein("start_area", d.start_area, "start area", "wide")} ·
        ${ein("region", d.region, "region", "wide")}</div></div>`;
}
// Course geometry is edited in ONE place — the Course & Marks tab (map + geocode + gate/island
// fields). The Races detail just summarizes each course, same delegation pattern as rules/fleet.
function detailCourseCard(c, ci) {
  const marks = c.marks || [];
  const missing = marks.filter((m) => m.lat == null || m.lon == null).length;
  const review = marks.filter((m) => m.coords_source === "needs_review").length;
  const warn = missing || review
    ? `<span class="pill warn">${missing ? missing + " without a position" : ""}${missing && review ? " · " : ""}${review ? review + " to check" : ""}</span>`
    : `<span class="pill ok">all marks placed</span>`;
  return `<div class="card"><h3>Course — ${ein(`courses.${ci}.name`, c.name, "course name")}</h3>
    <div class="muted" style="margin-bottom:8px">Divisions ${esc((c.applies_to_divisions || []).join(", "))}${
      c.distance_nm ? " · " + c.distance_nm + " nm" : ""}</div>
    <div class="dep-row"><a href="#course">Course &amp; Marks →</a>
      <span class="muted">${marks.length} mark${marks.length === 1 ? "" : "s"}${c.finish ? " + finish" : ""}</span> ${warn}</div></div>`;
}
// The rules/scoring/checklist + fleet now live in their own tabs — the Races view stays the ingest +
// library + sign-off hub and just points to them (avoids the duplicate editors, issue #28).
function detailDelegated(d) {
  const reqs = (d.requirements || []).length;
  const ipad = (d.requirements || []).filter((r) => r.deliver_to_ipad).length;
  const mods = ((d.rules_profile || {}).modifications || []).length;
  const fleet = (d.fleet || []).length;
  return `<div class="card"><h3>Rules, scoring, checklist &amp; fleet</h3>
    <div class="muted" style="font-size:12px;margin-bottom:8px">Edit these in their own tabs:</div>
    <div class="dep-grid">
      <div class="dep-row"><a href="#rules">Rules &amp; Checklist →</a> <span class="muted">${mods} rule change${mods === 1 ? "" : "s"}, scoring · ${reqs} checklist item${reqs === 1 ? "" : "s"} (${ipad} to iPad)</span></div>
      <div class="dep-row"><a href="#fleet">Fleet →</a> <span class="muted">${fleet} boat${fleet === 1 ? "" : "s"} and handicaps</span></div>
      <div class="dep-row"><a href="#course">Course &amp; Marks →</a> <span class="muted">marks on a map</span></div>
    </div></div>`;
}

/* WEATHER STATIONS (#309): the observed-wind stations the race's playbook freezes for the boat.
   Automatic (the stations near the course) until the race picks its own here. Stored on the race
   as `stations: {picked: [{id, kind, lat, lon, name}]}` (absent = automatic, `picked: []` = none).
   Saved by its own route, never by the race's Save (like chart overrides), so a re-ingest or
   another tab's save can't undo it. Ticks are local until "Save picks". */
const St = { rid: null, rows: null, notes: [], ticked: {}, live: {}, changed: false, busy: "", msg: "" };
const stKey = (s) => s.kind + ":" + s.id;
const stationPicks = (d) => (d && d.stations && Array.isArray(d.stations.picked) ? d.stations.picked : null);
// which stations, ignoring order and names: null = automatic
const stPickSig = (p) => (p ? JSON.stringify(p.map(stKey).sort()) : "null");
// a new station kind (a new source in obsarea) shows as its own name, no UI change needed
function stKind(k) { return k === "metar" ? "Airport" : k === "ndbc" ? "Buoy / coast" : String(k || ""); }
function stReset(d) {
  const p = stationPicks(d);
  Object.assign(St, { rid: d.race_id, base: JSON.stringify(p), notes: [], live: {}, changed: false,
    busy: "", msg: "", rows: p ? p.map((s) => Object.assign({}, s)) : null, ticked: {} });
  (p || []).forEach((s) => { St.ticked[stKey(s)] = true; });
}
function detailStationsCard(d) {
  // a reload of the same race can carry picks saved elsewhere (another browser): take them unless
  // this card has unsaved ticks, which then say so (Codex on #346)
  if (St.rid !== d.race_id) stReset(d);
  else if (JSON.stringify(stationPicks(d)) !== St.base) {
    if (!St.changed) stReset(d);
    else { St.base = JSON.stringify(stationPicks(d)); St.msg = "Picks changed elsewhere. Saving replaces them."; }
  }
  return `<div class="card" id="stCard">${stCardHtml(d)}</div>`;
}
function stCardHtml(d) {
  if (Lab.isDraft) return `<h3>Weather stations</h3><div class="muted">Save the race first.</div>`;
  const p = stationPicks(d), rows = St.rows || [];
  const using = p ? (p.length ? `Your picks (${p.length}).` : "None. The playbook gets no stations.")
    : "Automatic: the stations near the course.";
  const live = (s) => { const v = St.live[s.id]; return v == null ? "" : v ? "wind now" : '<span class="muted">no wind</span>'; };
  const trs = rows.map((s, i) => `<tr>
      <td><label class="echk"><input type="checkbox" ${St.ticked[stKey(s)] ? "checked" : ""} ${St.busy ? "disabled" : ""} onchange="stTick(${i}, this.checked)"
        aria-label="Use ${attr(s.id)}"></label></td>
      <td>${esc(s.id)}${s.auto ? ' <span class="pill" title="Picked automatically">auto</span>' : ""}</td>
      <td>${esc(s.name || "")}</td><td>${esc(stKind(s.kind))}</td>
      <td>${s.dist_nm != null ? esc(s.dist_nm) + " nm" : ""}</td><td>${live(s)}</td></tr>`).join("");
  const notes = (St.notes || []).map((n) => `<div class="muted" style="font-size:12px">${esc(n)}</div>`).join("");
  const busy = !!St.busy;
  return `<h3>Weather stations</h3>
    <div class="muted" style="margin-bottom:8px">Using: ${esc(using)}</div>
    <div class="dep-row">
      <button class="mini" onclick="stFind()" ${busy ? "disabled" : ""}>${St.busy === "find" ? "Looking…" : "Find stations"}</button>
      <input id="stAddId" placeholder="Station id" style="width:110px" onkeydown="if(event.key==='Enter')stAdd()">
      <button class="mini" onclick="stAdd()" ${busy ? "disabled" : ""}>Add</button>
      ${rows.length ? `<button class="mini" onclick="stCheck()" ${busy ? "disabled" : ""}>${St.busy === "check" ? "Checking…" : "Check live"}</button>` : ""}
    </div>
    ${notes}
    ${trs ? `<div class="vs-scroll"><table class="legs" style="margin-top:8px"><thead><tr><th></th><th>ID</th>
      <th>Name</th><th>Type</th><th>Away</th><th>Live</th></tr></thead><tbody>${trs}</tbody></table></div>
      <div id="stMap" class="coursemap" style="height:280px;margin-top:10px"></div>` : ""}
    <div class="dep-row" style="margin-top:8px">
      ${rows.length ? `<button class="mini" onclick="stSave(false)" ${busy || !St.changed ? "disabled" : ""}>Save picks</button>` : ""}
      ${p ? `<button class="mini" onclick="stSave(true)" ${busy ? "disabled" : ""}>Use automatic</button>` : ""}
      <span id="stMsg" class="muted" style="font-size:12px">${esc(St.msg || (St.changed ? "Not saved yet." : ""))}</span>
    </div>`;
}
function stPaint() {
  const el = document.getElementById("stCard");
  if (!el || !Lab.editDef || Lab.editDef.race_id !== St.rid) return;
  el.innerHTML = stCardHtml(Lab.editDef);
  stDrawMap();
}
// the course with the listed stations: ticked ones solid and labelled, the rest hollow
function stDrawMap() {
  const d = Lab.editDef;
  if (!d || !document.getElementById("stMap") || typeof drawCourseMap !== "function") return;
  const course = (d.courses || [])[0] || {};
  drawCourseMap("stMap", course, (St.rows || []).map((s) => Object.assign({}, s, { on: !!St.ticked[stKey(s)] })), true);
}
const stBase = () => "/api/races/" + encodeURIComponent(St.rid) + "/stations";
async function stFind() {
  const rid = St.rid;
  if (!rid || Lab.isDraft) return;
  St.busy = "find"; St.msg = ""; stPaint();
  try {
    const r = await jsonOrFriendly(await apiPost(stBase() + "/find", {}));
    if (St.rid !== rid) return;
    if (r.detail) throw new Error(r.detail);
    const rows = r.stations || [], have = new Set(rows.map(stKey));
    // keep the saved picks and anything ticked here that this search didn't list (added by id)
    const keep = (r.picked || []).concat((St.rows || []).filter((s) => St.ticked[stKey(s)]));
    keep.forEach((s) => { if (!have.has(stKey(s))) { have.add(stKey(s)); rows.push(Object.assign({}, s)); } });
    // the server's picks may be newer than this editor's (saved in another browser): take them into
    // the definition and its baseline, so Discard and the reload check use them (#348)
    const srv = Array.isArray(r.picked) ? r.picked : null;
    const moved = stPickSig(srv) !== stPickSig(stationPicks(Lab.editDef));
    if (moved) { syncStations(rid, srv ? { picked: srv } : null); St.base = JSON.stringify(srv); }
    if (!St.changed) {
      St.ticked = {};
      (srv || rows.filter((s) => s.auto)).forEach((s) => { St.ticked[stKey(s)] = true; });
    }
    St.rows = rows; St.notes = r.notes || [];
    St.msg = !rows.length ? "No stations found. Add one by id."
      : moved && St.changed ? "Picks changed elsewhere. Saving replaces them." : "";
  } catch (e) { if (St.rid === rid) St.msg = "Couldn't look: " + (e.message || e); }
  if (St.rid === rid) { St.busy = ""; stPaint(); }
}
function stTick(i, on) {
  const s = (St.rows || [])[i];
  if (!s || St.busy) return;          // no tick changes while a find/add/check/save runs
  St.ticked[stKey(s)] = !!on; St.changed = true; St.msg = "";
  stPaint(); syncDirty();
}
// unsaved ticks on the open race: in the Save bar and the leave prompt like any other edit
function stDirty() {
  return !!(St.changed && !Lab.isDraft && Lab.editDef && Lab.editDef.race_id === St.rid);
}
// drop unsaved ticks: back to the saved picks (the rows found stay listed)
function stDiscard() {
  const p = stationPicks(Lab.editDef);
  // saved picks missing from the list (saved elsewhere since it was found) join it, so they show
  // and a later save keeps them (Codex on #346)
  const have = new Set((St.rows || []).map(stKey));
  if (p && p.some((s) => !have.has(stKey(s))))
    St.rows = (St.rows || []).concat(p.filter((s) => !have.has(stKey(s))).map((s) => Object.assign({}, s)));
  const rows = St.rows;
  St.base = JSON.stringify(p);
  St.changed = false; St.msg = ""; St.ticked = {};
  if (p) p.forEach((s) => { St.ticked[stKey(s)] = true; });
  else (rows || []).filter((s) => s.auto).forEach((s) => { St.ticked[stKey(s)] = true; });
  stPaint();
}
const stTickSig = () => JSON.stringify(Object.keys(St.ticked).filter((k) => St.ticked[k]).sort());
async function stAdd() {
  const rid = St.rid, inp = document.getElementById("stAddId");
  const id = ((inp && inp.value) || "").trim();
  if (!rid || !id) return;
  St.busy = "add"; stPaint();
  try {
    const res = await apiPost(stBase() + "/lookup", { id });
    const r = await jsonOrFriendly(res);
    if (St.rid !== rid) return;
    if (!res.ok || !r.station) throw new Error(r.detail || "No station with that id.");
    const s = r.station;
    St.rows = St.rows || [];
    if (!St.rows.some((x) => stKey(x) === stKey(s))) St.rows.push(s);
    St.ticked[stKey(s)] = true; St.changed = true; syncDirty();
    St.msg = `Added ${s.id}${s.dist_nm != null ? " (" + s.dist_nm + " nm)" : ""}. Not saved yet.`;
  } catch (e) { if (St.rid === rid) St.msg = String(e.message || e); }
  if (St.rid === rid) { St.busy = ""; stPaint(); }
}
async function stCheck() {
  const rid = St.rid, rows = (St.rows || []).slice(0, 30);
  if (!rid || !rows.length) return;
  St.busy = "check"; stPaint();
  try {
    const r = await jsonOrFriendly(await apiPost(stBase() + "/check",
      { stations: rows.map((s) => ({ id: s.id, kind: s.kind })) }));
    if (St.rid !== rid) return;
    St.live = r.live || {};
    St.msg = "Live = wind in the last 3 h. The playbook keeps only those.";
  } catch (e) { if (St.rid === rid) St.msg = "Couldn't check: " + (e.message || e); }
  if (St.rid === rid) { St.busy = ""; stPaint(); }
}
async function stSave(auto) {
  const rid = St.rid;
  if (!rid || Lab.isDraft) return false;
  const picked = auto ? null : (St.rows || []).filter((s) => St.ticked[stKey(s)])
    .map((s) => ({ id: s.id, kind: s.kind, lat: s.lat, lon: s.lon, name: s.name, source: s.source }));
  const sentSig = stTickSig();
  St.busy = "save"; stPaint();
  let r;
  try {
    // through the race-definition save queue, so it can't interleave with a tab's own save
    r = await queueDef(async () => {
      const res = await apiPost(stBase(), { picked });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.detail || "error " + res.status);
      return j;
    });
  } catch (e) {
    if (St.rid === rid) { St.busy = ""; St.msg = "Not saved: " + (e.message || e); stPaint(); }
    return false;
  }
  syncStations(rid, r.stations);
  if (St.rid !== rid) return true;
  St.base = JSON.stringify(stationPicks({ stations: r.stations }));   // what's saved now
  St.busy = "";
  if (auto) {
    St.changed = false; St.ticked = {};
    (St.rows || []).filter((s) => s.auto).forEach((s) => { St.ticked[stKey(s)] = true; });
    St.msg = "Back to automatic. Build the playbook again to use them.";
  } else if (stTickSig() !== sentSig) {
    St.changed = true;                  // ticks moved while the save ran: those are still unsaved
    St.msg = "Changed while saving. Not saved yet.";
  } else {
    St.changed = false;
    St.msg = "Saved. Build the playbook again to use them.";
  }
  stPaint(); syncDirty();
  return true;
}
// The saved picks into every copy of the race the Lab holds: the editor's (and its clean baseline,
// so they don't read as an unsaved edit) and the Gameplan's.
function syncStations(rid, block) {
  const apply = (d) => {
    if (!d || d.race_id !== rid) return;
    if (block) d.stations = block; else delete d.stations;
  };
  if (Lab.editDef && Lab.editDef.race_id === rid) {
    apply(Lab.editDef);
    if (Lab.cleanDef) {
      try { const b = JSON.parse(Lab.cleanDef); apply(b); Lab.cleanDef = JSON.stringify(b); } catch (e) {}
    }
  }
  if (typeof Opt !== "undefined") apply(Opt.def);   // top-level const: not on window (Codex on #346)
}

/* WATCH PLAN (crew rotation) — authored here, delivered aboard with the homework (seeds the
   engine's /watch store), edited live from the iPad CREW tile. Lives on the definition so it
   survives an SI re-ingest (preserve list). The BLOCK LIST is the canonical format; the
   pattern generator (shared/watchplan.py, via /api/watchplan/generate) is a convenience. */
function watchPlanOf(d) {
  const w = (d.watch_plan = d.watch_plan || {});
  w.teams = w.teams || {};
  w.teams.A = w.teams.A || { name: "A", members: [] };
  w.teams.B = w.teams.B || { name: "B", members: [] };
  w.blocks = w.blocks || [];
  return w;
}
function watchWallToEpoch(val, tz) {
  const m = (val || "").match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
  if (!m) return null;
  const [, y, mo, d, h, mi] = m.map(Number);
  return tz ? zonedWallToEpoch(y, mo, d, h, mi, tz) : new Date(y, mo - 1, d, h, mi).getTime() / 1000;
}
function watchTeamMembers(tid, val) {
  watchPlanOf(Lab.editDef).teams[tid].members =
    val.split(",").map((s) => s.trim()).filter(Boolean);
}
function watchBlockSet(i, field, val) {
  const w = watchPlanOf(Lab.editDef), b = w.blocks[i];
  if (!b) return;
  if (field === "start" || field === "end") {
    const e = watchWallToEpoch(val, Lab.editDef.timezone || "");
    if (e != null) b[field] = e;
  } else if (field === "on") b.on = val;
  else if (field === "note") b.note = val.trim() || null;
  if (field !== "note") paintDetail();
}
function watchBlockAdd() {
  const w = watchPlanOf(Lab.editDef);
  const last = w.blocks[w.blocks.length - 1];
  const start = last ? last.end : Math.floor(Date.now() / 1000);
  w.blocks.push({ start, end: start + 4 * 3600, on: last && last.on === "A" ? "B" : "A", note: null });
  paintDetail();
}
function watchBlockDel(i) { watchPlanOf(Lab.editDef).blocks.splice(i, 1); paintDetail(); }
function watchClearBlocks() {
  if (!confirm("Clear all watches?")) return;
  watchPlanOf(Lab.editDef).blocks = [];
  paintDetail();
}
async function watchGen() {
  const w = watchPlanOf(Lab.editDef), tz = Lab.editDef.timezone || "";
  const anchor = watchWallToEpoch((document.getElementById("wgAnchor") || {}).value, tz);
  const hours = Number((document.getElementById("wgHours") || {}).value) || 0;
  let pattern = (document.getElementById("wgPattern") || {}).value;
  if (pattern === "custom") {
    pattern = ((document.getElementById("wgCustom") || {}).value || "")
      .split(",").map((s) => Number(s.trim())).filter((n) => n > 0);
  }
  const firstOn = (document.getElementById("wgFirst") || {}).value || "A";
  const msg = document.getElementById("watchMsg");
  if (anchor == null || !hours) { if (msg) msg.textContent = "Set the start time and total hours first."; return; }
  if (w.blocks.length && !confirm("Replace the current watches?")) return;
  try {
    const r = await (await apiPost("/api/watchplan/generate",
      { anchor, total_hours: hours, pattern, first_on: firstOn })).json();
    if (!(r.blocks || []).length) { if (msg) msg.textContent = "No watches made. Check the pattern."; return; }
    w.blocks = r.blocks;
    paintDetail();
    const m2 = document.getElementById("watchMsg");
    if (m2) m2.textContent = `${r.blocks.length} watches made. Set ALL for the start, then save.`;
  } catch (e) { if (msg) msg.textContent = "Couldn't make watches: " + (e.message || e); }
}
function detailWatchCard(d) {
  const w = watchPlanOf(d), tz = d.timezone || "";
  const teamRow = (tid) => `<div class="dep-row">
      <label>Team ${tid} ${ein(`watch_plan.teams.${tid}.name`, w.teams[tid].name, tid)}</label>
      <input class="ein" style="flex:1;min-width:260px" value="${attr((w.teams[tid].members || []).join(", "))}"
        placeholder="crew names, comma-separated" onchange="watchTeamMembers('${tid}', this.value)"></div>`;
  const hours = (b) => ((b.end - b.start) / 3600).toFixed(1).replace(/\.0$/, "");
  const onSel = (i, on) => `<select class="esel" onchange="watchBlockSet(${i}, 'on', this.value)">` +
    ["A", "B", "ALL"].map((o) => `<option ${o === on ? "selected" : ""}>${o}</option>`).join("") + `</select>`;
  const rows = w.blocks.map((b, i) => `<tr>
      <td><input class="ein" type="datetime-local" value="${epochToWall(b.start, tz)}" onchange="watchBlockSet(${i}, 'start', this.value)"></td>
      <td><input class="ein" type="datetime-local" value="${epochToWall(b.end, tz)}" onchange="watchBlockSet(${i}, 'end', this.value)"></td>
      <td class="muted">${hours(b)}h</td>
      <td>${onSel(i, b.on)}</td>
      <td><input class="ein" value="${attr(b.note || "")}" placeholder="note" onchange="watchBlockSet(${i}, 'note', this.value)"></td>
      <td><button class="mini" onclick="watchBlockDel(${i})">✕</button></td></tr>`).join("");
  return `<div class="card">
    <h3>Watch plan <span class="muted" style="font-weight:400">— ${w.blocks.length} watches${w.blocks.length ? "" : " (optional)"}</span></h3>
    <div class="muted" style="font-size:12px;margin-bottom:8px">Two teams take turns. <b>ALL</b> = all hands. Times are ${tz ? "race local (" + esc(tz) + ")" : "this browser's time"}.
      ${qhelp("Goes to the boat with the rest of the race prep. The iPad crew screen shows who's on and can change it live.")}</div>
    ${teamRow("A")}${teamRow("B")}
    <div class="opt-controls" style="margin-top:8px">
      <label>Start <input class="ein" type="datetime-local" id="wgAnchor"></label>
      <label>Total <input class="ein num" id="wgHours" value="48" style="width:52px"> h</label>
      <label>Pattern <select id="wgPattern" onchange="document.getElementById('wgCustom').style.display = this.value === 'custom' ? '' : 'none'">
        <option value="4on4off">4 on / 4 off</option><option value="3on3off">3 on / 3 off</option>
        <option value="6on6off">6 on / 6 off</option><option value="swedish">Swedish 4-4-4-6-6</option>
        <option value="custom">custom…</option></select></label>
      <input class="ein" id="wgCustom" placeholder="hours, e.g. 5,5,4,5,5" style="display:none;width:140px">
      <label>First on <select id="wgFirst"><option>A</option><option>B</option></select></label>
      <button class="mini" onclick="watchGen()">Make watches</button>
      ${w.blocks.length ? `<button class="mini" onclick="watchClearBlocks()">Clear</button>` : ""}
      <span id="watchMsg" class="muted" style="font-size:12px"></span>
    </div>
    ${w.blocks.length ? `<div class="tbl-scroll" style="margin-top:8px"><table class="legs">
      <thead><tr><th>from</th><th>until</th><th></th><th>team</th><th>note</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
      <button class="mini" style="margin-top:6px" onclick="watchBlockAdd()">+ watch</button>` : ""}
  </div>`;
}

function detailProvenance(p) {
  const srcs = (p.sources || []).map((s) =>
    `<li><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.label)}</a>
     <span class="muted">${esc(s.retrieved || "")}</span></li>`).join("");
  // what ingestion couldn't read: stays in "Check these" until dismissed here (then Save)
  const notes = (p.ingest_notes || []).map((n, i) => n.acknowledged
    ? `<li class="muted">${esc(n.text)} (dismissed)</li>`
    : `<li>${esc(n.text)} <button class="mini" onclick="dismissIngestNote(${i})">Dismiss</button></li>`).join("");
  return `<div class="card"><h3>Sources &amp; notes</h3>
    <ul style="margin:0 0 10px;padding-left:18px">${srcs || '<li class="muted">No sources recorded.</li>'}</ul>
    ${notes ? `<div class="muted" style="font-size:12px">Not fully read when ingested:</div>
    <ul style="margin:0 0 10px;padding-left:18px">${notes}</ul>` : ""}
    <label class="muted" style="font-size:12px">SI status ${ein("provenance.si_status", p.si_status, "SI status")}</label>
    <label class="muted" style="font-size:12px">Review notes ${etxt("provenance.review_status", p.review_status, "review notes")}</label></div>`;
}

function dismissIngestNote(i) {
  const n = Lab.editDef.provenance.ingest_notes[i];
  n.acknowledged = true;
  const v = Lab.editVal || {};
  v.warnings = (v.warnings || []).filter((w) => w !== "Ingest: " + n.text);
  paintDetail(); queueSyncDirty();
}

/* ---------- detail edit: structural mutations (repaint), then save / approve ---------- */
async function detailSave(silent) {
  const btn = document.getElementById("detailSaveBtn");
  const setMsg = (t) => { const m = document.getElementById("detailMsg"); if (m) m.textContent = t; };
  if (btn) btn.disabled = true;
  if (!silent) setMsg("Saving…");
  const sent = JSON.stringify(Lab.editDef), ed = Lab.editDef;
  try {
    const r = await postDef("/api/races", { definition: JSON.parse(sent) });
    if (!r.saved) { setMsg("Save failed: " + (r.detail || "?")); return false; }
    Lab.editVal = { errors: r.errors || [], warnings: r.warnings || [] };
    Lab.races = null; markSaved(sent, ed);
    if (!silent) {
      paintDetail(); refreshRaceList();
      setMsg(`Saved. ${(r.warnings || []).length} still to check.`);
    }
    return true;
  } catch (e) { setMsg("Save failed."); return false; }
  finally { if (btn) btn.disabled = false; }
}
async function detailApprove(approved) {
  const setMsg = (t) => { const m = document.getElementById("detailMsg"); if (m) m.textContent = t; };
  const sent = JSON.parse(JSON.stringify(Lab.editDef)), ed = Lab.editDef;
  try {
    const r = await postDef(`/api/races/${encodeURIComponent(sent.race_id)}/approve`,
      { definition: sent, approved });
    if (r.detail) { paintDetail(); setMsg(r.detail); return; }   // e.g. blocked by validation errors
    // approve persists the definition it was sent (+ the sign-off): that is the new clean baseline
    for (const o of [ed, sent]) {
      o.reviewed = r.reviewed; o.reviewed_at = r.reviewed_at;
      if (!approved) delete o.reviewed_at;
    }
    Lab.editVal = { errors: r.errors || [], warnings: r.warnings || [] };
    Lab.races = null; markSaved(JSON.stringify(sent), ed);
    paintDetail(); refreshRaceList();
    setMsg(approved ? "Approved for racing." : "Approval cleared.");
  } catch (e) { setMsg("Approve failed."); }
}
async function refreshRaceList() {
  try {
    Lab.races = (await (await apiGet("/api/races")).json()).races || [];
    // Gameplan and Deploy keep their own copy of the library: a new race must reach them too
    Opt.races = null; Dep.races = null;
    const el = document.getElementById("racelist");
    if (el) el.innerHTML = Lab.races.map(raceItem).join("");
  } catch (e) {}
}

/* ---------- Course & Marks review (map + edit + geocode + save) ---------- */
async function renderCourse() {
  const view = document.getElementById("view");
  if (!Lab.races) { try { Lab.races = (await (await apiGet("/api/races")).json()).races || []; } catch (e) {} }
  if (!Lab.sel) pickRace(Lab.races, null);
  if (!Lab.sel) { view.innerHTML = noRaceYet(); return; }
  view.innerHTML = '<div class="loading">Loading course…</div>';
  try { Lab.editDef = await (await apiGet("/api/races/" + encodeURIComponent(Lab.sel))).json(); }
  catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  if (stale("course")) return;
  paintCourse(); markClean();   // after the paint: courseEditCard fills in an empty start
}
/* Render the Course & Marks view from the in-memory Lab.editDef (no server refetch — so edits and
   geocoded coords are preserved). Callers set #courseMsg AFTER calling this. */
function paintCourse() {
  const d = Lab.editDef;
  document.getElementById("view").innerHTML = `<div class="dhead">
      <h2>Course &amp; Marks — ${esc(d.name)}</h2>
      <div class="dmeta">Check each mark. Fill in any marked <span class="need">needs review</span>
        (type lat/lon or tap Find), then Save.</div></div>
    <div id="courseMsg" class="muted" style="font-size:12px;margin-bottom:10px"></div>
    ${(d.courses || []).map((c, i) => courseEditCard(c, i)).join("")}
    <button id="saveCourseBtn" onclick="saveCourse()">Save course</button>
    <button class="mini" onclick="saveAndGameplan()">Save and route →</button>`;
  (d.courses || []).forEach((c, i) => drawCourseMap("map" + i, c, stationPicks(d)));
  syncDirty();
}
function courseEditCard(c, ci) {
  c.start = c.start || {};
  const rows = (c.marks || []).map((m, mi) => {
    const need = m.lat == null || m.coords_source === "needs_review";
    const isGate = m.type === "gate", isIsland = m.type === "island";
    return `<tr class="${need ? "needrow" : ""}">
      <td class="mono">${esc(m.seq)}</td>
      <td><input class="cin" style="width:auto;min-width:140px" size="${Math.max(16, String(m.name || "").length + 2)}" value="${esc(m.name || "")}"
        onchange="editMark(${ci},${mi},'name',this.value)"></td>
      <td><select onchange="editMark(${ci},${mi},'type',this.value)">
        ${["waypoint", "gate", "island", "buoy"].map((t) =>
          `<option ${m.type === t ? "selected" : ""}>${t}</option>`).join("")}</select></td>
      <td><select onchange="editMark(${ci},${mi},'rounding',this.value)">
        ${["none", "port", "starboard", "gate"].map((r) =>
          `<option ${m.rounding === r ? "selected" : ""}>${r}</option>`).join("")}</select></td>
      <td><div class="cstack"><input class="cin" value="${esc(m.lat)}" placeholder="lat"
        onchange="editMark(${ci},${mi},'lat',this.value)"><input class="cin" value="${esc(m.lon)}"
        placeholder="lon" onchange="editMark(${ci},${mi},'lon',this.value)"></div></td>
      <td>${isGate ? `<div class="cstack"><input class="cin" value="${esc(m.lat2)}" placeholder="lat2"
        onchange="editMark(${ci},${mi},'lat2',this.value)"><input class="cin" value="${esc(m.lon2)}"
        placeholder="lon2" onchange="editMark(${ci},${mi},'lon2',this.value)"></div>` : ""}</td>
      <td>${isIsland ? `<input class="cin" style="width:48px" value="${esc(m.radius_nm)}"
        placeholder="nm" onchange="editMark(${ci},${mi},'radius_nm',this.value)">` : ""}</td>
      <td>${esc(m.coords_source || "")}</td>
      <td>${need ? `<button class="mini" onclick="geocodeMark(${ci},${mi})">Find</button>` : ""}
        <button class="mini" title="remove" onclick="removeMark(${ci},${mi})">✕</button></td>
    </tr>`;
  }).join("");
  return `<div class="card"><h3>${esc(c.name)}</h3>
    <div id="map${ci}" class="coursemap"></div>
    <div style="font-size:13px;margin:8px 0">
      <b>Start</b>
      <input class="cin" value="${esc(c.start.lat)}" placeholder="start lat"
        onchange="editStart(${ci},'lat',this.value)">
      <input class="cin" value="${esc(c.start.lon)}" placeholder="start lon"
        onchange="editStart(${ci},'lon',this.value)">
      <span class="muted">${esc(c.start.coords_source || "")}</span>
    </div>
    <div class="tablewrap"><table class="marktable"><thead><tr><th>#</th><th>Mark</th><th>Type</th><th>Leave</th><th>Lat / Lon</th>
      <th>Gate end 2</th><th>Radius&nbsp;nm</th><th>Source</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    <button class="mini" onclick="addMark(${ci})">+ Add mark</button>
    ${finishEditor(c, ci)}</div>`;
}
/* The finish: 1 point (a finish mark) or 2 (a line), each name + lat/lon, plus the source — edited
   in place on Lab.editDef like the start. Nothing is written on render: a course with no finish
   only gets one when the user adds a point. */
function finishEditor(c, ci) {
  const f = (c.finish && typeof c.finish === "object" && !Array.isArray(c.finish)) ? c.finish : {};
  const pts = Array.isArray(f.points) ? f.points : [];
  const need = !pts.length || pts.some((p) => !p || p.lat == null || p.lon == null)
    || ["needs_review", "si_pending"].includes(f.coords_source);
  const rows = pts.map((p, k) => `<div class="finrow">
      <span class="mono">${k === 0 ? "Finish" : "Finish (2)"}</span>
      <input class="cin" style="width:160px" value="${esc((p && p.name) || "")}" placeholder="point name"
        onchange="editFinish(${ci},${k},'name',this.value)">
      <input class="cin" value="${esc(p && p.lat)}" placeholder="lat"
        onchange="editFinish(${ci},${k},'lat',this.value)">
      <input class="cin" value="${esc(p && p.lon)}" placeholder="lon"
        onchange="editFinish(${ci},${k},'lon',this.value)">
      <button class="mini" title="remove finish point" onclick="removeFinishPoint(${ci},${k})">✕</button>
    </div>`).join("");
  return `<div class="finedit${need ? " needrow" : ""}">
    <div><b>Finish</b> <span class="muted">${pts.length === 2 ? "line between two points"
      : pts.length === 1 ? "single finish mark" : "not set"}${f.crossing ? " · cross " + esc(f.crossing) : ""}</span>
      ${pts.length ? `<label class="muted" style="margin-left:8px">source
        <select onchange="editFinishSource(${ci},this.value)">${[...new Set(["si", "approx", "needs_review",
          f.coords_source || "needs_review"])].map((v) =>
          `<option ${(f.coords_source || "needs_review") === v ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>` : ""}</div>
    ${rows}
    ${pts.length < 2 ? `<button class="mini" onclick="addFinishPoint(${ci})">+ Add finish point</button>` : ""}
  </div>`;
}
function finishPoints(ci) {
  const c = Lab.editDef.courses[ci];
  if (!c.finish || typeof c.finish !== "object" || Array.isArray(c.finish)) c.finish = { type: "line", points: [], coords_source: "needs_review" };
  if (!Array.isArray(c.finish.points)) c.finish.points = [];
  return c.finish;
}
function finishSourceAfterEdit(f) {
  const ok = f.points.length && f.points.every((p) => p && p.lat != null && p.lon != null);
  if (ok && (!f.coords_source || ["si_pending", "needs_review"].includes(f.coords_source)))
    f.coords_source = "approx";
}
function editFinish(ci, k, field, val) {
  const f = finishPoints(ci), cur = f.points[k];
  const p = f.points[k] = (cur && typeof cur === "object" && !Array.isArray(cur)) ? cur : {};
  if (field === "name") p.name = val;
  else { const n = parseFloat(val); p[field] = isNaN(n) ? null : n; finishSourceAfterEdit(f); }
  paintCourse();
}
function editFinishSource(ci, val) {
  finishPoints(ci).coords_source = val;
  paintCourse();
}
function addFinishPoint(ci) {
  const f = finishPoints(ci);
  if (f.points.length >= 2) return;
  f.points.push({ name: f.points.length ? "Finish line end 2" : "Finish", lat: null, lon: null });
  if (f.points.length === 2 && f.type === "mark") f.type = "line";
  paintCourse();
  document.getElementById("courseMsg").textContent = "Finish point added. Set its lat/lon, then Save.";
}
function removeFinishPoint(ci, k) {
  const f = finishPoints(ci);
  f.points.splice(k, 1);
  paintCourse();
}
function editMark(ci, mi, field, val) {
  const m = Lab.editDef.courses[ci].marks[mi];
  if (["lat", "lon", "lat2", "lon2", "radius_nm"].includes(field)) {
    const n = parseFloat(val);
    m[field] = isNaN(n) ? null : n;
    if (m.lat != null && m.lon != null && m.coords_source === "needs_review") m.coords_source = "approx";
  } else { m[field] = val; }
  paintCourse();   // re-render from Lab.editDef (updates source cell + map; onchange = after blur)
}
function addMark(ci) {
  const marks = Lab.editDef.courses[ci].marks = (Lab.editDef.courses[ci].marks || []);
  marks.push({ seq: marks.length + 1, name: "New mark", type: "waypoint", rounding: "none",
    lat: null, lon: null, coords_source: "needs_review" });
  paintCourse();
  document.getElementById("courseMsg").textContent = "Mark added. Set its name and lat/lon, then Save.";
}
function removeMark(ci, mi) {
  const def = Lab.editDef, marks = def.courses[ci].marks;
  const [gone] = marks.splice(mi, 1);
  marks.forEach((m, i) => { m.seq = i + 1; });   // re-sequence
  paintCourse();
  undoToast(`Removed mark ${gone.name || gone.seq}.`, () => {
    if (Lab.editDef !== def || activeSec !== "course") return;   // another race or tab now
    marks.splice(mi, 0, gone);
    marks.forEach((m, i) => { m.seq = i + 1; });
    paintCourse();
  });
}
function editStart(ci, field, val) {
  const c = Lab.editDef.courses[ci]; c.start = c.start || {};
  const n = parseFloat(val);
  c.start[field] = isNaN(n) ? null : n;
  if (c.start.lat != null && c.start.lon != null &&
      (!c.start.coords_source || ["si_pending", "needs_review"].includes(c.start.coords_source)))
    c.start.coords_source = "approx";
  paintCourse();
}
async function saveAndGameplan() {
  if (!(await saveCourse())) return;
  if (window.Opt) { Opt.raceId = Lab.sel; Opt.def = Lab.editDef; Opt.courseId = null; Opt.result = null; }
  location.hash = "#gameplan";
}
async function geocodeMark(ci, mi) {
  const m = Lab.editDef.courses[ci].marks[mi];
  const msg = document.getElementById("courseMsg");
  msg.textContent = `Finding "${m.name}"…`;
  try {
    // Query the place name alone — appending the body of water (e.g. "Lake Huron") makes Nominatim
    // miss. The human verifies the proposed hit on the map (the display_name is shown) before saving.
    const r = await (await apiPost("/api/geocode", { q: m.name })).json();
    const hit = (r.results || [])[0];
    if (!hit) { msg.textContent = `Couldn't find "${m.name}". Type the lat/lon.`; return; }
    m.lat = hit.lat; m.lon = hit.lon; m.coords_source = "approx";
    paintCourse();   // re-render from Lab.editDef (preserves the edit) — then set the message
    document.getElementById("courseMsg").textContent =
      `Found "${m.name}" at ${hit.lat}, ${hit.lon} (${hit.display_name}). Check it on the map, then Save.`;
  } catch (e) { msg.textContent = "Search failed."; }
}
async function saveCourse() {
  const btn = document.getElementById("saveCourseBtn");
  const msg = document.getElementById("courseMsg");
  btn.disabled = true; msg.textContent = "Saving…";
  let ok = false;
  // mark the review touched in provenance
  Lab.editDef.provenance = Lab.editDef.provenance || {};
  Lab.editDef.provenance.review_status =
    "Checked in Course & Marks. Verify before racing.";
  const sent = JSON.stringify(Lab.editDef), ed = Lab.editDef;
  try {
    const r = await postDef("/api/races", { definition: JSON.parse(sent) });
    Lab.races = null; ok = !!r.saved;
    if (ok) markSaved(sent, ed);
    msg.textContent = r.saved ? `Saved. ${(r.warnings || []).length} still to check.`
      : ("Save failed: " + (r.detail || ""));
  } catch (e) { msg.textContent = "Save failed."; }
  btn.disabled = false;
  return ok;
}
// Course & Marks chart — a real slippy map (OSM + OpenSeaMap seamarks) so geocoded marks can be
// sanity-checked against actual geography (issue #26). Labeled markers per start/mark/gate/finish,
// island disks (with the rounding side), gate/finish lines, auto-fit to the course.
// stations (optional): weather stations as small purple dots, labelled by id; `on: false` = hollow,
// label on hover only. fitStations: frame them too (the stations card), else just the course.
function drawCourseMap(id, course, stations, fitStations) {
  const el = document.getElementById(id);
  if (!el || !window.L) return;
  Lab._courseMaps = Lab._courseMaps || {};
  if (Lab._courseMaps[id]) { try { Lab._courseMaps[id].remove(); } catch (e) {} delete Lab._courseMaps[id]; }
  const map = L.map(el); Lab._courseMaps[id] = map;
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap" }).addTo(map);
  L.tileLayer("https://tiles.openseamap.org/seamark/{z}/{x}/{y}.png", { maxZoom: 18, opacity: 0.9 }).addTo(map);
  const pts = [], pins = [];
  const pin = (lat, lon, label, color, prio = 2) => {
    if (lat == null || lon == null) return;
    const mk = L.circleMarker([lat, lon], { radius: 6, color: "#0b0b0e", weight: 1, fillColor: color, fillOpacity: 0.95 })
      .bindTooltip(label, { permanent: true, direction: "right", className: "cm-pin" }).addTo(map);
    // a label hidden by the declutter comes back while the pin is hovered/tapped
    mk.on("mouseover click", () => { const t = mk.getTooltip(); t && t.getElement() && t.getElement().classList.add("cm-force"); });
    mk.on("mouseout", () => { const t = mk.getTooltip(); t && t.getElement() && t.getElement().classList.remove("cm-force"); });
    mk._cmPrio = prio; pins.push(mk); pts.push([lat, lon]);
  };
  if (course.start && course.start.lat != null) pin(course.start.lat, course.start.lon, "Start", "#2ecc71", 0);
  (course.marks || []).forEach((m) => {
    if (m.type === "island" && m.lat != null) {
      L.circle([m.lat, m.lon], { radius: (m.radius_nm || 0.5) * 1852, color: "#ff8a5c", weight: 1,
        fillColor: "#ff8a5c", fillOpacity: 0.16 }).addTo(map);
      pin(m.lat, m.lon, m.name + " · leave " + (m.rounding && m.rounding !== "none" ? m.rounding : "either"), "#ff8a5c");
    } else if (m.type === "gate" && m.lat != null && m.lat2 != null) {
      L.polyline([[m.lat, m.lon], [m.lat2, m.lon2]], { color: "#f5b13d", weight: 3 }).addTo(map);
      pin(m.lat, m.lon, m.name, "#f5b13d"); pin(m.lat2, m.lon2, m.name + " (NE)", "#f5b13d", 3);
    } else if (m.lat != null) {
      pin(m.lat, m.lon, m.name + (m.rounding && m.rounding !== "none" ? " · " + m.rounding : ""), "#2f9bff");
    }
  });
  const fpRaw = (course.finish || {}).points;
  const fp = (Array.isArray(fpRaw) ? fpRaw : []).filter((p) => p && p.lat != null && p.lon != null);
  if (fp.length === 2) L.polyline([[fp[0].lat, fp[0].lon], [fp[1].lat, fp[1].lon]], { color: "#f5c451", weight: 3 }).addTo(map);
  fp.forEach((p, k) => pin(p.lat, p.lon, k === 0 ? "Finish" : "Finish (2)", "#f5c451", k === 0 ? 1 : 3));
  (stations || []).forEach((s) => {
    if (!s || s.lat == null || s.lon == null) return;
    const on = s.on !== false;
    const mk = L.circleMarker([s.lat, s.lon], { radius: 4, color: "#5b2bb5", weight: 1.5,
      fillColor: on ? "#b48cff" : "#ffffff", fillOpacity: on ? 1 : 0.5 })
      .bindTooltip(esc(s.id), { permanent: on, direction: "right", className: "cm-pin cm-station" }).addTo(map);
    if (on) {
      mk.on("mouseover click", () => { const t = mk.getTooltip(); t && t.getElement() && t.getElement().classList.add("cm-force"); });
      mk.on("mouseout", () => { const t = mk.getTooltip(); t && t.getElement() && t.getElement().classList.remove("cm-force"); });
      mk._cmPrio = 4; pins.push(mk);
    }
    if (fitStations) pts.push([s.lat, s.lon]);
  });
  // Declutter: in priority order (start, finish, marks in course order, 2nd finish/gate points) each
  // label goes right of its pin, else left, else is hidden until hovered/tapped. Re-run after every
  // zoom/pan so zooming in brings labels back.
  const declutter = () => {
    const kept = [];
    const hits = (r) => kept.some((k) => r.left < k.right + 2 && r.right > k.left - 2 && r.top < k.bottom + 2 && r.bottom > k.top - 2);
    pins.slice().sort((a, b) => a._cmPrio - b._cmPrio).forEach((mk) => {
      const t = mk.getTooltip(), el = t && t.getElement();
      if (!el) return;
      el.classList.remove("cm-hidden");
      let placed = null;
      for (const dir of ["right", "left"]) {
        if (t.options.direction !== dir) { t.options.direction = dir; t.update(); }
        const r = el.getBoundingClientRect();
        if (!r.width) return;
        if (!hits(r)) { placed = r; break; }
      }
      if (placed) kept.push(placed);
      else { t.options.direction = "right"; t.update(); el.classList.add("cm-hidden"); }
    });
  };
  map.on("zoomend moveend resize", declutter);
  if (pts.length) map.fitBounds(pts, { padding: [42, 42], maxZoom: 12 });
  else { map.setView([20, 0], 2); L.popup().setLatLng([20, 0]).setContent("No positions yet. Fill in the marks below.").openOn(map); }   // no venue default (#312)
  setTimeout(() => { try { map.invalidateSize(); declutter(); } catch (e) {} }, 80);   // settle tiles after the innerHTML layout
}

/* ---------- placeholders (all sections are now built) ---------- */

/* ---------- Gameplan / Optimizer (Lab-1) ---------- */
const Opt = { races: null, models: null, raceId: null, def: null, courseId: null,
  chosen: null, running: false, result: null, resolution: "auto", start: "", startDefault: null };

// What a BLANK Start routes from (#92) — the server decides (app/racestart.py): our division's gun,
// else the earliest gun; "now" only when there's no gun time or it has passed. Said in plain text
// under the field, not a tooltip.
async function optLoadStartDefault() {
  Opt.startDefault = null;
  if (!Opt.raceId) return;
  try {
    const r = await apiGet("/api/races/" + encodeURIComponent(Opt.raceId) + "/start");
    if (r.ok) Opt.startDefault = await r.json();
  } catch (e) { /* label falls back to the generic line */ }
  // re-word the note the moment the gun passes, if the screen is still open then
  clearTimeout(Opt.startTimer);
  const sd = Opt.startDefault, ms = sd && sd.race_start ? sd.race_start.epoch * 1000 - Date.now() : -1;
  if (sd && sd.source === "race_start" && ms > 0 && ms < 2 ** 31 - 1)
    Opt.startTimer = setTimeout(() => optStartInput(Opt.start), ms + 1000);
}
function optStartNote() {
  const sd = Opt.startDefault ? Object.assign({}, Opt.startDefault) : null, tz = optTz();
  // the screen can sit open past the gun — the server then routes from now, so say that
  if (sd && sd.source === "race_start" && sd.race_start.epoch <= Date.now() / 1000) sd.source = "now_passed";
  if ((Opt.start || "").trim()) {
    // echo the UTC the route will use, so the zone can't be misread (#100 G31)
    const e = optStartEpoch();
    const utc = tz && e != null ? `${new Date(e * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC. ` : "";
    return utc + "Routes from the time you picked. Clear it to route from "
      + (!sd || sd.source === "race_start" ? "the race start." : "now.");
  }
  const when = (e) => epochToWall(e, tz || "UTC").replace("T", " ") + " " + (tz ? tzAbbr(tz, e) : "UTC");
  if (!sd) return "Blank routes from the race start if a gun time is set, otherwise from now.";
  const rs = sd.race_start;
  if (sd.source === "race_start")
    return `Blank = race start: ${rs.division} gun, ${when(rs.epoch)}.`;
  if (sd.source === "now_passed")
    return `Blank = now. The ${rs.division} start (${when(rs.epoch)}) has passed.`;
  return "Blank = now. No gun time is set for this race. Add it on the Fleet tab.";
}
function optStartInput(v) {
  Opt.start = v;
  const n = document.getElementById("optStartNote"); if (n) n.textContent = optStartNote();
  const z = document.getElementById("optStartTz"); if (z) z.textContent = optStartZone();
}
// The zone's short name at a moment, e.g. "EDT" (or "GMT-4" where the zone has none).
function tzAbbr(tz, epoch) {
  try {
    const p = new Intl.DateTimeFormat("en-US", { timeZone: tz, timeZoneName: "short" })
      .formatToParts(new Date((epoch != null ? epoch : Date.now() / 1000) * 1000));
    return (p.find((x) => x.type === "timeZoneName") || {}).value || tz;
  } catch (e) { return tz; }
}
// The Start label's zone: the race zone's short name at the picked time (else the race start).
function optStartZone() {
  const tz = optTz(); if (!tz) return "UTC";
  const sd = Opt.startDefault, e = optStartEpoch();
  return tzAbbr(tz, e != null ? e : sd && sd.race_start ? sd.race_start.epoch : null);
}

// The race venue's IANA timezone, if the loaded RaceDefinition carries one.
function optTz() { return (Opt.def && Opt.def.timezone) || ""; }

// Offset (ms) of `tz` at `date`: (the same wall-clock read as if it were UTC) − the real UTC.
function tzOffsetMs(tz, date) {
  const dtf = new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23",
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const p = {};
  for (const part of dtf.formatToParts(date)) p[part.type] = part.value;
  const asUTC = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second);
  return asUTC - date.getTime();
}

// A wall-clock time (y/mo/d/h/mi) interpreted in `tz` → epoch seconds (DST-aware, two-pass).
function zonedWallToEpoch(y, mo, d, h, mi, tz) {
  const naive = Date.UTC(y, mo - 1, d, h, mi);
  const o1 = tzOffsetMs(tz, new Date(naive));
  const o2 = tzOffsetMs(tz, new Date(naive - o1));   // settle DST-boundary cases
  return (naive - o2) / 1000;
}

// Parse the "Start" field — the datetime-local picker's "YYYY-MM-DDThh:mm" value (a space separator
// and an optional :ss are also accepted). Interpreted in the race's local timezone when one is known,
// else as UTC. Returns epoch seconds, or null if blank/invalid.
function optStartEpoch() {
  const m = (Opt.start || "").trim().match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::\d{2})?$/);
  if (!m) return null;
  const [, y, mo, d, h, mi] = m.map(Number);
  const tz = optTz();
  return tz ? zonedWallToEpoch(y, mo, d, h, mi, tz)
            : Date.UTC(y, mo - 1, d, h, mi) / 1000;
}

async function renderGameplan() {
  const view = document.getElementById("view");
  if (!Opt.races) {
    view.innerHTML = '<div class="loading">Loading…</div>';
    try {
      Opt.races = (await (await apiGet("/api/races")).json()).races || [];
      const md = await (await apiGet("/api/models")).json();
      Opt.models = md.models; Opt.defaultModels = md.default;
      Opt.chosen = Opt.chosen || md.default.slice();
      await reloadBoats();
    } catch (e) { view.innerHTML = '<div class="placeholder">Couldn\'t load Gameplan.</div>'; return; }
  }
  { const want = pickRace(Opt.races, Opt.raceId);          // the race picked on any tab
    if (want && want !== Opt.raceId) await optPickRace(want, false); }
  await optLoadStartDefault();
  if (stale("gameplan")) return;
  view.innerHTML = `<div class="opt">
    <div class="card">
      <h3>Gameplan <span class="muted" style="font-weight:400">— best route on the forecast</span></h3>
      <div class="opt-groups">
        <div class="opt-group">
          <div class="opt-group-h">Course</div>
          <label>Race
            <select id="optRace" onchange="optPickRace(this.value)">
              ${Opt.races.map((r) => `<option value="${esc(r.race_id)}" ${r.race_id === Opt.raceId ? "selected" : ""}>${esc(r.name)}</option>`).join("")}
            </select></label>
          <label>Course <select id="optCourse" onchange="Opt.courseId=this.value; if (typeof Study !== 'undefined') Study.mount('studyCard')">${optCourseOpts()}</select></label>
          <label>Start (<span id="optStartTz">${esc(optStartZone())}</span>) <input type="datetime-local" id="optStart"
            value="${esc(Opt.start || "")}" oninput="optStartInput(this.value)"></label>
          <span id="optStartNote" class="opt-start-note">${esc(optStartNote())}</span>
        </div>
        <div class="opt-group">
          <div class="opt-group-h">Boat &amp; charts</div>
          ${optBoatControls()}
          <button class="mini" onclick="toggleBoatModel()">${Opt.showBoatModel ? "Hide" : "Show"} boat speeds &amp; sails</button>
        </div>
        <div class="opt-group">
          <div class="opt-group-h">Weather models</div>
          <div class="opt-models">${optModelChecks()}</div>
          ${typeof mcControls === "function" ? mcControls() : ""}
          <label>Ensemble runs <input type="number" id="optEns" value="0" min="0" style="width:64px" oninput="updateEnsembleControl()"></label>
          <span id="optEnsHint" class="muted" style="font-size:12px"></span>
          <div id="optEnsCost" class="muted" style="font-size:12px;margin-top:2px"></div>
        </div>
      </div>
      <div id="boatModelOut"></div>
      <div class="opt-run">
        <label class="optchk"><input type="checkbox" id="optAvoid" checked> Avoid land &amp; zones</label>
        <label class="optchk"><input type="checkbox" id="optWaves" checked> Waves</label>${qhelp("Slows the boat in waves. Uncheck for flat water.")}
        <label class="optchk"><input type="checkbox" id="optCurrent" checked> Current</label>${qhelp("Includes water current. Run once without it to see what it's worth.")}
        <label class="optchk"><input type="checkbox" id="optPerModel"> Route per model <span class="muted">(slower)</span></label>${qhelp("Also routes each weather model on its own and draws them all.")}
        <label class="optchk"><input type="checkbox" id="optCrit"> Time-loss band <span class="muted">(slower)</span></label>${qhelp("Shades where you can sail and lose under 5, 10 or 20 min on the best route. Narrow band: the route matters. Wide: the side hardly matters. A rough guide when the wind changes fast.")}${typeof ReverseLines !== "undefined" ? ReverseLines.optionHtml() + qhelp(ReverseLines.HELP) : ""}
        <label class="optchk">Detail
          <select id="optRes" oninput="updateResHint()">
            <option value="fast"${Opt.resolution === "fast" ? " selected" : ""}>Fast</option>
            <option value="auto"${(Opt.resolution || "auto") === "auto" ? " selected" : ""}>Auto</option>
            <option value="fine"${Opt.resolution === "fine" ? " selected" : ""}>Fine</option>
          </select></label>${qhelp("Fine is sharper near shore but slower. Fast is quicker.")}
        <button id="optRun" onclick="runOptimize()" ${Opt.running ? "disabled" : ""}>${Opt.running ? "Routing…" : "Find route →"}</button>
        <span id="optResHint" class="muted" style="font-size:11px"></span>
      </div>
      <div class="muted" style="font-size:12px;margin-top:6px">Routes the course on live weather. First run about 1 min.
        ${qhelp("Downloads forecasts from NOAA and ECMWF and sails them on the boat's own polar. Later runs reuse the download. Prep only: nothing changes after the start (rule 41).")}</div>
    </div>
    <div id="optOut"></div>
    <div id="studyCard"></div>
    <div class="card">
      <h3>Playbook <span class="muted" style="font-weight:400">— which side, and when to switch</span></h3>
      <div class="muted" style="font-size:12px;margin-bottom:8px">Routes many forecasts. Says which side to start and what would change it.
        ${qhelp("Groups the routes by which side of the first beat they favour. Claude writes the reasons, the cost and what would change the call, plus a decision tree. Freeze it to take it on the boat.")}</div>
      <label class="muted" style="font-size:12px">Depth
        <select id="pbFan" style="margin:0 8px 0 4px">
          <option value="quick">Quick: 6 scenarios, ~5 min (race morning)</option>
          <option value="standard">Standard: 9 scenarios, ~7 min</option>
          <option value="deep" selected>Deep: 15 scenarios, ~15 min (early in the week)</option>
        </select></label>${qhelp("More scenarios cover more weather but take longer.")}
      <button id="pbRun" onclick="synthPlaybook()" ${Pb.running ? "disabled" : ""}>${Pb.running ? "Building…" : "Build playbook →"}</button>
      <div id="pbOut"></div>
    </div></div>`;
  if (Opt.showBoatModel) renderBoatModel();
  updateEnsembleControl();
  updateResHint();
  if (Opt.result) showResult(renderOptResult, Opt.result, "optOut");
  if (typeof Study !== "undefined") Study.mount("studyCard");      // #378 study batch
  if (Pb.result) showResult(renderPbResult, Pb.result, "pbOut");
}

// A result that fails to draw says so in its own box (#325): before, an exception here left the
// Gameplan blank with no word why (renderGameplan isn't awaited, so nothing caught it).
function showResult(render, r, outId) {
  try { render(r); } catch (e) {
    console.error(e);
    const out = document.getElementById(outId);
    if (out) out.innerHTML = `<div class="card"><div class="placeholder">Couldn't show this route: ${esc(String((e && e.message) || e))}</div></div>`;
  }
}

function optCourseOpts() {
  const cs = (Opt.def && Opt.def.courses) || [];
  if (!Opt.courseId && cs.length) Opt.courseId = cs[0].id;
  return cs.map((c) => `<option value="${esc(c.id)}" ${c.id === Opt.courseId ? "selected" : ""}>${esc(c.name || c.id)}</option>`).join("");
}
function optModelChecks() {
  const m = Opt.models || {};
  return Object.keys(m).map((k) => {
    const on = Opt.chosen.includes(k);
    const ens = m[k].kind === "ensemble" ? ` <span class="muted">(${m[k].members} runs)</span>` : "";
    return `<label class="optchk"><input type="checkbox" value="${k}" ${on ? "checked" : ""} onchange="optToggle('${k}',this.checked)"> ${esc(k.toUpperCase())}${ens}</label>`;
  }).join("");
}
function optToggle(k, on) {
  Opt.chosen = Opt.chosen.filter((x) => x !== k);
  if (on) Opt.chosen.push(k);
  updateEnsembleControl();
  if (typeof mcRepaint === "function") mcRepaint();     // corrections rows follow the picks (#384)
}

/* The chosen ensemble sources + their real member counts (from /api/models). The ensemble-members
   field only does anything when one is selected, and the request caps each source at this count —
   so the cap is the LARGEST selected ensemble (a smaller source just maxes out internally). */
function optEnsembleInfo() {
  const m = Opt.models || {};
  const ens = Opt.chosen.filter((k) => m[k] && m[k].kind === "ensemble");
  const max = ens.reduce((a, k) => Math.max(a, m[k].members || 0), 0);
  return { names: ens.map((k) => k.toUpperCase()), max };
}

/* Enable/disable + cap + explain the ensemble field reactively (Orca-style clutter-removal: a
   control that's inert until it's meaningful, with a dynamic cap + a cost/diminishing-returns hint).
   Called on render and whenever a model checkbox toggles. */
const RES_HINTS = {
  fast: "Fast: quickest, less sharp near shore.",
  auto: "Auto: balanced. The default.",
  fine: "Fine: sharpest near shore and tight marks. Slower.",
};
function updateResHint() {
  const sel = document.getElementById("optRes"), hint = document.getElementById("optResHint");
  if (!sel || !hint) return;
  hint.textContent = RES_HINTS[sel.value] || "";
  if (typeof Study !== "undefined") Study.repaint();   // #378 time estimate follows Detail
}

function updateEnsembleControl() {
  const inp = document.getElementById("optEns");
  const hint = document.getElementById("optEnsHint");
  const cost = document.getElementById("optEnsCost");
  if (!inp) return;
  const { names, max } = optEnsembleInfo();
  const on = max > 0;
  inp.disabled = !on;
  inp.max = on ? max : 0;
  if (!on) { inp.value = "0"; }
  else if (parseInt(inp.value || "0", 10) > max) { inp.value = String(max); }
  inp.style.opacity = on ? "1" : "0.5";
  if (hint) hint.textContent = on
    ? `0 = main forecast only. Up to ${max} runs of ${names.join(" + ")}.`
    : "Tick GEFS or ECMWF-ENS to use this.";
  if (cost) {
    const n = parseInt(inp.value || "0", 10) || 0;
    cost.textContent = on && n > 0
      ? `${n} extra forecast${n > 1 ? "s" : ""} to download. 10–20 is plenty.`
      : "";
  }
  if (typeof Study !== "undefined") Study.repaint();   // #378 run count follows models + ensemble
}

/* Boat profile ([B]): active boat + editable draft + chart source. Draft sets the ENC depth no-go,
   so it drives the route. Draft and depths show in feet or metres per the Lab's depth unit (#312);
   stored in metres either way. */
// `still` (optional): checked after the fetch, before anything is applied; false → nothing changes.
async function reloadBoats(still) {
  const bd = await (await apiGet("/api/boats")).json();
  if (still && !still()) return false;
  Opt.boats = bd.boats || []; Opt.activeBoat = bd.active; Opt.chartSource = bd.chart_source;
  Opt.depthUnit = bd.depth_unit === "m" ? "m" : "ft";
}
const depthUnit = () => (Opt.depthUnit === "m" ? "m" : "ft");
// metres → a number in the Lab's unit (1 decimal), "" when unknown
function depthVal(m) {
  if (m == null || m === "" || isNaN(m)) return "";
  m = Number(m);                                                   // a profile may hold "2.1"
  return (depthUnit() === "m" ? m : m / 0.3048).toFixed(1);
}
const depthTxt = (m) => (m == null || isNaN(m) ? "?" : depthVal(m) + " " + depthUnit());
async function optSetDepthUnit(u) {
  await apiPost("/api/boats/active", { depth_unit: u });
  await reloadBoats(); renderGameplan();
}
function optBoatControls() {
  const ab = (Opt.boats || []).find((b) => b.boat_id === Opt.activeBoat) || {};
  const u = depthUnit();
  const isEnc = Opt.chartSource === "enc";
  return `${boatPickerHtml("optBoat")}
    <label>Draft <input type="number" id="optDraft" step="0.1" min="0" value="${depthVal(ab.draft_m)}" style="width:64px" onchange="optSaveDraft()">
      <select id="optDepthUnit" onchange="optSetDepthUnit(this.value)" aria-label="Depth unit">
        <option value="ft" ${u === "ft" ? "selected" : ""}>ft</option>
        <option value="m" ${u === "m" ? "selected" : ""}>m</option>
      </select></label>
    <label title="How much of the polar speed this crew sails. 100% = full polar.">Helm % <input type="number" id="optHelm" step="1" min="30" max="100" value="${Math.round((ab.helm_factor ?? 1) * 100)}" style="width:58px" onchange="optSaveHelm()"></label>
    ${typeof pcControlHtml === "function" ? pcControlHtml(ab) : ""}
    ${typeof mhControlHtml === "function" ? mhControlHtml(ab) : ""}
    ${typeof rlControlHtml === "function" ? rlControlHtml(ab, Opt.def) : ""}
    <label>Charts
      <select id="optChart" onchange="optSetChart(this.value)">
        <option value="natural_earth" ${!isEnc ? "selected" : ""}>Basic coastline</option>
        <option value="enc" ${isEnc ? "selected" : ""}>NOAA charts (uses draft)</option>
      </select></label>
    <span class="muted">${isEnc ? "avoids water under " + depthTxt(ab.safety_depth_m) : "coastline only, no depths"}</span>`;
}
/* One boat, two places (Gameplan "Boat & charts" and Fleet "Our boat"): the same picker and the
   same New boat button. Picking sets the Lab's active boat AND fills the race's "Our boat" from it
   (an unsaved race edit, like typing). The latest pick or typed value wins. */
function boatPickerHtml(id) {
  return `<label>Boat
      <select id="${id}" onchange="pickBoat(this.value)">
        ${(Opt.boats || []).map((b) => `<option value="${esc(b.boat_id)}" ${b.boat_id === Opt.activeBoat ? "selected" : ""}>${esc(b.name)} (${depthTxt(b.draft_m)})</option>`).join("")}
      </select></label>
    <button type="button" class="mini" onclick="newBoatFromCert()">New boat</button>`;
}
// The page the picker sits on, repainted after a pick.
const repaintBoatPage = () => (activeSec === "fleet" ? (Lab.editDef ? paintFleet() : renderFleet()) : renderGameplan());
// The race a new boat's cert lookup leans on (its rating countries).
const boatRaceId = () => (activeSec === "fleet" ? Lab.sel : Opt.raceId) || null;
// The boat model's unsaved thresholds belong to the ACTIVE boat: settle them before it changes. They
// live on Gameplan/Learnings only, so Fleet never asks (its unsaved race edits stay as they are).
const boatGuard = () => (activeSec === "fleet" ? Promise.resolve(true) : confirmLeave());
// Same boat? Sail numbers when both have one (case, spaces and dashes ignored), else the names.
// Same rule as the server's certboat._same_boat.
function sameOwnBoat(own, boat) {
  const n = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  const a = n((own || {}).sail), b = n((boat || {}).sail_number);
  if (a && b) return a === b;
  return n((own || {}).boat) === n((boat || {}).name);
}
// The active boat when the race's "Our boat" is another boat (or empty), else null.
function ownMismatch(own, boats, activeId) {
  const ab = (boats || []).find((b) => b.boat_id === activeId);
  return ab && !sameOwnBoat(own, ab) ? ab : null;
}
// The fields a fill owns. Division and anything else stay as on screen; MMSI only when the profile
// gave one (the reply's MMSI differs from the one sent).
const OWN_FILL_KEYS = ["boat", "sail", "orc_gph", "rating", "rating_col", "tod_allowance", "tod_col"];
function ownFilled(own, filled, sent) {
  const out = Object.assign({}, own || {});
  if (!filled || typeof filled !== "object") return out;
  for (const k of OWN_FILL_KEYS) {
    if (k in filled) out[k] = filled[k]; else delete out[k];
  }
  if ((filled.mmsi || "") !== ((sent || {}).mmsi || "")) out.mmsi = filled.mmsi;
  return out;
}
// A pick's token, taken once when it starts: a later pick (gen), typing in "Our boat" (rev),
// another race (d) or another tab (sec) since then means this pick's fill must not land.
function fillToken() {
  return { gen: (Lab.ownFillGen = (Lab.ownFillGen || 0) + 1), rev: Lab.ownRev || 0, d: Lab.editDef,
           sec: activeSec };
}
const fillCurrent = (t) => Lab.editDef === t.d && t.gen === (Lab.ownFillGen || 0) &&
  t.rev === (Lab.ownRev || 0) && activeSec === t.sec;
// Active-boat writes go one at a time, in pick order, so the last pick is the one the server
// keeps; a pick overtaken before its turn skips its write.
let boatWrite = Promise.resolve();
// Fill the open race's "Our boat" from boat `id` (Fleet). An unsaved race edit, never a save.
async function fillOwnFromBoat(id, t) {
  t = t || fillToken();
  const d = t.d;
  if (!d || !d.race_id || Lab.isDraft || !fillCurrent(t)) return;
  const sent = Object.assign({}, d.own || {});
  try {
    const r = await apiPost("/api/fleet/own-from-boat", { race_id: d.race_id, boat_id: id,
      scoring: (d.rules_profile || {}).scoring || null, own: sent });
    const j = await r.json();
    if (!fillCurrent(t)) return;   // another race, a later pick or typing since: that wins
    if (!r.ok) { Lab.fleetMsg = j.detail || "Couldn't fill our boat."; Lab.fleetMsgErr = true; return; }
    d.own = ownFilled(d.own, j.own, sent);
    Lab.fleetMsg = j.note || ""; Lab.fleetMsgErr = !!j.note;
  } catch (e) { if (fillCurrent(t)) { Lab.fleetMsg = String(e.message || e); Lab.fleetMsgErr = true; } }
}
async function pickBoat(id) {
  const t = fillToken();                         // once, up front: a later pick or typing wins
  const later = () => t.gen !== Lab.ownFillGen;  // a later pick owns the rest (fill + repaint)
  const here = () => activeSec === t.sec;          // repaint only the tab the pick was made on
  if (!(await boatGuard())) return later() || !here() ? undefined : repaintBoatPage();   // Stay → repaint puts the picker back
  if (later()) return;
  Opt.activeBoat = id;
  // the old boat's speeds card can't be edited while the new boat loads: it reloads below
  // (a hidden card just drops it; opening the card loads the new boat's)
  const hadModel = !!Opt.showBoatModel;
  Opt.boatModel = null;
  const post = boatWrite.then(() => (later() ? null : apiPost("/api/boats/active", { boat_id: id })));
  boatWrite = post.catch(() => {});
  let saved = null;
  try { saved = await post; } catch (e) { saved = { ok: false }; }
  if (later()) return;
  if (!saved || !saved.ok) {                     // the server kept the old boat: say so, fill nothing
    await reloadBoats(() => !later());
    if (hadModel && !later()) {                  // the card goes back to the boat still active
      try { const bm = await (await apiGet("/api/crossovers")).json(); if (!later()) bmLoaded(bm); }
      catch (e) { if (!later()) bmLoaded({ error: String(e) }); }
    }
    if (!later() && here()) { repaintBoatPage(); alert("Couldn't switch the boat. Try again."); }
    return;
  }
  await reloadBoats(() => !later());            // a later pick's list and active boat stand
  if (later()) return;
  if (hadModel) {   // the card shows the new boat's model, not the old one's
    let bm;
    try { bm = await (await apiGet("/api/crossovers")).json(); } catch (e) { bm = { error: String(e) }; }
    if (later()) return;                         // never over a later pick's model
    bmLoaded(bm);
  }
  // Fleet: fill the open race now (unless typed over since). Gameplan: Fleet fills when it next opens.
  if (t.sec === "fleet") {
    if (!here()) return;                         // left Fleet: no race edit behind the leave check
    Lab.ownFill = null; await fillOwnFromBoat(id, t);
    if (later() || !here()) return;
    syncDirty();
  } else Lab.ownFill = id;
  if (here()) repaintBoatPage();
}
// Fleet, "Our boat" is another boat than the Lab's active one → one line to fill it from there.
function fleetBoatLine(own) {
  const ab = ownMismatch(own, Opt.boats, Opt.activeBoat);
  return ab ? `<div class="muted" style="font-size:13px;margin-top:6px">Gameplan uses <b>${esc(ab.name)}</b>.
    <button type="button" class="mini" onclick="pickBoat(Opt.activeBoat)">Use it here</button></div>` : "";
}
/* New boat from its ORC certificate: paste the cert link, its number or the sail number → Look up
   shows what the public ORC list holds → Create boat saves it (the link itself is never opened). */
function nbPreviewHtml(p) {
  const rows = [["Boat", p.name], ["Sail", p.sail_number], ["Class", p.boat_class],
    ["Draft", depthTxt(p.draft_m)], ["Length", p.loa_m ? depthVal(p.loa_m) + " " + depthUnit() : "?"],
    ["GPH", p.gph ?? "?"], ["Certificate", p.ref_no + (p.issue_date ? ", issued " + p.issue_date : "")],
    ["Polar", p.polar_rows ? p.polar_rows + " speeds" : "none"]];
  return `<table class="nb-prev">${rows.map(([k, v]) => `<tr><td class="muted">${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</table>`;
}
function newBoatFromCert() {
  const el = document.createElement("div");
  el.className = "modal-back";
  el.innerHTML = `<div class="modal" role="dialog" aria-modal="true" aria-labelledby="nbH">
    <h3 id="nbH">New boat</h3>
    <p><label>ORC certificate link, number or sail number<br>
      <input id="nbCert" style="width:100%" autocomplete="off"></label></p>
    <p><label>Country (if not in the sail number) <input id="nbCountry" style="width:70px" maxlength="3" autocomplete="off"></label></p>
    <div id="nbOut"></div>
    <div class="modal-btns">
      <button data-c="cancel">Cancel</button>
      <button data-c="look" class="primary">Look up</button>
      <button data-c="create" class="primary" hidden>Create boat</button>
    </div></div>`;
  const $ = (s) => el.querySelector(s);
  const out = $("#nbOut");
  let found = null, gen = 0;
  const body = (save) => ({ cert: $("#nbCert").value.trim(), country: $("#nbCountry").value.trim() || null,
                            race_id: boatRaceId(), save });
  // a typed change outdates the preview: Create saves only the certificate shown
  const stale = () => { gen++; found = null; $("[data-c=create]").hidden = true; out.innerHTML = ""; };
  async function look() {
    const g = ++gen;
    found = null; $("[data-c=create]").hidden = true;
    if (!$("#nbCert").value.trim()) { out.innerHTML = '<p class="err">Enter a link, number or sail number.</p>'; return; }
    out.innerHTML = '<p class="muted">Looking up…</p>';
    try {
      const r = await apiPost("/api/boats/from-orc", body(false));
      const j = await r.json();
      if (g !== gen) return;                       // a newer lookup or an edit since
      if (!r.ok) {
        const where = (j.searched || []).length ? " Searched: " + j.searched.join(", ") + "." : "";
        out.innerHTML = `<p class="err">${esc((j.detail || "Not found.") + where)}</p>`; return;
      }
      found = j;
      out.innerHTML = nbPreviewHtml(j.preview) + `<p class="muted">Found in the ${esc(j.country)} list.</p>`;
      $("[data-c=create]").hidden = false; $("[data-c=create]").focus();
    } catch (e) { if (g === gen) out.innerHTML = `<p class="err">${esc(String(e.message || e))}</p>`; }
  }
  async function create() {
    if (!found) return;
    $("[data-c=create]").disabled = true;
    try {
      const r = await apiPost("/api/boats/from-orc", { cert: found.preview.ref_no, country: found.country,
                                                       race_id: boatRaceId(), save: true });
      const j = await r.json();
      if (!r.ok) { out.innerHTML = `<p class="err">${esc(j.detail || "Not saved.")}</p>`; $("[data-c=create]").disabled = false; return; }
      el.remove();
      await reloadBoats(); repaintBoatPage();
      if (j.boat_id !== Opt.activeBoat) {
        const c = await askModal(j.updated ? "Boat updated" : "Boat added",
          `${esc(j.note)} Use <b>${esc(j.summary.name)}</b> now?`,
          [{ c: "no", label: "Not now", cls: "" }, { c: "yes", label: "Use this boat", cls: "primary" }], "yes", "no");
        if (c === "yes") await pickBoat(j.boat_id);
      } else {
        // the active boat's polar changed: the open speeds card reloads, but never over unsaved
        // edits (confirmLeave asks) and never with a failed fetch (the card keeps what it had)
        if (Opt.boatModel && await boatGuard()) {
          try {
            const cr = await apiGet("/api/crossovers");
            if (cr.ok) { bmLoaded(await cr.json()); repaintBoatPage(); }
          } catch (e) { /* keep the card as it was */ }
        }
        await askModal("Boat updated", esc(j.note), [{ c: "ok", label: "OK", cls: "primary" }], "ok", "ok");
      }
    } catch (e) { out.innerHTML = `<p class="err">${esc(String(e.message || e))}</p>`; $("[data-c=create]").disabled = false; }
  }
  el.addEventListener("click", (e) => {
    const c = e.target.dataset ? e.target.dataset.c : null;
    if (e.target === el || c === "cancel") el.remove();
    else if (c === "look") look();
    else if (c === "create") create();
  });
  el.addEventListener("input", (e) => { if (e.target.tagName === "INPUT") stale(); });
  el.addEventListener("keydown", (e) => {
    if (e.key === "Escape") el.remove();
    else if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); look(); }
  });
  document.body.appendChild(el);
  $("#nbCert").focus();
}
async function optSetChart(src) {
  Opt.chartSource = src;
  await apiPost("/api/boats/active", { chart_source: src });
  renderGameplan();
}
// one or two fields of the active boat, merged on the server so quick edits don't overwrite each other (#436)
function optSaveBoatFields(fields) {
  return apiPost("/api/boats/" + encodeURIComponent(Opt.activeBoat) + "/fields", fields);
}
async function optSaveDraft() {
  const v = parseFloat(document.getElementById("optDraft").value);
  if (isNaN(v) || v <= 0) return;
  const m = depthUnit() === "m" ? v : v * 0.3048;                  // entered in the Lab's unit, read before any await
  await optSaveBoatFields({ draft_m: Math.round(m * 10000) / 10000 });  // stored in metres
  await reloadBoats(); renderGameplan();
}
async function optSaveHelm() {
  let pct = parseFloat(document.getElementById("optHelm").value);
  if (isNaN(pct)) return;
  pct = Math.max(30, Math.min(100, pct));                          // clamp to the modelled range
  await optSaveBoatFields({ helm_factor: Math.round(pct) / 100 });
  await reloadBoats(); renderGameplan();
}
/* Boat-model review: the polars + sail crossovers frozen into the playbook → loaded onto the copilot */
async function toggleBoatModel() {
  Opt.showBoatModel = !Opt.showBoatModel;
  if (Opt.showBoatModel && !Opt.boatModel) {
    try {
      bmLoaded(await (await apiGet("/api/crossovers")).json());
      Opt.polarGrid = await (await apiGet("/api/polars")).json();
    } catch (e) { bmLoaded({ error: String(e) }); }
  }
  renderGameplan();
}

function renderBoatModel() {
  const out = document.getElementById("boatModelOut"); if (!out) return;
  const m = Opt.boatModel;
  if (!m) { out.innerHTML = '<div class="loading">Loading boat model…</div>'; return; }
  if (m.error || !m.crossovers) { out.innerHTML = `<div class="placeholder">Boat model not available: ${esc(m.error || "no sail data")}</div>`; return; }
  out.innerHTML = boatModelCard(m);
}

// Sail palette (mirrors the .sail-bg-* CSS) — used to hatch the toss-up overlap bands in two colors.
const SAIL_COLORS = { J1: "#36b3ff", J2: "#66a9e0", J3: "#9b8cff", C0: "#4dd6c9", SS: "#f28cc4", A3: "#f5c451", S1: "#ff8042" };
// A sail's family (#305): the boat model's `sail_families`, else the usual shorthand (the same rules
// as shared/sail_vocab.py). A sail with no colour of its own wears its family's.
const SAIL_SHORTHAND = [[/^(C0|CODE ?0)/, "code0"], [/^(SS|STAY)/, "staysail"], [/^J\d/, "jib"],
  [/^G\d/, "genoa"], [/^A\d/, "asym"], [/^S\d/, "sym"]];
const FAMILY_COLORS = { jib: "#36b3ff", genoa: "#36b3ff", code0: "#4dd6c9", staysail: "#f28cc4",
  asym: "#f5c451", sym: "#ff8042" };
function sailFamily(s, m) {
  const fams = (m || Opt.boatModel || {}).sail_families || {};
  const n = String(s || "").toUpperCase();
  if (fams[n]) return fams[n];
  const hit = SAIL_SHORTHAND.find(([rx]) => rx.test(n));
  return hit ? hit[1] : "other";
}
// the boat's first sail of a family ("asym" → its A3), or null
function sailOfFamily(fam, m) {
  return ((m || {}).inventory || (m || {}).sail_inventory || []).find((s) => sailFamily(s, m) === fam) || null;
}
const sailColor = (s) => SAIL_COLORS[s] || FAMILY_COLORS[sailFamily(s)] || "#8899a6";
function hexRgba(hex, a) {
  const h = String(hex).replace("#", "");
  const n = parseInt(h.length === 3 ? h.replace(/(.)/g, "$1$1") : h, 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}

// The boat-model card HTML (crossover bands + jib change-downs + polar grid). Returned as a string so
// both the Gameplan review panel and the Learnings library can embed it.
function boatModelCard(m) {
  const tws = m.tws_buckets || [];
  // crossover bands: a horizontal 0–180° TWA axis per TWS, colored per sail
  const bands = tws.map((t) => {
    const zones = (m.crossovers[String(t)] || []).map((z) => {
      const left = (z.twa_min / 180 * 100).toFixed(1);
      const w = ((z.twa_max - z.twa_min) / 180 * 100).toFixed(1);
      return `<div class="xo-zone sail-bg-${esc(z.short)}" style="left:${left}%;width:${w}%" title="${esc(z.label)} ${z.twa_min}–${z.twa_max}°">${esc(z.short)}</div>`;
    }).join("");
    // toss-up overlays: two sails within ~2% of target → a thin two-colour striped strip along the
    // bottom of the track, so a sail the winner-take-all bands erased on a near-tie reappears in its
    // own colour without covering the zone labels (#101 G32).
    const overlaps = ((m.overlaps || {})[String(t)] || []).map((o) => {
      const left = (o.twa_min / 180 * 100).toFixed(1);
      const w = ((o.twa_max - o.twa_min) / 180 * 100).toFixed(1);
      const c1 = hexRgba(sailColor(o.sails[0]), 1), c2 = hexRgba(sailColor(o.sails[1]), 1);
      const bg = `repeating-linear-gradient(90deg, ${c1} 0 6px, ${c2} 6px 12px)`;
      return `<div class="xo-ol" style="left:${left}%;width:${w}%;background:${bg}" title="Toss-up: ${esc(o.sails.join(" ≈ "))} at ${o.twa_min}–${o.twa_max}°. Either sail works."></div>`;
    }).join("");
    return `<div class="xo-row"><span class="xo-tws">${t} kts</span><div class="xo-track xo-tu">${zones}${overlaps}</div></div>`;
  }).join("");
  const inv = (m.inventory || []).map((s) => `<span class="sail sail-${esc(s)}">${esc(s)}</span>`).join(" ");
  return `<div class="card boatmodel">
    <h3>Boat model — speeds &amp; sail choice</h3>
    <div class="muted" style="font-size:12px;margin-bottom:10px">The route and the boat's sail calls use these. Check before you lock in. Source: ${esc(m.source || "—")}.</div>
    <div class="bm-inv">Sails: ${inv}</div>
    ${renderJibCrossovers(m)}
    ${renderSailConfig(m)}
    <div class="jib-edit bm-save">
      <button class="mini" onclick="bmSaveClick()">Save sail settings</button>
      <span id="bmSaveMsg" class="muted" style="font-size:11px">Saves jibs, Code 0 and reefs together.</span>
    </div>
    <h4>Best sail by wind angle and speed</h4>
    <div class="muted" style="font-size:11px;margin-bottom:4px">From the ORC certificate. <b>Striped strip</b> under a band = toss-up, either sail works.
      ${qhelp("The certificate rates one jib. The jib split comes from your wind settings above. Striped means two sails are within 1.5% of each other.")}</div>
    <div class="xo-axis"><span>0°</span><span>45°</span><span>90°</span><span>135°</span><span>180°</span></div>
    <div class="xo">${bands}</div>
    ${renderPolarGrid()}
  </div>`;
}

/* Upwind jib change-downs by TWS (the boat's own names, e.g. J1/J2/J3) — NOT in the ORC cert (it
   rates one headsail), so these are editable crew/sailmaker thresholds. Three bands, two
   boundaries; another number of bands shows but is edited in the boat file. */
function renderJibCrossovers(m) {
  const jc = m.jib_crossovers || [];
  if (!jc.length) return `<div class="muted" style="font-size:12px">No jib changes set. The route uses the rated jib only.</div>`;
  const max = 35;     // axis ceiling for the TWS bars (kn)
  const bars = jc.map((b) => {
    const lo = b.tws_min != null ? b.tws_min : 0;
    const hi = b.tws_max != null ? b.tws_max : max;
    const left = (lo / max * 100).toFixed(1), w = ((hi - lo) / max * 100).toFixed(1);
    const rng = b.tws_min == null ? `<${b.tws_max}` : b.tws_max == null ? `${b.tws_min}+` : `${b.tws_min}–${b.tws_max}`;
    return `<div class="xo-zone sail-bg-${esc(b.sail)}" style="left:${left}%;width:${w}%" title="${esc(b.sail)} ${rng} kts">${esc(b.sail)} ${esc(rng)}</div>`;
  }).join("");
  const f = Opt.bmEdit || bmFormFrom(m);   // the inputs show the form (edits survive a repaint)
  return `<h4>Upwind jib changes by wind speed</h4>
    <div class="muted" style="font-size:11px;margin-bottom:6px">Your crew's change points. They set the jib on each upwind leg.</div>
    <div class="xo-axis"><span>0</span><span>~9</span><span>~17</span><span>~26</span><span>35 kts</span></div>
    <div class="xo"><div class="xo-row"><span class="xo-tws">TWS</span><div class="xo-track">${bars}</div></div></div>
    ${jc.length === 3 ? `<div class="jib-edit">
      <label>${esc(jc[0].sail)}→${esc(jc[1].sail)} at <input type="number" id="jibT1" value="${attr(f.t1)}" min="2" max="34" step="0.5" style="width:58px" oninput="bmSet('t1',this.value)"> kts</label>
      <label>${esc(jc[1].sail)}→${esc(jc[2].sail)} at <input type="number" id="jibT2" value="${attr(f.t2)}" min="2" max="34" step="0.5" style="width:58px" oninput="bmSet('t2',this.value)"> kts</label>
    </div>` : ""}`;
}

/* Code 0 band + mainsail reef points — crew sail-config overlays the ORC cert can't express (it
   rates neither). Editable here (Learnings + Gameplan share this card); they set the sail CALLS
   across routing legs, the crossover chart, the frozen bundle boat_model and the copilot digest —
   routing SPEED stays the rated envelope (no invented numbers). */
function renderSailConfig(m) {
  const f = Opt.bmEdit || bmFormFrom(m);
  const kite = esc(sailOfFamily("asym", m) || "kite");    // the boat's own asym (#305)
  return `<h4>Code 0 — light-air reaching</h4>
    <div class="muted" style="font-size:11px;margin-bottom:6px">When to fly the Code 0. Sets the sail call, not the boat speed.
      ${qhelp("The certificate doesn't rate the Code 0, so route speed stays the jib speed. The band shows as C0 in the chart below, in the leg sail calls and in the playbook.")}</div>
    <div class="jib-edit">
      <label><input type="checkbox" id="c0On" ${f.c0On ? "checked" : ""} onchange="bmSet('c0On',this.checked)"> fly the Code 0</label>
      <label>under <input type="number" id="c0Tws" value="${attr(f.c0Tws)}" min="3" max="20" step="0.5" style="width:58px" oninput="bmSet('c0Tws',this.value)"> kts</label>
      <label>TWA <input type="number" id="c0Alo" value="${attr(f.c0Alo)}" min="30" max="150" step="5" style="width:58px" oninput="bmSet('c0Alo',this.value)">–<input type="number" id="c0Ahi" value="${attr(f.c0Ahi)}" min="40" max="170" step="5" style="width:58px" oninput="bmSet('c0Ahi',this.value)">°</label>
    </div>
    <h4>Mainsail reef points</h4>
    <div class="muted" style="font-size:11px;margin-bottom:6px">Reef 1 to depower. A lower setting opens the slot when flying the ${kite}.</div>
    <div class="jib-edit">
      <label>Reef 1 (depower) at <input type="number" id="r1Tws" value="${attr(f.r1)}" min="4" max="45" step="0.5" style="width:58px" oninput="bmSet('r1',this.value)"> kts</label>
      <label>Reef 1 with the ${kite} at <input type="number" id="r1Slot" value="${attr(f.slot)}" min="4" max="45" step="0.5" style="width:58px" oninput="bmSet('slot',this.value)"> kts</label>
    </div>`;
}

/* The boat-model thresholds form — jib change-downs + Code 0 band + reef points — is ONE form with
   ONE save, and one source in the Lab's unsaved-edits mechanism (DIRTY_SOURCES). Its inputs bind to
   Opt.bmEdit as you type; Opt.bmClean is the form as the server has it. Saving posts only the
   section(s) that changed, so an edit in one section is never reverted by saving the other, and a
   repaint redraws the inputs from Opt.bmEdit. Lives on Learnings and the Gameplan review panel. */
const BM_JIB = ["t1", "t2"], BM_SC = ["c0On", "c0Tws", "c0Alo", "c0Ahi", "r1", "slot"];
const bmStr = (v) => (v == null || v === "" ? "" : isNaN(Number(v)) ? String(v) : String(Number(v)));
function bmFormFrom(m) {
  const jc = (m && m.jib_crossovers) || [], c0 = (m && m.code0) || {}, mr = (m && m.main_reefs) || {};
  return { t1: bmStr(jc[0] && jc[0].tws_max), t2: bmStr(jc[1] && jc[1].tws_max),
    c0On: c0.enabled !== false && c0.tws_max != null, c0Tws: bmStr(c0.tws_max ?? 9),
    c0Alo: bmStr(c0.twa_min ?? 55), c0Ahi: bmStr(c0.twa_max ?? 110),
    r1: bmStr(mr.r1_tws_kn), slot: bmStr(mr.r1_a3_slot_tws_kn) };
}
// A fresh /api/crossovers: the new baseline. Unsaved edits (if any) are kept on top of it — but only
// for the same boat; another boat's model starts clean (its thresholds are not this boat's edits).
function bmLoaded(m) {
  const keep = bmDirty() && !!m && !!Opt.boatModel && m.boat_id === Opt.boatModel.boat_id;
  Opt.boatModel = m;
  const f = m && m.crossovers ? bmFormFrom(m) : null;
  Opt.bmClean = f ? JSON.stringify(f) : null;
  if (!keep) Opt.bmEdit = f;
}
function bmSet(k, v) { if (Opt.bmEdit) Opt.bmEdit[k] = typeof v === "boolean" ? v : bmStr(v); }
function bmDirty() { return !!(Opt.bmEdit && Opt.bmClean) && JSON.stringify(Opt.bmEdit) !== Opt.bmClean; }
function bmDiscard() { Opt.bmEdit = Opt.bmClean ? JSON.parse(Opt.bmClean) : null; repaintBoatModel(); }
function repaintBoatModel() {
  const el = document.querySelector(".card.boatmodel");
  if (el && Opt.boatModel && Opt.boatModel.crossovers) el.outerHTML = boatModelCard(Opt.boatModel);
  syncDirty();
}
function bmMsg(t, bad) {
  const m = document.getElementById("bmSaveMsg");
  if (m) { m.textContent = t; m.style.color = bad ? "var(--warn)" : ""; }
}
async function bmSaveClick() {
  if (!bmDirty()) { bmMsg("Nothing to save."); return; }
  if (await saveBoatModel()) flashSavebar("Saved ✓");
}
// The request bodies for the sections of form f that differ from baseline `was`, validated first so
// a bad value can't leave a half-save. → {jib, sc} (null = section unchanged) or {err}.
function bmBodies(f, was) {
  const changed = (keys) => keys.some((k) => f[k] !== was[k]);
  let jib = null, sc = null;
  if (changed(BM_JIB)) {
    const t1 = parseFloat(f.t1), t2 = parseFloat(f.t2);
    // the boat's own three jibs, as its change-downs name them (#305)
    const n = (((Opt.boatModel || {}).jib_crossovers) || []).map((b) => b.sail);
    if (n.length !== 3) return { err: "Edit this boat's jib changes in its boat file." };
    if (isNaN(t1) || isNaN(t2) || t1 <= 0 || t1 >= t2) return { err: `${n[0]}→${n[1]} must be below ${n[1]}→${n[2]}.` };
    jib = { jib_crossovers: [{ sail: n[0], tws_max: t1 }, { sail: n[1], tws_min: t1, tws_max: t2 }, { sail: n[2], tws_min: t2 }] };
  }
  if (changed(BM_SC)) {
    const tws = parseFloat(f.c0Tws), alo = parseFloat(f.c0Alo), ahi = parseFloat(f.c0Ahi);
    // the same bounds /api/boats/sail-config enforces, checked before ANY post
    if (f.c0On && (isNaN(tws) || isNaN(alo) || isNaN(ahi) || alo >= ahi)) return { err: "Code 0: TWA min must be below max." };
    if (f.c0On && !(tws > 0 && tws <= 30 && alo >= 0 && ahi <= 180)) return { err: "Code 0: wind up to 30 kts, TWA within 0–180°." };
    const r1 = parseFloat(f.r1), slot = parseFloat(f.slot);
    if ([r1, slot].some((v) => !isNaN(v) && (v < 4 || v > 45))) return { err: "Reef points must be 4–45 kts (or blank)." };
    if (!isNaN(r1) && !isNaN(slot) && slot > r1) return { err: `The ${sailOfFamily("asym", Opt.boatModel) || "kite"} reef should be at or below the depower reef.` };
    sc = { code0: f.c0On ? { enabled: true, tws_max: tws, twa_min: alo, twa_max: ahi } : { enabled: false },
      main_reefs: { r1_tws_kn: isNaN(r1) ? null : r1, r1_a3_slot_tws_kn: isNaN(slot) ? null : slot } };
  }
  return { jib, sc };
}
// → true when saved (or nothing to save); false = a value is invalid or a post failed (message shown).
async function saveBoatModel() {
  if (!bmDirty()) return true;
  const f = JSON.parse(JSON.stringify(Opt.bmEdit)), sent = JSON.stringify(f);
  const pre = bmBodies(f, JSON.parse(Opt.bmClean));
  if (pre.err) { bmMsg(pre.err, true); return false; }
  bmMsg("Saving…");
  // The whole save — posts, the refetch and the new baseline — is ONE queued step, so leaving the tab
  // or Discard (both wait out the queue) can't run between the save and its baseline update.
  const ok = await queueDef(async () => {
    // diff against the baseline as it is NOW: an earlier save in the queue may have moved it
    const was = JSON.parse(Opt.bmClean), { jib, sc, err } = bmBodies(f, was);
    if (err) { bmMsg(err, true); return false; }
    const post = async (path, body) => {
      const r = await (await apiPost(path, body)).json();
      if (!r.saved) throw new Error(r.detail || "not saved");
      return r;
    };
    const clean = Object.assign({}, was);   // what the server holds so far
    try {
      if (jib) {
        await post("/api/boats/jib-crossovers", jib);
        BM_JIB.forEach((k) => { clean[k] = f[k]; });
      }
      if (sc) {
        await post("/api/boats/sail-config", sc);
        BM_SC.forEach((k) => { clean[k] = f[k]; });
      }
    } catch (e) {
      Opt.bmClean = JSON.stringify(clean);   // a section that did save is no longer dirty
      syncDirty(); bmMsg("Save failed: " + e.message, true);
      return false;
    }
    let fresh = null;
    try { fresh = await (await apiGet("/api/crossovers")).json(); } catch (e) {}
    if (fresh && fresh.crossovers) {
      Opt.boatModel = fresh;   // the bars + chart redraw from what the server now has
      if (JSON.stringify(Opt.bmEdit) === sent) { Opt.bmEdit = bmFormFrom(fresh); Opt.bmClean = JSON.stringify(Opt.bmEdit); }
      else Opt.bmClean = sent;   // edited again while the save ran → those edits stay unsaved
    } else Opt.bmClean = sent;
    return true;
  }).catch(() => { bmMsg("Save failed.", true); return false; });
  if (!ok) return false;
  repaintBoatModel();
  bmMsg("Saved.");
  return true;
}

function renderPolarGrid() {
  const g = Opt.polarGrid; if (!g || !g.grid) return "";
  if (!g.n_points) return `<div class="muted">${esc(g.note || "No polar for this boat.")}</div>`;
  const tws = g.tws_buckets, twa = g.twa_buckets;
  const head = `<tr><th>TWA \\ TWS</th>${tws.map((t) => `<th>${t}</th>`).join("")}</tr>`;
  const rows = twa.map((a) => `<tr><td class="pg-twa">${a}°</td>${tws.map((t) => {
    const v = g.grid[String(t)][String(a)];
    return `<td>${v == null ? "" : v.toFixed(1)}</td>`;
  }).join("")}</tr>`).join("");
  // folded by default: the full table pushed the Learnings tab's own cards far down (#101 G34)
  return `<details class="pg-fold" ${Opt.polarGridOpen ? "open" : ""} ontoggle="Opt.polarGridOpen=this.open">
    <summary><h4>Target boat speed (kn) by wind speed and angle</h4></summary>
    <div class="pg-wrap"><table class="pg">${head}${rows}</table></div>
    <div class="muted" style="font-size:11px;margin-top:4px">${g.n_points} points. The ORC speeds the route uses.</div>
  </details>`;
}

async function optPickRace(id, rerender = true) {
  Opt.raceId = id; rememberRace(id); Opt.courseId = null; Opt.result = null; Pb.result = null;
  try { Opt.def = await (await apiGet("/api/races/" + encodeURIComponent(id))).json(); }
  catch (e) { Opt.def = null; }
  if (rerender) renderGameplan();
}

async function runOptimize() {
  const out = document.getElementById("optOut");
  const ens = parseInt(document.getElementById("optEns").value || "0", 10) || 0;
  const avoidEl = document.getElementById("optAvoid");
  const pmEl = document.getElementById("optPerModel");
  const wavesEl = document.getElementById("optWaves");
  const currentEl = document.getElementById("optCurrent");
  const resEl = document.getElementById("optRes");
  Opt.resolution = resEl ? resEl.value : "auto";
  Opt.useWaves = wavesEl ? wavesEl.checked : true;
  Opt.useCurrent = currentEl ? currentEl.checked : true;
  const body = { race_id: Opt.raceId, course_id: Opt.courseId, models: Opt.chosen, ensemble_members: ens,
    avoid_land: avoidEl ? avoidEl.checked : true, per_model: pmEl ? pmEl.checked : false,
    resolution: Opt.resolution, use_waves: Opt.useWaves, use_current: Opt.useCurrent };
  const critEl = document.getElementById("optCrit");
  if (critEl && critEl.checked) body.criticality = true;                 // #379, opt-in
  if (typeof ReverseLines !== "undefined") ReverseLines.addToBody(body);   // #479, opt-in
  const startEpoch = optStartEpoch();
  if (startEpoch != null) body.start_epoch = startEpoch;
  const corr = typeof mcRequest === "function" ? mcRequest(Opt.raceId, Opt.chosen, optTz()) : null;
  if (corr) body.corrections = corr;                   // manual model corrections (#384)
  Opt.running = true; jobWebVersion(true);
  document.getElementById("optRun").disabled = true;
  document.getElementById("optRun").textContent = "Routing… (getting weather)";
  out.innerHTML = '<div class="card"><div class="loading">Getting the weather and routing the course…</div>' +
    '<div class="muted" id="optProg" style="font-size:12px;margin-top:6px"></div></div>';
  try {
    // background job — a slow/rate-limited weather source used to push the synchronous request
    // past the gateway's ~300 s cap (the old "timed out at the gateway" failure). Start + poll,
    // like the synthesis fan; the status's progress tail shows which source it's waiting on.
    const start = await (await apiPost("/api/optimize", body)).json();
    if (start.detail) throw new Error(start.detail);
    if (start.ok === false) throw new Error(start.note || "a route is already running");
    let r;
    while (true) {
      await new Promise((res) => setTimeout(res, 3000));
      const st = await (await apiGet("/api/optimize/status?job_id=" + encodeURIComponent(start.job_id || ""))).json();
      if (st.state === "done") { r = st.result; break; }
      if (st.state === "error") throw new Error(st.error || "routing failed");
      if (st.state === "idle") throw new Error("the route job stopped. Run it again.");
      const p = document.getElementById("optProg");
      if (p && st.progress && st.progress.length) p.textContent = st.progress[st.progress.length - 1];
    }
    // the race this route was asked for: its override buttons use it, whatever race is picked now
    if (r && typeof r === "object") r.race_id = r.race_id || body.race_id;
    Opt.result = r; Opt.running = false; jobWebVersion(false);
    renderGameplan();
  } catch (e) {
    Opt.running = false; jobWebVersion(false);
    out.innerHTML = '<div class="card"><div class="placeholder">Routing failed: ' + esc(String(e)) + '</div></div>';
    const b = document.getElementById("optRun"); if (b) { b.disabled = false; b.textContent = "Find route →"; }
  }
}

function renderOptResult(r) {
  const out = document.getElementById("optOut"); if (!out) return;
  if (!r.available) {
    // #370: a course that reached no mark keeps its route checks, so Override still shows
    out.innerHTML = `<div class="card"><div class="placeholder">No route: ${esc(r.note || "unavailable")}</div>
      ${r.start && r.start.note ? `<div class="opt-start-note">${esc(r.start.note)}</div>` : ""}
      ${safetyPanel(r.safety, "route", { race: r.race_id, course: r.course_id })}
      ${r.log ? `<div class="muted" style="font-size:12px">${r.log.map(esc).join("<br>")}</div>` : ""}</div>`;
    return;
  }
  const conf = r.route_confidence;
  const confCls = conf == null ? "" : conf >= 0.6 ? "ok" : conf >= 0.4 ? "warn" : "bad";
  const cov = r.wind_coverage;
  const covCls = cov == null ? "" : cov >= 0.9 ? "ok" : cov >= 0.6 ? "warn" : "bad";
  // Tier 3.2 — map-led "cockpit": the slippy map is the hero; the stats + collapsible result
  // sections (legs / briefing / wind field) live in a side rail beside it (stacks under on narrow).
  out.innerHTML = `<div class="opt-cockpit">
    <section class="cockpit-map"><div id="optMap" class="routemap routemap-hero"></div></section>
    <aside class="cockpit-rail">
      ${fcEndBanner(r.warnings)}
      <div class="rail-stats opt-stats">
        <div><b>${r.total_hours}</b><span>hours</span></div>
        <div><b>${r.total_sailed_nm}</b><span>nm sailed</span></div>
        <div><b>${r.total_direct_nm}</b><span>nm direct</span></div>
        <div><b>${r.total_tacks}</b><span>tacks/gybes</span></div>
        ${r.total_peels != null ? `<div title="Sail changes on the route. Skips a change when it doesn't pay."><b>${r.total_peels}</b><span>sail changes</span></div>` : ""}
        <div><b class="conf ${confCls}">${conf == null ? "—" : conf}</b><span>confidence (low ${r.min_confidence == null ? "—" : r.min_confidence})</span></div>
        <div><b class="conf ${covCls}">${cov == null ? "—" : Math.round(cov * 100) + "%"}</b><span>wind data</span></div>
        ${optCurrentStat(r)}
        ${optRealizedStat(r)}
      </div>
      <div class="rail-actions"><button id="pdfBtn" onclick="downloadGameplanPdf(this)" title="PDF of the route, legs, briefing and playbook, for the crew.">⬇ PDF report</button>
        <button id="shareBtn" onclick="shareGameplan(this)" title="A view-only link to the route player. No login needed.">🔗 Share player</button></div>
      ${r.start && r.start.note ? `<div class="opt-start-note">${esc(r.start.note)}</div>` : ""}
      ${optDegradedBanner(r)}
      ${typeof mcResultNote === "function" ? mcResultNote(r) : ""}
      ${typeof rlResultNote === "function" ? rlResultNote(r) : ""}
      ${typeof scRouteNote === "function" ? scRouteNote(r) : ""}
      ${seaDataNote(r.data, false)}
      ${safetyPanel(r.safety, "route", { race: r.race_id, course: r.course_id })}
      ${r.timed_out ? '<div class="pill warn">Routing ran out of time. The route may be incomplete.</div>' : ""}
      <details class="rail-sec" open><summary>Legs</summary>
        <div class="legs-head"><span class="muted" style="font-size:11px">Tap a leg to show it on the map.</span>
          <button class="mini" onclick="exportLegsCsv()" title="Leg table as a spreadsheet file.">⬇ CSV</button></div>
        ${optSailPlan(r)}
        <table class="legs"><thead><tr><th>To</th><th>Min</th><th>Point of sail</th><th>Sail</th><th>Tacks</th><th>TWS</th><th>TWD</th><th>Conf</th></tr></thead>
        <tbody>${r.legs.map((l, i) => optLegRow(l, i)).join("")}</tbody></table></details>
      <details class="rail-sec" open><summary>Briefing</summary><pre class="briefing">${esc(r.briefing || "")}</pre></details>
      <details class="rail-sec"><summary>Weather data &amp; land</summary>
        ${optObstacleNote(r)}
        ${(r.skipped_marks || []).length ? `<div class="muted" style="font-size:12px;margin-top:6px">Marks skipped (no position, fix in Course &amp; Marks): ${r.skipped_marks.map(esc).join(", ")}</div>` : ""}
        <div class="muted" style="font-size:12px;margin-top:6px">${(r.windfield.models || []).map((m) => m.note ? esc(m.note) :
          `${esc(m.model.toUpperCase())} ${esc(m.cycle)} — ${m.frames}${m.expected_frames ? "/" + m.expected_frames : ""} frames` +
          (m.cycle_fallbacks ? ` <span class="conf warn">(−${m.cycle_fallbacks} cycle)</span>` : "")).join(" · ")} · ${r.windfield.total_frames} frames total</div>
      </details>
      ${optModelSkill(r)}
    </aside></div>`;
  // the race's picked weather stations, when the picked race is the one this result routed
  const stDef = Opt.def && (!r.race_id || Opt.def.race_id === r.race_id) ? Opt.def : null;
  MapView.render("optMap", r, { stations: stationPicks(stDef) || [] });
}
function optLegRow(l, i) {
  const w = l.wind || {};
  const c = w.confidence, cc = c == null ? "" : c >= 0.6 ? "ok" : c >= 0.4 ? "warn" : "bad";
  return `<tr class="legrow" onclick="MapView.focusLeg(${i})" title="Show this leg on the map">
    <td>${esc(l.to)}</td><td>${l.leg_minutes}</td><td>${esc(l.point_of_sail || "—")}</td>
    <td>${l.sail ? `<span class="sail sail-${esc(l.sail)}">${esc(l.sail)}</span>` : "—"}${l.reef ? ` <span class="peelbadge" title="Main: ${esc(l.reef)}. ${esc(l.reef_why || "")}">▽${esc(l.reef)}</span>` : ""}${l.peels > 0 ? ` <span class="peelbadge" title="${l.peels} sail change(s) on this leg">⛵${l.peels}</span>` : ""}</td>
    <td>${l.tacks > 0 ? `<span class="tackbadge" title="${l.tacks} tack(s) or gybe(s) on this leg">⇄ ${l.tacks}</span>` : "0"}</td><td>${w.tws ?? "—"}</td><td>${w.twd ?? "—"}°</td>
    <td><span class="conf ${cc}">${c ?? "—"}</span></td></tr>`;
}

// CSV export of the leg table — Expedition's "email the crew" pattern, fully client-side.
function exportLegsCsv() {
  const r = Opt.result;
  if (!r || !r.legs) return;
  const hdr = ["leg", "to", "minutes", "eta_utc", "point_of_sail", "sail", "peels",
    "tacks", "direct_nm", "sailed_nm", "tws_kn", "twd_deg", "confidence"];
  const rows = r.legs.map((l, i) => {
    const w = l.wind || {};
    const eta = l.eta_epoch ? new Date(l.eta_epoch * 1000).toISOString().replace(".000Z", "Z") : "";
    return [i + 1, l.to, l.leg_minutes, eta, l.point_of_sail || "", (l.sail || "") + (l.reef ? "+" + l.reef : ""), l.peels ?? 0,
      l.tacks, l.direct_nm, l.sailed_nm, w.tws ?? "", w.twd ?? "", w.confidence ?? ""];
  });
  const csv = [hdr, ...rows].map((row) => row.map(csvCell).join(",")).join("\r\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `route_${esc(r.course_id || "course")}.csv`.replace(/[^\w.\-]/g, "_");
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function csvCell(v) {
  const s = String(v == null ? "" : v);
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

/* Public share link — freezes this gameplan into a read-only route-player page anyone with the
   link can open (unguessable token, no team login; served at /share/<token>). The PDF report
   also creates one automatically and embeds the link + QR. */
async function shareGameplan(btn) {
  const r = Opt.result;
  if (!r || !r.legs) { alert("Find a route first."); return; }
  const orig = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Creating link…"; }
  const raceName = (Lab.editDef && (Lab.editDef.name || Lab.editDef.race_id)) || Opt.raceId || "C4";
  try {
    const res = await apiPost("/api/share",
      { result: r, race_name: raceName, boat: (r.boat && r.boat.name) || r.boat_name || "" });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(j.detail || ("HTTP " + res.status));
    let copied = false;
    try { await navigator.clipboard.writeText(j.url); copied = true; } catch (e) { /* http or no permission */ }
    prompt(copied ? "Link copied. Send it to the crew:"
                  : "Copy this link and send it to the crew:", j.url);
  } catch (e) {
    alert("Share failed: " + String((e && e.message) || e));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = orig; }
  }
}

/* PDF report of the whole gameplan — the optimize result + (if synthesized) the branching playbook.
   Server-rendered (reportlab) so it's a clean, consistent, shareable document, streamed back as a blob
   and downloaded (same "email the crew" pattern as the CSV export, but the full report). */
async function downloadGameplanPdf(btn) {
  const r = Opt.result;
  if (!r || !r.legs) { alert("Find a route first."); return; }
  const orig = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Making PDF…"; }
  const raceName = (Lab.editDef && (Lab.editDef.name || Lab.editDef.race_id)) || Opt.raceId || "C4";
  try {
    const res = await apiPost("/api/gameplan/pdf",
      { result: r, playbook: (Pb && Pb.result && Pb.result.variants) ? Pb.result : null,
        race_name: raceName, boat: (r.boat && r.boat.name) || r.boat_name || "" });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      throw new Error(j.detail || ("HTTP " + res.status));
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = ("gameplan_" + raceName + ".pdf").replace(/[^\w.\-]/g, "_");
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
  } catch (e) {
    alert("PDF failed: " + String((e && e.message) || e));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = orig; }
  }
}

function optRealizedStat(r) {
  const rz = r.realized;
  if (!rz) return "";
  const pct = Math.round((rz.realized_pct ?? 1) * 100);
  const helm = Math.round((rz.helm_factor ?? 1) * 100);
  const hs = rz.sea_state_hs_mean || 0;
  const sea = hs > 0.05 ? ` · waves ~${hs.toFixed(1)}m` : "";
  const cls = pct >= 92 ? "ok" : pct >= 82 ? "warn" : "bad";
  // reshape gate: did the sea bend the route (⤳) or only tax the ETA (=)?
  const rsh = (hs > 0.05 && "wave_reshape" in rz)
    ? ` <span class="muted" title="${attr(rz.wave_reshape_note || "")}">${rz.wave_reshape ? "⤳ waves change route" : "= waves slow only"}</span>` : "";
  return `<div title="Route speed as % of the full polar (helm and waves). The gap is speed left to find."><b class="conf ${cls}">${pct}%</b><span>of polar · helm ${helm}%${sea}${rsh}</span></div>`;
}

// #308: what sea data a route, playbook or debrief used. Missing data is said plainly; tidal water
// with no current is loud (`loud`: show it here, where it isn't already in the warnings).
function seaDataNote(d, loud) {
  if (!d) return "";
  const notes = (d.notes || []).filter((n) => !/turned off/.test(n));
  const warn = loud && d.warning
    ? `<div class="pill bad" style="display:block;margin-top:8px;text-align:left"><b>⚠ ${esc(d.warning)}</b></div>` : "";
  const quiet = notes.length
    ? `<div class="muted sea-data" style="font-size:12px;margin-top:6px">${notes.map(esc).join(" ")}</div>` : "";
  return warn + quiet;
}

function optCurrentStat(r) {
  const c = r.current;
  if (!c || !c.loaded) return "";
  const src = c.label || (c.source || "current").toUpperCase();
  const peak = r.current_grid && r.current_grid.peak_drift_kn;
  const sub = c.source === "constant"
    ? `${c.drift_kn ?? "?"} kts @ ${c.set_deg ?? "?"}°`
    : `${peak ? `peak ${peak} kts` : "varies"}`;
  return `<div title="Water current included in leg times. Source ${esc(src)}."><b>${esc(src)}</b><span>current · ${esc(sub)}</span></div>`;
}

// Venue weather-model skill panel: each model weighted by its MEASURED past accuracy at this venue
// (forecast-vs-observed), recency-weighted across seasons. Weights are applied automatically, so we
// always show them + the RMSE that earned them + a button to deepen the history (pre-2021 archives).
function optModelSkill(r) {
  const s = r.model_skill;
  if (!s) return "";
  const btn = `<button class="mini" onclick="runModelSkillBackfill()" id="mskBackfill"
    title="Adds older forecasts (back to 2005) for this venue. Runs once.">⏳ Add older years (2005+)</button>`;
  if (!s.enabled) {
    return `<details class="rail-sec"><summary>Model skill</summary>
      <div class="muted" style="font-size:12px">${esc(s.note || s.reason || "not weighting")}.
      Using default model weights.</div>
      ${s.venue_key ? `<div class="muted" style="font-size:11px;margin-top:4px">Venue ${esc(s.venue_key)}${s.station ? " · " + esc(s.station) : ""}</div>${btn}` : ""}
      ${typeof ownSkillRail === "function" ? ownSkillRail(s) : ""}
    </details>`;
  }
  const rows = (s.table || []).map((t) => {
    const db = (t.bias_speed_kn || t.bias_dir_deg)
      ? `<span class="muted" title="usual direction error, corrected">${t.bias_dir_deg > 0 ? "+" : ""}${t.bias_dir_deg || 0}°</span>` : "—";
    const yrs = t.n_years ? ` <span class="muted" style="font-size:10px">${t.n_years}y</span>` : "";
    const wcell = t.reference
      ? `<span class="muted" title="Shown for reference. Not used in the route.">ref</span>`
      : `<b class="conf ${(t.weight >= 1.15) ? "ok" : (t.weight <= 0.85) ? "bad" : ""}">×${t.weight == null ? 1 : t.weight}</b>`;
    return `<tr><td>${esc(t.model.toUpperCase())}${yrs}</td><td>${t.vector_rmse_kn}</td>
      <td>${wcell}</td><td>${db}</td><td class="muted">${t.n}</td></tr>`;
  }).join("");
  const deep = s.deep ? `<span class="pill ok" title="Includes older forecasts (HRRR 2015+, GEFS 2005+)">older years</span>` : "";
  const total = (s.table || []).reduce((a, t) => a + (t.n || 0), 0);
  const nSt = (s.station || "").split("+").filter(Boolean).length;
  return `<details class="rail-sec" open><summary>Model skill — past accuracy here ${deep}</summary>
    <div class="muted" style="font-size:11px;margin-bottom:8px">
      How close each model's past forecasts were to the measured wind here. Better models count more in the route.
      ${qhelp("Lower error = more trusted. Each model's usual direction and speed error is corrected before mixing. The weights apply to the route above automatically.")}</div>
    <div class="rail-stats opt-stats" style="margin-bottom:8px">
      <div title="${esc(s.station_name || s.station || "")}"><b>${nSt || "—"}</b><span>obs station${nSt === 1 ? "" : "s"}</span></div>
      <div><b>${s.n_years || 1}</b><span>seasons</span></div>
      <div title="Race dates ±21 days, each year"><b>${s.window ? esc(s.window[0]) + "–" + esc(s.window[1]) : "—"}</b><span>years</span></div>
      <div title="Forecast vs measured pairs, all models"><b>${total.toLocaleString()}</b><span>comparisons</span></div>
      <div title="Older years count less. This is when a year counts half."><b>${s.recency_halflife_y}y</b><span>half weight after</span></div>
    </div>
    <div class="muted" style="font-size:10px;margin-bottom:3px">measured: ${esc(s.station || "—")} (${esc(s.obs_source || "")}) · forecasts: 2021+ ${s.deep ? "+ older years" : ""}</div>
    <table class="legs"><thead><tr>
      <th title="Model (years of data)">Model</th><th title="Typical wind error, kn. Lower is better.">Error kn</th>
      <th title="How much this model counts. 'ref' = not used.">Weight</th>
      <th title="Usual direction error, corrected">Bias</th>
      <th title="Number of comparisons">n</th></tr></thead>
      <tbody>${rows}</tbody></table>
    ${typeof ownSkillRail === "function" ? ownSkillRail(s) : ""}
    <div style="margin-top:6px">${btn}</div>
    <div id="mskMsg" class="muted" style="font-size:11px;margin-top:4px"></div>
  </details>`;
}

/* The deep backfill is a server-side BACKGROUND JOB (a full seasonal span ~an hour) — start it,
   then poll /status; the button/note live-update and the panel refreshes when the weights land. */
async function runModelSkillBackfill() {
  const b = document.getElementById("mskBackfill"); const msg = document.getElementById("mskMsg");
  if (!b) return;
  b.disabled = true; b.textContent = "Adding older years… (you can keep working)";
  const setMsg = (t) => { const m = document.getElementById("mskMsg"); if (m) m.textContent = t; };
  setMsg("Starting…");
  const body = { race_id: Opt.raceId, course_id: Opt.courseId };
  const se = optStartEpoch(); if (se != null) body.start_epoch = se;
  try {
    const start = await jsonOrFriendly(await apiPost("/api/model-skill/backfill", body));
    if (start.detail || (start.ok === false && !start.job)) throw new Error(start.detail || start.note || "refused");
    const poll = setInterval(async () => {
      try {
        const st = await (await api("/api/model-skill/backfill/status")).json();
        if (st.state === "running") {
          const last = (st.progress || []).slice(-1)[0];
          setMsg("Running… " + (last || "") + " (up to an hour, you can leave this page)");
          return;
        }
        clearInterval(poll);
        if (st.state === "done") {
          if (Opt.result) Opt.result.model_skill = st.result;
          if ((location.hash || "#races").slice(1) === "gameplan") renderGameplan();
        } else {
          setMsg("Failed: " + esc(String(st.error || st.state)));
          const btn = document.getElementById("mskBackfill");
          if (btn) { btn.disabled = false; btn.textContent = "⏳ Add older years (2005+)"; }
        }
      } catch (e) { /* transient poll error — keep polling */ }
    }, 5000);
  } catch (e) {
    setMsg("Failed: " + esc(String(e.message || e)));
    b.disabled = false; b.textContent = "⏳ Add older years (2005+)";
  }
}

function optSailPlan(r) {
  const sp = r.sail_plan || [];
  if (!sp.length) return "";
  const seq = sp.map((s) => `<span class="sail sail-${esc(s.sail)}">${esc(s.sail)}</span>`).join(' <span class="muted">→</span> ');
  return `<div class="sailplan"><span class="muted">Sail plan:</span> ${seq}</div>`;
}

/* ---------- Branching playbook (Lab-2b) ---------- */
const Pb = { running: false, result: null, freezing: false };

async function synthPlaybook() {
  const out = document.getElementById("pbOut");
  const ens = parseInt((document.getElementById("optEns") || {}).value || "0", 10) || 0;
  const wavesEl = document.getElementById("optWaves");
  const body = { race_id: Opt.raceId, course_id: Opt.courseId, models: Opt.chosen, ensemble_members: ens,
    use_waves: wavesEl ? wavesEl.checked : true,
    fan_depth: (document.getElementById("pbFan") || {}).value || "standard" };
  const startEpoch = optStartEpoch();
  if (startEpoch != null) body.start_epoch = startEpoch;
  Pb.running = true; Pb.result = null; Pb.jobId = null; jobWebVersion(true);
  Pb.ctx = { race: body.race_id, course: body.course_id };   // what this playbook is built on
  const b = document.getElementById("pbRun"); if (b) { b.disabled = true; b.textContent = "Building… (about 10 min)"; }
  out.innerHTML = '<div class="loading" style="margin-top:10px">Routing each forecast scenario and writing the playbook. About 10 min. You can keep working.</div>';
  try {
    const start = await (await apiPost("/api/playbook/synthesize", body)).json();
    if (start.ok === false) throw new Error(start.note || "a playbook is already building");
    // background job — poll for the bundle (the fan runs far past the gateway timeout)
    while (true) {
      await new Promise((r) => setTimeout(r, 10000));
      const st = await (await apiGet("/api/playbook/synthesize/status?job_id=" + encodeURIComponent(start.job_id || ""))).json();
      if (st.state === "done") { Pb.result = st.bundle; Pb.jobId = start.job_id; break; }
      if (st.state === "error") { Pb.result = { available: false, note: st.error }; break; }
      if (st.state === "idle") { Pb.result = { available: false, note: "the playbook job stopped. Run it again." }; break; }
    }
  } catch (e) {
    Pb.result = { available: false, note: String(e) };
  }
  Pb.running = false; jobWebVersion(false); renderGameplan();
}

function renderPbResult(b) {
  const out = document.getElementById("pbOut"); if (!out) return;
  if (b.available === false || !b.variants) {
    out.innerHTML = `<div class="placeholder" style="margin-top:10px">No playbook: ${esc(b.note || b.detail || "unavailable")}</div>
      ${safetyPanel(b.safety, "playbook", pbCtx(b))}`;
    return;
  }
  const safe = !!(b.safety && b.safety.ok);
  const agree = b.agreement == null ? "—" : Math.round(b.agreement * 100) + "%";
  const rec = (b.variants.find((v) => v.id === b.recommended) || {}).name || b.recommended || "—";
  const sig = b.signature;
  out.innerHTML = `<div class="pb">
    <div class="pb-head">
      ${fcEndBanner(b.warnings)}
      <div class="pb-headline">${esc(b.headline || "")}</div>
      <div class="pb-meta">
        <span class="pill ok">Start: ${esc(rec)}</span>
        <span class="pill">${agree} of forecasts agree</span>
        <span class="pill ${(b.decision_spread_min || 0) >= 15 ? "warn" : ""}">worth ~${Math.round(b.decision_spread_min || 0)} min</span>
        <span class="pill">${b.variants.length} options · ${(b.provenance || {}).n_scenarios || "?"} scenarios</span>
      </div>
      ${pbBoatModelNote(b)}
      ${pbWarnings(b, true)}
      ${seaDataNote(b.data, false)}
      ${safetyPanel(b.safety || { ok: false, problems: [{ text: "Built before route checks. Build the playbook again." }] }, "playbook", pbCtx(b))}
    </div>
    <div class="pb-variants">${b.variants.map((v) => pbVariantCard(v, v.id === b.recommended)).join("")}</div>
    ${pbPlaysSection(b)}
    ${pbDecisionTree(b)}
    <div class="pb-freeze">
      ${sig ? pbSigBox(b) :
        `<button id="pbFreeze" onclick="freezePlaybook()" ${Pb.freezing || !safe ? "disabled" : ""}>${Pb.freezing ? "Freezing…" : "🔒 Freeze for the boat"}</button>
         <span class="muted" style="font-size:12px">${safe ? "Saves a locked copy to send to the boat. No changes after the start." : "Can't freeze until the route checks pass. Fix them above, then build again."}</span>`}
    </div></div>`;
}

// ---- Playbook v2: the scenario PLAY LIBRARY (docs/PLAYBOOK_V2.md) -------------------------------
function pbPlaysSection(b) {
  const plays = b.plays || [];
  const robust = ((b.nominal || {}).robustness) || [];
  const cor = b.corridor;
  if (!plays.length && !robust.length) return "";
  const corLine = cor ? `<div class="muted" style="font-size:12px;margin:4px 0">
      <b>${cor.verdict === "geometry" ? "⚖ The side matters" : "🎯 Boat speed matters most"}:</b>
      ${esc(cor.note || "")} (most routes within ${cor.corridor_p90_nm ?? "—"} nm · worth up to ${cor.stakes_min ?? 0} min)</div>` : "";
  const robustLine = robust.length ? `<div class="muted" style="font-size:12px;margin:4px 0">
      ✅ Main plan still works if: ${robust.map((r) => esc(r.name || r.scenario)).join(" · ")}</div>` : "";
  const vs = b.venue_stats;
  const vsLine = vs ? `<div class="muted" style="font-size:11px;margin:4px 0">Typical here (${(vs.races || []).length} past race(s), ${vs.n_boats} boats): ${vs.xte_median_nm} nm off the plan (most within ${vs.xte_p90_nm}), ${vs.behind_median_min} min behind it (most within ${vs.behind_p90_min}).</div>` : "";
  return `<div style="margin-top:12px">
    <h4 style="margin:4px 0">Plays — ready answers if the weather changes (${plays.length})</h4>
    ${corLine}${robustLine}${vsLine}
    ${plays.map(pbPlayCard).join("")}
  </div>`;
}

function pbPlayCard(p) {
  const d = p.scenario || {};
  const preds = ((p.conditions || {}).predicates || [])
    .map((x) => `${esc(x.signal)} ${esc(x.op)} ${esc(String(x.value))}${x.sustain_min ? ` (≥${x.sustain_min} min)` : ""}`).join(" AND ");
  return `<details class="pb-var" style="margin-top:6px">
    <summary><b>${esc(p.name)}</b>
      <span class="pill">${esc(p.category)}</span>
      <span class="pill ${p.stakes_min >= 60 ? "warn" : ""}">worth ~${p.stakes_min ?? 0} min</span>
      ${p.favored_side ? `<span class="pill">${esc(p.favored_side)}</span>` : ""}
      <span class="muted" style="font-size:12px">${esc(p.summary || "")}</span></summary>
    <div class="pb-row"><span class="pb-lbl">You'll see</span><span>${esc((p.conditions || {}).narrative || "")}</span></div>
    ${preds ? `<div class="pb-row"><span class="pb-lbl">Triggers when</span><span class="mono" style="font-size:11px">${preds}</span></div>` : ""}
    ${p.rationale ? `<div class="pb-row"><span class="pb-lbl">Why</span><span>${esc(p.rationale)}</span></div>` : ""}
    ${p.tradeoffs ? `<div class="pb-row"><span class="pb-lbl">Cost</span><span>${esc(p.tradeoffs)}</span></div>` : ""}
    ${p.what_flips_it ? `<div class="pb-row flips"><span class="pb-lbl">Ends when</span><span>${esc(p.what_flips_it)}</span></div>` : ""}
    ${(p.response || {}).route ? `<div class="pb-row"><span class="pb-lbl">Route</span><span>${(p.response.route.legs || []).length} legs · ${p.response.route.total_sailed_nm ?? "—"} nm · ${p.response.route.total_tacks ?? "—"} tacks · sails ${esc(((p.response.route.sail_plan || []).map((s) => s.sail || s)).join("→") || "—")}</span></div>` : ""}
    ${(p.response || {}).guidance ? `<div class="pb-row"><span class="pb-lbl">The call</span><span><b>${esc(p.response.guidance)}</b></span></div>` : ""}
    ${p.boundary ? `<div class="pb-row"><span class="pb-lbl">Switch point</span><span>plan holds at ${p.boundary.holds}, changes by ${p.boundary.diverges}. Switch at <b>${p.boundary.threshold}</b>.</span></div>` : ""}
    ${(p.table || []).length ? `<div class="pb-row"><span class="pb-lbl">Per leg</span><span class="mono" style="font-size:11px">${p.table.map((r) => `${esc(r.to || `leg ${r.leg + 1}`)} · ${esc(r.side)} ${r.off_nm}nm: <b>${esc(r.verdict)}</b> (continue ${r.continue_min}m / rejoin ${r.rejoin_min}m)`).join("<br>")}</span></div>` : ""}
  </details>`;
}

// #242: the route checks. A route that fails one can't be frozen, deployed or sent as GPX. A mark the
// chart puts on land or shallow water can get a chart override, which opens the chart at that mark
// only. One click (#325): Override saves it and runs the route again.
// The race + course a playbook result was built on: its own, else what the build asked for.
function pbCtx(b) {
  return { race: (b && b.race_id) || (Pb.ctx && Pb.ctx.race), course: (b && b.course_id) || (Pb.ctx && Pb.ctx.course) };
}
// `ctx` = {race, course}: the race and course THIS result was routed on. The override buttons carry
// them, so a click never lands on whichever course is selected now (Codex on #287).
// Override is offered only where it helps (#325): a "blocked" mark the server says an override would
// open (`override`; a verdict from before #325 has none, and a chart block was all it could be).
// Not for a mark the router just didn't reach, nor one in a race zone, by an island or off the chart.
function safetyPanel(s, what, ctx) {
  if (!s) return "";
  // #405: each check's own state (safetychecks.js), ahead of the verdict
  const checks = typeof safetyChecksHtml === "function" ? safetyChecksHtml(s.checks) : "";
  const at = `data-race="${esc((ctx && ctx.race) || "")}" data-course="${esc((ctx && ctx.course) || "")}" data-what="${esc(what)}"`;
  const click = (remove) => `onclick="chartOverride(this.dataset.mark, ${remove}, this.dataset.race, this.dataset.course, this.dataset.what, this)"`;
  const done = new Set((s.overrides || []).map((o) => o.mark));
  const ov = (s.overrides || []).map((o) => `<li>${esc(o.mark)}: chart overridden${o.by && o.by !== "Lab" ? " by " + esc(o.by) : ""}${o.at ? ", " + esc(new Date(o.at * 1000).toISOString().slice(0, 16).replace("T", " ") + "Z") : ""}.${o.why ? " " + esc(o.why) : ""}
      <button class="mini" data-mark="${esc(o.mark)}" ${at} ${click(true)}>Remove</button></li>`).join("");
  // Cole on #242: no ENC depths (Canada) never fails a route; those legs are named here
  const notes = (s.notes || []).map((n) => `<div class="pill warn" style="display:block;margin-top:6px;text-align:left">
    ${esc(n.text || "No depth data: check the paper chart.")}${(n.legs || []).length ? `<br><span style="font-weight:400">${(n.legs || []).map(esc).join(", ")}</span>` : ""}</div>`).join("");
  if (s.ok) return checks + (ov ? `<div class="muted" style="font-size:12px;margin-top:6px">Route checks passed.<ul style="margin:2px 0 0 16px;padding:0">${ov}</ul></div>` : "") + notes;
  const canOverride = (p) => p.mark && p.code === "blocked" && p.override !== false && !done.has(p.mark);
  const items = (s.problems || []).map((p) => `<li>${p.route ? esc(p.route) + ": " : ""}${esc(p.text || p.code)}${p.fix ? " " + esc(p.fix) : ""}
      ${canOverride(p) ? `<button class="mini" data-mark="${esc(p.mark)}" ${at} ${click(false)}>Override</button>` : ""}</li>`).join("");
  return `<div class="pill bad" style="display:block;margin-top:8px;text-align:left">
    <b>⛔ Route checks failed. No freeze, Deploy or GPX${what === "route" ? " from this route" : ""}.</b>
    <ul style="margin:4px 0 0 16px;padding:0">${items}</ul>
    ${ov ? `<div style="font-weight:400;margin-top:4px">Chart overrides:<ul style="margin:2px 0 0 16px;padding:0">${ov}</ul></div>` : ""}</div>${checks}${notes}`;
}

// One click (#325): save (or remove) the override, then route again. `what` = which result the button
// is on: "route" (the Gameplan route: run it again, as Find route does) or "playbook" (say so inline:
// a build is ~10 min, so it's not started for you). No prompts, no confirm, no alert.
async function chartOverride(mark, remove, race, course, what, btn) {
  const rid = race, cid = course || null;   // the result's own race + course, never the picked one
  const say = (t) => {
    if (!btn) return;
    const sp = document.createElement("span");
    sp.className = "muted"; sp.style.marginLeft = "6px"; sp.textContent = t;
    btn.replaceWith(sp);
  };
  if (!rid) { say("Run the route again first."); return; }
  if (btn) { btn.disabled = true; btn.textContent = "Saving…"; }
  let r;
  try {
    // through the race-definition save queue, so it can't interleave with a tab's own save
    r = await queueDef(async () => {
      const res = await apiPost("/api/races/" + encodeURIComponent(rid) + "/chart-override",
        { course_id: cid, mark, remove: !!remove });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.detail || "error " + res.status);
      return j;
    });
  } catch (e) { say("Not saved: " + e.message); return; }
  syncOverrides(rid, r.course_id, r.chart_overrides);
  const verb = remove ? "Removed." : "Overridden.";
  // re-run only the route this button is on: same race + course as picked now, nothing running
  if (what === "route" && !Opt.running && rid === Opt.raceId && (!cid || cid === Opt.courseId)
      && document.getElementById("optRun")) {
    runOptimize();
    return;
  }
  say(verb + (what === "route" ? " Find route again." : " Build again."));
}

// The saved overrides into every copy of the race the Lab holds: the editor's (and its clean
// baseline, so they don't read as an unsaved edit, and a later save of another tab can't put the
// old list back) and the Gameplan's.
function syncOverrides(rid, courseId, ov) {
  const apply = (d) => {
    if (!d || d.race_id !== rid) return;
    const cs = d.courses || [];
    const c = cs.find((x) => x.id === courseId) || (courseId == null ? cs[0] : null);
    if (!c) return;
    if (ov && Object.keys(ov).length) c.chart_overrides = ov; else delete c.chart_overrides;
  };
  if (Lab.editDef && Lab.editDef.race_id === rid) {
    apply(Lab.editDef);
    if (Lab.cleanDef) {
      try { const b = JSON.parse(Lab.cleanDef); apply(b); Lab.cleanDef = JSON.stringify(b); } catch (e) {}
    }
    syncDirty();
  }
  if (Opt.def && Opt.def !== Lab.editDef) apply(Opt.def);   // Opt is a const: never on window
}

// the routes' own warnings (forecast ended, shoreline, …), plain, before anything is deployed (#51)
function pbWarnings(b, bannerShown) {
  const fe = fcEndOf(b.warnings);
  const w = (b.warnings || []).filter((x) => x !== fe);
  const top = bannerShown ? "" : fcEndBanner(b.warnings);
  if (!w.length) return top;
  return top + `<div class="pill ${b.degraded ? "bad" : "warn"}" style="display:block;margin-top:8px;text-align:left">
    <b>⚠ ${b.degraded ? "Check before you deploy" : "Notes"}</b>
    <ul style="margin:4px 0 0 16px;padding:0">${w.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`;
}

function pbVariantCard(v, recommended) {
  const conf = v.route_confidence, cc = conf == null ? "" : conf >= 0.6 ? "ok" : conf >= 0.4 ? "warn" : "bad";
  const share = v.share == null ? "—" : Math.round(v.share * 100) + "%";
  const rng = v.hours_range ? ` · ${v.hours_range[0]}–${v.hours_range[1]} h` : "";
  return `<div class="pb-var${recommended ? " rec" : ""}">
    <div class="pb-var-top">
      <b>${esc(v.name)}</b>${recommended ? '<span class="pill ok">recommended</span>' : ""}
      <span class="pill">${share}</span>
      <span class="muted" style="font-size:12px">${v.total_hours ?? "—"} h${rng} · <span class="conf ${cc}">confidence ${conf ?? "—"}</span> · ${esc((v.supported_by || []).map((m) => m.toUpperCase()).join(", "))}</span>
    </div>
    <div class="pb-var-sum">${esc(v.summary || "")}</div>
    ${(v.warnings || []).length ? `<div class="pb-row"><span class="pb-lbl">⚠</span><span>${(v.warnings || []).map(esc).join(" ")}</span></div>` : ""}
    ${pbSailPlanRow(v)}
    ${v.rationale ? `<div class="pb-row"><span class="pb-lbl">Why</span><span>${esc(v.rationale)}</span></div>` : ""}
    ${v.tradeoffs ? `<div class="pb-row"><span class="pb-lbl">Cost</span><span>${esc(v.tradeoffs)}</span></div>` : ""}
    ${v.what_flips_it ? `<div class="pb-row flips"><span class="pb-lbl">What changes it</span><span>${esc(v.what_flips_it)}</span></div>` : ""}
  </div>`;
}

function pbBoatModelNote(b) {
  const m = b.boat_model; if (!m || !m.sail_inventory) return "";
  const inv = (m.sail_inventory || []).map((s) => `<span class="sail sail-${esc(s)}">${esc(s)}</span>`).join(" ");
  return `<div class="pb-boatmodel muted" style="font-size:12px;margin-top:6px">⛵ Sails in this plan: ${inv} · draft ${depthTxt(m.draft_m)}.</div>`;
}

function pbSailPlanRow(v) {
  const sp = v.sail_plan || [];
  if (!sp.length) return "";
  const seq = sp.map((s) => `<span class="sail sail-${esc(s.sail)}">${esc(s.sail)}</span>`).join(' → ');
  return `<div class="pb-row"><span class="pb-lbl">Sail plan</span><span>${seq}</span></div>`;
}

function pbDecisionTree(b) {
  const t = b.decision_tree || [];
  if (!t.length) return "";
  return `<div class="pb-tree"><h4>Decision tree</h4><ol>${t.map((n) => {
    const v = (b.variants.find((x) => x.id === n.variant) || {}).name || n.variant || "";
    return `<li><span class="pb-observe">${esc(n.observe || "")}</span> → <b>${esc(n.action || "")}</b>${v ? ` <span class="pill">${esc(v)}</span>` : ""}</li>`;
  }).join("")}</ol></div>`;
}

function pbSigBox(b) {
  const sig = b.signature;
  const pid = Pb.frozenId || "";        // the server's id (race, course, content digest: #249)
  return `<div class="pb-sig">
    <span class="pill ok">🔒 Frozen</span>
    <code title="sha256">${esc((sig.value || "").slice(0, 16))}…</code>
    <span class="muted" style="font-size:12px">New revision. Activate it in <a href="#deploy">Deploy</a> to send it.</span>
    <button class="mini" onclick="downloadPlaybook('${esc(pid)}')">Download playbook</button>
    <button class="mini" onclick="downloadPlaybookGpx('${esc(pid)}')" title="Marks, route and options for the chartplotter. Load it with ActiveCaptain or a memory card.">⤓ GPX for chartplotter</button>
  </div>`;
}

// The bundle download is an /api/* route (team-token gated), so a plain <a> navigation 401s — it
// can't carry the bearer header. Fetch it through the authed api() helper, then save the blob.
async function downloadPlaybook(pid) {
  try {
    const res = await apiGet("/api/playbooks/" + encodeURIComponent(pid) + "/download");
    if (!res.ok) throw new Error("download failed (" + res.status + ")");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = pid + ".json";
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
  } catch (e) { alert("Couldn't download the playbook: " + e.message); }
}

// The gameplan as GPX for the boat's chartplotter (the GPSMAP imports GPX via ActiveCaptain /
// a memory card and draws it on the chart). Same authed-fetch dance as the bundle download.
async function downloadPlaybookGpx(pid) {
  try {
    const res = await apiGet("/api/playbooks/" + encodeURIComponent(pid) + "/gpx?variants=all");
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "download failed (" + res.status + ")");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = pid + ".gpx";
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
  } catch (e) { alert("Couldn't download the GPX: " + e.message); }
}

async function freezePlaybook() {
  if (!Pb.result) return;
  Pb.freezing = true;
  const b = document.getElementById("pbFreeze"); if (b) { b.disabled = true; b.textContent = "Freezing…"; }
  try {
    // #242: the server freezes the playbook it built (by job), not the copy in the browser
    const res = await apiPost("/api/playbook/freeze", { job_id: Pb.jobId });
    const r = await res.json();
    if (r.frozen) { Pb.result = r.bundle; Pb.frozenId = r.id; }
    else if (r.detail) alert("Not frozen. " + r.detail);    // #242: refused, and why
  } catch (e) { /* leave the draft; user can retry */ }
  Pb.freezing = false; renderGameplan();
}

/* ---------- Lock-in & Deploy ---------- */
const Dep = { races: null, raceId: null, ready: null, sel: null, busy: false, boat: null, boatBusy: false };

async function renderDeploy() {
  const view = document.getElementById("view");
  if (!Dep.races) {
    view.innerHTML = '<div class="loading">Loading…</div>';
    try { Dep.races = (await (await apiGet("/api/races")).json()).races || []; }
    catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  }
  { const rid = pickRace(Dep.races, Dep.raceId); if (Dep.raceId && rid !== Dep.raceId) Dep.sel = null; Dep.raceId = rid; }
  if (!Dep.raceId) { view.innerHTML = noRaceYet(); return; }
  try { Dep.ready = await (await apiGet("/api/deploy?race_id=" + encodeURIComponent(Dep.raceId))).json(); }
  catch (e) { view.innerHTML = '<div class="placeholder">Couldn\'t load the deploy page.</div>'; return; }
  if (stale("deploy")) return;
  paintDeploy();
  depCheckBoat();
  depLoadPlume();
}

// ---- Forecast plume: every router model along the planned route, run by run (app/plume.py) —
// the same payload the boat caches; drawn with the console's own plume.js.
const Plume = { data: null, field: "tws", only: null, busy: false, note: "" };
async function depLoadPlume() {
  try { Plume.data = await (await apiGet("/api/plume")).json(); } catch (e) { Plume.data = { error: e.message }; }
  const el = document.getElementById("depPlume");
  if (el && !stale("deploy")) el.innerHTML = plumePanelInner();
}
function plumeSet(k, v) {
  if (k !== "field" && k !== "only") return;
  Plume[k] = (k === "only" && (!v || Plume.only === v)) ? null : v; depLoadPlume();
}
document.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest("#depPlume button[data-pl-k]");
  if (b) plumeSet(b.dataset.plK, b.dataset.plV);
});
async function plumeRefresh() {
  Plume.busy = true; Plume.note = "Checking every model for a new run…"; depLoadPlume();
  try {
    await apiPost("/api/plume/refresh", {});
    for (let i = 0; i < 90; i++) {
      await new Promise((r) => setTimeout(r, 4000));
      const st = await (await apiGet("/api/plume/refresh/status")).json();
      Plume.note = (st.progress || []).slice(-1)[0] || Plume.note;
      if (st.state !== "running") { Plume.note = st.state === "error" ? "Failed: " + st.error : ""; break; }
      depLoadPlume();
    }
  } catch (e) {
    Plume.note = "Check failed: " + e.message;
  } finally {
    Plume.busy = false; depLoadPlume();
  }
}
async function plumeFollow(on) {
  await apiPost("/api/plume/target", on ? { race_id: Dep.raceId, playbook_id: (Dep.ready.lock_in || {}).playbook_id } : {});
  depLoadPlume();
}
function plumePanelInner() {
  const P = window.C4Plume, d = Plume.data;
  const head = `<h3>Forecast plume <span class="muted" style="font-weight:400">— every router model along the planned route, run by run (what the boat's Forecast tile shows)</span></h3>`;
  if (!d) return head + `<div class="muted">Loading…</div>`;
  if (d.error) return head + `<div class="banner warn">${esc(d.error)}</div>`;
  const tgt = d.target, lp = d.last_push, pl = d.plume;
  const frozenBar = d.paused ? `<div class="banner warn" style="margin:6px 0">Paused: race started ${esc(depStamp(d.race_start))}.</div>` : "";
  const follows = tgt ? `pinned to <b>${esc(tgt.race_id)}</b>${tgt.playbook_id ? ` · <code>${esc(tgt.playbook_id)}</code>` : ""}` : "following the race last pushed to the boat";
  const ctl = `<div class="opt-controls">
      <button onclick="plumeRefresh()" ${Plume.busy ? "disabled" : ""}>${Plume.busy ? "Checking…" : "Check for new runs now"}</button>
      ${tgt && tgt.race_id === Dep.raceId ? `<button class="ghost" onclick="plumeFollow(false)">Follow the boat's race</button>`
        : `<button class="ghost" onclick="plumeFollow(true)">Pin to this race${(Dep.ready.lock_in || {}).playbook_id ? " + active playbook" : ""}</button>`}
      <span class="muted">${follows}${d.recorder ? " · recorder on (hourly)" : " · recorder off (PLUME_RECORDER)"}</span>
    </div>${Plume.note ? `<div class="muted" style="font-size:12px">${esc(Plume.note)}</div>` : ""}`;
  const push = lp ? `<div class="muted" style="font-size:12px;margin-top:6px">Last push to the boat: ${esc(depStamp(lp.at))} (${esc(depAgo(lp.at))}) · ${lp.ok ? "✓ loaded" : "✗ " + esc(lp.error || "failed")}</div>` : `<div class="muted" style="font-size:12px;margin-top:6px">Not pushed to the boat yet.</div>`;
  if (!pl || !P || !P.available(pl)) return head + frozenBar + ctl + `<div class="muted">No runs recorded yet for this target.</div>` + push;
  const now = Date.now() / 1000;
  const b = (k, v, lab, on) => `<button class="${on ? "" : "ghost"}" data-pl-k="${esc(k)}" data-pl-v="${esc(v)}">${lab}</button>`;
  const picks = b("only", "", "All models", !Plume.only) + P.models(pl).map((m) => b("only", m.model, P.label(m.model), Plume.only === m.model)).join("");
  return head + frozenBar + ctl +
    `<div class="opt-controls">${b("field", "tws", "Speed", Plume.field === "tws")}${b("field", "twd", "Direction", Plume.field === "twd")} ${picks}</div>
     <div class="muted" style="font-size:12px">${esc(pl.label || "")} · newest run recorded ${esc(depAgo(pl.built_at))}</div>
     <div class="lab-plume" style="max-width:900px">${P.chartSvg(pl, { w: 860, h: 300, now: now, field: Plume.field, only: Plume.only, allRuns: true, back_h: 6, ahead_h: 24 })}
     ${P.legendHtml(pl, { only: Plume.only, cycles: true, now: now })}${P.runTimesHtml(pl, now)}</div>` +
    (typeof mcPlumeNote === "function" ? mcPlumeNote((tgt && tgt.race_id) || Dep.raceId) : "") + push;
}

// Live read of what the boat has loaded (read-only GETs over the Lab's Tailscale line). Slow when
// the boat is off the line (a few seconds of timeout), so it paints after the rest of the tab.
let depBoatSeq = 0;
async function depCheckBoat() {
  const seq = ++depBoatSeq;       // a slow older check must not overwrite a newer one (e.g. post-push)
  Dep.boatBusy = true; depPaintBoat();
  let boat;
  try {
    const res = await apiGet("/api/deploy/boat");
    boat = res.ok ? await res.json() : { error: "check failed (" + res.status + ")" };
  } catch (e) { boat = { error: e.message }; }
  if (seq !== depBoatSeq) return;
  Dep.boat = boat; Dep.boatBusy = false;
  if (!stale("deploy")) depPaintBoat();
}

function depPaintBoat() {
  const el = document.getElementById("depBoat");
  if (el && Dep.ready) el.innerHTML = boatPanelInner();
}

async function depPickRace(id) { Dep.raceId = id; rememberRace(id); Dep.sel = null; renderDeploy(); }

const depPill = (ok, label) => `<span class="pill ${ok ? "ok" : "warn"}">${ok ? "✓" : "⚠"} ${esc(label)}</span>`;

function paintDeploy() {
  const r = Dep.ready, lock = r.lock_in, pbs = r.playbooks || [], t = r.targets || {};
  if (!Dep.sel) Dep.sel = (lock && lock.playbook_id) || (pbs[0] && pbs[0].id) || "";
  const c = r.course, fl = r.fleet, ck = r.checklists;
  const pbReady = pbs.length > 0;
  const fmtDate = (e) => e ? new Date(e * 1000).toISOString().slice(0, 16).replace("T", " ") + "Z" : "—";
  // each freeze is its own revision (#249); only the ACTIVE one (the lock) is pushed
  const isActive = (b) => !!lock && b.id === lock.playbook_id && !r.lock_problem
    && !((b.signed_at || 0) > (lock.locked_at || 0));
  const pbRow = (b) => `<div class="dep-row"${b.id === Dep.sel ? ' style="font-weight:600"' : ""}>${isActive(b)
      ? `<span class="pill ok">● Active</span>`
      : `<button class="mini" onclick="depActivate('${esc(b.id)}')" ${Dep.busy ? "disabled" : ""}>Activate</button>`}
    <span><a href="javascript:void 0" onclick="Dep.sel='${esc(b.id)}'; paintDeploy()">Rev ${b.rev || "?"}</a> · ${esc(b.course_id || "—")} · ${esc(fmtDate(b.signed_at || b.generated_at))} · ${
      esc((b.degraded ? "⚠ " : "") + (b.signed ? "" : "draft · ") + (b.headline || "").slice(0, 60))} · ${b.n_variants} options${b.signature ? ` · <code>${esc(b.signature)}…</code>` : ""}${b.legacy ? ` <span class="muted">(old id)</span>` : ""}</span></div>`;
  const selPb = pbs.find((b) => b.id === Dep.sel) || {};

  document.getElementById("view").innerHTML = `<div class="opt">
    <div class="card">
      <h3>Lock-in &amp; Deploy <span class="muted" style="font-weight:400">— send the race prep to the boat</span></h3>
      <div class="opt-controls">
        <label>Race <select id="depRace" onchange="depPickRace(this.value)">
          ${Dep.races.map((x) => `<option value="${esc(x.race_id)}" ${x.race_id === Dep.raceId ? "selected" : ""}>${esc(x.name || x.race_id)}</option>`).join("")}
        </select></label>
      </div>

      <div class="dep-grid">
        <div class="dep-row">${depPill(r.reviewed, "Race reviewed")}<span class="muted">${r.reviewed ? "approved" : "approve it in the Races tab"}</span></div>
        <div class="dep-row">${depPill(c.ready, "Course")}<span class="muted">${esc(c.course_id || "—")} · ${c.marks} marks${c.skipped && c.skipped.length ? " · ⚠ " + c.skipped.length + " without a position (" + c.skipped.map(esc).join(", ") + ")" : ""}</span></div>
        <div class="dep-row">${depPill(fl.ready, "Fleet")}<span class="muted">${fl.roster} boats${fl.scoring ? " · " + esc(fl.scoring) : ""}${fl.tracker_permitted ? " · tracker permitted" : ""}${(fl.stale_ratings || []).length ? ` · <b>${fl.stale_ratings.length} old rating${fl.stale_ratings.length === 1 ? "" : "s"} not sent. Re-read ratings.</b>` : ""}</span></div>
        <div class="dep-row">${depPill(ck.ready, "Checklists")}<span class="muted">${ck.total} items · ${ck.ipad} go to the iPad as reminders</span></div>
        <div class="dep-row">${depPill((r.watch || {}).ready, "Watch plan")}<span class="muted">${(r.watch || {}).ready ? (r.watch.blocks + " watches. The iPad can still change them.") : "optional. Set it up in the Races tab."}</span></div>
        <div class="dep-row">${depPill(pbReady, "Playbook")}<span class="muted">${pbReady ? pbs.length + " frozen for this race" : "Build and freeze one in Gameplan."}</span></div>
      </div>
    </div>

    <div class="card">
      <h3>Playbook revisions</h3>
      ${pbReady ? `
        <div class="muted" style="font-size:12px;margin-bottom:6px">Each freeze is a new revision. Only the active one is sent.</div>
        <div class="dep-grid" id="depPbs">${pbs.map(pbRow).join("")}</div>
        ${pbWarnings(selPb)}` : `<div class="muted">No frozen playbook yet. Build one in <a href="#gameplan">Gameplan</a> and freeze it. Then activate it here.</div>`}
      ${lock ? `<div class="banner ok" style="margin-top:10px">● Active: <code>${esc(lock.playbook_id)}</code>${lock.signed ? ` · signature <code>${esc(lock.signature)}…</code>` : " · <b>unsigned</b>"} · ${esc(fmtDate(lock.locked_at))}</div>` : `${pbReady ? `<div class="banner warn" style="margin-top:10px">No active revision. Activate one to send it.</div>` : ""}`}
      ${r.lock_problem ? `<div class="banner warn" style="margin-top:10px">⚠ ${esc(r.lock_problem)}</div>` : ""}
      ${r.lock_note && !r.lock_problem ? `<div class="banner warn" style="margin-top:10px">⚠ ${esc(r.lock_note)}</div>` : ""}
    </div>

    <div class="card" id="depBoat">${boatPanelInner()}</div>

    <div class="card" id="depPlume">${plumePanelInner()}</div>

    ${lock ? deployPanel(lock, t) : ""}
  </div>`;
}

const depStamp = (e) => e ? new Date(e * 1000).toISOString().slice(0, 16).replace("T", " ") + "Z" : "—";
function depAgo(e) {
  if (!e) return "";
  const m = Math.max(0, Math.round((Date.now() / 1000 - e) / 60));
  if (m < 1) return "just now";
  if (m < 60) return m + " min ago";
  if (m < 48 * 60) return Math.round(m / 60) + " h ago";
  return Math.round(m / 1440) + " days ago";
}

// "What's on the boat": the live read when the boat answers, the last recorded push always, and
// plain warnings when the boat's load is not the homework locked in here.
function boatPanelInner() {
  const lp = (Dep.boat && Dep.boat.last_push) || (Dep.ready && Dep.ready.last_push) || {};
  const last = lp.last, lastOk = lp.last_ok;
  const b = Dep.boat && Dep.boat.boat;
  const lock = Dep.ready && Dep.ready.lock_in;
  const rid = Dep.raceId;
  const eng = (b && b.engine) || {}, cop = (b && b.copilot) || {};
  const epb = eng.playbook, cpb = cop.playbook;
  const warns = [];
  let liveRace = null;            // the race the boat itself says it holds (live read only)

  // live line
  let live;
  if (Dep.boatBusy && !b) live = `<div class="banner">Checking the boat…</div>`;
  else if (Dep.boat && Dep.boat.error) live = `<div class="banner warn">Couldn't check the boat (${esc(Dep.boat.error)}). Showing the last push only.</div>`;
  else if (b && !b.reachable) live = `<div class="banner warn"><b>Can't reach the boat.</b> Nothing below is live. ${last ? `This is the last push (${esc(depAgo(last.at))}). The boat may have changed since.` : "No push on record either."}<div class="muted" style="font-size:12px;margin-top:4px">${esc(eng.error || cop.error || "")}</div></div>`;
  else if (b) {
    const rows = [];
    const pbText = (p) => !p ? "no answer" : p.loaded === false ? "no playbook loaded" : p.loaded == null ? (p.note || "unknown") :
      `${esc(p.race_id || "?")}${p.id ? ` · <code>${esc(p.id)}</code>` : ""}${p.variants != null ? ` · ${p.variants} variants` : ""}${p.plays != null ? ` · ${p.plays} plays` : ""}${p.signed != null ? (p.signed ? (p.signature_ok === false ? " · ⚠ signature doesn't match" : ` · signed${p.signature ? ` <code>${esc(p.signature)}…</code>` : ""}`) : " · unsigned") : ""}${p.partial ? ` · <span class="muted">older boat software: race only</span>` : ""}`;
    const okPill = (ok, label) => `<span class="pill ${ok ? "ok" : "warn"}">${ok ? "●" : "○"} ${esc(label)}</span>`;
    rows.push(`<div class="dep-row">${okPill(eng.reachable, "Pi engine")}<span>${eng.reachable ? "playbook: " + pbText(epb) : "unreachable" + (eng.error ? " — " + esc(eng.error) : "")}</span></div>`);
    if (eng.course) rows.push(`<div class="dep-row"><span class="pill" style="visibility:hidden">● Pi engine</span><span>course: ${eng.course.available ? `${esc(eng.course.route || "?")} · ${eng.course.marks} marks${eng.course.mark_names && eng.course.mark_names.length ? ` <span class="muted">(${eng.course.mark_names.map(esc).join(" → ")})</span>` : ""}` : "none loaded"}</span></div>`);
    const oa = eng.orin_assets;
    if (oa) rows.push(`<div class="dep-row"><span class="pill" style="visibility:hidden">● Pi engine</span><span>re-route: ${!oa.available ? "no chart or boat profile" : `${oa.chart ? `chart for ${esc(oa.course_id || "?")}` : "no chart"} · ${oa.boat_id ? `boat ${esc(oa.boat_id)} <code>${esc(oa.boat_version || "")}</code>` : "no boat profile"}`}</span></div>`);
    // a boat with no Orin (#313): said, not shown as a failure
    if (cop.absent) rows.push(`<div class="dep-row"><span class="pill">– Orin copilot</span><span class="muted">${esc(cop.note || "No Orin on this boat.")}</span></div>`);
    else rows.push(`<div class="dep-row">${okPill(cop.reachable, "Orin copilot")}<span>${cop.reachable ? "playbook: " + pbText(cpb) : "unreachable" + (cop.error ? " — " + esc(cop.error) : "")}</span></div>`);
    live = `<div class="muted" style="font-size:12px">Checked · ${esc(depStamp(b.checked_at))}</div><div class="dep-grid">${rows.join("")}</div>`;

    // live mismatches
    liveRace = (epb && epb.race_id) || (cpb && cpb.loaded && cpb.race_id) || null;
    if (epb && cpb && epb.race_id && cpb.loaded && cpb.race_id && epb.race_id !== cpb.race_id)
      warns.push(`The Pi engine has <b>${esc(epb.race_id)}</b> but the Orin copilot has <b>${esc(cpb.race_id)}</b>. Push again so both match.`);
    if (liveRace && liveRace !== rid) {
      warns.push(`The boat is loaded for <b>${esc(liveRace)}</b>, not this race.`);
    } else if (lock && epb && epb.id && (epb.signature || "") !== (lock.signature || ""))
      // compared by signature: the engine names a bundle by race + start (the pre-#249 id), the
      // Lab by race + course + digest; the signature is what both agree on
      warns.push(`The boat's playbook (<code>${esc(epb.signature || epb.id)}</code>) is not the active one here (<code>${esc(lock.signature || lock.playbook_id)}</code>). Push to replace it.`);
    if ((epb && epb.loaded === false) || (cop.reachable && cpb && !cpb.loaded))
      warns.push(`${epb && epb.loaded === false ? "The Pi engine" : "The Orin copilot"} has no playbook loaded.`);
  }

  // last push
  const stepPills = (r) => (r.steps || []).map((x) => `<span class="pill ${x.ok ? "ok" : "warn"}" title="${esc(x.ok ? "" : ((x.detail || {}).error || (x.detail || {}).detail || ""))}">${x.ok ? "✓" : "✗"} ${esc(x.target)} · ${esc(x.step)}</span>`).join(" ");
  const pushLine = (r, label) => `<div style="margin-top:6px"><b>${label}</b> ${esc(depStamp(r.at))} <span class="muted">(${esc(depAgo(r.at))})</span> · ${esc(r.race_name || r.race_id || "?")}${r.playbook_id ? ` · playbook <code>${esc(r.playbook_id)}</code>` : " · <b>no playbook in this push</b>"} · ${r.ok ? `<span style="color:var(--accent2)">✓ all ${(r.steps || []).length} steps loaded</span>` : `<span style="color:var(--warn)">⚠ ${(r.steps || []).filter((x) => x.ok).length} of ${(r.steps || []).length} steps loaded</span>`}<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px">${stepPills(r)}</div></div>`;
  let pushes;
  if (!last) pushes = `<div class="muted" style="margin-top:6px">No push on record. Anything on the boat was loaded by hand or long ago.</div>`;
  else {
    pushes = pushLine(last, "Last push:");
    if (!last.ok && lastOk) pushes += pushLine(lastOk, "Last complete push:");
  }

  // a failed latest push always warns: the copilot's /health carries no bundle signature, so a
  // matching Pi playbook can't prove the Orin took the new one too
  if (last && !last.ok) {
    const bad = [...new Set((last.steps || []).filter((x) => !x.ok).map((x) => x.target))];
    warns.push(`The last push didn't finish${bad.length ? ` (failed on ${bad.map(esc).join(", ")})` : ""}. The boat may have a mix of old and new. Push again.`);
  }

  // push-record mismatches: the only signal when the boat is unreachable, and the fallback when an
  // older engine can't say exactly which playbook it holds (no bundle id in its answer), or the
  // copilot can't be read at all
  if (!(b && b.reachable && epb && epb.id && (cop.reachable || cop.absent))) {
    const ref = (last && last.ok) ? last : lastOk;
    if (ref && ref.race_id !== rid) { if (!liveRace) warns.push(`The last complete push was for <b>${esc(ref.race_name || ref.race_id)}</b>, not this race. This race's prep hasn't gone to the boat.`); }
    else if (lock && ref && ref.playbook_id === lock.playbook_id && (ref.signature || "") !== (lock.signature || ""))
      warns.push(`The last push sent a different version of <code>${esc(lock.playbook_id)}</code> than the active one. Activate it again and push.`);
    else if (lock && ref && ref.playbook_id !== lock.playbook_id) warns.push(`The active playbook <code>${esc(lock.playbook_id)}</code> hasn't reached the boat. The last full push (${esc(depAgo(ref.at))}) ${ref.playbook_id ? `sent <code>${esc(ref.playbook_id)}</code>` : "sent no playbook"}.`);
    else if (lock && ref && ref.at < lock.locked_at) warns.push("You activated a revision after the last push. Push again to be sure the boat matches.");
  }

  return `<h3>On the boat <span class="muted" style="font-weight:400">— what's loaded now</span>
      <button style="float:right;font-size:12px" onclick="depCheckBoat()" ${Dep.boatBusy ? "disabled" : ""}>${Dep.boatBusy ? "Checking…" : "↻ Check boat"}</button></h3>
    ${live || ""}
    ${warns.map((w) => `<div class="banner warn" style="margin:8px 0 0">⚠ ${w}</div>`).join("")}
    ${pushes}`;
}

function deployPanel(lock, t) {
  const rid = Dep.raceId, pid = lock.playbook_id;
  const hw = `homework_${rid}.json`, pb = `${pid}.json`;
  const cmds = [
    `# 1. Course + fleet → the Pi engine (Tailscale host: ${t.pi_host})`,
    `jq .course_load ${hw} | ssh ${t.pi_host} 'curl -sX POST ${t.pi_engine}/course/load -H "Content-Type: application/json" -d @-'`,
    `jq .fleet_load  ${hw} | ssh ${t.pi_host} 'curl -sX POST ${t.pi_engine}/fleet/load  -H "Content-Type: application/json" -d @-'`,
    ...(((Dep.ready || {}).checklists || {}).ipad ? [
      `jq .checklist_load ${hw} | ssh ${t.pi_host} 'curl -sX POST ${t.pi_engine}/checklist/load -H "Content-Type: application/json" -d @-'`,
    ] : []),
    ...(((Dep.ready || {}).watch || {}).ready ? [
      `jq .watch_load  ${hw} | ssh ${t.pi_host} 'curl -sX POST ${t.pi_engine}/watch       -H "Content-Type: application/json" -d @-'`,
    ] : []),
    ``,
    `# 2. Signed playbook → the Pi engine. The Pi passes it to the Orin copilot and approves it.`,
    `#    Check the answer: "copilot": {"loaded": true}. Never copy the file to the Orin by hand:`,
    `#    the copilot only uses a playbook the Pi approved.`,
    `ssh ${t.pi_host} 'curl -sX POST ${t.pi_engine}/playbook/load -H "Content-Type: application/json" -d @-' < ${pb}`,
  ].join("\n");
  const res = Dep.pushRes;
  const stepRow = (s) => `<div class="dep-row"><span class="pill ${s.ok ? "ok" : "warn"}">${s.ok ? "✓" : "✗"} ${esc(s.target)} · ${esc(s.step)}</span><span class="muted">${esc(s.ok ? pushDetail(s) : (s.detail && (s.detail.error || s.detail.detail)) || JSON.stringify(s.detail).slice(0, 120))}</span></div>`;
  const resHtml = !res ? "" : res.pushing ? `<div class="banner" style="margin-top:10px">Pushing to the boat…</div>`
    : res.refused ? `<div class="banner warn" style="margin-top:10px">⚠ ${esc(res.detail || "Race started. Not sent.")}</div>`
    : `<div class="banner ${res.ok ? "ok" : "warn"}" style="margin-top:10px">${res.ok ? "✓ Boat loaded. The iPad updates by itself." : "⚠ Push didn't finish. Fix it and push again."}</div>
       <div class="dep-grid" style="margin-top:8px">${(res.steps || []).map(stepRow).join("")}</div>${(res.notes || []).map((n) => `<div class="muted" style="margin-top:6px">${esc(n)}</div>`).join("")}`;
  return `<div class="card">
    <h3>Send to the boat</h3>
    <div class="muted" style="font-size:12px;margin-bottom:8px">Sends course, fleet, checklist, watch plan and playbook to the boat. Replaces what's there. If the boat is offline, use the downloads below.</div>
    <div class="dep-actions">
      <button id="depPush" onclick="depPush()" ${Dep.busy || (Dep.ready || {}).lock_problem ? "disabled" : ""}>🚀 Push to boat</button>
      <button class="mini" onclick="downloadPlaybook('${esc(pid)}')">⬇ Playbook file</button>
      <button class="mini" onclick="downloadHomework('${esc(rid)}')">⬇ Race prep file (Pi)</button>
    </div>
    ${resHtml}
    <div class="dep-cmds-h"><span class="muted">Boat offline? Run these by hand.</span>
      <button class="mini" onclick="depCopyCmds(this)">Copy</button></div>
    <pre class="dep-cmds" id="depCmds">${esc(cmds)}</pre>
  </div>`;
}

// Copy the hand-run commands (#98 G22). The clipboard API needs https; on plain http fall back to
// selecting the block and the old copy command, and if that fails too, leave it selected.
async function depCopyCmds(btn) {
  const pre = document.getElementById("depCmds"); if (!pre) return;
  let ok = false;
  try { await navigator.clipboard.writeText(pre.textContent); ok = true; } catch (e) { /* http */ }
  if (!ok) {
    const sel = window.getSelection(), range = document.createRange();
    range.selectNodeContents(pre); sel.removeAllRanges(); sel.addRange(range);
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  }
  btn.textContent = ok ? "Copied" : "Selected. Copy it.";
  setTimeout(() => { btn.textContent = "Copy"; }, 2500);
}

function pushDetail(s) {
  const d = s.detail || {};
  if (s.step === "playbook") return `${d.race_id || ""} · ${d.variants ?? "?"} variants · ${d.plays ?? 0} plays${d.signed ? " · signed" + (d.signature_ok === false ? " ⚠ signature doesn't match" : " ✓") : ""}`;
  return JSON.stringify(d).slice(0, 120);
}

async function depPush() {
  Dep.busy = true; Dep.pushRes = { pushing: true }; paintDeploy();
  try {
    const res = await apiPost("/api/deploy/push", { race_id: Dep.raceId });
    Dep.pushRes = await jsonOrFriendly(res);
    if (!res.ok) Dep.pushRes = { ok: false, steps: [], ...Dep.pushRes };
  } catch (e) { Dep.pushRes = { ok: false, steps: [{ target: "lab", step: "push", ok: false, detail: { error: e.message } }] }; }
  Dep.busy = false; paintDeploy();
  depCheckBoat();                 // the push is now on record — re-read what the boat holds
}

// Activate a frozen revision (#249): the lock is the one revision Push sends.
async function depActivate(pid) {
  if (!pid) return;
  Dep.sel = pid; Dep.busy = true;
  try {
    const res = await apiPost("/api/deploy/lock-in", { race_id: Dep.raceId, playbook_id: pid });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "error " + res.status);
  } catch (e) { alert("Couldn't activate: " + e.message); }
  Dep.busy = false; renderDeploy();
}

// Authed download of the homework package (the /api/* route needs the bearer; a plain <a> would 401).
async function downloadHomework(rid) {
  try {
    const res = await apiGet("/api/deploy/package/" + encodeURIComponent(rid) + "/download");
    if (!res.ok) throw new Error("download failed (" + res.status + ")");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = "homework_" + rid + ".json";
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
  } catch (e) { alert("Couldn't download the race prep file: " + e.message); }
}

/* ---------- Fleet (roster + ORC handicaps → corrected-time tactics homework) ---------- */
const fleetNum = (x) => { const v = parseFloat(String(x).replace(/[^0-9.\-]/g, "")); return isNaN(v) ? null : v; };

async function renderFleet() {
  const view = document.getElementById("view");
  if (!Lab.races) {
    view.innerHTML = '<div class="loading">Loading…</div>';
    try { Lab.races = (await (await apiGet("/api/races")).json()).races || []; }
    catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  }
  if (!Lab.sel) pickRace(Lab.races, null);
  if (!Lab.sel) { view.innerHTML = noRaceYet(); return; }
  let fetched = false;
  if (!Lab.editDef || Lab.editDef.race_id !== Lab.sel) {
    view.innerHTML = '<div class="loading">Loading fleet…</div>';
    try { Lab.editDef = await (await apiGet("/api/races/" + encodeURIComponent(Lab.sel))).json(); Lab.fleetMsg = ""; fetched = true; }
    catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  }
  if (stale("fleet")) return;
  const keepDirty = !fetched && raceDirty();   // re-entered with unsaved edits → don't bless them
  if (!Array.isArray(Lab.editDef.fleet)) Lab.editDef.fleet = [];
  if (!Lab.editDef.own || typeof Lab.editDef.own !== "object") Lab.editDef.own = {};
  Lab.fleetEdit = !Lab.editDef.fleet.length;   // empty roster → open the editor; populated → show the read-only view
  if (!keepDirty) markClean();            // freshly loaded from disk = in sync
  if (!Opt.boats) { try { await reloadBoats(); } catch (e) { /* the card shows no boats */ } }
  if (stale("fleet")) return;
  // a boat picked on Gameplan since: fill this race's "Our boat" from it (an unsaved edit)
  const pend = Lab.ownFill; Lab.ownFill = null;
  if (pend && pend === Opt.activeBoat && ownMismatch(Lab.editDef.own, Opt.boats, Opt.activeBoat)) {
    await fillOwnFromBoat(pend);
    if (stale("fleet")) return;
    syncDirty();
  }
  paintFleet();
}

async function fleetPickRace(id) {
  if (!(await confirmLeave())) return paintFleet();   // Stay → repaint puts the picker back
  rememberRace(id); Lab.editDef = null; Lab.fleetMsg = ""; Lab.fleetCols = []; renderFleet(); }
// A number typed by hand is tagged "manual" (#311): the Lab keeps hand-typed competitor numbers
// across a column switch, and only clears numbers it imported off another column.
const _FLEET_TAG = { rating: "rating_col", tod_allowance: "tod_col" };
function fleetSet(i, f, v) {
  const e = Lab.editDef && Lab.editDef.fleet[i];
  if (!e) return;
  e[f] = v;
  if (_FLEET_TAG[f]) e[_FLEET_TAG[f]] = "manual";
}
// Our boat's number is stamped with the column in force when typed, so a later column switch
// asks for it again instead of scoring the fleet against a number for another column.
// The column one boat (or our boat) scores on: same rule as race_def.rating_spec_for.
function _fleetColsFor(entry) {
  const d = Lab.editDef, sc = (d.rules_profile || {}).scoring || {};
  const div = ((entry || {}).division || "").trim();
  const dv = (d.divisions || []).find((x) => div && String(x.id || "").trim() === div);
  const rows = (sc.course_columns || []).filter((r) => r && (r.column || r.column_tod));
  let row = dv && rows.find((r) => r.course === dv.course_ref);
  // same rule as race_def.rating_spec: no course known → the only per-course column, if just one
  // and every course of the race has it
  const covers = (d.courses || []).every((c) => !c || !c.id || rows.some((r) => r.course === c.id));
  if (!dv && !row && rows.length && covers && new Set(rows.map((r) => (r.column || "") + "/" + (r.column_tod || ""))).size === 1) row = rows[0];
  return row ? { rating: row.column || sc.rating_column || null, tod: row.column_tod || null }
             : { rating: sc.rating_column || null, tod: sc.rating_column_tod || null };
}
function _fleetOwnCols() { return _fleetColsFor(Lab.editDef.own || {}); }
function fleetOwnSet(f, v) {
  if (!Lab.editDef) return;
  if (!Lab.editDef.own) Lab.editDef.own = {};
  const own = Lab.editDef.own;
  Lab.ownRev = (Lab.ownRev || 0) + 1;   // typing outdates a fill still in flight
  own[f] = v;
  if (f === "rating") own.rating_col = _fleetOwnCols().rating;
  if (f === "tod_allowance") own.tod_col = _fleetOwnCols().tod;
}
function fleetAddRow() { Lab.editDef.fleet.push({ boat: "", division: "", cls: "", owner: "", sail: "", orc_gph: null, rating: null, mmsi: "", source: "manual" }); Lab.fleetEdit = true; paintFleet(); }
function fleetRemove(i) { Lab.editDef.fleet.splice(i, 1); paintFleet(); }

// The race tracker's provider family, as app/trackers.py names it (#310): "yb", "file" or null.
const TRACKER_YB = ["yb", "ybtracking", "yellowbrick", "bycmack"];
const TRACKER_FILE = ["file", "upload", "gpx", "csv"];
function trackerKind(provider) {
  const p = String(provider || "").trim().toLowerCase();
  return TRACKER_YB.includes(p) ? "yb" : TRACKER_FILE.includes(p) ? "file" : null;
}

// Auto-import the roster from public data. source: 'tracker' = the race tracker's entry list
// (YB, or the uploaded fleet file), 'both' = tracker → ORC,
// 'website' = a regatta-site URL/pasted text → ORC, 'orc' = enrich the current roster. extra = {url|text}
// for the website source. Replaces the draft roster for review (nothing is saved until Save).
// blank = let the Lab use the race's list (its scoring block, else venue country + sail prefixes)
function _fleetCC() { return ((document.getElementById("fleetOrcCC") || {}).value || "").trim(); }
function _fleetScoring() {
  const rp = (Lab.editDef.rules_profile = Lab.editDef.rules_profile || {});
  return (rp.scoring = rp.scoring || {});
}
function fleetColSet(v) {
  const c = orcColSplit(v), sc = _fleetScoring();
  sc.rating_column = c.tot; sc.rating_column_tod = c.tod;
  // the whole tab repaints (ToD inputs come and go with the column), but a pasted entry list, a
  // typed link and a chosen PDF are carried over: the very elements, so the PDF stays chosen
  const keep = typeof document === "undefined" ? []
    : ["fleetWebUrl", "fleetWebText", "fleetEntryPdf"].map((id) => document.getElementById(id)).filter(Boolean);
  paintFleet();
  keep.forEach((old) => { const nu = document.getElementById(old.id); if (nu && nu !== old) nu.replaceWith(old); });
}
function fleetCCSet(v) {
  _fleetScoring().rating_countries = (v || "").split(",").map((c) => c.trim().toUpperCase()).filter(Boolean);
}
function _fleetApplyResult(r, ed) {
  if (Lab.editDef !== ed) return;   // switched race / discarded while the import ran — don't land on it
  if (!r.ok) { Lab.fleetMsg = r.note || r.detail || "import failed. No boats found."; Lab.fleetMsgErr = true; return; }
  Lab.editDef.fleet = r.entries || [];
  Lab.fleetMsgErr = false;
  const bits = [`${r.count} boats`];
  if (r.matched != null) bits.push(`${r.matched}/${r.total} matched to ORC`);
  if (r.unmatched && r.unmatched.length) bits.push(`${r.unmatched.length} need a handicap by hand`);
  if (r.seeded_mmsi) bits.push(`${r.seeded_mmsi} kept their MMSI`);
  if (r.orc_error) bits.push("ORC lookup failed: " + r.orc_error);
  if (r.rating_note) bits.push(r.rating_note);
  if (r.stale_cleared) bits.push(`${r.stale_cleared} old rating${r.stale_cleared === 1 ? "" : "s"} cleared`);
  if (r.own) Lab.editDef.own = r.own;
  if (r.own_note) bits.push(r.own_note);
  Lab.fleetCols = r.orc_columns || Lab.fleetCols || [];
  Lab.fleetMsgErr = !!(r.orc_error || r.rating_note || r.own_note);
  Lab.fleetMsg = "Imported " + bits.join(" · ") + ". Check below, then Save.";
}
// An import REPLACES the draft roster. With boats already in it, ask first and say how many go.
async function fleetConfirmReplace() {
  const n = ((Lab.editDef && Lab.editDef.fleet) || []).length;
  if (!n) return true;
  const boats = `${n} boat${n === 1 ? "" : "s"}`;
  return (await askModal("Replace the roster?",
    `This replaces all <b>${boats}</b> with the imported list. Handicaps you typed in are lost. MMSIs are kept. Nothing is saved until you Save.`,
    [{ c: "cancel", label: "Cancel", cls: "ghost" }, { c: "replace", label: `Replace ${boats}`, cls: "ghost danger" }],
    "cancel", "cancel")) === "replace";
}
async function fleetAutoImport(source, extra) {
  if (source !== "orc" && !(await fleetConfirmReplace())) return;
  const ed = Lab.editDef;
  Lab.fleetBusy = true;
  // a big fleet from a slow entry-list site (e.g. Bayview Mackinac ~200 boats via bycmack's embedded
  // entries page) + ORC enrichment can take a minute or two — set expectations so the wait isn't a mystery.
  Lab.fleetMsg = "Importing… A big fleet can take 2 min.";
  paintFleet();
  try {
    const r = await (await apiPost("/api/fleet/import", Object.assign(
      // fleet = the roster as it stands here (unsaved edits too): 'orc' enriches it, and seeded
      // MMSIs are carried over from it rather than from the last save
      // scoring/own too: a rating column picked here but not saved yet is the one to read (#311)
      { race_id: Lab.sel, source, country: _fleetCC(), fleet: Lab.editDef.fleet,
        scoring: _fleetScoring(), own: Lab.editDef.own || {} }, extra || {}))).json();
    _fleetApplyResult(r, ed);
  } catch (e) { Lab.fleetMsg = "import failed: " + e.message; }
  Lab.fleetBusy = false; if (activeSec === "fleet" && Lab.editDef) paintFleet();
}
function fleetWebImport() {
  const url = (document.getElementById("fleetWebUrl") || {}).value || "";
  const text = (document.getElementById("fleetWebText") || {}).value || "";
  if (!url.trim() && !text.trim()) { Lab.fleetMsg = "Paste a regatta entry-list URL or the entry-list text."; return paintFleet(); }
  fleetAutoImport("website", url.trim() ? { url: url.trim() } : { text });
}
async function fleetUploadEntry() {
  const f = (document.getElementById("fleetEntryPdf") || {}).files[0];
  if (!f) { Lab.fleetMsg = "Choose an entry-list PDF first."; return paintFleet(); }
  if (!(await fleetConfirmReplace())) return;
  const ed = Lab.editDef;
  Lab.fleetBusy = true; Lab.fleetMsg = "Reading the PDF…"; paintFleet();
  try {
    const fd = new FormData(); fd.append("file", f); fd.append("fleet", JSON.stringify(Lab.editDef.fleet));
    fd.append("scoring", JSON.stringify(_fleetScoring())); fd.append("own", JSON.stringify(Lab.editDef.own || {}));
    const q = "?race_id=" + encodeURIComponent(Lab.sel) + "&country=" + encodeURIComponent(_fleetCC());
    const r = await (await api("/api/fleet/import/upload" + q, { method: "POST", body: fd })).json();
    _fleetApplyResult(r, ed);
  } catch (e) { Lab.fleetMsg = "upload failed: " + e.message; }
  Lab.fleetBusy = false; if (activeSec === "fleet" && Lab.editDef) paintFleet();
}

/* Division GUN TIMES (from the SIs, race morning) — the elapsed-time term that makes the
   onboard corrected standings a FULL-race estimate. Rides fleet_blob → POST /fleet/load. */
function epochToWall(e, tz) {
  if (e == null) return "";
  try {
    // an SI extraction stores ISO local strings; the card writes epochs — render both
    const d = typeof e === "string" ? new Date(e) : new Date(e * 1000);
    const p = {};
    new Intl.DateTimeFormat("en-CA", { timeZone: tz || undefined, hourCycle: "h23",
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })
      .formatToParts(d).forEach((x) => { p[x.type] = x.value; });
    return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;
  } catch (err) { return ""; }
}
function fleetGunSet(div, val) {
  const m = (val || "").match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
  const ds = (Lab.editDef.division_starts = Lab.editDef.division_starts || {});
  if (!m) { delete ds[div]; }
  else {
    const [, y, mo, d, h, mi] = m.map(Number);
    const tz = Lab.editDef.timezone || "";
    ds[div] = tz ? zonedWallToEpoch(y, mo, d, h, mi, tz)
                 : new Date(y, mo - 1, d, h, mi).getTime() / 1000;
  }
 
  paintFleet();
}
function fleetGunsCard(roster, own) {
  const divs = [...new Set([(own.division || ""), ...roster.map((e) => e.division || "")]
    .map((d) => d.trim()).filter(Boolean))].sort();
  if (!divs.length) return "";
  const ds = Lab.editDef.division_starts || {};
  const tz = Lab.editDef.timezone || "";
  const set = divs.filter((d) => ds[d] != null).length;
  const rows = divs.map((d) => `<label style="margin-right:14px">${esc(d)}${(own.division || "").trim() === d ? " (us)" : ""}
    <input type="datetime-local" value="${epochToWall(ds[d], tz)}" onchange="fleetGunSet('${esc(d)}', this.value)"></label>`).join("");
  const body = `<div class="muted" style="font-size:12px;margin-bottom:8px">Needed for full-race corrected standings on the boat. Times are ${tz ? "race local (" + esc(tz) + ")" : "this browser's time"}. Save in the bar below.
      ${qhelp("From the sailing instructions, on race morning. Without these the boat uses the ⏺ LOG start, which is rough when divisions start at different times.")}</div>
    <div class="opt-controls">${rows}</div>`;
  // all set: fold the inputs away so the roster isn't pushed below the fold (#99 G25)
  if (set === divs.length) return `<details class="card" ${Lab.fleetGunsOpen ? "open" : ""} ontoggle="Lab.fleetGunsOpen=this.open">
    <summary><b>Start times by division</b> <span class="muted" style="font-weight:400">— all ${set} set</span></summary>
    <div style="margin-top:8px">${body}</div>
  </details>`;
  return `<div class="card">
    <h3>Start times by division <span class="muted" style="font-weight:400">— ${set}/${divs.length} set</span></h3>
    ${body}
  </div>`;
}

async function fleetFindOrc(i) {
  const e = (Lab.editDef.fleet || [])[i];
  if (!e) return;
  Lab.fleetMsg = `Searching ORC for "${e.boat}"…`; Lab.fleetMsgErr = false; paintFleet();
  try {
    const r = await (await apiPost("/api/fleet/orc-candidates",
      { race_id: Lab.sel, boat: e.boat, sail: e.sail, division: e.division || "", country: _fleetCC(),
        scoring: _fleetScoring(), own: Lab.editDef.own || {} })).json();
    Lab.fleetCand = { i, list: r.candidates || [], tot_col: r.tot_col || null, tod_col: r.tod_col || null };
    Lab.fleetMsg = (r.candidates || []).length
      ? `${r.candidates.length} ORC match(es) for "${e.boat}". Pick one below the row.`
      : (r.note || `No ORC match for "${e.boat}". Enter the handicap by hand.`);
    if (r.note && (r.candidates || []).length) Lab.fleetMsg += " " + r.note + ".";
  } catch (err) { Lab.fleetMsg = "ORC search failed: " + (err.message || err); Lab.fleetMsgErr = true; }
  paintFleet();
}
function fleetApplyCand(i, ci) {
  const e = (Lab.editDef.fleet || [])[i];
  const c = ((Lab.fleetCand || {}).list || [])[ci];
  if (!e || !c) return;
  const fc = Lab.fleetCand || {};
  e.orc_gph = c.orc_gph != null ? c.orc_gph : null;
  // the picked cert's numbers replace the old ones outright, nulls too: a cert without the race's
  // column must not leave the previous cert's rating beside its GPH (#311)
  e.rating = c.rating != null ? c.rating : null;
  e.tod_allowance = c.tod_allowance != null ? c.tod_allowance : null;
  if (e.rating != null) e.rating_col = fc.tot_col; else delete e.rating_col;
  if (e.tod_allowance != null) e.tod_col = fc.tod_col; else delete e.tod_col;
  if (!e.cls && c.cls) e.cls = c.cls;
  if (!e.sail && c.sail) e.sail = c.sail;
  e.source = (e.source || "") ? e.source + "+orc" : "orc";
  Lab.fleetCand = null;
 
  Lab.fleetMsg = `Applied ${c.yacht} (${c.country}) to "${e.boat}". Check it, then Save.`;
  paintFleet();
}

async function fleetSave() {
  // coerce numerics so the persisted JSON is clean (orc_gph/rating numbers|null)
  // the column tags ride along (#311): they say which column an imported number was read off
  const tags = (e) => Object.assign({},
    e.rating_col !== undefined ? { rating_col: e.rating_col } : {},
    e.tod_col !== undefined ? { tod_col: e.tod_col } : {});
  Lab.editDef.fleet = Lab.editDef.fleet.filter((e) => (e.boat || "").trim()).map((e) => Object.assign({
    boat: e.boat.trim(), division: e.division || "", cls: e.cls || "", owner: e.owner || "",
    sail: (e.sail || "").trim(), source: e.source || "manual",
    orc_gph: fleetNum(e.orc_gph), rating: fleetNum(e.rating), tod_allowance: fleetNum(e.tod_allowance),
    mmsi: (e.mmsi || "").trim() }, tags(e)));
  const own = Lab.editDef.own || {};
  Lab.editDef.own = Object.assign({ boat: (own.boat || "").trim(), sail: (own.sail || "").trim(),
    division: own.division || "", orc_gph: fleetNum(own.orc_gph), rating: fleetNum(own.rating),
    tod_allowance: fleetNum(own.tod_allowance), mmsi: (own.mmsi || "").trim() }, tags(own));
  Lab.fleetMsg = "Saving…"; Lab.fleetMsgErr = false; paintFleet();
  let ok = false;
  const sent = JSON.stringify(Lab.editDef), ed = Lab.editDef;
  try {
    const r = await postDef("/api/races", { definition: JSON.parse(sent) });
    if (r.saved) { const fx = r.rating_fixes; markSaved(sent, ed); ok = true; Lab.fleetMsgErr = !!fx;
      Lab.fleetMsg = `Saved. ${Lab.editDef.fleet.length} boat${Lab.editDef.fleet.length === 1 ? "" : "s"} in the roster.` + (fx ? " " + fx.note : ""); }
    else { Lab.fleetMsg = "Save failed."; Lab.fleetMsgErr = true; }
  } catch (e) { Lab.fleetMsg = "Save failed: " + e.message; Lab.fleetMsgErr = true; }
  paintFleet();
  return ok;
}

// The ORC certificate column picker (Rules race-wide, Rules per course, Fleet). One pick sets the
// ToT column and its ToD partner (ToT = 600 / ToD s/nm), stored as rating_column + rating_column_tod
// (or column + column_tod on a course row) exactly as before, so the server reads them unchanged.
const ORC_COLS = [
  { label: "Offshore, single number", tot: "TMF_Offshore", tod: "OSN" },
  { label: "Inshore, single number", tot: "TMF_Inshore", tod: "ILCWA" },
  { label: "Offshore triple: low wind", tot: "TN_Offshore_Low", tod: "TND_Offshore_Low" },
  { label: "Offshore triple: medium wind", tot: "TN_Offshore_Medium", tod: "TND_Offshore_Medium" },
  { label: "Offshore triple: high wind", tot: "TN_Offshore_High", tod: "TND_Offshore_High" },
  { label: "Inshore triple: low wind", tot: "TN_Inshore_Low", tod: "TND_Inshore_Low" },
  { label: "Inshore triple: medium wind", tot: "TN_Inshore_Medium", tod: "TND_Inshore_Medium" },
  { label: "Inshore triple: high wind", tot: "TN_Inshore_High", tod: "TND_Inshore_High" },
  { label: "All purpose", tot: "APHT", tod: "APHD" },
];
// Common US event columns, offered under Other until the Lab has read some certificates. Each is a
// real X_TOT / X_TOD pair on a 2026 US certificate.
const ORC_US_COLS = ["US_PREDRC", "US_PREDUP", "US_PREDDN", "US_APH",
  "US_BAYMAC_CV", "US_BAYMAC_SH", "US_HARVMOON"];
// Other: every X_TOT / X_TOD pair on the certificates the Lab has read (paired by name), else the US list.
function orcOtherCols(seen) {
  const std = new Set(ORC_COLS.flatMap((o) => [o.tot, o.tod]).filter(Boolean));
  const pairs = new Map();
  (seen || []).map(String).filter((c) => !std.has(c)).forEach((c) => {
    const m = /^(.+)_(TOT|TOD)$/i.exec(c);
    if (!m) return;
    const p = pairs.get(m[1]) || { tot: "", tod: "" };
    p[m[2].toUpperCase() === "TOT" ? "tot" : "tod"] = c;
    pairs.set(m[1], p);
  });
  const list = pairs.size ? [...pairs] : ORC_US_COLS.map((b) => [b, { tot: b + "_TOT", tod: b + "_TOD" }]);
  return list.sort((a, b) => a[0].localeCompare(b[0])).map(([b, p]) => ({ label: b, tot: p.tot, tod: p.tod }));
}
function orcColSplit(v) {
  const [tot, tod] = String(v || "").split("|");
  return { tot: (tot || "").trim(), tod: (tod || "").trim() };
}
const orcColRaw = (tot, tod) => [tot, tod].filter(Boolean).join(" / ");
// `call` is a call prefix the picked "TOT|TOD" value is appended to, e.g. "rulesColPick(".
// A saved pair the list doesn't hold shows as its own option, so it is never changed by a repaint.
function orcColSelect(tot, tod, call, blank) {
  tot = tot || ""; tod = tod || "";
  const other = orcOtherCols(Lab.fleetCols);
  const known = [...ORC_COLS, ...other].some((o) => o.tot === tot && o.tod === tod);
  const opt = (o) => `<option value="${attr(o.tot + "|" + o.tod)}"${o.tot === tot && o.tod === tod ? " selected" : ""}>` +
    `${esc(o.label)} · ${esc(orcColRaw(o.tot, o.tod))}</option>`;
  return `<select class="esel" onchange="${call}this.value)">` +
    `<option value="|"${!tot && !tod ? " selected" : ""}>${esc(blank || "Not set")}</option>` +
    (!known && (tot || tod) ? opt({ label: "Saved", tot, tod }) : "") +
    ORC_COLS.map(opt).join("") +
    `<optgroup label="Other${(Lab.fleetCols || []).length ? "" : " (common US, load ratings for more)"}">${other.map(opt).join("")}</optgroup>` +
    `</select>${tot || tod ? ` <span class="muted" style="font-size:11px">${esc(orcColRaw(tot, tod))}</span>` : ""}`;
}

// Which certificate number the race scores on (#311). Comes from the NOR/SI via Rules; set here when
// the import says it's unknown. Per-course columns are edited in Rules.
function fleetRatingCard(sc) {
  const sys = sc.rating_system || "";
  const perCourse = (sc.course_columns || []).filter((r) => r && (r.column || r.column_tod));
  if (sys && sys !== "ORC") {
    return `<div class="card"><h3>Ratings</h3><div class="muted" style="font-size:12px">${esc(sys)} race. ${sys === "ONE_DESIGN" ? "No ratings needed." : "No feed yet. Enter ratings by hand."}</div></div>`;
  }
  const known = sc.rating_column || perCourse.length;
  const per = perCourse.length
    ? `<div class="muted" style="font-size:12px;margin-top:6px">By course: ${perCourse.map((r) => `${esc(r.course)} ${esc(r.column)}`).join(" · ")}. Edit in <a href="#rules">Rules</a>.</div>` : "";
  return `<div class="card">
    <h3>Rating column ${known ? "" : '<span class="pill warn" style="margin-left:6px">unknown</span>'}</h3>
    ${known ? "" : '<div class="banner warn" style="margin-bottom:6px">Rating column unknown: pick one.</div>'}
    <div class="opt-controls">
      <label>ORC column ${orcColSelect(sc.rating_column, sc.rating_column_tod, "fleetColSet(")}</label>
      <button class="mini" onclick="fleetAutoImport('orc')" ${Lab.fleetBusy ? "disabled" : ""}>Re-read ratings</button>
      ${qhelp("The certificate number the race scores on. It's in the NOR or SI. Pick it, re-read, then Save.")}
    </div>${per}
  </div>`;
}

function fleetSrcBadge(e) {
  const s = e.source || "";
  if (!s || s === "manual") return "";
  const orc = s.includes("orc");
  return ` <span class="pill ${orc ? "ok" : "warn"}" title="${esc(orc ? "Handicap from ORC" : "No ORC handicap. Enter it by hand.")}" style="font-size:9px;padding:1px 5px">${orc ? "ORC" : "entry"}</span>`;
}

// Read-only "fleet at a glance" — the obvious list of the ingested roster (sorted by division, boat),
// with a coverage summary so a missing-handicap boat stands out. The editable grid lives in a details.
function fleetGlance(roster) {
  if (!roster.length) return "";
  const byDiv = {};
  roster.forEach((e) => { const k = (e.division || "—").trim() || "—"; byDiv[k] = (byDiv[k] || 0) + 1; });
  const divSummary = Object.entries(byDiv).sort().map(([k, n]) => `${esc(k)} ${n}`).join(" · ");
  const rated = roster.filter((e) => e.rating != null || e.orc_gph != null).length;
  const sorted = [...roster].sort((a, b) =>
    (a.division || "").localeCompare(b.division || "") || (a.boat || "").localeCompare(b.boat || ""));
  const li = (e) => {
    const i = roster.indexOf(e);
    const unrated = e.rating == null && e.orc_gph == null;
    const findBtn = unrated
      ? ` <button class="mini" onclick="fleetFindOrc(${i})" title="Search ORC by name and pick a match.">find</button>`
      : "";
    const cand = (Lab.fleetCand && Lab.fleetCand.i === i) ? `<tr><td colspan="6" style="padding:4px 8px 8px">${
      Lab.fleetCand.list.length ? Lab.fleetCand.list.map((c, ci) =>
        `<button class="mini" style="margin:2px" onclick="fleetApplyCand(${i},${ci})" title="match ${c.score}">` +
        `${esc(c.yacht || "?")} · ${esc(c.sail || "")} · ${esc(c.cls || "")} · GPH ${c.orc_gph ?? "—"}${c.rating != null ? " · ToT " + c.rating : ""} (${esc(c.country)})</button>`).join("")
      : '<span class="muted">no ORC match. Enter the handicap by hand.</span>'
    }</td></tr>` : "";
    return `<tr>
    <td><b>${esc(e.boat || "—")}</b>${fleetSrcBadge(e)}</td>
    <td class="muted">${esc(e.sail || "")}</td>
    <td class="muted">${esc(e.cls || "")}</td>
    <td>${esc(e.division || "")}</td>
    <td>${e.rating != null ? esc(e.rating) : '<span class="conf bad" title="No ORC handicap. Enter it.">—</span>' + findBtn}</td>
    <td class="muted">${e.orc_gph != null ? esc(e.orc_gph) : ""}</td></tr>` + cand;
  };
  return `<div class="muted" style="font-size:12px;margin-bottom:6px"><b>${roster.length}</b> boat${roster.length === 1 ? "" : "s"} · <b>${rated}</b> with an ORC handicap${rated < roster.length ? ` · <b class="conf bad">${roster.length - rated} missing a handicap</b>` : ""} · by division: ${divSummary}</div>
    <table class="fleet-tbl"><thead><tr><th>Boat</th><th>Sail #</th><th>Class</th><th>Div</th><th>ToT</th><th>GPH (s/nm)</th></tr></thead>
    <tbody>${sorted.map(li).join("")}</tbody></table>`;
}

function paintFleet() {
  const d = Lab.editDef, roster = d.fleet || [], own = d.own || {};
  const rp = d.rules_profile || {}, sc = rp.scoring || {}, tr = d.tracker || {};
  const inp = (val, ph, oninput, w) => `<input class="ein" style="width:${w}px" placeholder="${esc(ph)}" value="${esc(val == null ? "" : val)}" oninput="${oninput}">`;
  // a ToD allowance box only on boats whose course scores on a named ToD column (#311)
  const anyTod = roster.some((e) => _fleetColsFor(e).tod);
  const row = (e, i) => `<tr>
    <td>${inp(e.boat, "boat name", `fleetSet(${i},'boat',this.value)`, 140)}${fleetSrcBadge(e)}</td>
    <td>${inp(e.sail, "sail #", `fleetSet(${i},'sail',this.value)`, 70)}</td>
    <td>${inp(e.division, "div", `fleetSet(${i},'division',this.value)`, 48)}</td>
    <td>${inp(e.cls, "class", `fleetSet(${i},'cls',this.value)`, 64)}</td>
    <td>${inp(e.owner, "owner", `fleetSet(${i},'owner',this.value)`, 110)}</td>
    <td>${inp(e.orc_gph, "GPH", `fleetSet(${i},'orc_gph',this.value)`, 56)}</td>
    <td>${inp(e.rating, "ToT", `fleetSet(${i},'rating',this.value)`, 56)}</td>
    ${anyTod ? `<td>${_fleetColsFor(e).tod ? inp(e.tod_allowance, "s/nm", `fleetSet(${i},'tod_allowance',this.value)`, 56) : ""}</td>` : ""}
    <td>${inp(e.mmsi, "MMSI", `fleetSet(${i},'mmsi',this.value)`, 90)}</td>
    <td><button class="mini" onclick="fleetRemove(${i})" title="remove">✕</button></td></tr>`;
  const permitted = !!rp.tracker_permitted;
  const trKind = trackerKind(tr.provider);
  const trName = trKind === "file" ? "fleet file" : "YB tracker";

  document.getElementById("view").innerHTML = `<div class="opt">
    <div class="card">
      <h3>Fleet <span class="muted" style="font-weight:400">— boats and handicaps</span></h3>
      <div class="opt-controls">
        <label>Race <select id="fleetRace" onchange="fleetPickRace(this.value)">
          ${Lab.races.map((x) => `<option value="${esc(x.race_id)}" ${x.race_id === Lab.sel ? "selected" : ""}>${esc(x.name || x.race_id)}</option>`).join("")}
        </select></label>
        <span class="muted" style="font-size:12px">The boat uses this to show who's ahead on corrected time.</span>
      </div>
    </div>

    <div class="card">
      <h3>Our boat</h3>
      <div class="opt-controls">${boatPickerHtml("fleetBoat")}</div>
      ${fleetBoatLine(own)}
      <div class="opt-controls" style="margin-top:6px">
        <label>Name ${inp(own.boat, "Boat name", "fleetOwnSet('boat',this.value)", 150)}</label>
        <label>Division ${inp(own.division, "div", "fleetOwnSet('division',this.value)", 70)}</label>
        <label>ORC GPH (s/nm) ${inp(own.orc_gph, "GPH", "fleetOwnSet('orc_gph',this.value)", 70)}</label>
        <label>Sail # ${inp(own.sail, "sail #", "fleetOwnSet('sail',this.value)", 80)}</label>
        <label>ORC ToT coefficient ${inp(own.rating, "ToT", "fleetOwnSet('rating',this.value)", 80)}</label>
        ${_fleetOwnCols().tod ? `<label>ToD allowance (s/nm) ${inp(own.tod_allowance, "s/nm", "fleetOwnSet('tod_allowance',this.value)", 70)}</label>` : ""}
        <label>MMSI ${inp(own.mmsi, "MMSI", "fleetOwnSet('mmsi',this.value)", 100)}</label>
      </div>
      <div class="muted" style="font-size:12px;margin-top:6px">Race scoring: <b>${esc(sc.method || "not set")}</b>. Set it in <a href="#rules">Rules</a>.</div>
    </div>

    ${fleetGunsCard(roster, own)}

    ${fleetRatingCard(sc)}

    ${Lab.fleetMsg ? `<div class="banner ${Lab.fleetMsgErr ? "warn" : "ok"}" style="margin-bottom:8px">${esc(Lab.fleetMsg)}</div>` : ""}
    ${roster.length
      ? `<details class="card" ${Lab.fleetImportOpen ? "open" : ""} ontoggle="Lab.fleetImportOpen=this.open">
      <summary><b>Import the fleet</b> <span class="muted" style="font-weight:400">— replaces the list</span></summary>
      <div style="margin-top:8px">`
      : `<div class="card">
      <h3>Import the fleet</h3>
      <div>`}
      <div class="muted" style="font-size:12px;margin-bottom:8px">Gets boats from the race tracker and handicaps from ORC. Check the list, then Save. ${trKind ? (trKind === "file" ? "Boats come from the fleet file uploaded in Debrief." : "") : '<b>No tracker for this race.</b> Use the website import below, or add ORC handicaps to the current list.'}
        ${qhelp("The tracker gives boat, sail number, owner and class. ORC matches each boat by sail number or name and adds GPH and rating. Both are public.")}</div>
      <div class="opt-controls">
        <span class="muted" style="font-size:12px">From the <b>${trName}</b>:</span>
        <button class="${roster.length ? "mini" : ""}" onclick="fleetAutoImport('both')" ${Lab.fleetBusy || !trKind ? "disabled" : ""} title="${trKind ? "" : "No tracker for this race"}">${Lab.fleetBusy ? "Importing…" : "Boats + handicaps"}</button>
        <button class="mini" onclick="fleetAutoImport('tracker')" ${Lab.fleetBusy || !trKind ? "disabled" : ""}>Boats only</button>
        <label>ORC countries <input id="fleetOrcCC" class="ein" style="width:84px" value="${esc((sc.rating_countries || []).join(","))}" placeholder="from race" oninput="fleetCCSet(this.value)" title="Comma separated. Blank: the venue's country and the sail numbers."></label>
        <button class="mini" onclick="fleetAutoImport('orc')" ${Lab.fleetBusy ? "disabled" : ""}>Add ORC handicaps to list</button>
      </div>
      <div style="margin-top:10px;border-top:1px solid var(--line);padding-top:10px">
        <div class="muted" style="font-size:12px;margin-bottom:6px">Or from the <b>regatta website</b>. YachtScoring and Regatta Network links work directly. For other sites, copy the entry list and paste it below, or upload the PDF.
          ${qhelp("Paste a <code>yachtscoring.com/emenu/…</code> or <code>regattanetwork.com/…?regatta_id=…</code> link. Most other sites build the list in the browser, so the Lab can't read the link. ORC then fills the handicaps.")}</div>
        <div class="opt-controls">
          <input id="fleetWebUrl" class="ein" style="width:340px" placeholder="YachtScoring or Regatta Network link">
          <button class="${roster.length ? "mini" : ""}" onclick="fleetWebImport()" ${Lab.fleetBusy ? "disabled" : ""}>Import from website</button>
          <label>PDF <input type="file" id="fleetEntryPdf" accept=".pdf,application/pdf"></label>
          <button class="mini" onclick="fleetUploadEntry()" ${Lab.fleetBusy ? "disabled" : ""}>Upload PDF</button>
        </div>
        <textarea id="fleetWebText" rows="3" style="width:100%;box-sizing:border-box;margin-top:6px" placeholder="…or paste the entry list here, then tap Import from website"></textarea>
      </div>
      <div class="muted" style="font-size:11px;margin-top:6px">Import replaces the list (it asks first). Boats with no ORC match keep their name. Enter their handicap by hand.
        ${qhelp("ORC matches by sail number, so check it on unmatched boats. MMSIs you typed in are kept on a re-import. The MMSI is how a boat on AIS is matched to this list.")}</div>
      </div>
    ${roster.length ? "</details>" : "</div>"}

    <div class="card">
      <h3>Roster
        ${roster.length ? '<span class="pill warn if-dirty" style="margin-left:8px">not saved</span><span class="pill ok if-clean" style="margin-left:8px">saved</span>' : ""}</h3>
      ${roster.length ? fleetGlance(roster) : `<div class="banner warn">No boats yet. Import above or add boats by hand. Then <b>Save</b>.</div>`}
      <details ${Lab.fleetEdit ? "open" : ""} style="margin-top:10px" ontoggle="Lab.fleetEdit=this.open">
        <summary style="cursor:pointer;font-size:13px">Edit roster ${roster.length ? `(${roster.length})` : "(add boats)"}</summary>
        ${roster.length ? `<table class="fleet-tbl" style="margin-top:8px"><thead><tr>
          <th>Boat</th><th>Sail #</th><th>Div</th><th>Class</th><th>Owner</th><th>GPH (s/nm)</th><th>ToT</th>${anyTod ? "<th>ToD (s/nm)</th>" : ""}<th>MMSI</th><th></th>
          </tr></thead><tbody>${roster.map(row).join("")}</tbody></table>` : ""}
        <div style="margin-top:8px"><button class="mini" onclick="fleetAddRow()">+ Add boat</button></div>
      </details>
    </div>

    <div class="dep-row" style="margin-top:4px"><a href="#rules">Rules →</a>
      <span class="muted">scoring ${esc(sc.method || "not set")} · tracker ${tr.provider ? esc(tr.provider) + (permitted ? " (allowed on board)" : " (not allowed on board)") : "not set"}</span></div>
  </div>`;
  syncDirty();
}

/* ---------- Rules, Safety & Checklists ---------- */
/* Reuses the top-of-file constants (REQ_CATEGORIES / REQ_PHASES / TRIGGER_TYPES / PHASE_ORDER /
   PHASE_LABEL) and the path-binding helpers (ein / esel / etri / echk / eset). */
async function renderRules() {
  const view = document.getElementById("view");
  if (!Lab.races) {
    view.innerHTML = '<div class="loading">Loading…</div>';
    try { Lab.races = (await (await apiGet("/api/races")).json()).races || []; }
    catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  }
  if (!Lab.sel) pickRace(Lab.races, null);
  if (!Lab.sel) { view.innerHTML = noRaceYet(); return; }
  let fetched = false;
  if (!Lab.editDef || Lab.editDef.race_id !== Lab.sel) {
    view.innerHTML = '<div class="loading">Loading checklist…</div>';
    try { Lab.editDef = await (await apiGet("/api/races/" + encodeURIComponent(Lab.sel))).json(); fetched = true; }
    catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  }
  try { Lab.checked = (await (await apiGet("/api/checklist?race_id=" + encodeURIComponent(Lab.sel))).json()).checked || {}; }
  catch (e) { Lab.checked = {}; }
  if (stale("rules")) return;
  const keepDirty = !fetched && raceDirty();   // re-entered with unsaved edits → don't bless them
  if (!Lab.editDef.rules_profile || typeof Lab.editDef.rules_profile !== "object") Lab.editDef.rules_profile = {};
  if (!Array.isArray(Lab.editDef.rules_profile.modifications)) Lab.editDef.rules_profile.modifications = [];
  if (!Lab.editDef.rules_profile.scoring) Lab.editDef.rules_profile.scoring = {};
  if (!Array.isArray(Lab.editDef.requirements)) Lab.editDef.requirements = [];
  if (!keepDirty) markClean();   // after the shape fill-ins above, so they don't read as edits
  paintRules();
}

async function rulesPickRace(id) {
  if (!(await confirmLeave())) return paintRules();   // Stay → repaint puts the picker back
  rememberRace(id); Lab.editDef = null; renderRules();
}
function rulesCCSet(v) {
  Lab.editDef.rules_profile.scoring.rating_countries =
    (v || "").split(",").map((c) => c.trim().toUpperCase()).filter(Boolean);
}
// The race-wide ORC column: one pick sets the ToT column and its ToD partner.
function rulesColPick(v) {
  const c = orcColSplit(v), sc = Lab.editDef.rules_profile.scoring;
  sc.rating_column = c.tot; sc.rating_column_tod = c.tod;
  paintRules();
}
// Per-course ORC columns, for a race whose courses score on different numbers. Not set = race-wide column.
function rulesCourseCol(cid, v) {
  const c = orcColSplit(v), sc = Lab.editDef.rules_profile.scoring;
  const rows = (sc.course_columns || []).filter((r) => r && r.course !== cid);
  if (c.tot || c.tod) rows.push({ course: cid, column: c.tot, column_tod: c.tod });
  sc.course_columns = rows;
  paintRules();
}
function rulesCourseCols(d, sc) {
  const courses = d.courses || [];
  if (courses.length < 2) return "";
  const rowOf = (cid) => (sc.course_columns || []).find((r) => r && r.course === cid) || {};
  return `<div class="opt-controls" style="margin-top:6px"><span class="muted" style="font-size:12px">Column by course:</span>
    ${courses.map((c) => `<label>${esc(c.name || c.id)} ${orcColSelect(rowOf(c.id).column, rowOf(c.id).column_tod, `rulesCourseCol('${attr(c.id)}', `, "Same as race")}</label>`).join("")}</div>`;
}
function modAdd() { Lab.editDef.rules_profile.modifications.push({ ref: "", rule: "", summary: "" }); paintRules(); }
function modRemove(i) { rulesRemove(Lab.editDef.rules_profile.modifications, i, "rule change"); }
function reqAdd() {
  const ids = new Set(Lab.editDef.requirements.map((r) => r.id));
  if (rulesUndoHeld && rulesUndoHeld.id) ids.add(rulesUndoHeld.id);   // an Undo may still bring it back
  let n = Lab.editDef.requirements.length + 1, id = "req-" + n;
  while (ids.has(id)) { n++; id = "req-" + n; }
  Lab.editDef.requirements.push({ id, category: "safety", phase: "pre_start", text: "",
    trigger_type: "none", trigger_detail: "", deliver_to_ipad: false, critical: false, source: "" });
  paintRules();
}
function reqRemove(i) { rulesRemove(Lab.editDef.requirements, i, "checklist item"); }
let rulesUndoHeld = null;   // the last removed row, while its Undo may still restore it
function rulesRemove(list, i, what) {
  const def = Lab.editDef, [gone] = list.splice(i, 1);
  rulesUndoHeld = gone;
  paintRules();
  undoToast(`Removed ${what}.`, () => {
    if (Lab.editDef !== def || activeSec !== "rules") return;   // another race or tab now
    if (gone.id && list.some((r) => r.id === gone.id)) return;   // never two rows with one id
    list.splice(i, 0, gone);
    paintRules();
  });
}

async function checkToggle(id, on) {
  // one save at a time, so a failed save can be undone exactly (nothing else saved meanwhile)
  if (Lab.checkSaving) { paintRules(); return; }
  Lab.checked = Lab.checked || {};
  const checked = Lab.checked, rid = Lab.sel;  // this race's: the user may switch races meanwhile
  if (on) checked[id] = true; else delete checked[id];
  // persist progress (labstate-backed, separate from the RaceDefinition)
  Lab.checkSaving = true;
  try {
    const res = await apiPost("/api/checklist", { race_id: rid, checked });
    if (!res.ok) throw new Error("error " + res.status);
  } catch (e) {                    // not saved: undo the tick so the box shows what's stored
    if (on) delete checked[id]; else checked[id] = true;
    alert("Couldn't save that tick. Try again.");
  } finally { Lab.checkSaving = false; }
  if (Lab.checked === checked) paintRules();
}

async function rulesSave() {
  const msg = document.getElementById("rulesMsg");
  if (msg) msg.textContent = "Saving…";
  const sent = JSON.stringify(Lab.editDef), ed = Lab.editDef;
  try {
    const r = await postDef("/api/races", { definition: JSON.parse(sent) });
    if (r.saved) markSaved(sent, ed);
    paintRules();
    const m2 = document.getElementById("rulesMsg");
    if (m2) m2.textContent = r.saved ? `Saved · ${(r.errors || []).length} error(s), ${(r.warnings || []).length} warning(s).` +
      (r.rating_fixes ? " " + r.rating_fixes.note : "") : "Save failed.";
    return !!r.saved;
  } catch (e) { const m2 = document.getElementById("rulesMsg"); if (m2) m2.textContent = "Save failed: " + e.message; return false; }
}

function paintRules() {
  const d = Lab.editDef, rp = d.rules_profile, sc = rp.scoring || {}, mods = rp.modifications || [];
  const reqs = d.requirements, checked = Lab.checked || {};
  const ipadN = reqs.filter((r) => r.deliver_to_ipad).length;
  const critN = reqs.filter((r) => r.critical).length;
  const doneN = reqs.filter((r) => checked[r.id]).length;

  const reqBlock = (r, i) => `<div class="req-block ${r.critical ? "crit" : ""}">
    <div class="req-l1">
      <label class="req-chk"><input type="checkbox" ${checked[r.id] ? "checked" : ""} onchange="checkToggle('${attr(r.id)}',this.checked)"></label>
      ${ein(`requirements.${i}.text`, r.text, "item")}
      <button class="mini" onclick="reqRemove(${i})" title="remove">✕</button>
    </div>
    <div class="req-l2">
      ${esel(`requirements.${i}.category`, r.category, REQ_CATEGORIES)}
      ${esel(`requirements.${i}.phase`, r.phase, REQ_PHASES)}
      ${esel(`requirements.${i}.trigger_type`, r.trigger_type || "none", TRIGGER_TYPES)}
      ${ein(`requirements.${i}.trigger_detail`, r.trigger_detail, "when (detail)")}
      ${ein(`requirements.${i}.source`, r.source, "source §")}
      ${echk(`requirements.${i}.deliver_to_ipad`, r.deliver_to_ipad, "to iPad")}
      ${echk(`requirements.${i}.critical`, r.critical, "critical")}
    </div></div>`;

  let checklistHtml = "";
  PHASE_ORDER.forEach((ph) => {
    const items = reqs.map((r, i) => ({ r, i })).filter((x) => x.r.phase === ph);
    if (!items.length) return;
    checklistHtml += `<div class="phase-h">${esc(PHASE_LABEL[ph] || ph)} <span class="muted">· ${items.length}</span></div>`;
    checklistHtml += items.map((x) => reqBlock(x.r, x.i)).join("");
  });
  const orphans = reqs.map((r, i) => ({ r, i })).filter((x) => !PHASE_ORDER.includes(x.r.phase));
  if (orphans.length) checklistHtml += `<div class="phase-h">Other</div>` + orphans.map((x) => reqBlock(x.r, x.i)).join("");

  document.getElementById("view").innerHTML = `<div class="opt">
    <div class="card">
      <h3>Rules &amp; Checklist</h3>
      <div class="opt-controls">
        <label>Race <select onchange="rulesPickRace(this.value)">
          ${Lab.races.map((x) => `<option value="${attr(x.race_id)}" ${x.race_id === Lab.sel ? "selected" : ""}>${esc(x.name || x.race_id)}</option>`).join("")}
        </select></label>
      </div>
    </div>

    <div class="card">
      <h3>Checklist <span class="muted" style="font-weight:400">— ${reqs.length} items · ${ipadN} to iPad · ${critN} critical · ${doneN}/${reqs.length} checked</span></h3>
      <div class="muted" style="font-size:12px;margin-bottom:8px">The team's prep list. <b>To iPad</b> items pop up on the boat at the right time.</div>
      ${checklistHtml || '<div class="muted">No items yet.</div>'}
      <div style="margin-top:10px"><button class="mini" onclick="reqAdd()">+ Add item</button></div>
    </div>

    <div class="card">
      <h3>Race rules <span class="muted" style="font-weight:400">— outside help, scoring, rule changes</span></h3>
      <div class="opt-controls">
        <label>Rules edition ${ein("rules_profile.rrs_edition", rp.rrs_edition, "2025-2028")}</label>
        <label>Tracker allowed on board? ${etri("rules_profile.tracker_permitted", rp.tracker_permitted)}</label>
      </div>
      <div class="dep-grid" style="margin-top:8px">
        ${echk("rules_profile.info_available_to_all_permitted", rp.info_available_to_all_permitted, "Public info allowed on board (rule 41)")}
        ${echk("rules_profile.customized_advice_while_underway_prohibited", rp.customized_advice_while_underway_prohibited, "No outside advice while racing")}
        ${echk("rules_profile.appendix_wp", rp.appendix_wp, "Waypoint racing rules apply (Appendix WP)")}
      </div>
      <div class="opt-controls" style="margin-top:8px">
        <label>Scoring system ${ein("rules_profile.scoring.system", sc.system, "ORC")}</label>
        <label>Method ${ein("rules_profile.scoring.method", sc.method, "Single-Number ToT", "wide")}</label>
        <label>Ref ${ein("rules_profile.scoring.ref", sc.ref, "NOR §13")}</label>
      </div>
      <div class="opt-controls" style="margin-top:8px">
        <label>Rating ${esel("rules_profile.scoring.rating_system", sc.rating_system || "", ["", "ORC", "PHRF", "IRC", "ONE_DESIGN"])}</label>
        <label>ORC column ${orcColSelect(sc.rating_column, sc.rating_column_tod, "rulesColPick(")}</label>
        <label>ORC countries <input class="ein" value="${attr((sc.rating_countries || []).join(","))}" placeholder="from venue + sail numbers" oninput="rulesCCSet(this.value)"></label>
      </div>
      ${rulesCourseCols(d, sc)}
      <div style="margin-top:10px"><b style="font-size:12px">Rule changes</b>
        <div class="muted" style="font-size:11px;margin:2px 0 6px">Reference and rule on top, full text below.</div>
        ${mods.length ? mods.map((m, i) => `<div class="req-block">
            <div class="req-l1">${ein(`rules_profile.modifications.${i}.ref`, m.ref, "ref (e.g. NOR §2.1)")}
              ${ein(`rules_profile.modifications.${i}.rule`, m.rule, "rule (e.g. RRS 41)")}
              <button class="mini" onclick="modRemove(${i})" title="remove">✕</button></div>
            <div style="margin-top:5px">${etxt(`rules_profile.modifications.${i}.summary`, m.summary, "what the change says")}</div>
          </div>`).join("")
          : `<div class="muted" style="font-size:12px">No rule changes.</div>`}
        <div style="margin-top:6px"><button class="mini" onclick="modAdd()">+ Add rule change</button></div>
      </div>
    </div>

    <div class="dactions"><button onclick="rulesSave()">Save rules &amp; checklist</button>
      <span id="rulesMsg" class="muted" style="font-size:12px"></span>
      <span class="muted" style="font-size:11px">(ticks save by themselves)</span></div>
  </div>`;
  growAllTa();
  syncDirty();
}

/* ---------- Monitor (shore-side live view: fleet via tracker + our boat via cloud telemetry) ---------- */
const Mon = { raceId: null, demo: false, auto: true, data: null, map: null, fleetLayer: null, ownLayer: null, timer: null, lastAt: null };

async function renderMonitor() {
  if (Mon.timer) { clearInterval(Mon.timer); Mon.timer = null; }
  const view = document.getElementById("view");
  if (!Lab.races) {
    view.innerHTML = '<div class="loading">Loading…</div>';
    try { Lab.races = (await (await apiGet("/api/races")).json()).races || []; }
    catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  }
  Mon.raceId = pickRace(Lab.races, Mon.raceId);
  if (!Mon.raceId) { view.innerHTML = '<div class="placeholder">No race yet. <a href="#races">Add one in Races</a>.</div>'; return; }
  monToggleAuto(Mon.auto);         // on by default; started before the fetch so a newer request can't leave it off
  if (!(await monFetch()) || stale("monitor")) return;
  paintMonitor();
}

let monSeq = 0;   // only the newest request may land: a slow refresh for race A must not overwrite race B
async function monFetch() {
  const seq = ++monSeq;
  let data;
  try {
    data = await (await apiGet(`/api/monitor?race_id=${encodeURIComponent(Mon.raceId)}${Mon.demo ? "&demo=true" : ""}`)).json();
  } catch (e) { data = { error: String(e) }; }
  if (seq !== monSeq) return false;
  Mon.data = data;
  if (!data.error) Mon.lastAt = Date.now();
  return true;
}

async function monPickRace(id) { Mon.raceId = id; rememberRace(id); renderMonitor(); }
async function monToggleDemo(on) { Mon.demo = on; if ((await monFetch()) && !stale("monitor")) paintMonitor(); }
async function monRefresh() {
  if ((location.hash || "").slice(1) !== "monitor") { if (Mon.timer) { clearInterval(Mon.timer); Mon.timer = null; } return; }
  if (!(await monFetch()) || stale("monitor")) return;    // left the Monitor while the refresh was in flight
  paintMonitor();
}
function monToggleAuto(on) {
  Mon.auto = on;
  if (Mon.timer) { clearInterval(Mon.timer); Mon.timer = null; }
  if (on) Mon.timer = setInterval(monRefresh, 30000);
}

// Where the Monitor's fleet came from, as the backend's tracker provider names it (#310):
// "YB", "fleet file", the demo, or the raw provider name.
function monSourceLabel(fl) {
  if (!fl) return "tracker";
  if (fl.provider === "sample") return "demo";
  return fl.label || fl.provider || "tracker";
}

function paintMonitor() {
  const data = Mon.data || {};
  const fl = data.fleet || { fixes: [], reason: data.error || "no data" };
  const own = data.own || { available: false, reason: data.error || "no data" };
  const fixes = fl.fixes || [];
  const fmtAge = MonGeo.fmtAge;
  const fixAge = (t) => t ? Math.max(0, Date.now() / 1000 - t) : null;
  const staleAfter = fl.fresh_max_s || 3600;
  // COG (true, same as the fleet column) first; heading says which compass it came from. Both
  // dim when the boat is barely moving (COG is noise then; heading is still the compass).
  const sym = MonGeo.ownSymbol(own);
  const slow = !(own.sog != null && own.sog >= MonGeo.SLOW_KN);
  const dimIf = (on, t) => on ? `<span class="muted">${t}</span>` : t;
  const ownLine = own.available
    ? `<span class="pill ok">● live</span> ${own.lat.toFixed(3)}, ${own.lon.toFixed(3)} · SOG ${own.sog != null ? own.sog.toFixed(1) : "?"} kts · ${dimIf(slow || sym.cog == null, `COG ${own.cog != null ? Math.round(own.cog) + "°T" : "?"}`)} · ${dimIf(slow || !sym.headingFresh, esc(MonGeo.headingText(own)))}${own.tws != null ? " · TWS " + own.tws.toFixed(0) + " kts" : ""} · ${own.age_s != null ? Math.round(own.age_s) + "s ago" : ""}${own.stale ? " <span class=\"pill warn\">stale</span>" : ""}`
    : `<span class="pill warn">○ no live boat</span> <span class="muted">${esc(own.reason || "unavailable")}</span>`;
  // Pill colour and age come from the NEWEST fix's measured age (backend `freshness`), not the
  // tracker's configured delay — a dead feed still "promises" ~15 min.
  const flCls = { fresh: "ok", stale: "warn", very_stale: "bad" }[fl.freshness] || "warn";
  const flAge = fl.newest_age_s != null
    ? ` · latest position ${fmtAge(fl.newest_age_s)} old${fl.freshness === "fresh" ? "" : fl.freshness === "stale" ? " <span class=\"pill warn\">stale</span>" : " <span class=\"pill bad\">not live</span>"}`
    : " · <span class=\"pill warn\">position times unknown</span>";
  const flLine = fixes.length
    ? `<span class="pill ${flCls}">${fixes.length} boats</span> via ${esc(monSourceLabel(fl))}${flAge}${fl.live === false && fl.provider !== "sample" ? ' <span class="pill warn">file, not live</span>' : ""}${fl.delay_min ? ` <span class="muted">(tracker runs ~${fl.delay_min} min behind)</span>` : ""}${fl.demo || fl.provider === "sample" ? " <span class=\"pill warn\">demo</span>" : ""}`
    : `<span class="pill warn">no fleet</span> <span class="muted">${esc(fl.reason || "unavailable")}</span>`;
  const rivals = monRivals(fixes, own);
  const permNote = fl.onboard_permitted === true ? "race rules: tracker data allowed aboard"
    : fl.onboard_permitted === false ? "race rules: tracker data not allowed aboard"
      : "race rules: tracker use aboard not set";

  document.getElementById("view").innerHTML = `<div class="opt">
    <div class="card">
      <h3>Monitor <span class="muted" style="font-weight:400">— live view from shore</span></h3>
      <div class="opt-controls">
        <label>Race <select onchange="monPickRace(this.value)">
          ${Lab.races.map((x) => `<option value="${attr(x.race_id)}" ${x.race_id === Mon.raceId ? "selected" : ""}>${esc(x.name || x.race_id)}</option>`).join("")}
        </select></label>
        <button class="mini" onclick="monRefresh()">↻ Refresh</button>
        <label class="req-flag"><input type="checkbox" ${Mon.auto ? "checked" : ""} onchange="monToggleAuto(this.checked)"> auto refresh (30 s)</label>
        <label class="req-flag"><input type="checkbox" ${Mon.demo ? "checked" : ""} onchange="monToggleDemo(this.checked)"> demo fleet</label>
        <span class="muted" style="font-size:11px">${Mon.lastAt ? "updated " + new Date(Mon.lastAt).toLocaleTimeString() : ""}</span>
      </div>
      <div class="dep-grid" style="margin-top:8px">
        <div class="dep-row"><b style="min-width:78px;display:inline-block">Our boat</b> ${ownLine}</div>
        <div class="dep-row"><b style="min-width:78px;display:inline-block">Fleet</b> ${flLine} <span class="muted">· ${esc(permNote)}</span></div>
      </div>
    </div>
    <section class="cockpit-map"><div id="monMap" class="routemap routemap-hero"></div></section>
    ${fixes.length ? `<div class="card"><h3>Fleet positions <span class="muted" style="font-weight:400">— from the ${esc(monSourceLabel(fl))}</span></h3>
      <div class="muted" style="font-size:12px;margin-bottom:4px">Tap a row to find that boat on the map. ★ us · ● nearest rivals · grey = position over ${fmtAge(staleAfter)} old.</div>
      <table class="fleet-tbl mon-tbl"><thead><tr><th>Boat</th><th>SOG</th><th>COG °T</th><th>DTF</th><th>Age</th></tr></thead><tbody>
      ${fixes.map((f, i) => ({ f, i })).sort((a, b) => (b.f.own ? 1 : 0) - (a.f.own ? 1 : 0) || (a.f.dtf_nm ?? 1e9) - (b.f.dtf_nm ?? 1e9)).map(({ f, i }) => `<tr class="mon-row${f.own ? " own" : rivals.idx.has(i) ? " rival" : ""}${fixAge(f.time) != null && fixAge(f.time) > staleAfter ? " old" : ""}" onclick="monFocus(${i})" title="Show on the map">
        <td>${f.own ? "★ " : rivals.idx.has(i) ? "● " : ""}${esc(f.name || "?")}${f.own ? ' <span class="pill warn">us</span>' : ""}</td><td>${f.sog != null ? f.sog.toFixed(1) + " kts" : ""}</td>
        <td>${f.cog != null ? Math.round(f.cog) + "°" : ""}</td><td>${f.dtf_nm != null ? f.dtf_nm.toFixed(1) + " nm" : ""}</td>
        <td>${fmtAge(fixAge(f.time))}</td></tr>`).join("")}
      </tbody></table></div>` : ""}
  </div>`;
  initMonitorMap();
}

// The map labels only what a shore watcher needs to find at a glance: our boat (live telemetry
// and its own tracker fix) and the MON_RIVALS boats nearest to it. Everyone else is a plain dot
// with a hover/tap tooltip until the view is zoomed in far enough that few boats remain; labels
// that would overlap one already placed are skipped (higher priority wins), so a finish-line
// cluster never turns into a pile of names.
const MON_RIVALS = 5;
const MON_LABEL_ALL_MAX = 15;     // label every boat in view once this few are in view
const MON_GOLD = "#f5c451", MON_BLUE = "#36b3ff";
const MON_TIP = { direction: "top", offset: [0, -8] };   // above the dot, clear of the side labels

function monDistNm(a, b) {
  const k = Math.cos(((a.lat + b.lat) / 2) * Math.PI / 180);
  return Math.hypot((a.lat - b.lat) * 60, (a.lon - b.lon) * 60 * k);
}

// Which boats are "nearest rivals", measured from our tracker fix when the feed has one (same
// delay as theirs — like with like), else from the live position.
function monRivals(fixes, own) {
  const ownFix = fixes.find((f) => f.own);
  const ref = ownFix || (own.available ? own : null);
  if (!ref) return { ref: null, idx: new Set() };
  const near = fixes.map((f, i) => ({ i, f })).filter((x) => !x.f.own)
    .map((x) => ({ i: x.i, d: monDistNm(ref, x.f) })).sort((a, b) => a.d - b.d).slice(0, MON_RIVALS);
  return { ref: ownFix ? "tracker" : "live", idx: new Set(near.map((x) => x.i)) };
}

function initMonitorMap() {
  if (Mon.map) { try { Mon.map.remove(); } catch (e) {} Mon.map = null; }
  const el = document.getElementById("monMap");
  if (!el || !window.L) return;
  const map = L.map(el, { preferCanvas: true }); Mon.map = map;
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap" }).addTo(map);
  const data = Mon.data || {}, fl = data.fleet || {}, fixes = fl.fixes || [], own = data.own || {};
  const ownName = fl.own_name || "Our boat";
  const riv = Mon.rivals = monRivals(fixes, own);
  // Fit to the course marks + our boat + fixes near the course; a fix far off is drawn faint.
  const fit = MonGeo.fitView(data.marks, fixes, own);
  Mon.far = fit.far;
  // the course, faint, under everything: legs per course in sailing order, marks with their names
  const marks = (data.marks || []).filter((m) => m && m.lat != null && m.lon != null);
  const byCourse = {};
  marks.forEach((m) => { (byCourse[m.course] = byCourse[m.course] || []).push([m.lat, m.lon]); });
  Object.values(byCourse).forEach((ll) => { if (ll.length > 1) L.polyline(ll, { color: "#cdd2da", weight: 1.5, opacity: 0.5, dashArray: "4 6", interactive: false }).addTo(map); });
  marks.forEach((m) => L.circleMarker([m.lat, m.lon], { radius: 4, color: "#cdd2da", weight: 1.5, fillColor: "#0b0b0e", fillOpacity: 0.8 })
    .bindTooltip(esc(m.name || "mark"), MON_TIP).addTo(map));
  Mon.markers = [];
  // plain fleet first, rivals over them, our boat on top (canvas draws in insertion order)
  const order = fixes.map((f, i) => i).sort((a, b) =>
    (fixes[a].own ? 2 : riv.idx.has(a) ? 1 : 0) - (fixes[b].own ? 2 : riv.idx.has(b) ? 1 : 0));
  order.forEach((i) => {
    const f = fixes[i], rival = riv.idx.has(i);
    const style = f.own
      ? { radius: 7, color: MON_GOLD, weight: 3, fillColor: "#0b0b0e", fillOpacity: 0.9 }
      : rival ? { radius: 6, color: "#ffffff", weight: 1.5, fillColor: MON_BLUE, fillOpacity: 0.95 }
        : { radius: 4, color: MON_BLUE, weight: 1, fillColor: MON_BLUE, fillOpacity: 0.55 };
    if (fit.far.has(i)) Object.assign(style, { opacity: 0.35, fillOpacity: 0.2 });
    Mon.markers[i] = L.circleMarker([f.lat, f.lon], style)
      .bindTooltip(`${esc(f.name || "?")}${f.own ? " (us, tracker)" : ""}${f.sog != null ? " · " + f.sog.toFixed(1) + " kts" : ""}${fit.far.has(i) ? " · far off the course" : ""}`, MON_TIP).addTo(map);
  });
  if (own.available) monDrawOwn(map, own, ownName);
  else Mon.ownMarker = null;
  Mon.labelLayer = L.layerGroup().addTo(map);
  monLegend(map, fixes, own, riv, ownName);
  map.on("zoomend moveend", monPlaceLabels);
  if (fit.pts.length) map.fitBounds(fit.pts, { padding: [30, 30], maxZoom: 11 });
  else { map.setView([20, 0], 2); L.popup().setLatLng([20, 0]).setContent("No course or boat position yet.").openOn(map); }   // no venue default (#312)
  monPlaceLabels();
}

// Our live boat (#240): a hull along heading only when MonGeo.ownSymbol says the heading is fresh
// and true; COG as its own line, dimmed when slow; otherwise the plain gold dot.
function monDrawOwn(map, own, ownName) {
  const sym = MonGeo.ownSymbol(own);
  const tip = `${esc(ownName)} (us, live)${own.sog != null ? " · " + own.sog.toFixed(1) + " kts" : ""}`;
  L.circleMarker([own.lat, own.lon], { radius: 16, color: MON_GOLD, weight: 1, fillColor: MON_GOLD, fillOpacity: 0.18, interactive: false }).addTo(map);
  if (sym.cog != null) {
    L.marker([own.lat, own.lon], { interactive: false, keyboard: false, icon: L.divIcon({ className: "mon-vec-wrap", iconSize: [96, 96], iconAnchor: [48, 48],
      html: `<svg class="mon-cog${sym.cogDim ? " dim" : ""}" width="96" height="96" viewBox="-48 -48 96 96" style="transform:rotate(${sym.cog}deg)"><line x1="0" y1="0" x2="0" y2="-44"/><path d="M-5 -36 L0 -46 L5 -36"/></svg>` }) }).addTo(map);
  }
  if (sym.hull != null) {
    Mon.ownMarker = L.marker([own.lat, own.lon], { keyboard: false, icon: L.divIcon({ className: "mon-vec-wrap", iconSize: [28, 28], iconAnchor: [14, 14],
      html: `<svg class="mon-hull" width="28" height="28" viewBox="-14 -14 28 28" style="transform:rotate(${sym.hull}deg)"><path d="M0 -13 C6 -5 6 6 4 12 L-4 12 C-6 6 -6 -5 0 -13 Z"/></svg>` }) })
      .bindTooltip(tip, MON_TIP).addTo(map);
  } else {
    Mon.ownMarker = L.circleMarker([own.lat, own.lon], { radius: 8, color: "#0b0b0e", fillColor: MON_GOLD, fillOpacity: 1, weight: 2 })
      .bindTooltip(tip, MON_TIP).addTo(map);
  }
}

function monLegend(map, fixes, own, riv, ownName) {
  const ctl = L.control({ position: "bottomleft" });
  const sw = (css) => `<span class="mon-sw" style="${css}"></span>`;
  const rows = [];
  if (own.available) rows.push(`${sw(`background:${MON_GOLD};border:2px solid #0b0b0e;box-shadow:0 0 0 4px rgba(245,196,81,.3)`)} ${esc(ownName)} — live`);
  if (fixes.some((f) => f.own)) rows.push(`${sw(`background:#0b0b0e;border:3px solid ${MON_GOLD}`)} ${esc(ownName)} — tracker`);
  if (riv.idx.size) rows.push(`${sw(`background:${MON_BLUE};border:1.5px solid #fff`)} ${riv.idx.size} nearest rivals${riv.ref === "live" ? " (to our live position)" : ""}`);
  if (fixes.filter((f) => !f.own).length > riv.idx.size) rows.push(`${sw(`background:${MON_BLUE};opacity:.6;width:8px;height:8px`)} rest of the fleet — zoom in for names`);
  if (own.available) {
    const sym = MonGeo.ownSymbol(own);
    if (sym.cog != null) rows.push(`<span class="mon-sw mon-sw-line${sym.cogDim ? " dim" : ""}"></span> our course over ground${sym.cogDim ? " (barely moving)" : ""}`);
    if (sym.hull == null) rows.push(`<span class="mon-sw" style="background:none;border:none"></span> <span class="muted">${sym.headingFresh && sym.headingRef === "magnetic" ? "heading is magnetic: not drawn" : "no fresh heading: plain dot"}</span>`);
  }
  if (((Mon.data || {}).marks || []).length) rows.push(`<span class="mon-sw" style="background:#0b0b0e;border:1.5px solid #cdd2da;width:9px;height:9px"></span> course marks`);
  if (Mon.far && Mon.far.size) rows.push(`${sw(`background:${MON_BLUE};opacity:.25;width:8px;height:8px`)} ${Mon.far.size} far off the course (faint, not in view)`);
  if (!rows.length) return;
  ctl.onAdd = () => {
    const d = L.DomUtil.create("div", "mon-legend");
    d.innerHTML = rows.map((r) => `<div>${r}</div>`).join("");
    L.DomEvent.disableClickPropagation(d);
    return d;
  };
  ctl.addTo(map);
}

// Greedy label placement in screen space: own boat first, then rivals by distance, then (only
// when few boats are in view) everyone else. A label goes right of its dot, else left, else
// is skipped — the dot keeps its tooltip.
function monPlaceLabels() {
  const map = Mon.map;
  if (!map || !Mon.labelLayer) return;
  Mon.labelLayer.clearLayers();
  const data = Mon.data || {}, fl = data.fleet || {}, fixes = fl.fixes || [], own = data.own || {};
  const ownName = fl.own_name || "Our boat";
  const riv = Mon.rivals || { idx: new Set() };
  const size = map.getSize(), bounds = map.getBounds();
  const cands = [];
  if (own.available) cands.push({ lat: own.lat, lon: own.lon, text: ownName + " · live", cls: "own" });
  fixes.forEach((f, i) => { if (f.own) cands.push({ lat: f.lat, lon: f.lon, text: (f.name || ownName) + " · tracker", cls: "own" }); });
  riv.idx.forEach((i) => { const f = fixes[i]; cands.push({ lat: f.lat, lon: f.lon, text: f.name || "?", cls: "rival" }); });   // nearest first
  const inView = fixes.filter((f, i) => !f.own && !riv.idx.has(i) && bounds.contains([f.lat, f.lon]));
  const keyInView = cands.filter((c) => bounds.contains([c.lat, c.lon])).length;
  if (inView.length + keyInView <= MON_LABEL_ALL_MAX) inView.forEach((f) => cands.push({ lat: f.lat, lon: f.lon, text: f.name || "?", cls: "" }));
  const boxes = [];
  const hits = (b) => b.x0 < 0 || b.x1 > size.x || b.y0 < 0 || b.y1 > size.y
    || boxes.some((o) => b.x0 < o.x1 && b.x1 > o.x0 && b.y0 < o.y1 && b.y1 > o.y0);
  cands.forEach((c) => {
    const p = map.latLngToContainerPoint([c.lat, c.lon]);
    const w = c.text.length * (c.cls === "own" ? 7.2 : 6.4) + 12, h = 18, gap = c.cls === "own" ? 12 : 8;
    const right = { x0: p.x + gap, x1: p.x + gap + w, y0: p.y - h / 2, y1: p.y + h / 2 };
    const left = { x0: p.x - gap - w, x1: p.x - gap, y0: right.y0, y1: right.y1 };
    const side = !hits(right) ? "r" : !hits(left) ? "l" : (c.cls === "own" ? "r" : null);   // ours always shows
    if (!side) return;
    boxes.push(side === "r" ? right : left);
    L.marker([c.lat, c.lon], { interactive: false, keyboard: false,
      icon: L.divIcon({ className: "mon-lbl-wrap", iconSize: null, iconAnchor: [0, 0],
        html: `<span class="mon-lbl ${c.cls} ${side === "l" ? "left" : ""}" style="--gap:${gap}px">${esc(c.text)}</span>` }) })
      .addTo(Mon.labelLayer);
  });
}

// Table row → pan to that boat and ring it for a moment.
function monFocus(i) {
  const f = ((((Mon.data || {}).fleet) || {}).fixes || [])[i], map = Mon.map;
  if (!f || !map) return;
  const el = document.getElementById("monMap");
  if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
  map.setView([f.lat, f.lon], Math.max(map.getZoom(), 12));
  if (Mon.flash) { try { Mon.flash.remove(); } catch (e) {} }
  Mon.flash = L.circleMarker([f.lat, f.lon], { radius: 15, color: "#ffffff", weight: 3, fill: false, interactive: false }).addTo(map);
  const m = Mon.markers && Mon.markers[i];
  if (m) m.openTooltip();
  const ring = Mon.flash;
  setTimeout(() => { if (Mon.flash === ring) { try { ring.remove(); } catch (e) {} Mon.flash = null; } }, 3000);
}

/* ---------- Debrief (Lab-4 post-race judge loop) ---------- */
const Deb = { raceId: null, playbookId: null, playbooks: null, report: null, track: null,
  trackBusy: false, trackMsg: "", recordings: null, agent: null, job: null, poll: null, msg: "",
  viewing: null, practice: null, practiceMsg: "" };
// Fleet-retro card state (docs/RETRO_STUDY.md — debrief across the WHOLE fleet of a past race)
// No race is built in (#310): the fleet is routed on the course of a race picked here (default: the
// Debrief race), and the tracks come from that race's tracker: a YB id (from the race, or typed) or an
// uploaded fleet file (GPX/CSV), per app/trackers.py.
const Retro = { ybId: "", defRace: null, courseId: null, setup: null, msg: "", busy: false, races: null, job: null, report: null, poll: null };

async function renderDebrief() {
  const view = document.getElementById("view");
  if (!Lab.races) {
    view.innerHTML = '<div class="loading">Loading…</div>';
    try { Lab.races = (await (await apiGet("/api/races")).json()).races || []; }
    catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  }
  {
    const rid = pickRace(Lab.races, Deb.raceId);
    if (Deb.raceId && rid !== Deb.raceId) {   // another tab changed the race: drop the old race's report
      Deb.report = null; Deb.viewing = null; Deb.playbookId = null; Deb.recordings = null;
    }
    Deb.raceId = rid;
  }
  if (!Deb.raceId) {
    // Fleet retro and the practice sails need no race of ours, so they still show (G66, #322)
    await debLoadPractice();
    try { Deb.job = await (await apiGet("/api/debrief/run/status")).json(); }
    catch (e) { Deb.job = null; }
    if (Deb.job && Deb.job.state === "running" && !Deb.poll) Deb.poll = setInterval(debPoll, 4000);
    await retroLoad();
    if (stale("debrief")) return;
    return paintDebrief();
  }
  const race = Deb.raceId, left = () => stale("debrief") || Deb.raceId !== race;
  let pbs;
  try { pbs = ((await (await apiGet("/api/playbooks")).json()).playbooks || []).filter((b) => b.race_id === race); }
  catch (e) { pbs = []; }
  if (left()) return;     // a newer render for the race now picked owns the page
  Deb.playbooks = pbs;
  if (!Deb.playbookId || !Deb.playbooks.some((b) => b.id === Deb.playbookId)) Deb.playbookId = (Deb.playbooks[0] || {}).id || null;
  await debLoadRecordings();
  if (left()) return;
  try { Deb.job = await (await apiGet("/api/debrief/run/status")).json(); }
  catch (e) { Deb.job = null; }
  if (Deb.job && Deb.job.state === "running" && !Deb.poll) Deb.poll = setInterval(debPoll, 4000);
  await retroLoad();
  if (left()) return;
  paintDebrief();
  // G65: open the newest archived debrief so the tab never lands on nothing
  const latest = debLatestId();
  if (latest != null && !Deb.report && Deb.viewing == null && (Deb.job || {}).state !== "running") debOpenDebrief(latest);
}

async function retroLoad() {
  await retroRefresh();
  if (Retro.defRace == null && Deb.raceId) await retroSetup(Deb.raceId);
  try {
    Retro.job = await (await apiGet("/api/retro/run/status")).json();
    if (Retro.job.state === "running" && !Retro.poll) Retro.poll = setInterval(retroPoll, 8000);
  } catch (e) { /* card renders without job state */ }
}

// The newest archived debrief for this race, or null. Taken from the race's whole archive, so a
// debrief whose recording or track is gone still opens.
function debLatestId() {
  let best = null;
  (Deb.debriefs || []).concat((Deb.recordings || []).map((x) => x.debrief)).forEach((d) => {
    if (d && d.id != null && (!best || (d.created_at || 0) > (best.created_at || 0))) best = d;
  });
  return best ? best.id : null;
}

// Dates as YYYY-MM-DD, like the recording times beside them (G64).
function isoDate(ts) { return new Date(ts * 1000).toISOString().slice(0, 10); }

// Boat-track card: upload a GPX or get our track off the race's tracker (YB, or the fleet file in
// the retro archive — app/trackers.py), then "Run debrief" scores helm vs optimal.
// Tracks that DON'T come off the boat's own log — a GPX export or the race tracker. The boat's
// own recordings live in the recordings card above, which is the normal path.
function trackSourceLabel(src) {
  return src === "yb" ? "YB" : src === "file" ? "fleet file" : src === "boatlog" ? "boat log" : "GPX";
}
function debTrackCard() {
  const t = Deb.track || {};
  const status = t.available
    ? `<span class="pill ok">track loaded</span> <span class="muted">${esc(trackSourceLabel(t.source))}${t.boat ? " · " + esc(t.boat) : ""} · ${t.n} fixes${t.matched_by ? " · " + esc(t.matched_by) : ""}</span>`
    : `<span class="muted">No track yet. Upload a GPX or get it from the tracker.</span>`;
  return `<details class="card"><summary><b>Other track sources</b> <span class="muted" style="font-weight:400">— GPX file or race tracker</span></summary>
    <div style="margin:4px 0 8px">${status} ${t.available ? '<button class="mini" onclick="debClearTrack()">Remove</button>' : ""}</div>
    <div class="opt-controls">
      <label>GPX <input type="file" id="debGpx" accept=".gpx,application/gpx+xml,text/xml"></label>
      <button onclick="debUploadGpx()" ${Deb.trackBusy ? "disabled" : ""}>Upload GPX</button>
      <span class="muted">or</span>
      <label>Our boat <input id="debBoat" placeholder="boat name on the tracker" style="width:200px"></label>
      <button onclick="debFetchYb()" ${Deb.trackBusy ? "disabled" : ""}>${Deb.trackBusy ? "Fetching…" : "Get from tracker"}</button>
    </div>
    ${t.available && t.window ? `<div class="muted" style="font-size:12px;margin-top:4px">Window: <b>${esc(debWinRange(t.window))}</b> · ${t.window.kind === "derived" ? "from the recording" : "from the ⏺ LOG button"}${t.window.motion_device ? " · from the " + esc(t.window.motion_device) : ""}${(t.window.provenance || []).map((p) => "<br>· " + esc(p)).join("")}</div>` : ""}
    ${t.available && t.trust && t.trust.available && trustDanger((t.trust.summary || {}).danger_s, (t.trust.summary || {}).line)
      ? `<div style="margin-top:6px">${trustBanner("Instrument fault in this track", (t.trust.summary || {}).line, "Bad stretches are left out of the polar. Fix the calibration before the next race.")}</div>`
      : t.available && t.trust ? `<div class="muted" style="font-size:12px;margin-top:2px">Instrument check: ${t.trust.available ? `<b>${esc(((t.trust.summary || {}).line) || "done")}</b>. Bad stretches are left out.` : `<b>not run</b>. ${esc(t.trust.note || "")}`}</div>` : ""}
    <div class="muted" style="font-size:12px;margin-top:4px">GPX: export from Expedition, Vakaros, the instruments or a phone. Tracker: our track from YB, or from the fleet file in Fleet retro. ${Deb.trackMsg ? '<b>' + esc(Deb.trackMsg) + '</b>' : ""}</div>
  </div>`;
}

// The window a session will actually be loaded over: the record's, with the button's alongside
// whenever the two disagree (Jul 18: 7.36 h derived vs 1.81 h pressed).
function debWinRange(w) {
  const iso = (t) => new Date(t * 1000).toISOString().slice(11, 16) + "Z";
  return `${iso(w.start_ts)} → ${iso(w.end_ts)}` + (w.hours != null ? ` · ${w.hours} h` : "");
}

// ---- the recordings surface: what the boat sailed, and what has been debriefed ----------------
// Practice sails (#322): sessions with no race id, which no race lists. Same rows, same Debrief
// and boat Change; the debrief checks speed only (there is no course).
async function debLoadPractice() {
  let p;
  try {
    const r = await (await apiGet("/api/debrief/recordings?no_race=1")).json();
    p = { recordings: r.recordings || [], debriefs: r.debriefs || [], agent: r.agent || null };
  } catch (e) { p = { recordings: [], debriefs: [], agent: { available: false, note: "the Lab could not list practice sails" } }; }
  Deb.practice = p;
}

// The row list a button acts on: "p" = practice sails, else the race's recordings.
function debList(src) { return src === "p" ? ((Deb.practice || {}).recordings || []) : (Deb.recordings || []); }

async function debLoadRecordings() {
  if (Deb.raceId) await debLoadRace();
  await debLoadPractice();
}

async function debLoadRace() {
  // answers for a race the user has since left are dropped, never stored under the new one
  const race = Deb.raceId;
  let recs, agent, track, debs;
  try {
    const r = await (await apiGet("/api/debrief/recordings?race_id=" + encodeURIComponent(race))).json();
    recs = r.recordings || []; agent = r.agent || null; debs = r.debriefs || [];
  } catch (e) { debs = []; recs = []; agent = { available: false, note: "the Lab could not list recordings" }; }
  try { track = await (await apiGet("/api/debrief/track?race_id=" + encodeURIComponent(race))).json(); }
  catch (e) { track = null; }
  if (Deb.raceId !== race) return;
  Deb.recordings = recs; Deb.agent = agent; Deb.track = track; Deb.debriefs = debs;
}

// One button per recording: the job fetches the boat log for that session (if it isn't loaded
// already) and judges it. No ordering for the crew to get right.
async function debRunRecording(i, src) {
  const x = debList(src)[i];
  const practice = src === "p";
  if (!x) return;
  if (x.debrief) {
    const go = await askModal("Run this debrief again?",
      "This adds a new run. The old one stays in the archive. To see it again, tap <b>Open</b>.",
      [{ c: "no", label: "Cancel", cls: "ghost" }, { c: "yes", label: "Run again", cls: "primary" }], "no", "no");
    if (go !== "yes") return;
  }
  Deb.msg = ""; Deb.practiceMsg = ""; Deb.report = null; Deb.viewing = null;
  // a practice sail names no race and no plan: the Lab debriefs it as a practice sail
  const body = practice ? { recording: x.recording }
    : { race_id: Deb.raceId, playbook_id: Deb.playbookId || undefined, recording: x.recording };
  if (x.session_id != null || x.start_ts != null) {
    body.session_id = x.session_id; body.start_ts = x.start_ts; body.name = x.name;
  }
  // the boat the session was sailed on (#320): the Lab files the debrief under it
  if (x.kit !== undefined) {
    body.kit = x.kit; body.boat_id = x.boat_id || null; body.boat_name = x.boat_name || null;
  }
  try {
    const r = await (await apiPost("/api/debrief/run", body)).json();
    if (!r.ok) { debSetMsg(src, r.note || r.detail || "could not start the debrief"); return paintDebrief(); }
    Deb.job = { state: "running", progress: [], race_id: practice ? null : Deb.raceId, recording: x.recording };
    if (Deb.poll) clearInterval(Deb.poll);
    Deb.poll = setInterval(debPoll, 4000);
  } catch (e) { debSetMsg(src, "could not start the debrief: " + (e.message || e)); }
  paintDebrief();
}

// Which boat a session was sailed on (#320): fix a wrong pick, or give an "Other boat" its
// profile (e.g. after importing its ORC cert). Debriefs under the old boat stop counting.
function debSetMsg(src, m) { if (src === "p") Deb.practiceMsg = m; else Deb.msg = m; }

async function debEditBoat(i, src) {
  const x = debList(src)[i];
  if (!x || x.start_ts == null) return;
  let list = [];
  try { list = (await (await apiGet("/api/boats")).json()).boats || []; } catch (e) { list = []; }
  const opts = list.map((b) => `<option value="${esc(b.boat_id)}"${b.boat_id === x.boat_id ? " selected" : ""}>${esc(b.name || b.boat_id)}</option>`).join("")
    + `<option value=""${x.boat_id && x.boat_has_profile ? "" : " selected"}>Other boat</option>`;
  const ask = askModal("Which boat was sailed?",
    `<select id="sbPick">${opts}</select> <input id="sbName" placeholder="Other boat name" value="${x.boat_has_profile ? "" : esc(x.boat_name || "")}">`
      + (x.debrief ? `<br><span class="muted">Its debrief stops counting for ${esc(x.boat_name || "the old boat")}. Debrief it again after.</span>` : ""),
    [{ c: "no", label: "Cancel", cls: "ghost" }, { c: "yes", label: "Save", cls: "primary" }], "yes", "no");
  const sel = document.getElementById("sbPick"), nm = document.getElementById("sbName");
  if (await ask !== "yes") return;
  const body = { kit: x.kit, start_ts: x.start_ts, race_id: x.race_id, recording: x.recording };
  if (sel && sel.value) body.boat_id = sel.value; else body.boat_name = nm ? nm.value : "";
  try {
    const r = await apiPost("/api/debrief/session-boat", body);
    const j = await r.json();
    debSetMsg(src, r.ok ? "Boat changed to " + j.boat.name + "." : (j.detail || "Couldn't change the boat."));
  } catch (e) { debSetMsg(src, "Couldn't change the boat."); }
  await debLoadRecordings();
  paintDebrief();
}

async function debPoll() {
  try { Deb.job = await (await apiGet("/api/debrief/run/status")).json(); } catch (e) { return; }
  if (Deb.job.state !== "running") {
    if (Deb.poll) { clearInterval(Deb.poll); Deb.poll = null; }
    if (Deb.job.state === "done") { Deb.report = Deb.job.report; Deb.viewing = null; }
    await debLoadRecordings();
  }
  if (location.hash.replace("#", "") === "debrief") paintDebrief();
}

// A debrief already archived reopens from the record — re-running one is a choice, not the only
// way to see it again.
async function debOpenDebrief(id) {
  Deb.msg = ""; Deb.viewing = id; Deb.report = null; paintDebrief();
  const race = Deb.raceId;
  // an answer for a race, debrief or run the user has since moved off is dropped, not shown
  const moved = () => Deb.raceId !== race || Deb.viewing !== id;
  try {
    const d = await (await apiGet("/api/learning/debriefs/" + id)).json();
    if (moved()) return;
    const rep = d.report || {};
    Deb.report = Object.assign({ available: true, race_name: d.race_name, archived_id: d.id,
                                 archived_at: d.created_at }, rep);
    if (Deb.report.actual_track && d.perf_bins) Deb.report.actual_track.n_bins = d.perf_bins.length;
  } catch (e) {
    if (moved()) return;
    Deb.msg = "could not open that debrief"; Deb.viewing = null;
  }
  if (!stale("debrief")) paintDebrief();
}

// One table row per recording; `src` "p" = the practice sails list (its buttons act on that list).
function debRecRows(rs, src) {
  const j = Deb.job || {};
  const running = j.state === "running";
  const arg = (i) => src === "p" ? `${i},'p'` : `${i}`;
  return rs.map((x, i) => {
    const d = x.debrief;
    const when = x.start_ts ? new Date(x.start_ts * 1000).toISOString().slice(0, 16).replace("T", " ") + "Z" : "—";
    const grew = x.marker_hours != null && x.hours != null && x.hours - x.marker_hours > 0.05
      ? `<div class="muted" style="font-size:11px">LOG button stopped at ${x.marker_hours} h</div>` : "";
    const state = d
      ? `<span class="pill ok">debriefed</span> <span class="muted">${isoDate(d.created_at)}${d.polar_pct != null ? " · " + d.polar_pct + "% of polar" : ""}${d.n_bins ? " · " + d.n_bins + " measured cells" : ""}${x.n_debriefs > 1 ? " · " + x.n_debriefs + " runs" : ""}</span>`
      : (x.track ? `<span class="pill">track loaded</span> <span class="muted">${x.track.n} fixes</span>`
                 : `<span class="muted">not debriefed yet</span>`);
    const isThis = running && j.recording != null && x.recording != null
      && Math.abs(j.recording - x.recording) < 1;
    const onScreen = !running && d && Deb.viewing != null && Deb.viewing === d.id;
    // a practice sail's stored track whose session left the boat log: no race and no session to
    // debrief it under, so only its archived debrief opens (Codex on #323)
    const canRun = !(src === "p" && x.session_id == null);
    const btns = running
      ? (isThis ? '<span class="muted">running…</span>' : "")
      : (canRun ? `<button class="mini" onclick="debRunRecording(${arg(i)})">${d ? "Re-run" : "Debrief"}</button>`
                : '<span class="muted">not on the boat log</span>')
        + (d ? (onScreen ? ' <span class="pill ok" style="margin-left:8px">showing</span>'
                         : ` <button class="mini" style="margin-left:8px" onclick="debOpenDebrief(${d.id})">Open</button>`) : "")
        + (x.track && typeof Replay !== "undefined" ? ` <button class="mini" style="margin-left:8px" onclick="Replay.openRow(${arg(i)})">Replay</button>` : "");
    return `<tr${isThis || onScreen ? ' class="winrow"' : ""}>
      <td><b>${esc(x.name || "recording")}</b><div class="muted" style="font-size:11px">${when}${x.kind ? " · " + esc(x.kind) : ""}</div>${x.kit !== undefined && x.start_ts != null
        ? `<div style="font-size:11px">Boat: <b>${esc(x.boat_name || "?")}</b>${x.boat_has_profile ? "" : ' <span class="pill warn">no profile</span>'} <a href="javascript:void 0" onclick="debEditBoat(${arg(i)})">Change</a></div>` : ""}</td>
      <td>${x.hours != null ? x.hours + " h" : "—"}${grew}</td>
      <td>${state}</td>
      <td style="white-space:nowrap">${btns}</td></tr>`;
  }).join("");
}

// The running debrief's progress line, under whichever list started it.
function debProgress(mine) {
  const j = Deb.job || {};
  if (!mine) return "";
  return j.state === "running"
    ? `<div class="muted" style="font-size:12px;margin-top:6px">Debrief running… <span class="loading-dot"></span><br>${esc((j.progress || []).slice(-3).join(" · "))}</div>`
    : (j.state === "error" ? `<div class="banner warn" style="font-size:12px;margin-top:6px">Debrief failed: ${esc(j.error || "")}</div>` : "");
}

// Practice sails (#322): sessions with no race. Debrief checks speed only.
function debPracticeCard() {
  const p = Deb.practice;
  if (!p) return `<div class="card"><h3>Practice sails</h3><div class="loading">Loading…</div></div>`;
  const rows = debRecRows(p.recordings || [], "p");
  const agentNote = p.agent && p.agent.available === false
    ? `<div class="banner warn" style="font-size:12px;margin-bottom:8px">${esc(p.agent.note || "the boat agent is unreachable")}</div>` : "";
  return `<div class="card">
    <h3>Practice sails <span class="muted" style="font-weight:400">— no race</span></h3>
    ${agentNote}
    ${rows ? `<table class="fleet-tbl"><thead><tr><th>Sail</th><th>Length</th><th>State</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
           : '<div class="placeholder">No practice sails yet.</div>'}
    ${debProgress(debJobIsPractice())}
    ${Deb.practiceMsg ? `<div class="muted" style="font-size:12px;margin-top:6px"><b>${esc(Deb.practiceMsg)}</b></div>` : ""}
    <div class="muted" style="font-size:11px;margin-top:6px">Debrief checks speed only. No race, so no tactics.</div>
  </div>`;
}

// Did the practice sails list start the debrief job? (the job knows its race, null for practice)
function debJobIsPractice() { return (Deb.job || {}).race_id === null; }

function debRecordingsCard() {
  const rs = Deb.recordings;
  const agentNote = Deb.agent && Deb.agent.available === false
    ? `<div class="banner warn" style="font-size:12px;margin-bottom:8px">${esc(Deb.agent.note || "the boat agent is unreachable")}</div>` : "";
  if (!rs) return `<div class="card"><h3>Recordings</h3><div class="loading">Loading…</div></div>`;
  const rows = debRecRows(rs, "");
  const prog = debProgress(!debJobIsPractice());
  return `<div class="card">
    <h3>Recordings <span class="muted" style="font-weight:400">— races the boat logged</span></h3>
    ${agentNote}
    ${rows ? `<table class="fleet-tbl"><thead><tr><th>Recording</th><th>Length</th><th>State</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
           : '<div class="placeholder">No recordings for this race yet.</div>'}
    ${prog}
    ${Deb.msg ? `<div class="muted" style="font-size:12px;margin-top:6px"><b>${esc(Deb.msg)}</b></div>` : ""}
    <div class="muted" style="font-size:11px;margin-top:6px">A debrief scores boat speed against the polar. With a frozen playbook it also checks the tactics.
      ${qhelp("Speed needs only the recording, and it teaches the boat model. Tactics says which side paid and how much time the plan lost.")}</div>
  </div>`;
}

async function debUploadGpx() {
  const f = document.getElementById("debGpx").files[0];
  if (!f) { Deb.trackMsg = "Choose a .gpx file first."; return paintDebrief(); }
  Deb.trackBusy = true; Deb.trackMsg = ""; paintDebrief();
  try {
    const fd = new FormData(); fd.append("file", f);
    const r = await (await api("/api/debrief/track/upload?race_id=" + encodeURIComponent(Deb.raceId), { method: "POST", body: fd })).json();
    Deb.trackMsg = r.ok ? `Loaded ${r.n} fixes from ${f.name}.` : (r.detail || "upload failed");
    if (r.ok && typeof manForget === "function") manForget();
  } catch (e) { Deb.trackMsg = "upload failed"; }
  Deb.trackBusy = false;
  await debLoadRecordings();
  paintDebrief();
}

async function debFetchYb() {
  const boat = document.getElementById("debBoat").value.trim();
  Deb.trackBusy = true; Deb.trackMsg = ""; paintDebrief();
  try {
    const r = await (await apiPost("/api/debrief/track/fetch", { race_id: Deb.raceId, boat })).json();
    Deb.trackMsg = r.ok ? `Fetched ${r.n} fixes for ${esc(r.boat || boat)} (${r.matched_by || "matched"}).`
      : (r.note || r.detail || "fetch failed") + (r.boats ? ". Boats: " + r.boats.slice(0, 20).join(", ") : "");
    if (r.ok && typeof manForget === "function") manForget();
  } catch (e) { Deb.trackMsg = "fetch failed"; }
  Deb.trackBusy = false;
  await debLoadRecordings();
  paintDebrief();
}

async function debClearTrack() {
  await apiPost("/api/debrief/track/clear", { race_id: Deb.raceId });
  if (typeof manForget === "function") manForget();
  Deb.trackMsg = "Track removed.";
  await debLoadRecordings();
  paintDebrief();
}

async function debPickRace(id) {
  Deb.raceId = id; rememberRace(id); Deb.report = null; Deb.viewing = null; Deb.playbookId = null;
  Deb.recordings = null; renderDebrief();
}

async function debApply() {
  const ta = document.getElementById("debLearn"); if (!ta) return;
  const msg = document.getElementById("debApplyMsg"); if (msg) msg.textContent = "Saving…";
  try {
    const r = await (await apiPost("/api/debrief/apply", { race_id: Deb.raceId, learnings: ta.value })).json();
    if (msg) msg.textContent = r.saved ? "Added to Learnings ✓" : ("Failed: " + (r.note || ""));
  } catch (e) { if (msg) msg.textContent = "Failed: " + e.message; }
}

// Cut at a word near n characters and say so with an ellipsis (G62).
function clipText(s, n) {
  s = String(s || "");
  if (s.length <= n) return s;
  const cut = s.slice(0, n - 1), sp = cut.lastIndexOf(" ");
  return (sp > n * 0.6 ? cut.slice(0, sp) : cut).replace(/[\s,;:·-]+$/, "") + "…";
}

function paintDebrief() {
  const r = Deb.report;
  const running = (Deb.job || {}).state === "running";
  const pbOpts = (Deb.playbooks || []).map((b) => `<option value="${attr(b.id)}" ${b.id === Deb.playbookId ? "selected" : ""}>${esc((b.signed ? "🔒 " : "") + clipText(b.headline || b.id, 90))} · ${b.n_variants} var</option>`).join("");
  let body = "";
  if (r && r.available) body = debReport(r);
  else if (r && !r.available) body = `<div class="card"><div class="placeholder">${esc(r.note || "debrief unavailable")}</div></div>`;
  if (!Deb.raceId) {
    document.getElementById("view").innerHTML = `<div class="opt">
      <div class="card"><div class="placeholder">No race yet. <a href="#races">Add one in Races</a>.</div></div>
      ${debPracticeCard()}
      <div id="replayHost"></div>
      ${body}
      ${typeof manCard === "function" ? manCard(r, Deb) : ""}
      ${typeof ownSkillCard === "function" ? ownSkillCard(r) : ""}
      ${retroCard()}</div>`;
    if (typeof Replay !== "undefined") Replay.attach();
    if (running && !Deb.poll) Deb.poll = setInterval(debPoll, 4000);
    return;
  }

  document.getElementById("view").innerHTML = `<div class="opt">
    <div class="card">
      <h3>Debrief <span class="muted" style="font-weight:400">— how the race went</span></h3>
      <div class="opt-controls">
        <label>Race <select onchange="debPickRace(this.value)">
          ${Lab.races.map((x) => `<option value="${attr(x.race_id)}" ${x.race_id === Deb.raceId ? "selected" : ""}>${esc(x.name || x.race_id)}</option>`).join("")}
        </select></label>
        ${(Deb.playbooks || []).length
          ? `<label title="The plan to check tactics against. Optional.">Compare to plan <select onchange="Deb.playbookId=this.value" style="min-width:300px">${pbOpts}</select></label>`
          : `<span class="muted">No frozen playbook for this race. The debrief checks speed only.</span>`}
      </div>
    </div>
    ${debRecordingsCard()}
    ${debPracticeCard()}
    <div id="replayHost"></div>
    ${body}
    ${typeof manCard === "function" ? manCard(r, Deb) : ""}
      ${typeof ownSkillCard === "function" ? ownSkillCard(r) : ""}
    ${debTrackCard()}
    ${retroCard()}
  </div>`;
  if (typeof Replay !== "undefined") Replay.attach();   // #373: the replay card survives repaints
  if (running && !Deb.poll) Deb.poll = setInterval(debPoll, 4000);
}

// ---- Fleet retro (docs/RETRO_STUDY.md): past-race archive + per-boat optimizer backtest ---------
function retroCard() {
  const races = Retro.races || [];
  const j = Retro.job || {};
  const running = j.state === "running";
  const archived = races.map((x) =>
    `<button class="pill${x.race_id === Retro.ybId ? " ok" : ""}" style="cursor:pointer;border:none"
       title="Select this archived race and load its report"
       onclick="retroPick('${attr(x.race_id)}')">${esc(x.race_id)} · ${x.entries} boats · ${x.tracks} tracks · ${x.polars} polars · ${x.runs} runs</button>`).join(" ")
    || '<span class="muted">nothing archived yet</span>';
  const jobLine = running
    ? `<div class="muted" style="font-size:12px;margin-top:6px">Scoring the fleet… <span class="loading-dot"></span><br>${esc((j.progress || []).slice(-3).join(" · "))}</div>`
    : (j.state === "done" && j.result && j.result.ok === false ? `<div class="muted" style="font-size:12px;margin-top:6px"><b>Stopped:</b> ${esc(j.result.note || "")}</div>`
       : j.state === "done" && j.result ? `<div class="muted" style="font-size:12px;margin-top:6px"><b>Done:</b> ${j.result.ran} boats scored${(j.result.failed || []).length ? ", " + j.result.failed.length + " failed" : ""}.</div>`
       : (j.state === "error" ? `<div class="muted" style="font-size:12px;margin-top:6px"><b>Error:</b> ${esc(j.error || "")}</div>` : ""));
  const su = Retro.setup || {};
  return `<div class="card">
    <h3>Fleet retro <span class="muted" style="font-weight:400">— how every boat sailed a past race</span></h3>
    <div style="margin:4px 0 8px">${archived}</div>
    <div class="opt-controls">
      <label title="The fleet is routed on this race's course">Route on <select id="retroDef" onchange="retroSetup(this.value)">
        <option value="" ${Retro.defRace ? "" : "selected"}>Pick a race</option>
        ${(Lab.races || []).map((x) => `<option value="${attr(x.race_id)}" ${x.race_id === Retro.defRace ? "selected" : ""}>${esc(x.name || x.race_id)}</option>`).join("")}
      </select></label>
      ${((Retro.setup || {}).courses || []).length > 1 ? `<label>Course <select onchange="Retro.courseId=this.value">
        ${Retro.setup.courses.map((c) => `<option value="${attr(c.id)}" ${c.id === Retro.courseId ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
      </select></label>` : ""}
      ${su.upload ? "" : `<label>YB race id <input type="text" id="retroYb" value="${attr(Retro.ybId)}" placeholder="from the race's tracker" style="width:170px"></label>`}
      ${Retro.defRace && trackerKind(su.provider) !== "yb" ? `<label title="GPX: one named track per boat, or one file per boat. CSV: boat, time, lat, lon.">Fleet file <input type="file" id="retroFile" multiple accept=".gpx,.csv,application/gpx+xml,text/csv,text/xml"></label>` : ""}
      <button class="mini" onclick="retroIngest()" ${Retro.busy ? "disabled" : ""}>1 · Get race</button>
      <button class="mini" onclick="retroPolars()" ${Retro.busy ? "disabled" : ""}>2 · Find ORC polars</button>
      <button class="mini" onclick="retroRun()" ${Retro.busy || running ? "disabled" : ""}>${running ? "Scoring…" : "3 · Score the fleet"}</button>
      <button class="mini" onclick="retroReport()" ${Retro.busy ? "disabled" : ""}>4 · Report</button>
      ${Retro.msg ? `<span class="muted" style="font-size:12px">${esc(Retro.msg)}</span>` : ""}
    </div>
    ${Retro.setup && Retro.setup.note && !Retro.ybId ? `<div class="muted" style="font-size:12px;margin-top:6px">${esc(Retro.setup.note)}</div>` : ""}
    ${jobLine}
    ${retroReportHtml()}
    <div class="muted" style="font-size:12px;margin-top:6px">Compares each boat's line and speed with its best route. Shows patterns, not proof.
      ${qhelp("Each boat gets its own ORC polar and the forecast at its own start. A good crew both routes well and sails fast. Comparisons run within each division to reduce rating luck. Everything is kept in the retro archive.")}</div>
  </div>`;
}

function retroReportHtml() {
  const r = Retro.report;
  if (!r) return "";
  if (!r.ok) return `<div class="placeholder" style="margin-top:8px">${esc(r.note || "no report")}</div>`;
  const rho = (v) => v === null || v === undefined ? "—" : `<b style="color:${v > 0.25 ? "var(--ok, #2e7d32)" : (v < -0.25 ? "var(--warn, #b26a00)" : "inherit")}">${v}</b>`;
  const pooled = r.pooled ? `<div style="margin:6px 0"><b>All boats (${r.pooled.n}):</b>
      time behind best route ρ=${rho(r.pooled.rho_behind_min)} ·
      distance off best route ρ=${rho(r.pooled.rho_xte)} ·
      % of polar ρ=${rho(r.pooled.rho_polar_pct)}
      <span class="muted" style="font-size:12px">(ρ above 0 for the first two: boats closer to the best route finished higher. ρ below 0 for polar: faster boats finished higher.)</span></div>` : "";
  const divs = (r.divisions || []).map((d) => `
    <details style="margin-top:6px"><summary><b>${esc(d.division)}</b> — n=${d.n} ·
      behind ρ=${rho(d.rho_behind_min)} · off route ρ=${rho(d.rho_xte)} · extra distance ρ=${rho(d.rho_extra_distance)} · polar ρ=${rho(d.rho_polar_pct)}
      · top third went: ${esc(Object.entries(d.top_third_sides || {}).map(([s, n]) => s + "×" + n).join(", ") || "—")}</summary>
      <table class="tbl" style="margin-top:4px"><tr><th>#</th><th>boat</th><th>behind best route</th><th>off route (avg)</th><th>extra distance</th><th>polar %</th><th>side</th></tr>
      ${d.boats.map((b) => `<tr><td>${b.rank}</td><td>${esc(b.boat || "?")}</td><td>${b.behind_min == null ? "—" : Math.round(b.behind_min) + " min"}</td><td>${b.xte_nm == null ? "—" : b.xte_nm + " nm"}</td><td>${b.extra_pct == null ? "—" : b.extra_pct + "%"}</td><td>${b.polar_pct == null ? "—" : b.polar_pct}</td><td>${esc(b.side || "—")}</td></tr>`).join("")}
      </table></details>`).join("");
  return `<div style="margin-top:8px">${pooled}${divs}</div>`;
}

async function retroRefresh() {
  try { Retro.races = (await (await apiGet("/api/retro/races")).json()).races || []; } catch (e) { Retro.races = []; }
}
// The typed YB id, when the box is on the page; else keep what we have (the card may not be drawn yet)
function retroReadYb() {
  const box = document.getElementById("retroYb");
  if (box && typeof box.value === "string") Retro.ybId = box.value.trim();
  return Retro.ybId;
}
// Pick the race whose course the fleet is routed on: fills its YB id (if the box is empty), course
// and ORC countries from the race definition.
async function retroSetup(defRace) {
  retroReadYb();
  Retro.defRace = defRace || ""; Retro.setup = null; Retro.courseId = null;
  if (defRace) {
    let setup = null;
    try {
      const r = await apiGet("/api/retro/setup?def_race_id=" + encodeURIComponent(defRace));
      if (r.ok) setup = await r.json();
    } catch (e) { /* card still works with a typed id */ }
    // a slower answer for a race picked earlier must not overwrite the race picked now
    if (Retro.defRace !== defRace) return;
    Retro.setup = setup;
    if (setup) {
      Retro.courseId = setup.course_id;
      retroReadYb();     // an id typed while the request was out wins over the race's own
      if (!Retro.ybId && setup.yb_id) Retro.ybId = setup.yb_id;
    }
  }
  if (location.hash.replace("#", "") === "debrief") paintDebrief();
}
function retroBody(extra) {
  return JSON.stringify(Object.assign({ race_id: Retro.ybId, def_race_id: Retro.defRace || null }, extra || {}));
}
async function retroPick(raceId) {
  // click an archived-race pill → select it + load its report (no ids to remember)
  Retro.ybId = raceId; Retro.report = null;
  paintDebrief();
  await retroReport();
}
async function retroIngest() {
  retroReadYb();
  const box = document.getElementById("retroFile");
  if (box && box.files && box.files.length) return retroUpload(box.files);
  Retro.busy = true; Retro.msg = "getting tracks and results…"; paintDebrief();
  try {
    const r = await (await api("/api/retro/ingest", { method: "POST", headers: { "Content-Type": "application/json" }, body: retroBody() })).json();
    Retro.msg = r.ok ? `got ${r.tracks} tracks, ${r.results} results, ${r.divisions} divisions` : (r.note || r.detail || "couldn't get the race");
  } catch (e) { Retro.msg = "couldn't get the race"; }
  Retro.busy = false; await retroRefresh(); paintDebrief();
}
// A race whose tracker has no public feed: upload the fleet's tracks (GPX/CSV, app/trackers.py).
// They are archived under the picked race's id, which the next steps then use.
async function retroUpload(files) {
  if (!Retro.defRace) { Retro.msg = "Pick a race to route on."; paintDebrief(); return; }
  Retro.busy = true; Retro.msg = "reading the file…"; paintDebrief();
  try {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    const r = await (await api("/api/retro/upload?def_race_id=" + encodeURIComponent(Retro.defRace), { method: "POST", body: fd })).json();
    if (r.ok) Retro.ybId = r.race_id;
    Retro.msg = r.ok ? `got ${r.tracks} tracks, ${r.results} results` + (r.note ? `. ${r.note}` : "") : (r.detail || r.note || "couldn't read the file");
  } catch (e) { Retro.msg = "couldn't read the file"; }
  Retro.busy = false; await retroRefresh(); paintDebrief();
}
async function retroPolars() {
  retroReadYb();
  Retro.busy = true; Retro.msg = "finding ORC polars…"; paintDebrief();
  try {
    // Countries come from the picked race (its list, else venue + sail numbers), else sail numbers
    const r = await (await api("/api/retro/polars", { method: "POST", headers: { "Content-Type": "application/json" }, body: retroBody() })).json();
    Retro.msg = r.ok ? `${r.matched} boats matched to ORC polars (${(r.countries || []).join(", ")})` : (r.note || r.detail || "polar match failed");
  } catch (e) { Retro.msg = "polar match failed"; }
  Retro.busy = false; await retroRefresh(); paintDebrief();
}
async function retroRun() {
  retroReadYb();
  Retro.msg = "";
  if (!Retro.defRace) { Retro.msg = "Pick a race to route on."; paintDebrief(); return; }
  try {
    const r = await (await api("/api/retro/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: retroBody({ course_id: Retro.courseId || null }) })).json();
    if (!r.ok && r.note) { Retro.msg = r.note; paintDebrief(); return; }
    Retro.job = { state: "running", progress: [] };
    if (Retro.poll) clearInterval(Retro.poll);
    Retro.poll = setInterval(retroPoll, 8000);
  } catch (e) { Retro.msg = "couldn't start scoring"; }
  paintDebrief();
}
async function retroPoll() {
  try { Retro.job = await (await apiGet("/api/retro/run/status")).json(); } catch (e) { return; }
  if (Retro.job.state !== "running" && Retro.poll) { clearInterval(Retro.poll); Retro.poll = null; await retroRefresh(); }
  if (location.hash.replace("#", "") === "debrief") paintDebrief();
}
async function retroReport() {
  retroReadYb();
  Retro.busy = true; Retro.msg = "building report…"; paintDebrief();
  try { Retro.report = await (await apiGet("/api/retro/report?race_id=" + encodeURIComponent(Retro.ybId))).json(); Retro.msg = ""; }
  catch (e) { Retro.msg = "report failed"; }
  Retro.busy = false; paintDebrief();
}

function debTrackScore(at) {
  if (!at.available) {
    return `<div class="card"><h3>Speed vs polar</h3><div class="placeholder">${esc(at.note || "No track scored for this recording.")}</div></div>`;
  }
  const tb = at.time_behind_optimal_min;
  const tbTxt = tb == null ? "—" : (tb >= 0 ? tb + " min behind" : Math.abs(tb) + " min faster");
  const row = (label, val) => `<div class="dep-row"><b style="min-width:150px;display:inline-block">${label}</b> ${val}</div>`;
  // >100% can be real (soft rating / sailing above the cert) once the current is removed — colour it
  // ok when current-corrected, warn when not (likely a fair tide), and a runaway >120 always warns.
  const over = at.polar_pct > 108;
  const polCls = at.polar_pct == null ? "" : (at.polar_pct > 120 ? "warn" : over ? (at.current_corrected ? "ok" : "warn") : (at.polar_pct >= 90 ? "ok" : "bad"));
  const overNote = over ? (at.current_corrected ? " · over 100%: faster than the rating" : " · over 100%: probably current") : "";
  const pol = at.polar_pct == null ? null
    : `<span class="pill ${polCls}">${at.polar_pct}% of polar</span> <span class="muted">(${at.polar_samples} samples${overNote})</span>`;
  const ccNote = at.current_corrected
    ? `<span class="muted"> · current removed (avg ${at.current_mean_kn ?? "?"} kts)</span>`
    : (at.polar_pct != null ? '<span class="muted"> · current not removed</span>' : "");
  // helm_pct = flat-water-equivalent (sea-state loss removed) — the number the learning loop refines
  // helm_factor from. Show it when the seaway materially depressed the raw polar%.
  const helmGap = (at.wave_corrected && at.helm_pct != null && at.polar_pct != null) ? (at.helm_pct - at.polar_pct) : 0;
  const helmRow = helmGap >= 3
    ? row("Helm (waves removed)", `<span class="pill ok">${at.helm_pct}%</span> <span class="muted">waves ~${at.sea_state_hs_mean ?? "?"} m cost ~${helmGap} pts. This is the crew's number.</span>`)
    : "";
  const cav = (at.caveats || []).length
    ? `<div class="banner warn" style="margin-top:8px;font-size:12px">${at.caveats.map(esc).join("<br>")}</div>` : "";
  return `<div class="card">
    <h3>Speed vs polar <span class="muted" style="font-weight:400">— ${esc(at.source === "boatlog" ? "the boat's own log" : trackSourceLabel(at.source) + " track")}${at.boat ? " · " + esc(at.boat) : ""} · ${at.fixes_scored}/${at.fixes_total} fixes used${(at.perf_bins || at.n_bins) ? " · " + ((at.perf_bins || []).length || at.n_bins) + " measured cells saved" : ""}${(at.trust || {}).refused_samples ? " · " + at.trust.refused_samples + " left out (" + esc((at.trust.refused_channels || []).join(", ")) + ")" : ""}</span></h3>
    <div class="dep-grid">
      ${at.oracle_hours != null ? row("Vs best route", `${tbTxt} <span class="muted">(sailed ${at.elapsed_hours != null ? at.elapsed_hours.toFixed(1) + " h" : "—"}, best route ${at.oracle_hours.toFixed(1)} h)</span>`)
        : row("Sailed", `${at.elapsed_hours != null ? at.elapsed_hours.toFixed(1) + " h" : "—"} <span class="muted">(no playbook, so no best route to compare)</span>`)}
      ${row("Distance sailed", `${at.sailed_nm} nm` + (at.extra_distance_pct != null ? ` · <b>${at.extra_distance_pct}% more</b> than the best route${at.optimal_nm != null ? " (" + at.optimal_nm + " nm)" : ""}` : "") + (at.rhumb_nm ? ` <span class="muted">(direct ${at.rhumb_nm} nm)</span>` : ""))}
      ${at.xte_mean_nm != null ? row("Off the best route", `avg ${at.xte_mean_nm} nm · mostly within ${at.xte_p90_nm} nm · max ${at.xte_max_nm} nm`) : ""}
      ${at.side_worked ? row("First beat side", `<b>${esc(at.side_worked)}</b>`) : ""}
      ${pol ? row("% of polar", pol + ccNote) : ""}
      ${helmRow}
    </div>
    ${cav}
    <div class="muted" style="font-size:11px;margin-top:6px">Nobody sails the best route exactly. Use these for coaching.
      ${qhelp('Extra distance and distance off route = steering and tactics. % of polar = helm and trim. The measured cells feed <a href="#learnings">Learnings → Refine the boat model</a>.')}</div>
  </div>`;
}

function debReport(r) {
  const c = r.critique || {};
  const w = r.recording || (r.actual_track || {}).window || null;
  const head = `<div class="card">
    <h3>${esc(r.race_name || "Debrief")} <span class="muted" style="font-weight:400">— ${w && w.start_ts ? esc(new Date(w.start_ts * 1000).toISOString().slice(0, 16).replace("T", " ") + "Z") + (w.hours != null ? " · " + w.hours + " h" : "") : "loaded track"}</span></h3>
    ${r.archived_id ? `<div class="muted" style="font-size:12px">Saved debrief #${r.archived_id}${r.archived_at ? " · " + new Date(r.archived_at * 1000).toLocaleString() : ""}.</div>` : ""}
    ${r.tactics_available ? "" : `<div class="banner" style="font-size:12px;margin-top:6px"><b>Speed only.</b> ${esc(r.tactics_note || "No frozen playbook, so tactics aren't checked.")}</div>`}
    ${seaDataNote(r.data, true)}
  </div>`;
  return head + (r.tactics_available ? debTacticsCard(r) : "") + `
    <div class="card">
      <h3>Coach's critique <span class="muted" style="font-weight:400">— ${esc(c.model || "built-in")}</span></h3>
      <p style="margin:4px 0">${esc(c.assessment || "")}</p>
      ${c.key_lesson ? `<p style="margin:4px 0"><b>Lesson:</b> ${esc(c.key_lesson)}</p>` : ""}
      ${c.brain_edit ? `<p style="margin:4px 0"><b>Change for the boat's advisor:</b> ${esc(c.brain_edit)}</p>` : ""}
      ${c.boat_model_note ? `<p style="margin:4px 0"><b>Boat model:</b> ${esc(c.boat_model_note)}</p>` : ""}
    </div>
    ${debTrackScore(r.actual_track || {})}
    ${r.no_race ? "" : `<div class="card">
      <h3>Save to Learnings <span class="muted" style="font-weight:400">— check it, then add it</span></h3>
      <textarea id="debLearn" rows="3" style="width:100%;box-sizing:border-box">${esc(c.proposed_learnings || "")}</textarea>
      <div style="margin-top:8px"><button onclick="debApply()">Add to Learnings</button> <span id="debApplyMsg" class="muted" style="font-size:12px"></span></div>
    </div>`}`;
}

// The tactics half — only when a frozen playbook gave the oracle something to judge against.
function debTacticsCard(r) {
  const reg = r.regret, o = r.oracle, pb = r.playbook;
  const pill = reg.side_matched ? '<span class="pill ok">side matched</span>' : '<span class="pill warn">side missed</span>';
  const regMin = reg.minutes != null ? (reg.minutes >= 0 ? reg.minutes + " min slower than the best route" : Math.abs(reg.minutes) + " min faster (plan beat the best route)") : "—";
  const lostRow = `<div class="dep-row"><b style="min-width:130px;display:inline-block">Time lost</b> ${esc(regMin)}${reg.basis && reg.basis.note ? ` <span class="muted">· ${esc(reg.basis.note)}</span>` : ""}</div>`;
  const vrows = (pb.variants || []).map((v) => `<tr class="${v.side === reg.side_paid ? "winrow" : ""}">
      <td>${esc(v.side || "?")}${v.side === pb.recommended ? " ★" : ""}</td>
      <td>${v.total_hours != null ? v.total_hours.toFixed(1) + " h" : ""}</td>
      <td>${v.share != null ? Math.round(v.share * 100) + "%" : ""}</td>
      <td>${v.side === reg.side_paid ? "✓ paid" : ""}</td></tr>`).join("");
  return `<div class="card">
      <h3>Tactics ${pill}</h3>
      <div class="dep-grid">
        <div class="dep-row"><b style="min-width:130px;display:inline-block">Side that paid</b> <b>${esc(reg.side_paid)}</b> · recommended <b>${esc(reg.recommended_side || "—")}</b> ${reg.side_matched ? "(matched)" : "(missed)"}</div>
        <div class="dep-row"><b style="min-width:130px;display:inline-block">Best route</b> ${o.total_hours != null ? o.total_hours.toFixed(1) + " h" : "—"} · plan predicted ${pb.predicted_hours != null ? pb.predicted_hours.toFixed(1) + " h" : "—"}</div>
        ${typeof debBasisRows === "function" ? debBasisRows(r, lostRow) : lostRow}
      </div>
      <table class="fleet-tbl" style="margin-top:8px"><thead><tr><th>Option</th><th>Predicted</th><th>Forecasts</th><th>Outcome</th></tr></thead><tbody>${vrows}</tbody></table>
      <div class="muted" style="font-size:11px;margin-top:6px">★ = recommended · highlighted = the side that paid. ${esc(r.caveat || "")}</div>
    </div>`;
}

/* ---------- Learnings (boat-level library + per-regatta notes) ---------- */
async function renderLearnings() {
  const view = document.getElementById("view");
  view.innerHTML = '<div class="loading">Loading learnings…</div>';
  try {
    await reloadBoats();
    bmLoaded(await (await apiGet("/api/crossovers")).json());
    Opt.polarGrid = await (await apiGet("/api/polars")).json();
    if (!Lab.races) Lab.races = (await (await apiGet("/api/races")).json()).races || [];
  } catch (e) { view.innerHTML = '<div class="placeholder">Failed to load learnings.</div>'; return; }
  if (!Lab.sel) pickRace(Lab.races, null);
  let fetched = false;
  if (Lab.sel && (!Lab.editDef || Lab.editDef.race_id !== Lab.sel)) {
    try { Lab.editDef = await (await apiGet("/api/races/" + encodeURIComponent(Lab.sel))).json(); fetched = true; } catch (e) {}
  }
  await learnReload();
  if (stale("learnings")) return;
  // a boat-model save repaints via renderLearnings() — only a fresh load is a clean baseline
  if (fetched || !raceDirty()) markClean();
  paintLearnings();
}

async function learnPickRace(id) {
  if (!(await confirmLeave())) return paintLearnings();   // Stay → repaint puts the picker back
  rememberRace(id); Lab.editDef = null; renderLearnings();
}
async function learnSaveNotes() {
  if (!Lab.editDef) return false;
  const ta = document.getElementById("learnNotes");
  if (ta) Lab.editDef.learnings_notes = ta.value;
  const msg = document.getElementById("learnMsg"); if (msg) msg.textContent = "Saving…";
  const sent = JSON.stringify(Lab.editDef), ed = Lab.editDef;
  try {
    const r = await postDef("/api/races", { definition: JSON.parse(sent) });
    if (r.saved) markSaved(sent, ed);
    if (msg) msg.textContent = r.saved ? "Saved." : "Save failed.";
    return !!r.saved;
  } catch (e) { if (msg) msg.textContent = "Save failed: " + e.message; return false; }
}

function paintLearnings() {
  const ab = (Opt.boats || []).find((b) => b.boat_id === Opt.activeBoat) || {};
  const m = Opt.boatModel;
  const card = (m && m.crossovers) ? boatModelCard(m) : `<div class="card"><div class="placeholder">Boat model unavailable.</div></div>`;
  const d = Lab.editDef || {};
  document.getElementById("view").innerHTML = `<div class="opt">
    <div class="card">
      <h3>Learnings <span class="muted" style="font-weight:400">— what we know about the boat and venue</span></h3>
      <div class="muted" style="font-size:12px">Boat: <b>${esc(ab.name || Opt.activeBoat || "—")}</b>${ab.draft_m != null ? " · draft " + depthTxt(ab.draft_m) : ""} · change it in <a href="#gameplan">Gameplan</a>. The route uses the speeds and sails below.</div>
    </div>
    ${card}
    <div class="card">
      <h3>Notes for this race</h3>
      <div class="opt-controls">
        <label>Race <select onchange="learnPickRace(this.value)">
          ${(Lab.races || []).map((x) => `<option value="${attr(x.race_id)}" ${x.race_id === Lab.sel ? "selected" : ""}>${esc(x.name || x.race_id)}</option>`).join("")}
        </select></label>
      </div>
      <div class="muted" style="font-size:12px;margin:8px 0 4px">Venue tips, calibration reminders, anything for this race.</div>
      <textarea id="learnNotes" rows="6" oninput="if (Lab.editDef) Lab.editDef.learnings_notes = this.value" style="width:100%;box-sizing:border-box" placeholder="e.g. Cove Island current sets NE on the ebb; J2 crossover felt early last year — try 15 kts; main calibration +2° at the masthead…">${esc(d.learnings_notes || "")}</textarea>
      <div style="margin-top:8px"><button onclick="learnSaveNotes()">Save notes</button> <span id="learnMsg" class="muted" style="font-size:12px"></span></div>
    </div>
    ${learnRefineCard(ab)}
    ${learnWaveCard(ab)}
    ${learnTrendCard() + learnConfigCard()}
    ${learnArchiveCard()}
  </div>`;
}

// Lab-4: human-reviewed boat-model refinement. propose() suggests; nothing lands until the human
// approves — the polars/helm only change on an explicit Approve click.
function learnRefineCard(ab) {
  const L = Lab.learning || {};
  const pending = (L.proposals || []).find((p) => p.status === "proposed" && (p.kind || "boat_model") === "boat_model");
  const adjN = (ab.polar_adjustments || []).length;
  const applied = (ab.helm_factor != null && Math.abs(ab.helm_factor - 1) > 1e-6) || adjN
    ? `<div class="muted" style="font-size:12px">In use: helm <b>${ab.helm_factor != null ? ab.helm_factor : 1}</b>${ab.helm_factor > 1 ? " (faster than the rating)" : ""}${adjN ? ` · <b>${adjN}</b> polar tweaks` : " · no polar tweaks"}.</div>` : "";
  let body;
  if (L.busy) body = '<div class="loading">Working…</div>';
  else if (pending) body = learnProposalReview(pending);
  else body = `<div class="muted" style="font-size:12px">Suggest changes to <b>${esc(ab.name || "this boat")}</b>'s boat model from past debriefs. <b>Nothing changes until you approve.</b></div>
    <div style="margin-top:8px"><button onclick="learnPropose()">Suggest changes</button> ${L.msg ? `<span class="muted" style="font-size:12px">${esc(L.msg)}</span>` : ""}</div>`;
  return `<div class="card">
    <h3>Refine the boat model <span class="muted" style="font-weight:400">— you approve every change</span></h3>
    ${applied}
    ${body}
    <div class="muted" style="font-size:11px;margin-top:8px">The ORC polar stays the base. Approved changes sit on top.
      ${qhelp("Helm sets the overall speed level. Polar tweaks show where the boat is fast or slow at a given wind speed and angle.")}</div>
  </div>`;
}

function learnProposalReview(p) {
  const s = p.summary || {};
  const pos = s.by_point_of_sail || {};
  const rows = (p.adjustments || []).map((a, i) => `<tr>
    <td><label class="req-chk"><input type="checkbox" data-adj="${i}" checked></label></td>
    <td>${a.tws} kts</td><td>${a.twa}°</td><td>${esc(a.point_of_sail)}</td>
    <td><b class="conf ${a.mult < 1 ? "bad" : "ok"}">×${a.mult}</b></td>
    <td class="muted">${esc(a.basis || "")}</td></tr>`).join("");
  return `<div class="dep-grid" style="margin-bottom:8px">
      <div class="dep-row"><b style="min-width:150px;display:inline-block">Overall</b> ${s.overall_pct}% of polar over ${s.n_samples} samples · ${s.recordings ? s.recordings.length + " recording(s) of " : ""}${(s.races || []).length} race(s)${s.excluded_forecast_bins ? ` · <span class="muted">${s.excluded_forecast_bins} from forecasts left out</span>` : ""}${s.excluded_inferred_bins ? ` · <span class="muted">${s.excluded_inferred_bins} from GPS speed left out</span>` : ""}${s.excluded_mixed_bins ? ` · <span class="muted">${s.excluded_mixed_bins} partly measured left out</span>` : ""}${s.thin_cells_skipped ? ` · <span class="muted">${s.thin_cells_skipped} cell(s) under ${s.min_cell_samples} samples skipped</span>` : ""}</div>
      <div class="dep-row"><b style="min-width:150px;display:inline-block">Helm</b> ${p.helm_current} → <b>${p.helm_proposed}</b>${p.helm_proposed > 1 ? ' <span class="muted">(faster than the rating)</span>' : ""} <input id="learnHelmEdit" type="number" step="0.01" min="0.5" max="1.2" value="${p.helm_proposed}" style="width:70px;margin-left:8px"> <span class="muted">(you can edit)</span></div>
      ${Object.keys(pos).length ? `<div class="dep-row"><b style="min-width:150px;display:inline-block">By point of sail</b> ${Object.entries(pos).map(([k, v]) => `${k} ${v}%`).join(" · ")}</div>` : ""}
    </div>
    ${rows ? `<div class="muted" style="font-size:12px;margin-bottom:4px">Suggested polar tweaks. Untick any you don't want:</div>
    <table class="fleet-tbl" id="learnAdjTbl"><thead><tr><th></th><th>TWS</th><th>TWA</th><th>Point of sail</th><th>Change</th><th>Why</th></tr></thead><tbody>${rows}</tbody></table>`
      : '<div class="muted" style="font-size:12px">No polar tweaks. The boat matches the polar shape. Helm only.</div>'}
    <div style="margin-top:10px">
      <button onclick="learnApply(${p.id})">✓ Approve &amp; apply</button>
      <button class="mini" onclick="learnReject(${p.id})">Reject</button>
      <span id="learnApplyMsg" class="muted" style="font-size:12px"></span>
    </div>`;
}

// Lab-4 condition attribution: calibrate the sea-state degradation coefficients (ROUTE_WAVE_K_* per
// point of sail) from the boat's realized-polar archive. Same human-approved discipline as helm/polars.
function learnWaveCard(ab) {
  const L = Lab.learning || {};
  const pending = (L.proposals || []).find((p) => p.status === "proposed" && p.kind === "wave_coeffs");
  const wc = ab.wave_coeffs || {};
  const appliedTxt = Object.keys(wc).length
    ? `<div class="muted" style="font-size:12px">In use, speed loss per metre of wave: upwind <b>${wc.k_up}</b> · reach <b>${wc.k_reach}</b> · run <b>${wc.k_down}</b> (counts above ${wc.hs_deadband} m, floor ${wc.floor}).</div>`
    : `<div class="muted" style="font-size:12px">Using default wave settings. Fit them to this boat below.</div>`;
  let body;
  if (L.waveBusy) body = '<div class="loading">Fitting…</div>';
  else if (pending) body = learnWaveReview(pending);
  else body = `<div class="muted" style="font-size:12px">Works out how much waves slow the boat, from past debriefs. Needs races in different wave heights. <b>Nothing changes until you approve.</b></div>
    <div style="margin-top:8px"><button onclick="learnCalibrateWaves()">Fit from past races</button> ${L.waveMsg ? `<span class="muted" style="font-size:12px">${esc(L.waveMsg)}</span>` : ""}</div>`;
  return `<div class="card">
    <h3>Wave model <span class="muted" style="font-weight:400">— you approve every change</span></h3>
    ${appliedTxt}
    ${body}
    <div class="muted" style="font-size:11px;margin-top:8px">Keeps wave losses out of the helm number.
      ${qhelp("Waves are counted here, so helm stays a flat-water number. Each point of sail is fit on its own and kept within safe limits. One with no range of wave heights keeps its default.")}</div>
  </div>`;
}

function learnWaveReview(p) {
  const s = p.summary || {};
  const pos = s.by_point_of_sail || {};
  const prop = p.wave || {};
  const label = { upwind: "Upwind", reaching: "Reaching", downwind: "Running" };
  const rows = Object.entries(pos).map(([k, d]) => `<tr>
    <td>${esc(label[k] || k)}</td>
    <td>${d.k_current}</td>
    <td><b class="conf ${d.confidence > 0 ? "ok" : ""}">${d.k_proposed}</b>${d.confidence > 0 ? "" : ' <span class="muted">(kept)</span>'}</td>
    <td>${d.n_cells} / ${d.hs_spread} m</td>
    <td>${d.confidence != null ? Math.round(d.confidence * 100) + "%" : "—"}${d.r2 != null ? ` · r²${d.r2}` : ""}</td>
    <td class="muted" style="font-size:11px">${esc(d.note || (d.helm_level != null ? "helm level " + d.helm_level : ""))}</td></tr>`).join("");
  const db = s.deadband || {};
  const dbRow = db.proposed != null
    ? `<div class="dep-row" style="margin:2px 0"><b style="min-width:150px;display:inline-block">Waves count above</b> ${db.current} → <b>${db.proposed}</b> m <span class="muted">(${esc(db.source === "fit" ? "from the data" : "default")}${db.floor != null ? ` · floor ${db.floor}` : ""})</span></div>`
    : "";
  return `<div class="muted" style="font-size:12px;margin:4px 0">From ${p.n_bins} cells in ${(s.races || []).length} race(s). Suggested speed loss per metre of wave:</div>
    ${dbRow}
    <table class="fleet-tbl"><thead><tr><th>Point of sail</th><th>Now</th><th>Proposed</th><th>Cells / wave range</th><th>Confidence</th><th></th></tr></thead><tbody>${rows}</tbody></table>
    <div style="margin-top:10px">
      <button onclick="learnApplyWave(${p.id})">✓ Approve &amp; apply</button>
      <button class="mini" onclick="learnReject(${p.id})">Reject</button>
      <span id="learnWaveMsg" class="muted" style="font-size:12px"></span>
    </div>`;
}

// Lab-4 condition attribution: multi-race trend — see the model improving over a season.
/* Observed polars BY SAIL CONFIGURATION — the innovation record: the crew's sails-bar log
   attributes every fix of a boat-log debrief to its configuration, so combinations the
   crossover chart doesn't rate (C0+J2, kite+staysail…) accumulate their own observed curves. */
function learnConfigCard() {
  const cp = (Lab.learning || {}).configPolars;
  const inner = !cp ? '<div class="muted">Loading…</div>'
    : !(cp.configs || []).length
      ? '<div class="muted" style="font-size:12px">Log sail changes, then run a boat-log debrief.</div>'
      : cp.configs.map((g) => `<details style="margin-bottom:6px"><summary style="cursor:pointer">
          <b>${esc(g.config)}</b> <span class="muted">· ${g.n_cells} cell${g.n_cells === 1 ? "" : "s"} · ${g.samples} samples · ${g.races} race${g.races === 1 ? "" : "s"}</span></summary>
          <table style="margin-top:6px"><thead><tr><th>TWS</th><th>TWA</th><th>best speed</th><th>vs rating</th><th>n</th></tr></thead>
          <tbody>${g.cells.map((c) => `<tr><td>${c.tws}</td><td>${c.twa}°</td><td><b>${c.best_stw}</b> kts</td><td class="muted">${c.target_stw} (${c.pct}%)</td><td class="muted">${c.samples}</td></tr>`).join("")}</tbody></table>
        </details>`).join("");
  return `<div class="card">
    <h3>Speed by sail combination <span class="muted" style="font-weight:400">— from the CURRENT SAILS log</span></h3>
    ${inner}
    ${cp && (cp.configs || []).length ? `<div class="muted" style="font-size:11px;margin-top:6px">${esc(cp.note || "")}</div>` : ""}
  </div>`;
}

function learnTrendCard() {
  const t = (Lab.learning || {}).trend || {};
  const s = t.series || [];
  if (s.length < 1) return "";
  const bar = (v, lo, hi, cls) => {
    if (v == null) return '<span class="muted">—</span>';
    const f = Math.max(0, Math.min(1, (v - lo) / (hi - lo)));
    return `<span class="tbar"><span class="tbar-fill ${cls}" style="width:${Math.round(f * 100)}%"></span></span>`;
  };
  const rows = s.map((d) => `<tr>
    <td>${d.created_at ? isoDate(d.created_at) : ""}</td>
    <td>${esc(d.race_name || d.race_id || "")}</td>
    <td>${d.helm_pct != null ? d.helm_pct + "%" : "—"} ${bar(d.helm_pct, 70, 105, "ok")}</td>
    <td>${d.polar_pct != null ? d.polar_pct + "%" : "—"}</td>
    <td>${d.time_behind_min != null ? d.time_behind_min + " min" : "—"}</td>
    <td>${d.regret_min != null ? d.regret_min + " min" : "—"}</td>
    <td>${d.sea_state_hs_mean != null ? d.sea_state_hs_mean + " m" : "—"}</td></tr>`).join("");
  const ms = (t.milestones || []).map((m) => {
    const a = m.applied || {};
    const what = a.wave_coeffs ? "wave model" : (a.helm_factor != null ? `helm ${a.helm_factor}` + ((a.polar_adjustments || []).length ? ` + ${a.polar_adjustments.length} polar cells` : "") : "refinement");
    const when = m.decided_at ? isoDate(m.decided_at) : "";
    return `<li>${when} — approved <b>${esc(what)}</b></li>`;
  }).join("");
  return `<div class="card">
    <h3>Performance trend <span class="muted" style="font-weight:400">— ${s.length} race(s), oldest → newest</span></h3>
    <table class="fleet-tbl"><thead><tr><th>Date</th><th>Race</th><th>Helm (no waves)</th><th>% of polar</th><th>Behind best route</th><th>Time lost</th><th>Waves</th></tr></thead><tbody>${rows}</tbody></table>
    ${ms ? `<div class="muted" style="font-size:12px;margin-top:8px">Applied refinements:</div><ul class="muted" style="font-size:12px;margin:4px 0">${ms}</ul>` : ""}
    <div class="muted" style="font-size:11px;margin-top:6px">Helm should go up and time lost should go down as changes land.
      ${qhelp("Helm has the wave loss removed. % of polar still includes waves. The gap between them is the conditions.")}</div>
  </div>`;
}

function learnArchiveCard() {
  const dbs = (Lab.learning || {}).debriefs || [];
  if (!dbs.length) return `<div class="card"><h3>Performance archive</h3><div class="muted" style="font-size:12px">No debriefs yet. Run one in the <a href="#debrief">Debrief</a> tab.</div></div>`;
  const rows = dbs.map((d) => `<tr>
    <td>${d.created_at ? isoDate(d.created_at) : ""}</td>
    <td>${esc(d.race_name || d.race_id || "")}${d.window_start ? `<div class="muted" style="font-size:11px">recording ${new Date(d.window_start * 1000).toISOString().slice(0, 16).replace("T", " ")}Z${d.elapsed_hours != null ? " · " + d.elapsed_hours + " h" : ""}</div>` : ""}</td>
    <td>${d.regret_min != null ? d.regret_min + " min" : "—"}</td>
    <td>${d.time_behind_min != null ? d.time_behind_min + " min" : "—"}</td>
    <td>${d.oversail_pct != null ? d.oversail_pct + "%" : "—"}</td>
    <td>${d.polar_pct != null ? d.polar_pct + "%" : "—"}</td>
    <td>${d.helm_pct != null ? d.helm_pct + "%" : "—"}</td>
    <td>${esc(d.side_worked || "—")}${d.side_matched != null ? (d.side_matched ? " ✓" : " ✗") : ""}</td>
    <td>${esc(d.track_source || "—")}</td></tr>`).join("");
  return `<div class="card">
    <h3>Performance archive <span class="muted" style="font-weight:400">— ${dbs.length} debrief(s)</span></h3>
    <table class="fleet-tbl"><thead><tr><th>Date</th><th>Race</th><th>Time lost</th><th>Behind best route</th><th>Extra distance</th><th>% of polar</th><th>Helm %</th><th>Side</th><th>Track</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="muted" style="font-size:11px;margin-top:6px">Every debrief is kept here for the season.</div>
  </div>`;
}

async function learnPropose() {
  Lab.learning = Object.assign({}, Lab.learning, { busy: true, msg: "" }); paintLearnings();
  try {
    const r = await (await apiPost("/api/learning/propose", {})).json();
    if (!r.ok) Lab.learning = Object.assign({}, Lab.learning, { busy: false, msg: r.note || "no proposal" });
    else await learnReload();
  } catch (e) { Lab.learning = Object.assign({}, Lab.learning, { busy: false, msg: "couldn't suggest changes" }); }
  paintLearnings();
}

async function learnApply(pid) {
  const helm = parseFloat(document.getElementById("learnHelmEdit").value);
  const keep = [...document.querySelectorAll("#learnAdjTbl input[data-adj]")];
  const prop = ((Lab.learning || {}).proposals || []).find((p) => p.id === pid) || {};
  const adjustments = (prop.adjustments || []).filter((_, i) => (keep[i] ? keep[i].checked : true));
  document.getElementById("learnApplyMsg").textContent = "Applying…";
  try {
    const r = await (await apiPost(`/api/learning/proposals/${pid}/apply`, { helm_factor: helm, adjustments })).json();
    if (!r.ok) { document.getElementById("learnApplyMsg").textContent = r.note || "apply failed"; return; }
    await reloadBoats(); await learnReload(); paintLearnings();
  } catch (e) { document.getElementById("learnApplyMsg").textContent = "apply failed"; }
}

async function learnReject(pid) {
  await apiPost(`/api/learning/proposals/${pid}/reject`, {});
  await learnReload(); paintLearnings();
}

async function learnCalibrateWaves() {
  Lab.learning = Object.assign({}, Lab.learning, { waveBusy: true, waveMsg: "" }); paintLearnings();
  try {
    const r = await (await apiPost("/api/learning/calibrate-waves", {})).json();
    if (!r.ok) Lab.learning = Object.assign({}, Lab.learning, { waveBusy: false, waveMsg: r.note || "not enough data" });
    else await learnReload();
  } catch (e) { Lab.learning = Object.assign({}, Lab.learning, { waveBusy: false, waveMsg: "fit failed" }); }
  Lab.learning = Object.assign({}, Lab.learning, { waveBusy: false }); paintLearnings();
}

async function learnApplyWave(pid) {
  const msg = document.getElementById("learnWaveMsg"); if (msg) msg.textContent = "Applying…";
  try {
    const r = await (await apiPost(`/api/learning/proposals/${pid}/apply`, {})).json();
    if (!r.ok) { if (msg) msg.textContent = r.note || "apply failed"; return; }
    await reloadBoats(); await learnReload(); paintLearnings();
  } catch (e) { if (msg) msg.textContent = "apply failed"; }
}

async function learnReload() {
  try {
    const [props, dbs, trend, cfg] = await Promise.all([
      (await apiGet("/api/learning/proposals")).json(),
      (await apiGet("/api/learning/debriefs")).json(),
      (await apiGet("/api/learning/trend")).json(),
      (await apiGet("/api/learning/config-polars")).json(),
    ]);
    Lab.learning = { busy: false, msg: "", waveBusy: false, waveMsg: "",
      proposals: props.proposals || [], debriefs: dbs.debriefs || [], trend,
      configPolars: cfg };
  } catch (e) { Lab.learning = Object.assign({ busy: false }, Lab.learning); }
}

// #473: "Forecast ends <time>, N h before the finish." is a banner on top, not a line in a list
function fcEndOf(ws) {
  return (ws || []).find((w) => typeof w === "string" && w.startsWith("Forecast ends ")) || "";
}
function fcEndBanner(ws) {
  const w = fcEndOf(ws);
  return w ? `<div class="pill bad fc-end" style="display:block;margin-bottom:8px;text-align:left;font-weight:600">⚠ ${esc(w)}</div>` : "";
}

function optDegradedBanner(r) {
  const fe = fcEndOf(r.warnings);
  const w = (r.warnings || []).filter((x) => x !== fe);
  if (!w.length && !r.degraded) return "";
  const cls = r.degraded ? "bad" : "warn";
  const landFailed = (r.obstacles || {}).land === "failed";
  const head = landFailed ? "⚠ Land not checked. Don't use this route."
    : r.degraded ? "⚠ Weak forecast. Read this before using the route." : "⚠ Notes";
  // when degraded, surface the common-error checklist inline so the cause is actionable (2.5)
  const checklist = r.degraded ? `<div style="margin-top:6px;font-size:12px;font-weight:400">
    <b>What usually fixes it:</b>
    <ul style="margin:3px 0 0 16px;padding:0">
      <li>The newest forecast may not be out yet. Try again in 30 min, or add GFS.</li>
      <li>Uncheck ECMWF if it's slow.</li>
      <li>HRRR covers 48 h and RRFS 84 h. For a longer race, use GFS.</li>
      <li>If a Fine run ran out of time, set Detail to <b>Auto</b> or <b>Fast</b>.</li>
    </ul></div>` : "";
  return `<div class="pill ${cls}" style="display:block;margin-bottom:8px;text-align:left">
    <b>${head}</b>${w.length ? `<ul style="margin:4px 0 0 16px;padding:0">${w.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}${checklist}</div>`;
}

function optObstacleNote(r) {
  const ob = r.obstacles || {};
  if (ob.land === "failed") return '<div class="pill bad" style="display:block;font-size:12px;margin-top:6px;text-align:left">Shoreline didn\'t load. The route may cross land.</div>';
  if (!ob.active) return '<div class="muted" style="font-size:12px;margin-top:6px">Land avoidance is off. The route may cross land.</div>';
  const L = ob.layers || {};
  const steps = r.obstacle_steps_avoided || 0;
  const boat = r.boat ? esc(r.boat.name) : "boat";
  if (ob.source === "enc") {
    return `<div class="muted" style="font-size:12px;margin-top:6px">⚓ <b>NOAA charts</b>: the route avoids land, shoals and obstructions.
      It keeps out of water under <b>${ob.safety_depth_m ?? "?"} m</b> (${boat} draft plus a margin). Not for navigation. Check the official chart.
      ${qhelp(`${steps} route steps avoided. Chart cells: land ${L.coastline || 0}, shoal ${L.shoal || 0}, rocks ${L.obstruction || 0}, zones ${L.zones || 0}.`)}</div>`;
  }
  return `<div class="muted" style="font-size:12px;margin-top:6px">⛰ Basic coastline: the route avoids land, islands and race zones.
    No depths. Pick <b>NOAA charts</b> above to avoid shoals.
    ${qhelp(`${steps} route steps avoided. Map cells: coastline ${L.coastline || 0}, islands ${L.islands || 0}, zones ${L.zones || 0}. Data: Natural Earth ${esc(ob.data_version || "")}.`)}</div>`;
}


/* ---------- Polar (the observed polar — instruments only) ----------
   The debrief interface Cole asked for 2026-09-09: every past race's measured performance as a
   polar diagram + tables, and the decision hook for what future optimizer runs sail on. Data is
   /api/polar/observed (app/obspolar.py): measured TWS/TWA/STW only, trust-gated, kite-gated —
   never GRIB, never the cert (the cert appears only as a dashed reference curve). */
const Pol = { data: null, tws: null, config: "all", race: "all", split: "config",
  busy: false, proposals: null, sources: null, use: null, msg: "", _maxV: null,
  rescore: null, rsJob: null, rsPoll: null, rsMsg: "" };

// Colour follows the sail, never the filter: each sail wears its SAIL_COLORS colour, the same one
// as the crossover chart and its legend (#240). A two-sail set is drawn in its first sail's colour
// with the second sail's colour dashed over it. Configs sort like the crossover chart (#305): by the
// first sail's family (headsail, Code 0, asym, sym, staysail), then single sails before sets.
const POL_FAMILY_ORDER = ["jib", "genoa", "code0", "asym", "sym", "staysail"];
function polRank(cfg) {
  if (!cfg || cfg === "—") return 99;
  const parts = String(cfg).split("+"), i = POL_FAMILY_ORDER.indexOf(sailFamily(parts[0]));
  return (i < 0 ? POL_FAMILY_ORDER.length : i) * 10 + Math.min(parts.length, 9);
}
const polOrder = (x, y) => polRank(x) - polRank(y) || x.localeCompare(y);
const POL_SS = "#f28cc4";             // the staysail's colour, until SAIL_COLORS carries SS (#259)
const POL_SPARE = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9"];
function polSailHex(t) {
  if (typeof SAIL_COLORS !== "undefined" && SAIL_COLORS[t]) return SAIL_COLORS[t];
  return t === "SS" ? POL_SS : null;
}
// Race instances are ORDERED (they happened in sequence), so they get a sequential ramp rather
// than a categorical palette: oldest lightest, newest darkest. It encodes which race AND when,
// and it can never be mistaken for the sail colors above — the two modes mean different things
// and must not share a vocabulary.
const POL_RACE_RAMP = ["#a5e0ef", "#6cc6e0", "#38a8cc", "#2a86ab", "#1f6485"];

// [first sail colour, second sail colour or null]. Reef tokens (R1…) carry no colour.
function polColors(cfg) {
  if (!cfg) return ["#9a9aa6", null];
  const hex = String(cfg).split("+").map(polSailHex).filter(Boolean);
  if (hex.length) return [hex[0], hex[1] && hex[1] !== hex[0] ? hex[1] : null];
  // a sail with no colour of its own gets a stable spare slot from the sorted config list
  const extras = ((Pol.data || {}).configs || []).filter((c) => !polSailHex(String(c).split("+")[0]));
  return [POL_SPARE[Math.max(0, extras.indexOf(cfg)) % POL_SPARE.length], null];
}
function polColor(cfg) { return polColors(cfg)[0]; }
// The legend/table swatch: one colour, or the two sails split diagonally.
function polSwatch(cfg) {
  const [a, b] = polColors(cfg);
  const bg = b ? `linear-gradient(135deg, ${a} 50%, ${b} 50%)` : a;
  return `<span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${bg};margin-right:4px"></span>`;
}
// The logged configs in the crossover chart's order.
function polConfigNames() {
  return ((Pol.data || {}).configs || []).slice().sort(polOrder);
}

// the race instances that carry measured cells, oldest first (the ramp's order)
function polRaces() {
  return ((Pol.data || {}).races || [])
    .filter((r) => !r.skipped && r.recording != null)
    .slice().sort((x, y) => x.recording - y.recording);
}
function polRaceColor(rec) {
  const i = polRaces().findIndex((r) => polSameRec(r.recording, rec));
  return i < 0 ? "#9a9aa6" : POL_RACE_RAMP[i % POL_RACE_RAMP.length];
}
function polRaceName(rec) {
  const r = polRaces().find((x) => polSameRec(x.recording, rec));
  return r ? (r.name || "recording") : "recording";
}
function polSameRec(a, b) {
  return a != null && b != null && Math.abs(Number(a) - Number(b)) < 1;
}

async function renderPolar() {
  const view = document.getElementById("view");
  if (!Pol.data) {
    view.innerHTML = '<div class="loading">Loading the observed polar…</div>';
    try {
      Pol.data = await (await apiGet("/api/polar/observed")).json();
      Pol._maxV = null;
      Opt.polarGrid = Opt.polarGrid || (await (await apiGet("/api/polars")).json());
    } catch (e) { view.innerHTML = '<div class="placeholder">Failed to load.</div>'; return; }
  }
  try { Pol.proposals = ((await (await apiGet("/api/learning/proposals")).json()).proposals || []); }
  catch (e) { Pol.proposals = []; }
  try { Pol.sources = ((await (await apiGet("/api/learning/bin-sources")).json()).sources || []); }
  catch (e) { Pol.sources = []; }
  try { Pol.rescore = (await (await apiGet("/api/learning/rescore/latest")).json()).run || null; }
  catch (e) { Pol.rescore = null; }
  if (stale("polar")) return;
  // every race teaches the model until a human says otherwise
  if (!Pol.use) {
    Pol.use = {};
    (Pol.sources || []).forEach((x) => { Pol.use[polUseKey(x.recording)] = true; });
  }
  const buckets = Pol.data.tws_buckets || [];
  if (Pol.tws == null || !buckets.includes(Pol.tws)) {
    // default to the bucket with the most evidence, not the first
    const n = {}; (Pol.data.cells || []).forEach((c) => { n[c.tws] = (n[c.tws] || 0) + c.samples; });
    Pol.tws = buckets.slice().sort((a, b) => (n[b] || 0) - (n[a] || 0))[0] || null;
  }
  paintPolar();
}

async function polRefresh() {
  Pol.busy = true; paintPolar();
  try { Pol.data = await (await apiGet("/api/polar/observed?refresh=1")).json(); Pol._maxV = null; }
  catch (e) { /* keep the cached build */ }
  Pol.busy = false; Pol.tws = null; renderPolar();
}

// The cells behind the table and the config curves, for the current race filter. One race means
// that race's OWN p80 (re-pooled from its samples server-side), not a slice of the pooled build.
function polCells(tws, config) {
  const d = Pol.data || {};
  const src = Pol.race === "all" ? (d.cells || [])
    : (d.race_cells || []).filter((c) => polSameRec(c.recording, Pol.race));
  return src.filter((c) => (tws == null || c.tws === tws)
    && (config === "all" || (c.config || "—") === config));
}

// The cells the evidence gate REFUSED, under the same filters as polCells — so the card can say
// what it is not showing at the TWS and race on screen, not just a grand total. A gate nobody can
// see is a lie about where the numbers came from.
function polThin(tws, config) {
  const d = Pol.data || {};
  const src = Pol.race === "all" ? (d.refused_thin || [])
    : (d.refused_thin_race || []).filter((c) => polSameRec(c.recording, Pol.race));
  return src.filter((c) => (tws == null || c.tws === tws)
    && (config === "all" || (c.config || "—") === config));
}

// ONE radial scale for the whole tab. Cole, 2026-09-16: the chart must not rescale between the
// TWS chips — it did, and the jump he caught between 22 and 24 kn was the CERT reference, not the
// record: the cert's fastest cell steps 11.12 -> 14.26 kn across those buckets while the boat's
// own best moved 8.73 -> 9.23. A curve that looked longer was only drawn bigger. The scale is
// taken over everything this tab can ever draw — every TWS bucket, every race, every config, and
// every cert bucket that can appear as the reference — so it is immune to the race and sail
// filters too, and two screenshots are legitimately comparable.
function polMaxV() {
  if (Pol._maxV) return Pol._maxV;
  const d = Pol.data || {};
  let m = 4;
  for (const set of [d.cells, d.race_cells, d.race_curves, d.curve])
    (set || []).forEach((c) => { if (c.stw > m) m = c.stw; });
  const g = Opt.polarGrid;
  if (!g || !g.grid) return Math.max(6, Math.ceil((m + 0.4) / 2) * 2);   // don't memoise a
  Object.values(g.grid).forEach((row) =>                                 // scale missing the cert
    Object.values(row).forEach((v) => { if (v != null && v > m) m = v; }));
  // round up to a whole ring, so the outermost 2 kn ring is the chart's edge
  Pol._maxV = Math.max(6, Math.ceil((m + 0.4) / 2) * 2);
  return Pol._maxV;
}

// What the chart draws: one series per sail configuration, or one per race instance.
function polSeries() {
  const d = Pol.data || {};
  if (Pol.split === "race") {
    const src = (d.race_curves || []).filter((c) => c.tws === Pol.tws
      && (Pol.race === "all" || polSameRec(c.recording, Pol.race)));
    const by = {};
    src.forEach((c) => (by[c.recording] = by[c.recording] || []).push(c));
    return Object.keys(by)
      .sort((x, y) => Number(x) - Number(y))
      .map((rec) => ({ key: rec, label: polRaceName(Number(rec)), color: polRaceColor(Number(rec)),
                       pts: by[rec].slice().sort((m, n) => m.twa - n.twa) }));
  }
  const cells = polCells(Pol.tws, Pol.config);
  const by = {};
  cells.forEach((c) => { const k = c.config || "—"; (by[k] = by[k] || []).push(c); });
  return Object.keys(by)
    .sort(polOrder)
    .map((name) => {
      const [color, color2] = polColors(name === "—" ? null : name);
      const pts = by[name].slice().sort((m, n) => m.twa - n.twa);
      return { key: name, label: name === "—" ? "unknown sails" : name, color, color2, pts };
    });
}

function polCertCurve(tws) {
  // nearest ORC-rated TWS bucket, reference only — dashed, muted, labelled
  const g = Opt.polarGrid; if (!g || !g.grid) return null;
  const buckets = (g.tws_buckets || []).map(Number);
  if (!buckets.length) return null;
  const b = buckets.reduce((x, y) => Math.abs(y - tws) < Math.abs(x - tws) ? y : x);
  const pts = (g.twa_buckets || []).map((a) => ({ twa: Number(a), stw: g.grid[String(b)][String(a)] }))
    .filter((p) => p.stw != null).sort((x, y) => x.twa - y.twa);
  return pts.length ? { tws: b, pts } : null;
}

function polSvg() {
  const series = polSeries();
  const cert = polCertCurve(Pol.tws);
  const maxV = polMaxV();     // fixed across every TWS chip and every filter — see polMaxV()
  const CX = 70, CY = 320, R = 268;   // the plot is a half circle right of CX; the viewBox crops to it
  const rr = (v) => R * v / maxV;
  const XY = (twa, v) => [CX + rr(v) * Math.sin(twa * Math.PI / 180), CY - rr(v) * Math.cos(twa * Math.PI / 180)];
  let out = [];
  Pol._pts = [];
  // rings every 2 kn + spokes every 30° — recessive grid
  for (let v = 2; v <= maxV + 1e-9; v += 2) {
    const [x0, y0] = XY(0, v), [x1, y1] = XY(180, v);
    out.push(`<path d="M ${x0} ${y0} A ${rr(v)} ${rr(v)} 0 0 1 ${x1} ${y1}" fill="none" stroke="var(--line)" stroke-width="1"/>`);
    // ring speeds sit left of the 0° spoke, clear of every angle label (G88)
    out.push(`<text x="${CX - 4}" y="${CY - rr(v) + 4}" fill="var(--muted)" font-size="10" text-anchor="end">${v}</text>`);
  }
  for (let a = 0; a <= 180; a += 30) {
    const [x, y] = XY(a, maxV);
    out.push(`<line x1="${CX}" y1="${CY}" x2="${x}" y2="${y}" stroke="var(--line)" stroke-width="1"/>`);
    const [lx, ly] = XY(a, maxV + 0.35);
    out.push(`<text x="${lx}" y="${ly + 3}" fill="var(--muted)" font-size="11" text-anchor="middle">${a}°</text>`);
  }
  out.push(`<text x="${CX + R * 0.62}" y="${CY - R - 14}" fill="var(--muted)" font-size="11" text-anchor="middle">wind angle · rings = boat speed kn</text>`);
  if (typeof polScSvg === "function") out.push(polScSvg(XY, maxV));   // log points, behind (#376)
  if (cert) {
    const d = cert.pts.map((p, i) => (i ? "L" : "M") + XY(p.twa, p.stw).map((n) => n.toFixed(1)).join(" ")).join(" ");
    out.push(`<path d="${d}" fill="none" stroke="var(--muted)" stroke-width="2" stroke-dasharray="6 5" opacity="0.75"/>`);
    // named in the legend below the chart, not at the curve end — the deep sector is where the
    // observed labels live, and the reference must never crowd the record
  }
  for (const sr of series) {
    if (sr.pts.length > 1) {
      const d = sr.pts.map((p, i) => (i ? "L" : "M") + XY(p.twa, p.stw).map((n) => n.toFixed(1)).join(" ")).join(" ");
      out.push(`<path d="${d}" fill="none" stroke="${sr.color}" stroke-width="2"/>`);
      if (sr.color2) out.push(`<path d="${d}" fill="none" stroke="${sr.color2}" stroke-width="2" stroke-dasharray="7 7"/>`);
    }
    for (const p of sr.pts) {
      const [x, y] = XY(p.twa, p.stw);
      const i = Pol._pts.push({ ...p, label: sr.label, mode: Pol.split, x, y }) - 1;
      out.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4" fill="${sr.color}" stroke="${sr.color2 || "var(--panel)"}" stroke-width="2"/>`);
      // a finger-sized hit area; tap toggles the details, a mouse can also hover (G39)
      out.push(`<circle class="pol-hit" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="22" fill="transparent" style="cursor:pointer"
        onclick="polTipTap(event,${i})" onpointerenter="polTipHover(event,${i})" onpointerleave="polTipLeave(event)"/>`);
    }
    // no label on the curve: they piled on each other and on the ring numbers; the legend names
    // every line (G40)
  }
  return `<svg viewBox="30 16 350 600" style="width:100%;max-width:440px;max-height:80vh;display:block" role="img"
    aria-label="Observed polar, TWS ${Pol.tws} kn, by ${Pol.split === "race" ? "race instance" : "sail configuration"}">${out.join("")}</svg>`;
}

function polTip(ev, i) {
  const c = (Pol._pts || [])[i];
  if (!c) return;
  let tip = document.getElementById("polTipEl");
  if (!tip) { tip = document.createElement("div"); tip.id = "polTipEl"; document.body.appendChild(tip); }
  tip.setAttribute("style", "position:fixed;z-index:99;background:var(--panel2);border:1px solid var(--line);" +
    "border-radius:8px;padding:8px 10px;font-size:12px;pointer-events:none;max-width:260px;" +
    `left:${Math.min(ev.clientX + 14, innerWidth - 280)}px;top:${ev.clientY + 12}px`);
  const src = c.mode === "race" ? "all sails this race flew at this angle"
    : (c.races ? `${c.races.length} race(s): ${esc(c.races.join(", "))}`
               : esc(polRaceName(c.recording)));
  tip.innerHTML = `<b>${esc(c.label)}</b> · TWS ${c.tws} · TWA ${c.twa}°<br>` +
    `Speed <b>${kn2(c.stw)}</b> kn (best held) · typical ${kn2(c.median_stw)} kn<br>` +
    `${c.seconds != null ? c.seconds : c.samples} s of data (${c.samples} fixes) · ${src}`;
}
let polTipPinned = null;           // the point whose details were opened by a tap/click
// Hit circles overlap where points sit close, so the tap goes to the NEAREST point, not to
// whichever circle was drawn last.
function polNearest(ev, i) {
  const svg = ev.target && ev.target.ownerSVGElement, m = svg && svg.getScreenCTM && svg.getScreenCTM();
  if (!m || typeof DOMPoint === "undefined") return i;
  const q = new DOMPoint(ev.clientX, ev.clientY).matrixTransform(m.inverse());
  let best = i, bd = Infinity;
  (Pol._pts || []).forEach((p, j) => { const d = (p.x - q.x) ** 2 + (p.y - q.y) ** 2; if (d < bd) { bd = d; best = j; } });
  return best;
}
function polTipHover(ev, i) { if (ev.pointerType === "mouse" && polTipPinned == null) polTip(ev, polNearest(ev, i)); }
function polTipLeave(ev) { if (ev.pointerType === "mouse" && polTipPinned == null) polTipHide(); }
function polTipTap(ev, i) {
  i = polNearest(ev, i);
  if (polTipPinned === i) { polTipHide(); return; }
  polTip(ev, i); polTipPinned = i;
}
function polTipHide() { polTipPinned = null; const t = document.getElementById("polTipEl"); if (t) t.remove(); }
document.addEventListener("pointerdown", (e) => {
  if (polTipPinned != null && !(e.target.closest && e.target.closest(".pol-hit"))) polTipHide();
});
// Boat speeds always with two decimals, so a column lines up (G91).
function kn2(v) { return v == null || v === "" || isNaN(Number(v)) ? "—" : Number(v).toFixed(2); }

function polUseKey(rec) { return rec == null ? "none" : String(Math.round(Number(rec))); }
function polToggleUse(key, on) { Pol.use[key] = on; paintPolar(); }
function polSetAllUse(on) {
  (Pol.sources || []).forEach((x) => { Pol.use[polUseKey(x.recording)] = on; });
  paintPolar();
}
function polSelectedRecordings() {
  return (Pol.sources || []).filter((x) => Pol.use[polUseKey(x.recording)]).map((x) => x.recording);
}

// Which race instances feed the boat model. The count of what is being LEFT OUT is on screen
// next to the button, because a filter nobody can see is a lie about where the numbers came from.
function polDecisionsCard() {
  const pending = (Pol.proposals || []).find((p) => p.status === "proposed");
  const src = Pol.sources || [];
  const chosen = polSelectedRecordings();
  const rows = src.map((x) => {
    const k = polUseKey(x.recording);
    const on = !!Pol.use[k];
    const dot = x.recording != null
      ? `<span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${polRaceColor(x.recording)};margin-right:5px"></span>` : "";
    return `<tr>
      <td><label style="cursor:pointer"><input type="checkbox" ${on ? "checked" : ""}
        onchange="polToggleUse('${k}', this.checked)"> ${dot}<b>${esc(x.race_name || x.race_id || "recording")}</b></label>
        <div class="muted" style="font-size:11px">${x.recording ? esc(new Date(x.recording * 1000).toISOString().slice(0, 16).replace("T", " ") + "Z") : "uploaded track (no recording)"}${x.hours != null ? " · " + x.hours + " h" : ""}${x.track_source ? " · " + esc(x.track_source) : ""}</div></td>
      <td>${x.measured_bins} measured cell(s)<div class="muted" style="font-size:11px">${x.samples} samples${x.n_bins > x.measured_bins ? ` · ${x.n_bins - x.measured_bins} from forecasts, not used` : ""}</div></td>
      <td>${x.polar_pct != null ? x.polar_pct + "% of polar" : "—"}<div class="muted" style="font-size:11px">${x.debrief_id ? "debrief #" + x.debrief_id : ""}</div></td></tr>`;
  }).join("");
  const undebriefed = polRaces().filter((r) => !src.some((x) => polSameRec(x.recording, r.recording)));
  return `<div class="card">
    <h3>Teach the boat model <span class="muted" style="font-weight:400">— pick which races count</span></h3>
    <div class="muted" style="font-size:12px;margin-bottom:6px">Only measured wind counts. Nothing changes until you approve it.
      ${qhelp("The route uses the ORC polar plus the changes you approved. Suggestions use measured wind only. Data from forecasts is left out and counted.")}</div>
    ${pending ? `<div class="dep-row"><span class="pill warn">suggestion #${pending.id} waiting</span> helm ${pending.helm_current} → <b>${pending.helm_proposed}</b> · ${(pending.adjustments || []).length} polar tweak(s) · from ${((pending.summary || {}).recordings || []).length || "?"} recording(s)${(pending.summary || {}).excluded_by_choice ? `, ${(pending.summary || {}).excluded_by_choice} left out by you` : ""} · <a href="#learnings">review it</a></div>` : ""}
    ${src.length ? `<div class="muted" style="font-size:12px;margin:8px 0 4px">Which races teach the boat model:</div>
      <table class="fleet-tbl"><thead><tr><th>Race</th><th>Gives</th><th>Debrief</th></tr></thead><tbody>${rows}</tbody></table>
      <div style="margin-top:4px"><button class="mini" onclick="polSetAllUse(true)">All</button> <button class="mini" onclick="polSetAllUse(false)">None</button></div>`
      : '<div class="placeholder">Nothing yet. Debrief a recording in the <a href="#debrief">Debrief</a> tab first.</div>'}
    ${undebriefed.length ? `<div class="muted" style="font-size:12px;margin-top:6px">Not debriefed yet: ${undebriefed.map((r) => esc(r.name)).join(", ")}. <a href="#debrief">Debrief them</a> to use them.</div>` : ""}
    <div style="margin-top:8px">
      <button class="mini" onclick="polPropose()" ${src.length && chosen.length ? "" : "disabled"}>Suggest changes from ${chosen.length} of ${src.length} race(s)</button>
      <span class="muted" id="polMsg" style="font-size:12px">${esc(Pol.msg || "")}</span>
    </div>
  </div>`;
}

// A trust sweep that found DANGER windows is an instrument fault (Jul 18: compass 98° off GPS
// course for 43 min) — not a footnote. `danger_s` is the structured signal; artifacts built
// before it existed only carry the human line, whose channel entries read "<ch> DANGER for …".
function trustDanger(dangerS, line) {
  if (dangerS != null) return dangerS > 0;
  return /\bDANGER\b/.test(line || "");
}

function trustBanner(title, line, tail) {
  const parts = String(line || "").split("; ").filter(Boolean);
  return `<div class="banner bad" role="alert"><b>⚠ ${esc(title)}</b>
    ${parts.map((p) => `<div class="banner-line">${esc(p)}</div>`).join("")}
    ${tail ? `<div class="banner-tail">${tail}</div>` : ""}</div>`;
}

function polDangerBanner(races) {
  const bad = races.filter((r) => !r.skipped && trustDanger(r.trust_danger_s, r.trust_line));
  return bad.map((r) => trustBanner(`Instrument fault — ${r.name}`, r.trust_line,
    `${r.refused_by_trust ? r.refused_by_trust + " fixes left out of the polar." : "Those stretches are left out of the polar."} Fix the calibration before the next race. The same sensor feeds the boat's live numbers.`)).join("");
}

function paintPolar() {
  const d = Pol.data || {};
  const cells = polCells(Pol.tws, Pol.config);
  const minS = Math.round((d.grid || {}).min_seconds || 60);
  const thin = polThin(Pol.tws, Pol.config);
  const allTws = d.tws_buckets || [];
  polTipHide();                       // the chart is redrawn; an open tip would point at nothing
  const cfgs = ["all", ...polConfigNames(), "—"];
  const races = polRaces();
  const byRace = Pol.split === "race";
  const chips = allTws.map((t) =>
    `<button class="mini" style="${t === Pol.tws ? "background:var(--accent);color:#fff" : ""}"
       onclick="Pol.tws=${t};paintPolar()">${t} kn</button>`).join(" ");
  const cfgSel = `<select ${byRace ? "disabled" : ""} onchange="Pol.config=this.value;paintPolar()">${cfgs.map((c) =>
    `<option value="${esc(c)}" ${c === Pol.config ? "selected" : ""}>${c === "all" ? "all sails" : c === "—" ? "unknown sails" : esc(c)}</option>`).join("")}</select>`;
  const raceSel = `<select onchange="Pol.race=this.value==='all'?'all':Number(this.value);paintPolar()">
    <option value="all" ${Pol.race === "all" ? "selected" : ""}>all races</option>
    ${races.slice().reverse().map((r) => `<option value="${r.recording}" ${polSameRec(Pol.race, r.recording) ? "selected" : ""}>${esc(r.name)}${r.hours != null ? " · " + r.hours + " h" : ""}</option>`).join("")}
  </select>`;
  const splitRadio = ["config", "race"].map((k) =>
    `<label style="cursor:pointer;margin-right:10px"><input type="radio" name="polsplit" value="${k}" ${Pol.split === k ? "checked" : ""}
      onchange="Pol.split='${k}';paintPolar()"> ${k === "config" ? "sails" : "race"}</label>`).join("");
  const legend = byRace
    ? races.map((r) => `<span style="white-space:nowrap"><span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${polRaceColor(r.recording)};margin-right:4px"></span>${esc(r.name)}</span>`).join(" &nbsp; ")
    : polConfigNames().map((c) => `<span style="white-space:nowrap">${polSwatch(c)}${esc(c)}</span>`).join(" &nbsp; ") + ` &nbsp; <span style="white-space:nowrap"><span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:#9a9aa6;margin-right:4px"></span>unknown sails</span>`;
  const legendTail = ` &nbsp; <span style="white-space:nowrap;color:var(--muted)"><svg width="22" height="8"><line x1="0" y1="4" x2="22" y2="4" stroke="#9a9aa6" stroke-width="2" stroke-dasharray="5 4"/></svg> ORC rating (for reference)</span>`;
  const tbl = cells.length ? `<div class="pg-wrap"><table class="pg">
    <tr><th>TWA</th><th>sails</th><th>best held (kn)</th><th>typical (kn)</th><th>data (s)</th><th>${Pol.race === "all" ? "races" : "race"}</th></tr>
    ${cells.slice().sort((a, b) => a.twa - b.twa || String(a.config).localeCompare(String(b.config))).map((c) =>
      `<tr><td>${c.twa}°</td><td>${polSwatch(c.config)}${esc(c.config || "unknown")}</td>
       <td><b>${kn2(c.stw)}</b></td><td>${kn2(c.median_stw)}</td><td>${c.seconds != null ? c.seconds : c.samples}</td><td>${esc(c.races ? c.races.join(", ") : polRaceName(c.recording))}</td></tr>`).join("")}
  </table></div>` : '<div class="placeholder">No measured cells at this TWS for this race.</div>';
  document.getElementById("view").innerHTML = `<div class="opt">
    ${polDangerBanner(d.races || [])}
    <div class="card">
      <h3>Observed polar <span class="muted" style="font-weight:400">— what the boat really sailed, from the instruments</span>
        ${qhelp("Measured wind and boat speed only. The dashed line is the ORC rating, shown for reference.")}</h3>
      ${(d.races || []).map((r) => r.skipped
        ? `<div class="muted" style="font-size:12px">⊘ ${esc(r.name)} — ${esc(r.skipped)}</div>`
        : `<div class="muted" style="font-size:12px"><b style="color:var(--ink)">${esc(r.name)}</b> · ${r.hours} h · ${r.fixes} fixes (${r.refused_by_trust} failed the instrument check) · ${r.measured_samples} measured${r.refused_below_min_twa ? ", " + r.refused_below_min_twa + " below " + ((d.grid || {}).min_twa_deg || 30) + "° TWA (not sailing)" : ""}${r.cells != null ? " → " + r.cells + " cells" : ""}${r.thin_cells ? " (+" + r.thin_cells + " under " + minS + " s, left out)" : ""} · instruments: ${trustDanger(r.trust_danger_s, r.trust_line) ? '<span class="pill bad">⚠ fault, see above</span>' : esc(r.trust_line || "—")}</div>`).join("")}
      <div style="margin-top:6px"><button class="mini" onclick="polRefresh()" ${Pol.busy ? "disabled" : ""}>${Pol.busy ? "Rebuilding…" : "Rebuild"}</button>
      <span class="muted" style="font-size:11px"> built ${d.generated_at ? new Date(d.generated_at * 1000).toISOString().slice(0, 16) + "Z" : "—"}${d.refresh_error ? " · last refresh failed: " + esc(d.refresh_error) : ""}</span></div>
    </div>
    <div class="card">
      <div class="opt-controls" style="margin-bottom:6px">TWS: ${chips}</div>
      <div class="opt-controls" style="margin-bottom:6px">race: ${raceSel} &nbsp; sails: ${cfgSel} &nbsp;
        <span class="muted">lines by:</span> ${splitRadio}</div>
      ${typeof polScControls === "function" ? `<div class="opt-controls" style="margin-bottom:6px">${polScControls()}</div>` : ""}
      ${byRace ? `<div class="muted" style="font-size:12px;margin-bottom:4px">One line per race, all sails together. The sail filter is off.</div>` : ""}
      ${polSvg()}
      <div class="muted" style="font-size:12px;margin-top:4px">${legend}${legendTail}</div>
      ${typeof polScLegend === "function" ? polScLegend() : ""}
      <div class="muted" style="font-size:11px;margin-top:4px">Rings every 2 kn, up to ${polMaxV()} kn. The scale never changes, so a longer line is a faster boat.</div>
    </div>
    <div class="card"><h3>Cells at ${Pol.tws} kn${Pol.race === "all" ? "" : " · " + esc(polRaceName(Pol.race))} <span class="muted" style="font-weight:400">— best speed held, at least ${minS} s of data each</span></h3>${tbl}
      ${thin.length ? `<div class="muted" style="font-size:11px;margin-top:6px">Not shown: <b>${thin.length}</b> cell(s) with under ${minS} s of data (${thin.slice().sort((x, y) => y.seconds - x.seconds).slice(0, 6).map((c) => `${c.twa}°${c.config ? " " + esc(c.config) : ""} ${c.seconds}s`).join(", ")}${thin.length > 6 ? `, +${thin.length - 6} more` : ""}). Too short to trust.</div>` : ""}</div>
    ${polDecisionsCard()}
    ${polRescoreCard()}
  </div>`;
}

/* ---------- Re-score (#245) ----------
   The saved races scored again with today's evidence code, next to what the boat sails on now.
   A run changes nothing. Approving one makes an ordinary suggestion, applied (or not) in
   Learnings — the boat only changes there (ADR-0003). */
const RS_STATUS = { same: "same", changes: "changes", dropped: "back to polar", new: "new" };
const RS_WHY = { thin: "too little data", deadband: "within 4%", no_data: "no data", few_races: "too few races" };
function rsMult(v) { return v == null ? "—" : "×" + Number(v).toFixed(3); }
function rsPct(v) { return (v > 0 ? "+" : "") + Math.round(v * 1000) / 10 + "%"; }
function rsData(pct, n) { return n == null ? "—" : `${pct != null ? pct + "% · " : ""}${n}`; }

function polRescoreCard() {
  const run = Pol.rescore, job = Pol.rsJob;
  const running = job && job.state === "running";
  const head = `<h3>Re-score <span class="muted" style="font-weight:400">— saved races, today's scoring</span>
    ${qhelp("Scores the saved races again with the fixed scoring and compares with what the boat uses now. Nothing changes until you approve it in Learnings.")}</h3>`;
  const btn = `<button class="mini" onclick="polRescoreStart()" ${running ? "disabled" : ""}>${running ? "Scoring…" : run ? "Score again" : "Re-score"}</button>
    <span class="muted" style="font-size:12px">${esc(running ? ((job.progress || []).slice(-1)[0] || "") : (Pol.rsMsg || ""))}</span>`;
  if (!run) return `<div class="card">${head}<div class="muted" style="font-size:12px;margin-bottom:6px">Nothing changes on the boat.</div>${btn}</div>`;
  const cmp = run.comparison || {};
  const recs = (run.recordings || []).map((r) => {
    const when = r.window_start ? new Date(r.window_start * 1000).toISOString().slice(0, 16).replace("T", " ") + "Z" : "uploaded track";
    return r.status === "scored"
      ? `<div class="muted" style="font-size:12px">${esc(when)} · ${r.hours != null ? r.hours + " h · " : ""}${r.measured_bins} measured cell(s) · ${r.samples} samples · ${r.polar_pct != null ? r.polar_pct + "% of polar" : "—"}${r.old_polar_pct != null ? " (was " + r.old_polar_pct + "%)" : ""} · ${r.track === "stored" ? "saved track" : "from the boat log"}${r.current_corrected ? "" : " · no current"}${r.wave_corrected ? "" : " · no waves"}${r.trust_checked === false ? ' · <span class="pill bad">instrument check didn\'t run</span>' : ""}</div>`
      : `<div class="muted" style="font-size:12px">⊘ ${esc(when)} · left out: ${esc(r.note || "")}</div>`;
  }).join("");
  let body;
  if (!cmp.available) {
    body = `<div class="placeholder">${esc(cmp.note || "Nothing to compare.")}</div>`;
  } else {
    const c = cmp.counts || {}, h = cmp.helm || {};
    const rows = (cmp.rows || []).map((r) => {
      const moved = r.status !== "same";
      return `<tr${moved ? "" : ' class="muted"'}><td>${r.tws} kn · ${r.twa}°</td>
        <td>${rsMult(r.now)}</td><td>${moved ? "<b>" + rsMult(r.new) + "</b>" : rsMult(r.new)}</td>
        <td>${r.status === "same" ? "—" : rsPct(r.change)}</td>
        <td>${esc(RS_STATUS[r.status] || r.status)}${r.why ? " · " + esc(RS_WHY[r.why] || r.why) : ""}${r.left_out_before ? " · you left it out before" : ""}</td>
        <td>${rsData(r.now_pct, r.now_samples)} → ${rsData(r.new_pct, r.new_samples)}</td></tr>`;
    }).join("");
    const w = cmp.wave || {};
    const wave = w.available
      ? `<div class="muted" style="font-size:12px;margin-top:6px">Waves: ${Object.entries(w.keys || {}).filter(([, v]) => v.now !== v.new).map(([k, v]) => `${esc(k)} ${v.now} → <b>${v.new}</b>`).join(" · ") || "no change"}. Not part of this suggestion. Fit waves in Learnings.</div>`
      : `<div class="muted" style="font-size:12px;margin-top:6px">Waves: no change. ${esc(w.note || "")}</div>`;
    body = `<div class="dep-row">Helm <b>${h.now}</b> → <b>${h.new}</b>${h.change ? " (" + (h.change > 0 ? "+" : "") + h.change + ")" : ""}
        · ${c.changes || 0} of ${cmp.applied_cells || 0} cells change · ${c.dropped || 0} back to polar · ${c.new || 0} new · ${c.same || 0} same</div>
      <div class="muted" style="font-size:12px">Overall ${cmp.overall_pct.now != null ? cmp.overall_pct.now + "%" : "—"} → ${cmp.overall_pct.new}% of polar · samples ${cmp.samples.now != null ? cmp.samples.now : "—"} → ${cmp.samples.new}</div>
      <div class="pg-wrap" style="margin-top:6px"><table class="pg">
        <tr><th>cell</th><th>now</th><th>new</th><th>change</th><th></th><th>data (% · samples)</th></tr>${rows}</table></div>${wave}`;
  }
  const decided = run.status === "proposed"
    ? `<span class="pill ok">suggestion #${run.proposal_id} made</span> <a href="#learnings">review it in Learnings</a>`
    : run.status === "rejected" ? `<span class="pill">rejected</span>`
    : run.status === "stale" ? `<span class="pill warn">out of date</span> <span class="muted">A session's boat changed. Re-score again.</span>` : "";
  const act = run.status === "ready" && cmp.available
    ? `<button class="mini" onclick="polRescoreDecide(${run.id},'propose')">Approve as suggestion</button>
       <button class="mini" style="margin-left:8px" onclick="polRescoreDecide(${run.id},'reject')">Reject</button>
       <div class="muted" style="font-size:11px;margin-top:4px">Approve makes a suggestion. The boat changes only when you apply it in Learnings.</div>`
    : decided;
  return `<div class="card">${head}
    <div class="muted" style="font-size:12px;margin-bottom:6px">Run #${run.id} · ${isoDate(run.created_at)} · scoring ${esc(run.evidence_version || "")}. Nothing changes on the boat.</div>
    ${recs}<div style="margin-top:6px">${body}</div>
    <div style="margin-top:8px">${act}</div>
    <div style="margin-top:8px">${btn}</div></div>`;
}

async function polRescoreStart() {
  Pol.rsMsg = "";
  try {
    const r = await (await apiPost("/api/learning/rescore", {})).json();
    if (!r.ok) { Pol.rsMsg = r.note || r.detail || "couldn't start"; return paintPolar(); }
    Pol.rsJob = { state: "running", progress: [], job_id: r.job_id };
    if (Pol.rsPoll) clearInterval(Pol.rsPoll);
    Pol.rsPoll = setInterval(polRescorePoll, 3000);
  } catch (e) { Pol.rsMsg = "couldn't start: " + (e.message || e); }
  paintPolar();
}

async function polRescorePoll() {
  const id = (Pol.rsJob || {}).job_id || "";
  try { Pol.rsJob = await (await apiGet("/api/learning/rescore/status?job_id=" + encodeURIComponent(id))).json(); }
  catch (e) { return; }
  if (Pol.rsJob.state !== "running") {
    if (Pol.rsPoll) { clearInterval(Pol.rsPoll); Pol.rsPoll = null; }
    if (Pol.rsJob.state === "done") Pol.rescore = Pol.rsJob.result || Pol.rescore;
    else Pol.rsMsg = Pol.rsJob.error || "re-score failed";
  }
  if (location.hash.replace("#", "") === "polar") paintPolar();
}

async function polRescoreDecide(id, what) {
  if (what === "reject") {
    const go = await askModal("Reject this re-score?", "The boat keeps what it uses now.",
      [{ c: "no", label: "Cancel", cls: "ghost" }, { c: "yes", label: "Reject", cls: "primary" }], "no", "no");
    if (go !== "yes") return;
  }
  try {
    const r = await (await apiPost(`/api/learning/rescore/${id}/${what}`, {})).json();
    Pol.rsMsg = r.ok ? (what === "propose" ? `Suggestion #${r.proposal_id} made. Apply it in Learnings.` : "Rejected.")
                     : (r.note || "couldn't save");
  } catch (e) { Pol.rsMsg = "couldn't save: " + (e.message || e); }
  renderPolar();
}

async function polPropose() {
  Pol.msg = "Proposing…"; paintPolar();
  try {
    const r = await (await apiPost("/api/learning/propose", { recordings: polSelectedRecordings() })).json();
    Pol.msg = r.ok ? `Suggestion #${r.id} made from ${(r.summary || {}).n_samples || "?"} samples. Review it in Learnings.`
                   : (r.note || "couldn't suggest changes");
  } catch (e) { Pol.msg = "couldn't suggest changes: " + (e.message || e); }
  renderPolar();
}

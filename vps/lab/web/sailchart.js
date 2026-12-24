/* Sail chart (#501 part 1): one see-through shape per sail on a TWA x TWS grid, drawn and locked
   here. The boat's working chart is on its profile; a race locks one saved version (a frozen copy),
   the playbook freezes it and the Deploy push carries it aboard. Server: app/sailchart.py; shapes
   and their rules: shared/sail_chart.py.

   Finger, pen or mouse (pointer events): tap a sail to select it, drag its points, double-tap an
   edge or use Add point to add one, tap a point then Remove point (or Delete). Ctrl/Cmd+Z undoes. The pure helpers (sc*) are tested in
   tools/lab-web/sail_chart.test.mjs. */

const SCD = { W: 760, H: 520, A0: 30, A1: 180, T0: 0, T1: 40 };
const scX = (a) => ((a - SCD.A0) * SCD.W) / (SCD.A1 - SCD.A0);
const scY = (t) => SCD.H - ((t - SCD.T0) * SCD.H) / (SCD.T1 - SCD.T0);
const scR = (v) => Math.round(v * 2) / 2;               // points snap to 0.5 deg / 0.5 kn
// chart pixels → [twa, tws], kept on the chart, snapped
function scFromXY(x, y) {
  const a = SCD.A0 + (x * (SCD.A1 - SCD.A0)) / SCD.W;
  const t = SCD.T0 + ((SCD.H - y) * (SCD.T1 - SCD.T0)) / SCD.H;
  return [scR(Math.min(SCD.A1, Math.max(0, a))), scR(Math.min(60, Math.max(0, t)))];
}
const scPts = (poly) => poly.map(([a, t]) => `${scX(a).toFixed(1)},${scY(t).toFixed(1)}`).join(" ");

// Same rule as shared/sail_chart.inside (ray cast); a point on an edge is in when `edges`.
function scOnEdge(poly, x, y) {
  for (let i = 0; i < poly.length; i++) {
    const [x1, y1] = poly[i], [x2, y2] = poly[(i + 1) % poly.length];
    const cross = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1);
    if (Math.abs(cross) < 1e-9 && x >= Math.min(x1, x2) - 1e-9 && x <= Math.max(x1, x2) + 1e-9
        && y >= Math.min(y1, y2) - 1e-9 && y <= Math.max(y1, y2) + 1e-9) return true;
  }
  return false;
}
function scInside(poly, a, t, edges = true) {
  if (!poly || poly.length < 3) return false;
  if (scOnEdge(poly, a, t)) return edges;
  let c = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > t) !== (yj > t) && a < ((xj - xi) * (t - yi)) / (yj - yi) + xi) c = !c;
  }
  return c;
}
const scFold = (a) => Math.abs((((a + 180) % 360) + 360) % 360 - 180);
const scSailsAt = (chart, tws, twa) => ((chart && chart.sails) || [])
  .filter((s) => scInside(s.polygon, scFold(twa), tws)).map((s) => s.name);
function scRanges(poly) {
  const a = poly.map((p) => p[0]), t = poly.map((p) => p[1]);
  return { twaMin: Math.min(...a), twaMax: Math.max(...a), twsMin: Math.min(...t), twsMax: Math.max(...t) };
}
// the other sails sharing ground with `name` (touching along an edge doesn't count)
function scOverlaps(chart, name) {
  const sails = (chart && chart.sails) || [];
  const me = sails.find((s) => s.name === name);
  if (!me) return [];
  const r = scRanges(me.polygon);
  return sails.filter((o) => o !== me && (() => {
    const ro = scRanges(o.polygon);
    const a0 = Math.max(r.twaMin, ro.twaMin), a1 = Math.min(r.twaMax, ro.twaMax);
    const t0 = Math.max(r.twsMin, ro.twsMin), t1 = Math.min(r.twsMax, ro.twsMax);
    for (let a = a0; a <= a1; a += 2) for (let t = t0; t <= t1; t += 0.5)
      if (scInside(me.polygon, a, t, false) && scInside(o.polygon, a, t, false)) return true;
    return false;
  })()).map((o) => o.name);
}
// the edge (i → i+1) nearest a point, in chart pixels → {i, d}
function scNearestEdge(poly, a, t) {
  const px = scX(a), py = scY(t);
  let best = { i: 0, d: Infinity };
  poly.forEach((p, i) => {
    const q = poly[(i + 1) % poly.length];
    const x1 = scX(p[0]), y1 = scY(p[1]), x2 = scX(q[0]), y2 = scY(q[1]);
    const L = (x2 - x1) ** 2 + (y2 - y1) ** 2;
    const u = L ? Math.max(0, Math.min(1, ((px - x1) * (x2 - x1) + (py - y1) * (y2 - y1)) / L)) : 0;
    const d = Math.hypot(px - (x1 + u * (x2 - x1)), py - (y1 + u * (y2 - y1)));
    if (d < best.d) best = { i, d };
  });
  return best;
}
function scInsertPoint(poly, a, t, max = 40) {
  if (poly.length >= max) return null;
  const { i } = scNearestEdge(poly, a, t);
  const out = poly.map((p) => p.slice());
  out.splice(i + 1, 0, [scR(a), scR(t)]);
  return { poly: out, index: i + 1 };
}
// "Add point" (no double-click on an iPad): the middle of the edge after point i, or of the
// longest edge when no point is picked.
function scAddMidpoint(poly, i, max = 40) {
  if (poly.length >= max || poly.length < 2) return null;
  let k = i;
  if (k == null || k < 0 || k >= poly.length) {
    k = 0;
    let best = -1;
    poly.forEach((p, j) => {
      const q = poly[(j + 1) % poly.length], d = Math.hypot(q[0] - p[0], (q[1] - p[1]) * 4);   // 1 kn ~ 4 deg on this chart
      if (d > best) { best = d; k = j; }
    });
  }
  const p = poly[k], q = poly[(k + 1) % poly.length];
  const out = poly.map((x) => x.slice());
  // the true middle, not snapped to 0.5: a snapped middle can sit off a short slanted edge
  out.splice(k + 1, 0, [(p[0] + q[0]) / 2, (p[1] + q[1]) / 2]);
  return { poly: out, index: k + 1 };
}
function scRemovePoint(poly, i, min = 3) {
  if (poly.length <= min || i < 0 || i >= poly.length) return null;
  return poly.filter((_p, k) => k !== i).map((p) => p.slice());
}
// a new sail's starting shape: a small box near the middle of the chart
const scNewShape = () => [[80, 8], [80, 16], [110, 16], [110, 8]];
// undo: snapshots of the chart before each change
function scPush(st) {
  st.undo.push(JSON.stringify(st.work));
  if (st.undo.length > 100) st.undo.shift();
}
function scUndo(st) {
  if (!st.undo.length) return false;
  st.work = JSON.parse(st.undo.pop());
  if (st.sel && !st.work.sails.some((s) => s.name === st.sel)) st.sel = (st.work.sails[0] || {}).name || null;
  st.selPt = null;
  return true;
}
const scFmt = (n) => String(Math.round(n * 2) / 2);
// the lock line for race `raceId` given this boat's locks and the saved version
function scLockState(locks, raceId, saved, dirty) {
  const lk = (locks || []).find((l) => l.race_id === raceId) || null;
  if (lk && saved != null && lk.version === saved && !dirty)
    return { locked: true, text: `Locked for ${lk.race_name || raceId} (v${lk.version}). It goes aboard next time you send to the boat. Edits now make v${saved + 1}.` };
  if (lk) return { locked: false, text: `${lk.race_name || raceId} uses v${lk.version}. Lock again to change it.` };
  return { locked: false, text: "Not locked for this race. The boat gets no chart until you lock one." };
}
// logged points (the Polar tab's scatter rows) → [{twa, tws, sail}] coloured by the crew's sail
function scLogDots(scatter, names) {
  if (!scatter || !Array.isArray(scatter.rows)) return [];
  const f = scatter.fields || [];
  const ix = (k) => f.indexOf(k);
  const ia = ix("twa"), it = ix("tws"), ic = ix("config");
  if (ia < 0 || it < 0) return [];
  const known = new Set(names || []);
  return scatter.rows.map((r) => {
    const parts = String(r[ic] || "").toUpperCase().split(/[+ ,]+/).filter(Boolean);
    return { twa: scFold(Number(r[ia])), tws: Number(r[it]), sail: parts.find((p) => known.has(p)) || parts[0] || null };
  }).filter((d) => Number.isFinite(d.twa) && Number.isFinite(d.tws));
}

/* ---------------------------------------------------------------------------------- the page */
// #501 part 3: what the sail chart did to the route, and what it costs against the polar.
// `r.sail_chart` (the optimizer + routerun): {label, text, cost_min, forced: [{text}], notes}.
function scRouteLines(sc) {
  if (!sc) return [];
  const lines = [sc.text || "", ...((sc.forced || []).slice(0, 2).map((c) => c.text)),
    ...(sc.notes || []).slice(0, 2)];
  return lines.filter(Boolean);
}
function scRouteNote(r) {
  const sc = r && r.sail_chart;
  if (!sc) return "";
  // which chart the route used: "Locked for <race> (v3)" or "Unlocked chart v7" (#501)
  const head = sc.label || `Sail chart${sc.version != null ? ` v${sc.version}` : ""}`;
  const lines = scRouteLines(sc);
  return `<div class="muted sc-route-note" style="font-size:var(--fs-sm);margin:4px 0">${esc(head)}: ${lines.map(esc).join(" ") || "followed."}</div>`;
}
// The side panel's "Chart vs polar" card: the chart against the boat's sail polars, cell by cell
// (`POST .../sail-chart/vs-polar`), and what the race's locked chart cost on the last Gameplan route.
function scVsPolarHtml(vp, route) {
  const rows = [];
  if (route && route.text) rows.push(`<div><b>${esc(route.text)}</b> <span class="muted">Last route${route.version != null ? `, chart v${route.version}` : ""}.</span></div>`);
  if (!vp) rows.push('<div class="muted">Working it out…</div>');
  else if (vp.error) rows.push(`<div class="muted">${esc(vp.error)}</div>`);
  else {
    if (!(vp.worse || []).length && !(vp.uncovered || []).length && !(vp.unsailable || []).length) rows.push("<div>Chart picks the polar's fastest sail everywhere.</div>");
    (vp.unsailable || []).forEach((c) => rows.push(`<div class="sc-fix">${esc(c.text)}</div>`));
    (vp.worse || []).forEach((c) => rows.push(`<div>${esc(c.text)}</div>`));
    (vp.uncovered || []).forEach((c) => rows.push(`<div>${esc(c.text)}</div>`));
    if (vp.cells) rows.push(`<div class="muted">Slower than the polar in ${vp.worse_cells} of ${vp.cells} spots. No sail in ${vp.uncovered_cells}.</div>`);
  }
  return `<div class="card sc-vspolar"><h3>Chart vs polar</h3><div style="font-size:var(--fs-sm);line-height:1.6">${rows.join("")}</div></div>`;
}
const SCs = { bid: null, data: null, work: null, clean: null, sel: null, selPt: null, undo: [],
  ov: { targets: true, log: true }, log: null, logFor: null, raceId: null, races: null, msg: "",
  imp: null, addSails: [], drag: null };

const scDirty = () => !!(SCs.work && SCs.clean !== null && JSON.stringify(SCs.work) !== SCs.clean);
function scDiscard() {
  SCs.work = SCs.clean ? JSON.parse(SCs.clean) : null; SCs.undo = []; SCs.imp = null; SCs.addSails = [];
  scPaint();
}
const scSaved = () => ((SCs.data && SCs.data.chart) || {}).version ?? null;
const scSail = () => (SCs.work && SCs.work.sails.find((s) => s.name === SCs.sel)) || null;
const scMax = () => ((SCs.data || {}).limits || {}).max_points || 40;

async function renderSailChart() {
  const view = document.getElementById("view");
  view.innerHTML = '<div class="loading">Loading…</div>';
  try {
    if (!Opt.boats) await reloadBoats();
    SCs.races = (await (await apiGet("/api/races")).json()).races || [];
  } catch (e) { view.innerHTML = '<div class="placeholder">Couldn\'t load the sail chart.</div>'; return; }
  if (stale("sailchart")) return;
  SCs.raceId = pickRace(SCs.races, SCs.raceId);
  await scLoad(Opt.activeBoat);
}
async function scLoad(bid) {
  SCs.bid = bid;
  const gen = SCs.loadGen = (SCs.loadGen || 0) + 1;   // a later load (another boat) wins
  if (!bid) { document.getElementById("view").innerHTML = '<div class="placeholder">No boat. Add one in Boat > Profile &amp; limits.</div>'; return; }
  let d;
  try { d = await (await apiGet(`/api/boats/${encodeURIComponent(bid)}/sail-chart`)).json(); }
  catch (e) { d = { error: String(e) }; }
  if (stale("sailchart") || gen !== SCs.loadGen) return;   // never an older boat's chart over the new one
  SCs.data = d;
  SCs.work = { sails: JSON.parse(JSON.stringify((d.chart && d.chart.sails) || [])) };
  SCs.clean = JSON.stringify(SCs.work);
  SCs.undo = []; SCs.imp = null; SCs.addSails = []; SCs.selPt = null;
  SCs.sel = (SCs.work.sails[0] || {}).name || null;
  SCs.vp = null; SCs.vpWant = null;
  scPaint();
  if (SCs.ov.log) scLoadLog();
}
// the "Chart vs polar" card for the chart as drawn now (saved or not); a burst of edits asks once
async function scLoadVsPolar() {
  const bid = SCs.bid, sails = JSON.stringify((SCs.work || {}).sails || []);
  if (!bid || sails === "[]" || sails === SCs.vpWant) return;
  clearTimeout(SCs.vpTimer);
  SCs.vpWant = sails;
  SCs.vpTimer = setTimeout(async () => {
    let vp;
    try {
      const res = await apiPost(`/api/boats/${encodeURIComponent(bid)}/sail-chart/vs-polar`, { chart: { sails: JSON.parse(sails) } });
      vp = await res.json();
      if (!res.ok) vp = { error: vp.detail || "Couldn't compare with the polar." };
    } catch (e) { vp = { error: "Couldn't compare with the polar." }; }
    if (stale("sailchart") || SCs.bid !== bid || SCs.vpWant !== sails) return;
    SCs.vp = vp;
    scSideRepaint();
  }, 600);
}
async function scLoadLog() {
  if (SCs.logFor === SCs.bid) return;
  const bid = SCs.bid;
  SCs.logFor = bid; SCs.log = null;
  let log;
  try {
    const art = await (await apiGet("/api/polar/observed")).json();
    // the observed polar is the active boat's own sailing (#320)
    log = art.boat_id && art.boat_id !== bid ? [] : scLogDots(art.scatter, (SCs.data || {}).sails);
  } catch (e) { log = []; }
  if (SCs.logFor !== bid || SCs.bid !== bid) return;      // switched boats meanwhile: not this boat's log
  SCs.log = log;
  if (!stale("sailchart")) scPaintChart();
}

function scBtn(label, onclick, extra = "") {
  return `<button class="ghost" onclick="${onclick}" ${extra}>${label}</button>`;
}
function scPaint() {
  const view = document.getElementById("view");
  const d = SCs.data || {};
  if (d.error || d.detail) { view.innerHTML = `<div class="placeholder">${esc(d.error || d.detail)}</div>`; return; }
  const boat = (Opt.boats || []).find((b) => b.boat_id === SCs.bid) || {};
  const saved = scSaved(), dirty = scDirty();
  const ls = scLockState(d.locks, SCs.raceId, saved, dirty);
  const race = (SCs.races || []).find((r) => r.race_id === SCs.raceId);
  const lockBtn = !race ? "" : ls.locked
    ? `<button class="ghost" onclick="scUnlock()">Unlock</button>`
    : `<button onclick="scLock()" ${dirty || saved == null ? 'disabled title="Save the chart first."' : ""}>Lock v${saved ?? "?"} for ${esc(race.name || race.race_id)}</button>`;
  view.innerHTML = `<div class="sc">
    <div class="sc-head">
      <h2>Sail chart</h2>
      <span class="pill">${saved == null ? "no chart yet" : `v${saved}`}${dirty ? " · unsaved" : ""}</span>
      <span class="muted">${esc(boat.name || SCs.bid)}</span>
      <span class="sc-grow"></span>
      ${scBtn("Build from polar", "scBuild()", d.has_sail_polars ? "" : 'disabled title="This boat has no sail polars."')}
      <label class="ghost sc-file">Import Expedition file<input type="file" accept=".txt,.csv,.tsv,text/plain" onchange="scImportFile(this)" hidden></label>
      ${scBtn("Import Sailing Performance .xml (coming)", "", "disabled")}
      ${scBtn("Export", "scExport()", saved == null ? "disabled" : "")}
      ${scBtn("Undo", "scUndoClick()", SCs.undo.length ? "" : "disabled")}
      <button onclick="scSave()" ${dirty ? "" : "disabled"}>Save</button>
    </div>
    <div class="sc-lockrow">
      <label>Race <select onchange="scPickRace(this.value)">${(SCs.races || []).map((r) =>
        `<option value="${esc(r.race_id)}" ${r.race_id === SCs.raceId ? "selected" : ""}>${esc(r.name || r.race_id)}</option>`).join("")}</select></label>
      <div class="sc-lockbar ${ls.locked ? "ok" : ""}">${esc(ls.text)}</div>
      ${lockBtn}
    </div>
    ${SCs.msg ? `<div class="sc-msg">${esc(SCs.msg)}</div>` : ""}
    ${scImportPanel()}
    <div class="sc-wrap"><div class="sc-cols">
      <div class="card sc-sails">${scSailList()}</div>
      <div class="card sc-chartcard">
        <div class="sc-chips">
          <button class="pill sc-chip ${SCs.ov.targets ? "on" : ""}" onclick="scToggle('targets')" title="The best angle to sail upwind and downwind, from the polar">Target angles</button>
          <button class="pill sc-chip ${SCs.ov.log ? "on" : ""}" onclick="scToggle('log')">Our sailing</button>
          <span class="sc-grow"></span>
          <span class="t-sm muted">Drag a point. Double-tap an edge, or use Add point, to add one.</span>
        </div>
        <div id="scChart"></div>
      </div>
      <div class="sc-side">${scSidePanel()}</div>
    </div></div>
    <div id="scLearn" class="card sc-learn"></div>
  </div>`;
  scPaintChart();
  if (typeof sclMount === "function") sclMount();   // "From our sailing" (sailchart_learn.js, #501)
  if (typeof syncDirty === "function") syncDirty();
  scLoadVsPolar();
}
function scSailList() {
  const names = (SCs.data || {}).sails || [];
  const have = new Set(SCs.work.sails.map((s) => s.name));
  const rows = SCs.work.sails.map((s) => {
    const r = scRanges(s.polygon);
    return `<div class="sc-sail ${s.name === SCs.sel ? "sel" : ""}" onclick="scSelect('${esc(s.name)}')">
      <span class="sc-sw" style="background:${esc(s.color)}"></span><b>${esc(s.name)}</b>
      <span class="muted">${scFmt(r.twsMin)}–${scFmt(r.twsMax)} kn</span></div>`;
  }).join("");
  const free = names.filter((n) => !have.has(n));
  return `<h3>Sails</h3>${rows || '<div class="t-sm muted">No shapes yet. Build from polar or add a sail.</div>'}
    ${free.length ? `<select class="sc-add" onchange="scAddSail(this.value)"><option value="">+ Add sail</option>${free.map((n) => `<option>${esc(n)}</option>`).join("")}</select>` : ""}
    <div class="t-sm mt-6 muted">Names come from the boat's sail list.</div>`;
}
function scSidePanel() {
  const s = scSail();
  const d = SCs.data || {};
  const vers = `<div class="card"><h3>Versions</h3>
    <div style="font-size:var(--fs-sm);line-height:1.8">${scSaved() == null ? "Not saved yet." : `<div><b>v${scSaved()}</b> saved${d.chart && d.chart.from ? ` · ${esc({ polar: "built from polar", edit: "edited", import: "imported" }[d.chart.from] || d.chart.from)}` : ""}</div>`}
    ${(d.locks || []).map((l) => `<div><b>v${l.version}</b> locked: ${esc(l.race_name || l.race_id)}</div>`).join("")}</div></div>`;
  const lastRoute = (typeof Opt !== "undefined" && Opt.result && Opt.result.race_id === SCs.raceId)
    ? Opt.result.sail_chart : null;
  const vp = (SCs.work.sails || []).length ? scVsPolarHtml(SCs.vp, lastRoute) : "";
  if (!s) return vers + vp;
  const r = scRanges(s.polygon), ov = scOverlaps(SCs.work, s.name);
  const pts = s.polygon.map(([a, t], i) => `<tr class="${i === SCs.selPt ? "sel" : ""}" onclick="scPickPt(${i})">
      <td>${i + 1}</td>
      <td><input type="number" step="0.5" min="0" max="180" value="${a}" onchange="scSetPt(${i},0,this.value)" style="width:62px"></td>
      <td><input type="number" step="0.5" min="0" max="60" value="${t}" onchange="scSetPt(${i},1,this.value)" style="width:56px"></td></tr>`).join("");
  return `<div class="card">
      <div class="sc-selhead"><span class="sc-sw big" style="background:${esc(s.color)}"></span><b class="sc-selname">${esc(s.name)}</b>
        <input type="color" value="${esc(s.color)}" onchange="scSetColor(this.value)" title="Colour"></div>
      <div class="sc-grid2"><div><div class="muted">Wind</div><b>${scFmt(r.twsMin)}–${scFmt(r.twsMax)} kn</b></div>
        <div><div class="muted">Angle</div><b>${scFmt(r.twaMin)}–${scFmt(r.twaMax)}°</b></div></div>
      <div class="mt-10 t-sm">${ov.length ? `Overlaps ${esc(ov.join(", "))}. Either sail is fine there.` : "No overlaps."}</div>
      <table class="legs sc-pts"><thead><tr><th>#</th><th>TWA°</th><th>kn</th></tr></thead><tbody>${pts}</tbody></table>
      <div class="sc-row">
        <button class="mini" onclick="scAddPt()" ${s.polygon.length >= scMax() ? "disabled" : ""}>Add point</button>
        <button class="mini" onclick="scRemovePt()" ${SCs.selPt == null || s.polygon.length <= 3 ? "disabled" : ""}>Remove point</button>
        <button class="mini" onclick="scRemoveSail()">Remove sail</button>
      </div>
      <div class="t-sm mt-6 muted">Points: ${s.polygon.length} (max ${scMax()}).</div>
    </div>${vp}${vers}`;
}
function scImportPanel() {
  const imp = SCs.imp;
  if (!imp || !imp.unknown || !imp.unknown.length) return "";
  const names = (SCs.data || {}).sails || [];
  const rows = imp.unknown.map((u) => `<label>${esc(u)} → <select data-raw="${esc(u)}">
      ${names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("")}
      <option value="+">Add as new sail</option><option value="">Leave out</option></select></label>`).join("");
  return `<div class="card sc-imp"><h3>Sails not in the boat's list</h3>
    <div class="sc-row">${rows}</div>
    <div class="sc-row"><button onclick="scImportApply()">Use these</button>
      <button class="ghost" onclick="SCs.imp=null;scPaint()">Cancel</button></div></div>`;
}

function scPaintChart() {
  const el = document.getElementById("scChart");
  if (!el || !SCs.work) return;
  const { W, H } = SCD;
  const grid = [];
  for (let a = 30; a <= 180; a += 10) grid.push(`<line x1="${scX(a)}" y1="0" x2="${scX(a)}" y2="${H}" class="sc-gl"/><text x="${scX(a)}" y="${H + 16}" class="sc-lab" text-anchor="middle">${a}</text>`);
  for (let t = 0; t <= 40; t += 4) grid.push(`<line x1="0" y1="${scY(t)}" x2="${W}" y2="${scY(t)}" class="sc-gl"/><text x="-8" y="${scY(t) + 4}" class="sc-lab" text-anchor="end">${t}</text>`);
  // the selected sail on top, so its points and edges get the clicks
  const order = SCs.work.sails.filter((s) => s.name !== SCs.sel).concat(SCs.work.sails.filter((s) => s.name === SCs.sel));
  const shapes = order.map((s) => {
    const sel = s.name === SCs.sel;
    return `<polygon points="${scPts(s.polygon)}" fill="${esc(s.color)}" fill-opacity="${sel ? 0.55 : 0.28}" stroke="${esc(s.color)}" stroke-width="${sel ? 3 : 1.2}" stroke-linejoin="round" class="pointer" onmousedown="event.stopPropagation()" onclick="scSelect('${esc(s.name)}')"><title>${esc(s.name)}</title></polygon>`;
  }).join("");
  const labels = SCs.work.sails.map((s) => {
    const n = s.polygon.length, cx = s.polygon.reduce((m, p) => m + p[0], 0) / n, cy = s.polygon.reduce((m, p) => m + p[1], 0) / n;
    return `<text x="${scX(cx)}" y="${scY(cy)}" class="sc-name" text-anchor="middle">${esc(s.name)}</text>`;
  }).join("");
  const tg = (SCs.data || {}).targets;
  const tgt = SCs.ov.targets && tg ? ["up", "down"].map((k) => {
    const pts = (tg[k] || []).filter(([a, t]) => t <= SCD.T1);       // only what fits the chart
    return pts.length > 1 ? `<polyline points="${scPts(pts)}" fill="none" class="sc-tgt"/>` : "";
  }).join("") : "";
  const colors = Object.fromEntries(SCs.work.sails.map((s) => [s.name, s.color]));
  // one dot per steady stretch once "From our sailing" has looked (sailchart_learn.js), else the log
  const logPts = (typeof sclDots === "function" && sclDots()) || SCs.log;
  const dots = SCs.ov.log && logPts ? logPts.filter((p) => p.twa >= SCD.A0 && p.tws <= SCD.T1)
    .map((p) => `<circle cx="${scX(p.twa).toFixed(1)}" cy="${scY(p.tws).toFixed(1)}" r="${p.r || 3}" fill="${esc(colors[p.sail] || "#8899a6")}" class="sc-dot"/>`).join("") : "";
  const learn = typeof sclChartLayer === "function" ? sclChartLayer() : "";
  const s = scSail();
  const edges = s ? s.polygon.map((p, i) => {
    const q = s.polygon[(i + 1) % s.polygon.length];
    return `<line x1="${scX(p[0])}" y1="${scY(p[1])}" x2="${scX(q[0])}" y2="${scY(q[1])}" class="sc-edge" onpointerup="scEdgeTap(event)"/>`;
  }).join("") : "";
  const handles = s ? s.polygon.map(([a, t], i) => `<circle cx="${scX(a)}" cy="${scY(t)}" r="${i === SCs.selPt ? 8 : 6}" class="sc-h ${i === SCs.selPt ? "sel" : ""}"/>` +
    `<circle cx="${scX(a)}" cy="${scY(t)}" r="22" class="sc-hit" onpointerdown="scDragStart(event,${i})"/>`).join("") : "";
  const logNote = SCs.ov.log && SCs.log && !SCs.log.length ? '<div class="t-sm muted">No logged sailing for this boat yet.</div>' : "";
  const legend = scLegendHtml(!!tgt, dots ? (logPts === SCs.log ? "log" : "stretch") : "", SCs.work.sails);
  el.innerHTML = `<svg id="scSvg" class="sc-svg" viewBox="-40 -10 ${W + 56} ${H + 48}" preserveAspectRatio="xMidYMid meet">
      <rect x="0" y="0" width="${W}" height="${H}" class="sc-bg"/>${grid.join("")}
      ${shapes}${labels}${tgt}${learn}${dots}${edges}${handles}
      <text x="${W / 2}" y="${H + 36}" class="sc-lab" text-anchor="middle">True wind angle (°)</text>
      <text x="-32" y="${H / 2}" class="sc-lab" text-anchor="middle" transform="rotate(-90 -32 ${H / 2})">True wind (kn)</text>
    </svg>${legend}${logNote}`;
}
// What the dashed lines and the dots mean, under the chart. Only what's on screen gets a line.
// dots: "log" = one per logged reading, "stretch" = one per steady stretch ("From our sailing").
function scLegendHtml(targets, dots, sails) {
  const rows = [];
  if (targets) rows.push(`<span class="sc-leg"><svg width="28" height="10" aria-hidden="true"><line x1="1" y1="5" x2="27" y2="5" class="sc-tgt"/></svg>
    Target angles: the polar's best angle upwind and downwind at each wind speed</span>`);
  if (dots) {
    // a few sail colours, then the grey "unknown sail" dot; the Sails list is the colour key
    const cols = [...(sails || []).slice(0, 3).map((x) => x.color), "#8899a6"];
    const swatch = `<svg width="${12 * cols.length + 2}" height="12" aria-hidden="true">${cols
      .map((c, i) => `<circle cx="${7 + i * 12}" cy="6" r="4.5" fill="${esc(c)}" class="sc-dot"/>`).join("")}</svg>`;
    rows.push(`<span class="sc-leg">${swatch} Our sailing: ${dots === "stretch"
      ? "one dot per steady stretch, bigger = longer"
      : "one dot per sampled reading"}, in the colour of the sail that was up (colours as in Sails). Grey = no sail logged, or one not on this chart.</span>`);
  }
  return rows.length ? `<div class="t-sm muted sc-legend">${rows.join("")}</div>` : "";
}
function scSvgPoint(ev) {
  const svg = document.getElementById("scSvg");
  const pt = svg.createSVGPoint(); pt.x = ev.clientX; pt.y = ev.clientY;
  const p = pt.matrixTransform(svg.getScreenCTM().inverse());
  return scFromXY(p.x, p.y);
}

/* ---- actions ---- */
function scSelect(name) { if (SCs.sel !== name) { SCs.sel = name; SCs.selPt = null; scPaint(); } }
function scToggle(k) { SCs.ov[k] = !SCs.ov[k]; if (k === "log" && SCs.ov.log) scLoadLog(); scPaint(); }
function scPickRace(id) { SCs.raceId = id; if (typeof rememberRace === "function") rememberRace(id); scPaint(); }
function scPickPt(i) { SCs.selPt = i; scPaintChart(); scSideRepaint(); }
function scSideRepaint() { const el = document.querySelector(".sc-side"); if (el) el.innerHTML = scSidePanel(); }
function scChanged() { SCs.msg = ""; scPaint(); }
function scUndoClick() { if (scUndo(SCs)) scChanged(); }
function scSetColor(c) { const s = scSail(); if (!s) return; scPush(SCs); s.color = c; scChanged(); }
function scSetPt(i, k, v) {
  const s = scSail(), n = Number(v);
  if (!s || !Number.isFinite(n)) return scPaint();
  scPush(SCs); s.polygon[i][k] = scR(Math.max(0, Math.min(k ? 60 : 180, n))); SCs.selPt = i; scChanged();
}
function scRemovePt() {
  const s = scSail(); if (!s || SCs.selPt == null) return;
  const out = scRemovePoint(s.polygon, SCs.selPt);
  if (!out) return;
  scPush(SCs); s.polygon = out; SCs.selPt = null; scChanged();
}
function scAddPt() {
  const s = scSail(); if (!s) return;
  const r = scAddMidpoint(s.polygon, SCs.selPt, scMax());
  if (!r) { SCs.msg = `A shape has at most ${scMax()} points.`; return scPaint(); }
  scPush(SCs); s.polygon = r.poly; SCs.selPt = r.index; scChanged();
}
function scRemoveSail() {
  if (!SCs.sel) return;
  if (typeof confirm === "function" && !confirm(`Remove ${SCs.sel} from the chart? Undo brings it back.`)) return;
  scPush(SCs); SCs.work.sails = SCs.work.sails.filter((s) => s.name !== SCs.sel);
  SCs.sel = (SCs.work.sails[0] || {}).name || null; SCs.selPt = null; scChanged();
}
function scAddSail(name) {
  if (!name) return;
  const pal = (SCs.data || {}).palette || ["#4f6bed"];
  scPush(SCs);
  SCs.work.sails.push({ name, color: pal[SCs.work.sails.length % pal.length], polygon: scNewShape() });
  SCs.sel = name; SCs.selPt = null; scChanged();
}
// Two taps (or clicks) on the same edge within 400 ms add a point there. dblclick doesn't
// fire for a finger on iPad Safari, so the double is counted here for mouse and touch alike.
function scEdgeTap(ev) {
  const now = Date.now(), last = SCs.edgeTap;
  const near = last && Math.hypot(ev.clientX - last.x, ev.clientY - last.y) < 30;
  if (last && now - last.t < 400 && near) { SCs.edgeTap = null; return scEdgeDbl(ev); }
  SCs.edgeTap = { t: now, x: ev.clientX, y: ev.clientY };
}
function scEdgeDbl(ev) {
  const s = scSail(); if (!s) return;
  const [a, t] = scSvgPoint(ev);
  const r = scInsertPoint(s.polygon, a, t, scMax());
  if (!r) { SCs.msg = `A shape has at most ${scMax()} points.`; return scPaint(); }
  scPush(SCs); s.polygon = r.poly; SCs.selPt = r.index; scChanged();
}
// Pointer events, so a finger, a pen and a mouse all drag. A tap that moves under 6 px only picks
// the point (a finger always jitters a little).
function scDragStart(ev, i) {
  ev.preventDefault(); ev.stopPropagation();
  // keep the finger's offset from the point, so a grab near the ring's edge doesn't make it jump
  const s0 = scSail(), at = scSvgPoint(ev), p0 = s0 ? s0.polygon[i] : at;
  SCs.drag = { i, before: JSON.stringify(SCs.work), moved: false, x: ev.clientX, y: ev.clientY, id: ev.pointerId,
    da: p0[0] - at[0], dt: p0[1] - at[1] };
  SCs.selPt = i;
  const move = (e) => {
    const s = scSail(), dr = SCs.drag; if (!s || !dr || (dr.id != null && e.pointerId !== dr.id)) return;
    if (!dr.moved && Math.hypot(e.clientX - dr.x, e.clientY - dr.y) < 6) return;
    e.preventDefault();
    const [a, t] = scSvgPoint(e);
    s.polygon[dr.i] = [scR(Math.max(0, Math.min(180, a + dr.da))), scR(Math.max(0, Math.min(60, t + dr.dt)))];
    dr.moved = true; scPaintChart();
  };
  const up = (e) => {
    const dr = SCs.drag; if (dr && dr.id != null && e && e.pointerId != null && e.pointerId !== dr.id) return;
    window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up);
    window.removeEventListener("pointercancel", up);
    SCs.drag = null;
    if (dr && dr.moved) { SCs.undo.push(dr.before); scChanged(); } else { scPaintChart(); scSideRepaint(); }
  };
  window.addEventListener("pointermove", move, { passive: false });
  window.addEventListener("pointerup", up); window.addEventListener("pointercancel", up);
  scPaintChart();
}
// Ctrl/Cmd+Z undoes; Delete removes the selected point (not while typing in a field)
window.addEventListener("keydown", (e) => {
  if (typeof activeSec === "undefined" || activeSec !== "sailchart") return;
  if (/^(INPUT|SELECT|TEXTAREA)$/.test((e.target || {}).tagName || "")) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); scUndoClick(); }
  else if ((e.key === "Delete" || e.key === "Backspace") && SCs.selPt != null) { e.preventDefault(); scRemovePt(); }
});

async function scBuild() {
  SCs.msg = "Building…"; scPaint();
  try {
    const r = await apiPost(`/api/boats/${encodeURIComponent(SCs.bid)}/sail-chart/build`, {});
    const j = await r.json();
    if (!r.ok) { SCs.msg = j.detail || "Couldn't build."; return scPaint(); }
    scPush(SCs); SCs.work = { sails: j.chart.sails, from: "polar" };
    SCs.sel = (SCs.work.sails[0] || {}).name || null; SCs.selPt = null;
    SCs.msg = "Built from the polar. Check it, then Save.";
  } catch (e) { SCs.msg = "Couldn't build: " + (e.message || e); }
  scPaint();
}
function scImportFile(input) {
  const f = input.files && input.files[0];
  if (!f) return;
  const rd = new FileReader();
  rd.onload = () => { SCs.imp = { text: String(rd.result || ""), unknown: [] }; scImportSend({}); };
  rd.readAsText(f);
  input.value = "";
}
async function scImportSend(mapping) {
  try {
    const r = await apiPost(`/api/boats/${encodeURIComponent(SCs.bid)}/sail-chart/import`, { text: SCs.imp.text, mapping });
    const j = await r.json();
    if (!r.ok) { SCs.msg = j.detail || "Couldn't read the file."; SCs.imp = null; return scPaint(); }
    if (j.unknown && j.unknown.length) { SCs.imp.unknown = j.unknown; SCs.msg = ""; return scPaint(); }
    scPush(SCs); SCs.work = { sails: j.chart.sails, from: "import" };
    SCs.addSails = Object.values(mapping).filter((v) => v && !((SCs.data || {}).sails || []).includes(v));
    SCs.sel = (SCs.work.sails[0] || {}).name || null; SCs.selPt = null; SCs.imp = null;
    SCs.msg = "Imported. Check it, then Save.";
  } catch (e) { SCs.msg = "Couldn't import: " + (e.message || e); SCs.imp = null; }
  scPaint();
}
function scImportApply() {
  const mapping = {};
  document.querySelectorAll(".sc-imp select[data-raw]").forEach((s) => {
    const raw = s.getAttribute("data-raw");
    mapping[raw] = s.value === "+" ? raw.trim().toUpperCase() : s.value;
  });
  scImportSend(mapping);
}
function scExport() {
  window.open(`/api/boats/${encodeURIComponent(SCs.bid)}/sail-chart/export`, "_blank");
}
// → true when saved (or nothing to save)
async function scSave() {
  if (!scDirty()) return true;
  const body = { chart: SCs.work.sails.length ? { sails: SCs.work.sails, from: SCs.work.from || "edit" } : null,
    base_version: scSaved(), add_sails: SCs.addSails };
  try {
    const r = await apiPost(`/api/boats/${encodeURIComponent(SCs.bid)}/sail-chart`, body);
    let j = {};
    try { j = await r.json(); } catch (e) { /* not JSON: the generic line */ }
    if (!r.ok || !j.saved) { SCs.msg = j.detail || "Not saved."; scPaint(); return false; }
    const keepSel = SCs.sel;
    await scLoad(SCs.bid);
    SCs.sel = keepSel; SCs.msg = j.chart ? `Saved as v${j.chart.version}.` : "Saved. No chart now.";
    scPaint();
    return true;
  } catch (e) { SCs.msg = "Not saved: " + (e.message || e); scPaint(); return false; }
}
// one lock / unlock post → "" when the server took it, else what to show (its reason first)
async function scLockPost(body, fail) {
  try {
    const r = await apiPost(`/api/races/${encodeURIComponent(SCs.raceId)}/sail-chart-lock`, body);
    let j = {};
    try { j = await r.json(); } catch (e) { /* not JSON: the generic line */ }
    return r.ok && j.saved ? "" : (j.detail || fail);
  } catch (e) { return `${fail} ${e.message || e}`; }
}
async function scLock() {
  // locked: the lock bar says so; refused: the reason stays on the page after the reload
  const msg = await scLockPost({ boat_id: SCs.bid, version: scSaved() }, "Not locked.");
  await scLoad(SCs.bid); SCs.msg = msg; scPaint();
}
async function scUnlock() {
  if (!confirm("Unlock? The race then takes no sail chart aboard until you lock one.")) return;
  const msg = await scLockPost({ unlock: true }, "Not unlocked.");
  await scLoad(SCs.bid); SCs.msg = msg || "Unlocked."; scPaint();
}

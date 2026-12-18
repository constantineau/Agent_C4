/* Earlier route runs (#478): every Find route is kept per race and course (newest 10 + pinned).
   A section in the Route rail lists them; tap one to see how today's route differs
   ("ETA 25 min later. Now goes right of the direct line to M3. Splits at M2."); Pin keeps one
   past the 10. A run on a course that has since changed says "course changed".
   The run tapped is drawn faint and dashed on the map (the "Earlier run" layer, through the map
   hooks in maphooks.js when they are there; without them the list still works). U3a: the line
   takes the theme's --muted colour, and the map legend says which run it is and how its time
   compares ("Run of 13 Dec 10:40: 25 min slower"). It never replaces the route line.
   Server: vps/lab/app/routehistory.py; the comparison: shared/routecompare.py. */
const RH = { raceId: null, courseId: null, current: null, runs: null, pick: null, diff: {}, err: null,
  pickPath: null };
const RH_LAYER = "earlier-run";

function rhEsc(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

// "13 Dec 10:40" in the race's time zone (the browser's when the race has none)
function rhWhen(epochS, tz) {
  if (!epochS) return "";
  try {
    return new Intl.DateTimeFormat("en-GB", { timeZone: tz || undefined, day: "numeric",
      month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
      .format(new Date(epochS * 1000)).replace(",", "");
  } catch (e) { return new Date(epochS * 1000).toISOString().slice(5, 16).replace("T", " "); }
}

// the rail section: filled once the list comes back
function rhPanel(r) {
  if (!r || !r.race_id) return "";
  const same = RH.raceId === r.race_id && RH.courseId === (r.course_id || null) && RH.current === (r.run_id || null);
  if (!same) {
    RH.raceId = r.race_id; RH.courseId = r.course_id || null; RH.current = r.run_id || null;
    RH.runs = null; RH.pick = null; RH.diff = {}; RH.err = null; RH.pickPath = null;
  }
  setTimeout(rhLoad, 0);
  return `<details class="rail-sec rh" open><summary>Earlier runs</summary><div id="rhBody">${rhBodyHtml()}</div></details>`;
}

function rhEarlier() {
  return (RH.runs || []).filter((x) => x.run_id !== RH.current);
}

function rhBodyHtml() {
  if (RH.err) return `<div class="muted rh-note">${rhEsc(RH.err)}</div>`;
  if (!RH.runs) return `<div class="muted rh-note">Loading…</div>`;
  const runs = RH.runs;
  if (!rhEarlier().length && !runs.length) return `<div class="muted rh-note">No earlier runs yet. Each Find route is kept here.</div>`;
  const tz = typeof optTz === "function" ? optTz() : "";
  const rows = runs.map((x) => {
    const cur = x.run_id === RH.current;
    const on = !cur && x.run_id === RH.pick;
    const d = RH.diff[x.run_id];
    // an incomplete route's finish_epoch is where it stopped, not an ETA
    const eta = x.finish_epoch && x.complete !== false ? `ETA ${rhWhen(x.finish_epoch, tz)}` : "No finish";
    const nm = x.total_sailed_nm != null ? ` · ${x.total_sailed_nm} nm` : "";
    return `<li class="rh-row${on ? " on" : ""}">
      <button class="rh-pick ghost" ${cur ? "disabled" : `onclick="rhPick('${rhEsc(x.run_id)}')"`} title="${cur ? "The route shown now" : "How the route shown now differs from this one"}">
        <span class="rh-name">${cur ? "This run: " : ""}${rhEsc(x.name || "Route")}</span>
        <span class="rh-meta muted">${rhEsc(rhWhen(x.saved_at, tz))} · ${rhEsc(eta)}${rhEsc(nm)}${x.course_changed ? ' · <span class="pill warn">course changed</span>' : ""}</span>
      </button>
      <button class="mini rh-pin${x.pinned ? " on" : ""}" onclick="rhPin('${rhEsc(x.run_id)}', ${x.pinned ? "false" : "true"})"
        title="${x.pinned ? "Unpin: goes when it's older than the newest 10" : "Pin: keep it past the newest 10"}">${x.pinned ? "Unpin" : "Pin"}</button>
      ${on ? `<div class="rh-diff">${d ? rhEsc(d) : "…"}</div>` : ""}
    </li>`;
  }).join("");
  const none = rhEarlier().length ? "" : `<div class="muted rh-note">No earlier runs yet.</div>`;
  return `<ul class="rh-list">${rows}</ul>${none}`;
}

function rhRedraw() {
  const el = document.getElementById("rhBody");
  if (el) el.innerHTML = rhBodyHtml();
}

async function rhLoad(force) {
  if (!RH.raceId || (RH.runs && !force)) return;
  const want = RH.raceId + "|" + RH.courseId;
  try {
    const q = RH.courseId ? "?course_id=" + encodeURIComponent(RH.courseId) : "";
    const res = await (await apiGet("/api/races/" + encodeURIComponent(RH.raceId) + "/route-runs" + q)).json();
    if (want !== RH.raceId + "|" + RH.courseId) return;      // the race changed meanwhile
    RH.runs = res.runs || []; RH.err = (!RH.runs.length && res.note) || null;
    // open on the run just before this one, so "did it move?" is answered without a tap
    if (!RH.pick && RH.current) { const prev = rhEarlier()[0]; if (prev) { rhRedraw(); return rhPick(prev.run_id); } }
  } catch (e) { RH.err = "Couldn't load earlier runs."; }
  rhRedraw();
}

async function rhPick(id) {
  RH.pick = RH.pick === id ? null : id;
  RH.pickPath = null;
  rhRedraw();
  rhMapRedraw();
  if (RH.pick) rhLoadPath(id);
  if (!RH.pick || RH.diff[id]) return;
  if (!RH.current) { RH.diff[id] = "This run wasn't kept, so nothing to compare."; return rhRedraw(); }
  try {
    const c = await (await apiGet("/api/races/" + encodeURIComponent(RH.raceId) + "/route-runs/compare?a="
      + encodeURIComponent(id) + "&b=" + encodeURIComponent(RH.current))).json();
    RH.diff[id] = c.text || c.detail || "No difference found.";
  } catch (e) { RH.diff[id] = "Couldn't compare."; }
  rhRedraw();
}

async function rhPin(id, pinned) {
  try {
    await apiPost("/api/races/" + encodeURIComponent(RH.raceId) + "/route-runs/" + encodeURIComponent(id) + "/pin", { pinned });
  } catch (e) { /* the list below says what stuck */ }
  await rhLoad(true);
}

// the tapped run's line, for the faint map layer
async function rhLoadPath(id) {
  try {
    const run = await (await apiGet("/api/races/" + encodeURIComponent(RH.raceId) + "/route-runs/" + encodeURIComponent(id))).json();
    if (RH.pick !== id) return;                       // another run was tapped meanwhile
    RH.pickPath = Array.isArray(run.path) ? run.path : null;
  } catch (e) { RH.pickPath = null; }
  rhMapRedraw();
}

// how the picked run's time compares with the run on screen, from the list's own numbers:
// elapsed (start to finish) when both have them, so a later start isn't counted as slower
function rhTimeDiff(pick, cur) {
  if (!pick || !cur) return "";
  if (pick.complete === false || !pick.finish_epoch) return "didn't finish";
  if (cur.complete === false || !cur.finish_epoch) return "";
  const el = (x) => (x.start_epoch ? x.finish_epoch - x.start_epoch : null);
  const a = el(pick), b = el(cur);
  const d = Math.round(((a != null && b != null) ? a - b : pick.finish_epoch - cur.finish_epoch) / 60);
  if (Math.abs(d) < 1) return "same time";
  const h = Math.floor(Math.abs(d) / 60), m = Math.abs(d) % 60;
  const t = h ? `${h} h ${String(m).padStart(2, "0")} min` : `${m} min`;
  return `${t} ${d > 0 ? "slower" : "faster"}`;
}

// the legend line for the line on the map ("" when no run is drawn)
function rhLegendText() {
  if (!RH.pick || !RH.pickPath || RH.pickPath.length < 2) return "";
  const h = typeof MapHooks !== "undefined" && MapHooks.getLayer ? MapHooks.getLayer(RH_LAYER) : null;
  if (h && !h.on) return "";                         // the layer's box is unticked
  const runs = RH.runs || [];
  const p = runs.find((x) => x.run_id === RH.pick), c = runs.find((x) => x.run_id === RH.current);
  if (!p) return "";
  const tz = typeof optTz === "function" ? optTz() : "";
  const diff = rhTimeDiff(p, c);
  return `<i class="rh-dash"></i>Run of ${rhEsc(rhWhen(p.saved_at, tz))}${diff ? ": " + rhEsc(diff) : ""}`;
}
function rhLegend() { return `<span class="mv-sw rh-legend">${rhLegendText()}</span>`; }

function rhMapRedraw() {
  if (typeof document !== "undefined" && document.querySelectorAll) {
    const html = rhLegendText();
    document.querySelectorAll(".rh-legend").forEach((el) => { el.innerHTML = html; });
  }
  if (typeof MapView !== "undefined" && MapView && typeof MapView.redrawLayer === "function") {
    try { MapView.redrawLayer(RH_LAYER); } catch (e) { /* no map on screen */ }
  }
}

// draw the earlier run faint and dashed under the route; only over the run it was compared with
function rhDraw(ctx, project, R) {
  const p = RH.pickPath;
  if (!p || p.length < 2 || !R || (R.run_id || null) !== RH.current || R.race_id !== RH.raceId) return;
  ctx.save();
  ctx.globalAlpha = 0.7;
  ctx.strokeStyle = rhColour();
  ctx.lineWidth = 2;
  ctx.setLineDash([6, 5]);
  ctx.beginPath();
  p.forEach((pt, i) => {
    const xy = project(pt[0], pt[1]);
    if (i) ctx.lineTo(xy.x, xy.y); else ctx.moveTo(xy.x, xy.y);
  });
  ctx.stroke();
  ctx.restore();
}

// the theme's muted ink (tokens.css): the line reads in Day, Dusk and Night
function rhColour() {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue("--muted").trim();
    if (v) return v;
  } catch (e) { /* no document (tests) */ }
  return "gray";
}
if (typeof document !== "undefined" && document.addEventListener) {
  document.addEventListener("c4-theme", () => rhMapRedraw());
  // the layer's box ticked or unticked (the map's own listener has redrawn the line): the legend
  document.addEventListener("change", (e) => {
    if (e && e.target && e.target.dataset && e.target.dataset.hook === RH_LAYER) rhMapRedraw();
  });
}

// register with the map hooks (#513) when they are loaded; a Lab without them just has no line
if (typeof MapView !== "undefined" && MapView && typeof MapView.addLayer === "function") {
  MapView.addLayer(RH_LAYER, { label: "Earlier run", pane: "under", draw: rhDraw,
    when: (R) => !!(R && R.available && R.race_id), legend: rhLegend });
}

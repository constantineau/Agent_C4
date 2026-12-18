/* Route steps (#477): one row per router step (r.steps, built by app/routesteps.py), a CSV of
   them, and a small meteogram along the route (wind, waves, current over time) drawn from the
   same rows. Tap a row to set the map's time. Shown in the Route rail under Legs.
   Both ways (U3a): moving the time slider lights the step being sailed and scrolls the table to
   it; tapping a row (or Enter on it) moves the slider. */

const RS_COLS = [   // [header, key, format]
  ["Time", "t", (v) => rsHm(v)], ["Leg", "leg"], ["Hdg", "hdg", rsDeg], ["TWS", "tws"],
  ["TWD", "twd", rsDeg], ["TWA", "twa", rsDeg], ["BSP", "bsp"], ["SOG", "sog"], ["Target", "target"],
  ["AWS", "aws"], ["AWA", "awa", rsDeg], ["Sail", "sail"], ["Tack", "tack"],
  ["Current", "cur_drift", (v, s) => (v == null ? "—" : `${v} kn → ${s.cur_set}°`)],
  ["Waves", "hs", (v) => (v == null ? "—" : v + " m")],
  ["Forecasts agree", "conf", (v) => (v == null ? "—" : v >= 0.6 ? "high" : v >= 0.4 ? "some" : "low")],
];
const RS_CSV = ["t", "lat", "lon", "leg", "hdg", "cog", "bsp", "sog", "target", "tws", "twd", "twa",
  "tack", "aws", "awa", "sail", "cur_set", "cur_drift", "hs", "conf"];

function rsHm(t) { return t == null ? "—" : new Date(t * 1000).toISOString().slice(11, 16) + "Z"; }
function rsDeg(v) { return v == null ? "—" : v + "°"; }
function rsCell(v) {
  const s = String(v == null ? "" : v);
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

// the Steps section for the Route rail ("" when the route has no steps)
function rsSection(r) {
  const st = (r && r.steps) || [];
  if (!st.length) return "";
  const head = RS_COLS.map(([h]) => `<th>${h}</th>`).join("");
  const body = st.map((s, i) => `<tr class="legrow rs-row" data-i="${i}" tabindex="0" onclick="rsPick(${i})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();rsPick(${i})}">${RS_COLS.map(([, k, f]) =>
    `<td>${esc(f ? f(s[k], s) : (s[k] == null ? "—" : s[k]))}</td>`).join("")}</tr>`).join("");
  return `<details class="rail-sec rs-sec" ontoggle="if(this.open)rsShowLit()"><summary>Steps (${st.length})</summary>
    ${rsMeteogram(st)}
    <div class="legs-head"><span class="t-sm muted">Tap a step to set the map's time.</span>
      <button class="mini" onclick="rsExportCsv()" title="Every step as a spreadsheet file.">⬇ CSV</button></div>
    <div class="rs-scroll"><table class="legs rs-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>
  </details>`;
}

// the map's time slider to the frame nearest the step (setFrame moves the thumb and tells the
// map's time listeners, MapView.onTime). The tapped row stays lit on that frame, even when the
// frame's time falls in another step; moving the slider off it lets the slider pick again.
let rsPin = null;           // {i, t}: the tapped row, and the frame time the tap set
function rsPick(i) {
  const r = Opt.result, s = r && r.steps && r.steps[i];
  if (!s) return;
  rsPin = null;
  rsMark(i);
  if (typeof MapView === "undefined") return;
  const times = (r.wind_grid && r.wind_grid.times) || [];
  const k = rsNearest(times, s.t);
  if (k >= 0 && typeof MapView.setFrame === "function") {
    rsPin = { i, t: times[k] };
    MapView.setFrame(k);
  }
}

// the step being sailed at time t (the last one starting at or before it), or -1
function rsStepAt(steps, t) {
  let k = -1;
  for (let i = 0; i < steps.length && steps[i].t <= t; i++) k = i;
  return k;
}
// light row i; `scroll`: bring it into the table's view (the slider moved, not a tap on the row)
function rsMark(i, scroll) {
  document.querySelectorAll(".rs-row.on").forEach((el) => el.classList.remove("on"));
  const row = i >= 0 ? document.querySelector(`.rs-row[data-i="${i}"]`) : null;
  if (!row) return;
  row.classList.add("on");
  if (scroll) rsScrollTo(row);
}

// scroll only the steps table (never the pane or the page) so the row shows under the sticky
// header. A closed Steps section isn't scrolled; opening it shows the lit row (rsShowLit).
function rsScrollTo(row) {
  const box = row && row.closest ? row.closest(".rs-scroll") : null;
  if (!box || !box.getBoundingClientRect) return;
  const sec = box.closest ? box.closest("details") : null;
  if (sec && !sec.open) return;
  const head = box.querySelector ? box.querySelector("thead") : null;
  const top = row.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
  const hh = head ? head.offsetHeight || 0 : 0;
  const rh = row.offsetHeight || 0;
  if (top - hh < box.scrollTop) box.scrollTop = Math.max(0, top - hh);
  else if (top + rh > box.scrollTop + box.clientHeight) box.scrollTop = top + rh - box.clientHeight;
}
function rsShowLit() {
  const row = document.querySelector(".rs-row.on");
  if (row) rsScrollTo(row);
}
// the slider moves: light up the step it's on (map hooks, #513; absent before that merges)
if (typeof MapView !== "undefined" && typeof MapView.onTime === "function") {
  MapView.onTime((t, source) => {
    const st = typeof Opt !== "undefined" && Opt.result && Opt.result.steps;
    if (source !== "route" || !st || t == null) return;
    if (rsPin && rsPin.t === t) { rsMark(rsPin.i); return; }
    rsPin = null;
    rsMark(rsStepAt(st, t), true);
  });
}

function rsNearest(times, t) {
  let bi = -1, bd = Infinity;
  for (let i = 0; i < times.length; i++) { const d = Math.abs(times[i] - t); if (d < bd) { bd = d; bi = i; } }
  return bi;
}

function rsCsv(steps) {
  const iso = (t) => new Date(t * 1000).toISOString().replace(".000Z", "Z");
  const head = ["time_utc", ...RS_CSV.slice(1)];
  const rows = steps.map((s) => [iso(s.t), ...RS_CSV.slice(1).map((k) => s[k])]);
  return [head, ...rows].map((row) => row.map(rsCell).join(",")).join("\r\n") + "\r\n";
}

function rsExportCsv() {
  const r = Opt.result;
  if (!r || !r.steps || !r.steps.length) return;
  const blob = new Blob([rsCsv(r.steps)], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `route_steps_${r.course_id || "course"}.csv`.replace(/[^\w.\-]/g, "_");
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// meteogram: one strip per series that has data, on a shared time axis. Wind strip carries the
// direction as a label every few hours. Gust and pressure aren't downloaded, so they aren't drawn.
function rsMeteogram(steps) {
  const W = 340, H = 64, L = 44, R = 8, FS = 14, T0 = steps[0].t, T1 = steps[steps.length - 1].t;
  if (!(T1 > T0)) return "";
  const x = (t) => L + (W - L - R) * (t - T0) / (T1 - T0);
  const strips = [["Wind kn", "tws", "var(--accent)"], ["Waves m", "hs", "#4aa3ff"], ["Current kn", "cur_drift", "#3ecf8e"]]
    .filter(([, k]) => steps.some((s) => s[k] != null));
  if (!strips.length) return "";
  const out = strips.map(([label, k, col], si) => {
    const pts = steps.filter((s) => s[k] != null);
    const hi = Math.max(...pts.map((s) => s[k]), k === "tws" ? 5 : 0.5);
    const y = (v) => FS + 4 + (H - 2 * FS - 10) * (1 - v / hi);
    const line = pts.map((s, i) => `${i ? "L" : "M"}${x(s.t).toFixed(1)},${y(s[k]).toFixed(1)}`).join("");
    let dirs = "";
    if (k === "tws") {                 // the wind's direction, ~5 labels along the strip
      const every = Math.max(1, Math.floor(pts.length / 5));
      dirs = pts.filter((s, i) => i % every === 0 && s.twd != null).map((s) =>
        `<text x="${x(s.t).toFixed(1)}" y="${H - 1}" font-size="${FS}" text-anchor="middle" fill="var(--muted)">${s.twd}°</text>`).join("");
    }
    return `<g transform="translate(0,${si * H})">
      <text x="${L + 4}" y="${FS}" font-size="${FS}" fill="var(--muted)">${label}</text>
      <text x="${L - 4}" y="${y(hi) + FS / 2}" font-size="${FS}" text-anchor="end" fill="var(--muted)">${Math.round(hi * 10) / 10}</text>
      <line x1="${L}" y1="${H - FS - 6}" x2="${W - R}" y2="${H - FS - 6}" stroke="var(--line)"/>
      <path d="${line}" fill="none" stroke="${col}" stroke-width="1.5"/>${dirs}</g>`;
  }).join("");
  const h = strips.length * H + FS + 4;
  const ticks = [0, 0.5, 1].map((f) => { const t = T0 + f * (T1 - T0);
    return `<text x="${x(t).toFixed(1)}" y="${h - 1}" font-size="${FS}" text-anchor="${f === 0 ? "start" : f === 1 ? "end" : "middle"}" fill="var(--muted)">${rsHm(t)}</text>`; }).join("");
  return `<svg class="rs-meteo" viewBox="0 0 ${W} ${h}" width="100%" role="img" aria-label="Wind, waves and current along the route">${out}${ticks}</svg>
    <div class="t-sm muted">Along the route. No gusts or pressure (not downloaded).</div>`;
}

/* Wind + wave limits (#474): where the router should not send the boat. The boat's own (profile
   `route_limits`) and this race's override (race `route_limits`: a number replaces the boat's,
   "off" turns it off, blank keeps the boat's). Blank everywhere = no limits. Shown in Gameplan
   "Boat & charts"; the route says which limit shaped it (rlResultNote). */
const RL_ROWS = [   // [label, key, max allowed]
  ["Upwind min (kn)", "min_tws_up_kn", 80], ["Upwind max (kn)", "max_tws_up_kn", 80],
  ["Downwind min (kn)", "min_tws_down_kn", 80], ["Downwind max (kn)", "max_tws_down_kn", 80],
  ["Waves max (m)", "max_hs_m", 20], ["Gusts max (kn)", "max_gust_kn", 100],
];

// "" → null (not set); a number in 0..hi → that (0.1); "off" → false when `race`; else NaN
function rlParse(s, hi, race) {
  const t = String(s ?? "").trim().toLowerCase();
  if (t === "") return null;
  if (race && t === "off") return false;
  const v = Number(t);
  if (!Number.isFinite(v) || v < 0 || v > hi) return NaN;
  return Math.round(v * 10) / 10;
}

const rlShow = (v) => (v === false ? "off" : v == null || !Number.isFinite(Number(v)) ? "" : String(Number(v)));

function rlCount(lim) {
  return Object.values(lim || {}).filter((v) => v !== null && v !== undefined).length;
}

function rlControlHtml(ab, def) {
  const b = (ab && ab.route_limits) || {}, r = (def && def.route_limits) || {};
  const n = rlCount(b) + rlCount(r);
  const rows = RL_ROWS.map(([label, key, hi]) => `<tr><td>${label}</td>
      <td><input type="number" id="rlB_${key}" step="0.5" min="0" max="${hi}" value="${rlShow(b[key])}" placeholder="none" style="width:58px" onchange="rlSaveBoat()"></td>
      <td><input type="text" id="rlR_${key}" value="${rlShow(r[key])}" placeholder="boat's" style="width:58px" onchange="rlSaveRace()"${def && def.race_id ? "" : " disabled"}></td></tr>`).join("");
  return `<details class="rl-limits" style="display:inline-block;vertical-align:top"><summary title="Wind and waves the route keeps the boat out of. Blank = no limit.">Wind limits${n ? ` (${n})` : ""}</summary>
    <table class="legs" style="width:auto;margin-top:4px"><thead><tr><th></th><th>Boat</th><th>This race</th></tr></thead><tbody>${rows}</tbody></table>
    <div class="muted" style="font-size:11px">Upwind = wind forward of the beam. This race: a number, "off", or blank for the boat's. Gusts are not checked yet (no gust data).</div>
    <div class="muted" id="rlMsg" style="font-size:11px"></div></details>`;
}

// the column's limits → {key: value}, or null when one is out of range (then nothing is saved)
function rlCollect(prefix, race) {
  const out = {};
  for (const [, key, hi] of RL_ROWS) {
    const el = document.getElementById(prefix + key);
    const v = rlParse(el && el.value, hi, race);
    if (Number.isNaN(v)) return null;
    if (v !== null) out[key] = v;
  }
  return out;
}

function rlSay(t) { const m = document.getElementById("rlMsg"); if (m) m.textContent = t; }

async function rlPost(url, lim) {
  const res = await apiPost(url, { limits: Object.keys(lim).length ? lim : null });
  if (res && res.ok === false) {
    let d = "Not saved.";
    try { d = (await res.json()).detail || d; } catch (e) { /* keep the short one */ }
    rlSay(d);
    return null;
  }
  return res;
}

async function rlSaveBoat() {
  const lim = rlCollect("rlB_", false);
  if (!lim) { rlSay("Out of range. Not saved."); return; }
  if (!(await rlPost("/api/boats/" + encodeURIComponent(Opt.activeBoat) + "/route-limits", lim))) return;
  await reloadBoats(); renderGameplan();
}

async function rlSaveRace() {
  const lim = rlCollect("rlR_", true);
  if (!lim) { rlSay("Out of range. Not saved."); return; }
  if (!Opt.def || !Opt.def.race_id) return;
  if (!(await rlPost("/api/races/" + encodeURIComponent(Opt.def.race_id) + "/route-limits", lim))) return;
  // the race held in memory takes them too (the server keeps its own on other saves)
  if (Object.keys(lim).length) Opt.def.route_limits = lim; else delete Opt.def.route_limits;
  renderGameplan();
}

// Under the route: what the limits did, in a line (a broken one is already in the notes above)
function rlResultNote(r) {
  const lim = r && r.limits;
  if (!lim || !(lim.notes || []).length) return "";
  const warned = new Set(r.warnings || []);
  const lines = lim.notes.filter((t) => !warned.has(t));
  if (!lines.length) return "";
  return `<div class="muted rl-note" style="font-size:12px;margin:4px 0">Limits: ${lines.map(esc).join(" ")}</div>`;
}

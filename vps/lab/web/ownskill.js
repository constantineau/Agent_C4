/* Models vs our own wind log (#383). Server: app/ownskill.py (scores, store, pooling into the
   blend weights), the debrief's report.own_skill, GET/POST /api/model-skill/own.
   Two places call in:
     - the Debrief tab: ownSkillCard(report) — each model's error vs our logged wind, and whether
       this race counts toward the area's model weights (with leave out / put back);
     - Gameplan's Model skill panel: ownSkillRail(skill) — our log on/off for the area's weights.
   Uses app.js helpers (apiGet, apiPost, esc, attr, qhelp). */
"use strict";

// "1.2 kn light" / "about right"; + = the model had more wind
function osSpeed(b) {
  if (b == null) return "—";
  if (Math.abs(b) < 0.5) return "about right";
  return Math.abs(b).toFixed(1) + " kn " + (b > 0 ? "strong" : "light");
}
// "8° left" / "about right"; + = the model's wind was to the right of ours
function osDir(d) {
  if (d == null) return "—";
  if (Math.abs(d) < 3) return "about right";
  return Math.abs(Math.round(d)) + "° " + (d > 0 ? "right" : "left");
}

function osAgo(epoch) {
  if (!epoch) return "";
  const d = Math.max(0, (Date.now() / 1000 - epoch) / 86400);
  return d < 1 ? "today" : Math.round(d) + " d ago";
}

// Does this race count toward the area's model weights? One line + one button.
function osWeightRow(o) {
  const run = o.run;
  if (!o.trusted) return `<div class="muted" style="font-size:12px">Doesn't count toward model weights: the wind sensor wasn't checked.</div>`;
  if (!run) return `<div class="muted" style="font-size:12px">Not kept for model weights.</div>`;
  if (!run.enabled) {
    return `<div style="font-size:12px">Model weights here use shore stations only.
      <button class="mini" onclick="ownSkillSetArea('${attr(o.area_key)}', true, this)">Use our log too</button>
      ${qhelp("Our wind log can be off by a steady amount (sensor setup). For the weights, the offset every model shares is taken out first, and each model's own correction stays from the shore stations. One race counts for a little; many races at most half.")}</div>`;
  }
  return run.use
    ? `<div style="font-size:12px">Counts toward model weights here.
        <button class="mini" onclick="ownSkillUse(${Number(run.id)}, false, this)">Leave this race out</button></div>`
    : `<div style="font-size:12px">Left out of model weights.
        <button class="mini" onclick="ownSkillUse(${Number(run.id)}, true, this)">Put it back</button></div>`;
}

function ownSkillCard(r) {
  const o = (r && r.own_skill) || null;
  if (!o) return "";
  const notes = (o.notes || []).map((n) => `<div class="muted" style="font-size:11px">${esc(n)}</div>`).join("");
  if (!o.available) {
    return `<div class="card"><h3>Models vs our wind log</h3>
      <div class="muted" style="font-size:12px">${esc(o.note || "Not scored.")}</div>${notes}</div>`;
  }
  const rows = (o.models || []).map((m) => `<tr>
      <td>${esc(String(m.model).toUpperCase())}</td>
      <td>${esc(osSpeed(m.tws_bias_kn))}</td><td class="muted">${m.tws_rms_kn != null ? m.tws_rms_kn.toFixed(1) + " kn" : "—"}</td>
      <td>${esc(osDir(m.twd_bias_deg))}</td><td class="muted">${m.twd_rms_deg != null ? Math.round(m.twd_rms_deg) + "°" : "—"}</td>
      <td class="muted">${m.n}</td><td class="muted">${m.coverage != null ? Math.round(m.coverage * 100) + "%" : "—"}</td></tr>`).join("");
  const missing = (o.missing || []).length
    ? `<div class="muted" style="font-size:11px">No match: ${esc(o.missing.map((m) => String(m).toUpperCase()).join(", "))}.</div>` : "";
  return `<div class="card" id="ownSkillCard">
    <h3>Models vs our wind log <span class="muted" style="font-weight:400">— ${esc(String(o.hours))} h of log</span></h3>
    <div style="margin:4px 0">${(o.lines || []).map((l) => `<div>${esc(l)}</div>`).join("")}</div>
    <table class="fleet-tbl" style="margin-top:6px"><thead><tr>
      <th>Model</th><th title="Average speed error">Speed</th><th title="Typical speed error (RMS)">± kn</th>
      <th title="Average direction error">Direction</th><th title="Typical direction error (RMS)">± °</th>
      <th title="10-minute samples compared">n</th><th title="Share of the race compared">Covered</th></tr></thead>
      <tbody>${rows}</tbody></table>
    ${missing}
    <div class="muted" style="font-size:11px;margin-top:4px">${esc(o.source || "")}</div>
    ${notes}
    <div id="ownSkillWeight" style="margin-top:6px">${osWeightRow(o)}</div>
  </div>` + osRefreshSoon(o);
}

// A saved debrief carries the run's state from when it ran; the switch or a leave-out may have
// changed since (Codex on #459). Ask the server once per report, then repaint the weights line.
const OsAsked = new WeakSet();
function osRefreshSoon(o) {
  if (!o.run || !o.area_key || OsAsked.has(o)) return "";
  OsAsked.add(o);
  setTimeout(() => osRefresh(o), 0);
  return "";
}
async function osRefresh(o) {
  try {
    const res = await apiGet("/api/model-skill/own?area=" + encodeURIComponent(o.area_key));
    if (!res.ok) return;
    const st = await res.json();
    const run = (st.runs || []).find((x) => x.id === o.run.id);
    o.run = run ? { id: run.id, use: !!run.use, enabled: !!st.enabled } : null;
    const host = document.getElementById("ownSkillWeight");
    if (host) host.innerHTML = osWeightRow(o);
  } catch (e) { /* keep the saved state */ }
}

// the open debrief report, so a button can update its card in place
function osReport() { return (typeof Deb !== "undefined" && Deb.report) || null; }

async function ownSkillUse(id, use, btn) {
  if (btn) btn.disabled = true;
  try {
    const res = await apiPost("/api/model-skill/own", { run_id: id, use });
    if (!res.ok) throw new Error("server " + res.status);
    const o = (osReport() || {}).own_skill;
    if (o && o.run && o.run.id === id) o.run.use = use;
    const host = document.getElementById("ownSkillWeight");
    if (host && o) host.innerHTML = osWeightRow(o);
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = "Failed. Try again"; }
  }
}

async function ownSkillSetArea(area, on, btn) {
  if (btn) btn.disabled = true;
  try {
    const res = await apiPost("/api/model-skill/own", { area, enabled: on });
    if (!res.ok) throw new Error("server " + res.status);
    const o = (osReport() || {}).own_skill;
    if (o && o.run && o.area_key === area) o.run.enabled = on;
    const host = document.getElementById("ownSkillWeight");
    if (host && o && o.area_key === area) host.innerHTML = osWeightRow(o);
    const msg = document.getElementById("osRailMsg");
    if (msg) msg.textContent = on ? "On. Run the route again to use it." : "Off. Run the route again to drop it.";
    const rb = document.getElementById("osRailBtn");
    if (rb) { rb.textContent = on ? "Turn off" : "Turn on"; rb.setAttribute("onclick", `ownSkillSetArea('${attr(area)}', ${!on}, this)`); rb.disabled = false; }
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = "Failed. Try again"; }
  }
}

// Gameplan's Model skill panel: which skill the weights used, and our log's switch for the area.
function ownSkillRail(s) {
  const o = (s && s.own_skill) || null;
  if (!s || !s.venue_key || !o) return "";
  const kept = o.counted_runs || 0;
  const state = o.used
    ? `Our log: on · ${kept} race${kept === 1 ? "" : "s"}, ${o.hours || 0} h${o.newest ? ", newest " + esc(osAgo(o.newest)) : ""}`
    : o.enabled ? "Our log: on, no checked race here yet"
    : `Our log: off${o.runs ? ` · ${o.runs} race${o.runs === 1 ? "" : "s"} kept` : ""}`;
  return `<div style="font-size:11px;margin:6px 0">
    <b>Weights from:</b> ${esc(s.skill_source || "shore stations")}<br>
    ${state}
    <button class="mini" id="osRailBtn" onclick="ownSkillSetArea('${attr(s.venue_key)}', ${!o.enabled}, this)">${o.enabled ? "Turn off" : "Turn on"}</button>
    ${qhelp("Scores each model against the wind we logged in past races here (from the debrief). Only races where the wind sensor was checked count. Changes the weights only, never a model's correction.")}
    <span id="osRailMsg" class="muted"></span></div>`;
}

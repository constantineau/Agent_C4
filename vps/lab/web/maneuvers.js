/* Tacks and gybes (#375): every manoeuvre in the debriefed track, what it cost, and averages per
   side and per sail setup. Server: app/maneuvers.py, GET /api/debrief/maneuvers.
   Uses app.js helpers (apiGet, esc, qhelp). The Debrief tab calls manCard(report, Deb) while it
   paints; the card fills itself in when the answer arrives, without repainting the tab.

   For other views (replay map, strip chart): the last answer per recording is kept in
   ManData.byKey, and each answer is announced as a "c4:maneuvers" event on document with
   {key, race_id, recording, data}. Each manoeuvre has id, type, t, t_start, t_end, window,
   lat, lon, loss_s, loss_m, counted. */
"use strict";

// `gen` goes up on every manForget: an answer to a request sent before it is dropped (#400).
const ManData = { byKey: {}, pending: {}, ids: new WeakMap(), nextId: 1, gen: 0 };

// A new debrief report object (a run finished, a debrief opened) is a new version of the answer.
function manReportId(r) {
  if (!ManData.ids.has(r)) ManData.ids.set(r, ManData.nextId++);
  return ManData.ids.get(r);
}

// The key is per recording AND per track version (see manTarget): a replaced track is a new key.
function manKey(raceId, recording) { return (raceId == null ? "@norace" : raceId) + "|" + (recording == null ? "" : Math.round(recording)); }

// Which stored track the card is about: the open debrief's recording, else a loaded GPX/tracker
// track for the race. null = nothing to show. `sig` changes whenever the track or the debrief
// behind it does (a GPX replaced, a track fetched or removed, a debrief re-run), so an answer is
// never served for a track that has since changed (Codex on #396).
function manTrackSig(t) {
  // `revision` is the server's hash of every field the analysis reads (times, positions, the
  // instrument channels, the sail log, the trust sweep). An older server sends none: fall back to
  // hashing what the tab has (the polyline).
  return t && t.available
    ? [t.source, t.n, t.boat, t.matched_by, t.recording, t.revision || manFixHash(t.fixes)].join("~") : "none";
}
// A cheap hash of the polyline ([[lat, lon], …]): the fallback when no server revision is given.
function manFixHash(fixes) {
  if (!Array.isArray(fixes) || !fixes.length) return "0";
  const step = Math.max(1, Math.floor(fixes.length / 1000));
  let h = 5381;
  const add = (p) => {
    const str = Array.isArray(p) ? p.join(",") : String(p);
    for (let k = 0; k < str.length; k++) h = ((h * 33) ^ str.charCodeAt(k)) >>> 0;
  };
  for (let i = 0; i < fixes.length; i += step) add(fixes[i]);
  add(fixes[fixes.length - 1]);
  return h.toString(36);
}
// Drop every kept answer. The Debrief tab calls this after any track upload, fetch or removal,
// on top of the revision in the key. Requests still in flight are disowned: their answers are
// for the old track and must not refill the cache (#400).
function manForget() { ManData.byKey = {}; ManData.pending = {}; ManData.gen++; }

function manTarget(r, deb) {
  const t = (deb || {}).track;
  if (r && r.available) {
    const rec = (r.recording || {}).start_ts;
    const rsig = "r" + manReportId(r);
    if (r.no_race) return rec == null ? null : { raceId: null, recording: rec, sig: rsig };
    const rid = r.race_id || (deb || {}).raceId;
    // a debrief of the race's GPX/tracker track (no recording) reads the same stored file
    return rid ? { raceId: rid, recording: rec == null ? null : rec,
      sig: rsig + (rec == null ? "|" + manTrackSig(t) : "") } : null;
  }
  if (t && t.available && (deb || {}).raceId) {
    return { raceId: deb.raceId, recording: t.recording == null ? null : t.recording, sig: manTrackSig(t) };
  }
  return null;
}

function manUrl(tg) {
  const q = tg.raceId == null ? "no_race=1" : "race_id=" + encodeURIComponent(tg.raceId);
  return "/api/debrief/maneuvers?" + q + (tg.recording != null ? "&recording=" + encodeURIComponent(tg.recording) : "");
}

function manCard(r, deb) {
  const tg = manTarget(r, deb);
  if (!tg) return "";
  const key = manKey(tg.raceId, tg.recording) + "|" + (tg.sig || "");
  const have = ManData.byKey[key];
  if (!have && !ManData.pending[key]) manLoad(tg, key);
  return `<div class="card" id="manCard" data-key="${esc(key)}">${have ? manBody(have) : manShell('<div class="loading">Looking for tacks and gybes…</div>')}</div>`;
}

async function manLoad(tg, key) {
  ManData.pending[key] = true;
  const gen = ManData.gen;
  let d, failed = false;
  try {
    const res = await apiGet(manUrl(tg));
    if (res.ok === false) throw new Error("HTTP " + res.status);
    d = await res.json();
  } catch (e) {
    failed = true;
    d = { available: false, note: "Could not load tacks and gybes.", maneuvers: [] };
  }
  if (gen !== ManData.gen) return;     // forgotten while in flight: the next paint asks again
  delete ManData.pending[key];
  ManData.shown = { key, data: d };    // what the card shows now (a failure isn't kept below)
  // a failure is shown but not kept, so the next paint asks again
  if (!failed) ManData.byKey[key] = d;
  try {
    document.dispatchEvent(new CustomEvent("c4:maneuvers",
      { detail: { key, race_id: tg.raceId, recording: tg.recording, data: d } }));
  } catch (e) { /* no listeners is fine */ }
  const el = document.getElementById("manCard");
  if (el && el.dataset.key === key) el.innerHTML = manBody(d);
}

// The turns on the chart (#388, charttools.js): a dot each, bigger = more time lost.
function manShowOnChart(btn) {
  if (typeof ChartTools === "undefined") return;
  const card = btn && btn.closest ? btn.closest("#manCard") : null;
  const key = card ? card.dataset.key : null;
  const d = (key && ManData.byKey[key]) || (ManData.shown && ManData.shown.key === key ? ManData.shown.data : null);
  ChartTools.showStudy(ChartTools.manLayer(d, "Tacks and gybes"));
}

function manShell(inner) {
  return `<h3>Tacks and gybes <span class="fw-400 muted">— time lost per turn</span></h3>${inner}`;
}

const manF = (v, nd) => (v == null ? "—" : Number(v).toFixed(nd == null ? 0 : nd));
const manClock = (t) => new Date(t * 1000).toISOString().slice(11, 19) + "Z";
const manSide = (s) => (s === "port" ? "P" : "S");

function manAvgRow(label, g) {
  return `<tr><td>${label}</td><td>${g.n}</td><td><b>${manF(g.loss_s)}</b></td><td>${manF(g.loss_m)}</td>
    <td>${manF(g.recover_s)}</td><td>${manF(g.entry_kn, 1)} / ${manF(g.min_kn, 1)} / ${manF(g.exit_kn, 1)}</td></tr>`;
}

// Why no turn made the averages: unmeasured, or measured but unchecked / in an instrument fault.
function manNoneWhy(ms) {
  const measured = ms.filter((m) => m.loss_m != null);
  if (!measured.length) return "None of these turns could be measured.";
  const unchecked = measured.some((m) => (m.flags || []).includes("instruments not checked"));
  return unchecked
    ? "None of these turns are in the averages: the instrument check didn't run on this track. Losses are in the list below."
    : "None of these turns are in the averages: the instruments were faulty there. Losses are in the list below.";
}

function manBody(d) {
  if (!d || !d.available) return manShell(`<div class="placeholder">${esc((d && d.note) || "No track for this recording.")}</div>`);
  const ms = d.maneuvers || [];
  const s = d.summary || {};
  const warn = d.basis === "gps" || d.basis === "mixed" || (d.trust_checked === false && d.basis !== "none")
    ? `<div class="t-sm mb-6 banner warn">${esc(d.note || "Wind guessed from the track. Losses are rough.")}</div>`
    : (d.note ? `<div class="t-sm mb-6 muted">${esc(d.note)}</div>` : "");
  if (!ms.length) return manShell(warn || `<div class="placeholder">No tacks or gybes found.</div>`);
  const plural = { tack: "Tacks", gybe: "Gybes" };
  const avg = [];
  ["tack", "gybe"].forEach((k) => {
    const g = s[k];
    if (!g || !g.n) return;
    avg.push(manAvgRow(`<b>${plural[k]}</b>`, g));
    (s.groups || []).filter((x) => x.type === k && x.by === "side")
      .forEach((x) => avg.push(manAvgRow(`<span class="muted">onto ${esc(x.key)}</span>`, x)));
    const cfgs = (s.groups || []).filter((x) => x.type === k && x.by === "config");
    if (cfgs.length > 1 || (cfgs.length === 1 && cfgs[0].key)) {
      cfgs.forEach((x) => avg.push(manAvgRow(`<span class="muted">${esc(x.key || "sails not logged")}</span>`, x)));
    }
  });
  const left = (s.found || 0) - (s.counted || 0);
  const rows = ms.map((m) => `<tr${m.counted ? "" : ' class="muted"'}>
      <td>${manClock(m.t)}</td><td>${m.type === "tack" ? "Tack" : "Gybe"}</td>
      <td>${manSide(m.from_side)}→${manSide(m.to_side)}</td>
      <td><b>${manF(m.loss_s)}</b></td><td>${manF(m.loss_m)}</td>
      <td>${manF(m.entry_kn, 1)} / ${manF(m.min_kn, 1)} / ${manF(m.exit_kn, 1)}</td>
      <td>${manF(m.recover_s)}</td><td>${esc(m.config || "")}</td>
      <td class="t-sm">${esc((m.flags || []).join("; "))}</td></tr>`).join("");
  return manShell(`${warn}
    ${avg.length ? `<table class="fleet-tbl"><thead><tr><th></th><th>Count</th><th>Lost (s)</th><th>Lost (m)</th><th>Back to speed (s)</th><th>Speed in / low / out (kts)</th></tr></thead><tbody>${avg.join("")}</tbody></table>`
      : `<div class="placeholder">${esc(manNoneWhy(ms))}</div>`}
    ${left > 0 ? `<div class="t-sm mt-4 muted">${left} of ${s.found} not in the averages. See the notes below.</div>` : ""}
    <details class="mt-8"><summary>All ${ms.length} turns</summary>
      <table class="fleet-tbl"><thead><tr><th>Time</th><th>Type</th><th>Side</th><th>Lost (s)</th><th>Lost (m)</th><th>Speed in / low / out</th><th>Back to speed (s)</th><th>Sails</th><th>Note</th></tr></thead><tbody>${rows}</tbody></table>
    </details>
    ${typeof ChartTools !== "undefined" && ms.some((m) => m.lat != null && m.lon != null)
      ? `<div class="mt-8"><button class="ghost" onclick="manShowOnChart(this)">Show on chart</button></div>` : ""}
    <div class="t-sm mt-6 muted">Lost = distance to windward (or downwind) vs the steady speed before and after.
      ${qhelp("We compare the distance made toward the wind (away from it on a run) over about a minute around each turn with what the boat made sailing steady just before and just after. Lost (s) is how long it takes to sail that distance back. Back to speed: seconds from head to wind (or the gybe) until the boat is at 90% of its speed before the turn. Side: P→S is a tack or gybe from port onto starboard.")}</div>`);
}

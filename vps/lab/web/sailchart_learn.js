/* The sail chart from our own sailing (#501 part 4): the "From our sailing" panel under the sail
   chart editor. Steady stretches from the boat log, per sail; proposals to move a boundary or add
   ground, each with its evidence, Accept or Reject. Accept saves a NEW chart version (never a
   race's locked copy); Reject is remembered until the evidence grows.
   Server: app/sailchart_learn.py (maths: app/sailtests.py). The editor (sailchart.js) calls
   sclMount() after it paints, sclChartLayer() for the highlighted cells and sclDots() for the
   per-stretch dots. The pure helpers (scl*) are tested in tools/lab-web/sail_chart_learn.test.mjs. */

const SCL = { bid: null, data: null, sel: null, off: [], busy: false, msg: "", seq: 0 };

// minutes, plain: 95 s -> "2 min", 30 s -> "30 s"
function sclDur(s) {
  if (s == null) return "";
  return s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`;
}
// the recordings to ask for: null (all) when none is unticked
function sclRecordings(races, off) {
  const ok = (races || []).filter((r) => !r.skipped && r.recording != null);
  const on = ok.filter((r) => !(off || []).includes(r.recording)).map((r) => r.recording);
  return on.length === ok.length ? null : on;
}
// one line on what the look found and left out
function sclSummary(d) {
  if (!d || !d.built) return "Not looked yet.";
  const c = d.counts || {};
  const races = (d.races || []).filter((r) => !r.skipped);
  const taps = races.filter((r) => r.sail_taps > 0).length;
  const parts = [`${c.stretches || 0} steady stretches in ${races.length} race${races.length === 1 ? "" : "s"}`];
  if (taps < races.length) parts.push(`${races.length - taps} with no sail taps`);
  if (c.two_sails_one_slot) parts.push(`${c.two_sails_one_slot} left out: two jibs or two kites up`);
  return parts.join(". ") + ".";
}
// the evidence of one proposal, per sail: "J3: 5 stretches, 9 min, 100%"
function sclEvidence(p) {
  const ev = (p && p.proposal && p.proposal.evidence) || {};
  return ((p && p.proposal && p.proposal.sails) || []).filter((s) => ev[s]).map((s) =>
    `${s}: ${ev[s].n} stretches, ${sclDur(ev[s].seconds)}${ev[s].pct != null ? `, ${Math.round(ev[s].pct)}% of polar` : ""}`);
}
// what Accept would do to each sail, in words: ["J3: 4 cells added", "J2: 4 cells removed"]
function sclChangeLines(p) {
  const pv = (p && p.proposal && p.proposal.preview) || {};
  if (!pv.change) return [];
  return Object.entries(pv.change).map(([sail, c]) => {
    const parts = [];
    if ((c.added || []).length) parts.push(`${c.added.length} cell${c.added.length === 1 ? "" : "s"} added`);
    if ((c.lost || []).length) parts.push(`${c.lost.length} cell${c.lost.length === 1 ? "" : "s"} removed`);
    return `${sail}: ${parts.join(", ") || "redrawn"}`;
  });
}
// why Accept is off, or "" when it's on. Accept needs the change on the chart first (picked).
function sclBlock(p, sel, dirty) {
  const pv = (p && p.proposal && p.proposal.preview) || {};
  if (p.stale) return "The chart changed. Look again.";
  if (pv.problem) return pv.problem;
  if (!pv.change) return "Look again to see what it changes.";
  if (dirty) return "Save or undo your edits first.";
  if (p.id !== sel) return "Pick it to see the change on the chart.";
  return "";
}
// one proposal row; `dirty`: the editor has unsaved edits (accept would overwrite them)
function sclProposalHtml(p, sel, dirty) {
  const why = sclBlock(p, sel, dirty);
  const pv = (p.proposal && p.proposal.preview) || {};
  const change = p.id === sel && pv.change
    ? `<div class="scl-ch">${sclChangeLines(p).map((l) => `<span>${esc(l)}</span>`).join("")}
        <span class="muted">On the chart: blue added, red removed, dashed the new outline. Accept redraws ${esc(Object.keys(pv.change).join(" and "))} on the 5° × 2 kn grid.</span></div>` : "";
  return `<div class="scl-prop ${p.id === sel ? "sel" : ""}" data-pid="${p.id}" onclick="sclPick(${p.id})">
    <div class="scl-text">${esc(p.text)}</div>
    <div class="scl-ev">${sclEvidence(p).map((e) => `<span>${esc(e)}</span>`).join("")}</div>
    ${change}
    <div class="sc-row">
      ${pv.problem ? "" : `<button class="mini" onclick="event.stopPropagation();sclDecide(${p.id},'accept')" ${why ? `disabled title="${esc(why)}"` : ""}>Accept</button>`}
      <button class="mini ghost" onclick="event.stopPropagation();sclDecide(${p.id},'reject')">Reject</button>
      ${why ? `<span class="muted" style="font-size:12px">${esc(why)}</span>` : ""}
    </div></div>`;
}
function sclDecidedHtml(d) {
  const when = d.decided_at ? new Date(d.decided_at * 1000).toLocaleDateString() : "";
  const what = d.status === "applied" ? `Accepted, saved as v${d.applied_version}` : "Rejected";
  return `<div class="scl-done"><b>${what}</b> <span class="muted">${esc(when)}</span> · ${esc(d.text)}${d.decided_note ? ` <i>(${esc(d.decided_note)})</i>` : ""}</div>`;
}
function sclPanelHtml(d, st, dirty) {
  const races = ((d && d.races) || []);
  const raceRows = races.map((r) => r.skipped
    ? `<span class="muted" style="font-size:12px">${esc(r.name || "")}: not counted (${esc(r.skipped)})</span>`
    : `<label class="scl-race"><input type="checkbox" ${(st.off || []).includes(r.recording) ? "" : "checked"} ${st.busy ? "disabled" : ""} onchange="sclToggleRace(${r.recording})">
        ${esc(r.name || String(r.recording))} <span class="muted">${r.stretches || 0} stretches${r.sail_taps ? "" : ", no sail taps"}</span></label>`).join("");
  const props = (d && d.proposals) || [];
  const rules = (d && d.rules) || {};
  const propHtml = !d || !d.built ? "" : props.length
    ? props.map((p) => sclProposalHtml(p, st.sel, dirty)).join("")
    : `<div class="muted" style="font-size:13px">No changes to propose. A proposal needs ${rules.min_stretches || 3} stretches of each sail.</div>`;
  const done = ((d && d.decided) || []).slice(0, 5);
  return `<div class="sc-row"><h3 style="margin:0">From our sailing</h3><span class="sc-grow"></span>
      <button class="ghost" onclick="sclLook(false)" ${st.busy ? "disabled" : ""}>${d && d.built ? "Look again" : "Look at our sailing"}</button>
      ${d && d.built ? `<button class="ghost" onclick="sclLook(true)" ${st.busy ? "disabled" : ""} title="Read the boat log again">Read the log again</button>` : ""}
    </div>
    <div class="muted" style="font-size:12px;margin:4px 0 8px">Steady stretches of ${rules.min_seconds || 60} s or more, one sail set, no tack, gybe or sail change.</div>
    ${st.msg ? `<div class="sc-msg">${esc(st.msg)}</div>` : ""}
    ${d && d.error ? `<div class="sc-msg">${esc(d.error)}</div>` : ""}
    ${((d && d.notes) || []).map((n) => `<div class="sc-msg">${esc(n)}</div>`).join("")}
    <div style="font-size:13px;margin-bottom:6px">${esc(sclSummary(d))}</div>
    ${raceRows ? `<div class="sc-row scl-races">${raceRows}</div>` : ""}
    ${propHtml}
    ${done.length ? `<div class="scl-hist"><div class="muted" style="font-size:12px">Decided</div>${done.map(sclDecidedHtml).join("")}</div>` : ""}`;
}
function sclBox([a0, a1, t0, t1], cls) {
  const x = scX(Math.max(a0, SCD.A0)), w = scX(Math.min(a1, SCD.A1)) - x;
  const y = scY(Math.min(t1, SCD.T1)), h = scY(Math.max(t0, SCD.T0)) - y;
  return w > 0 && h > 0 ? `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${w.toFixed(1)}" height="${h.toFixed(1)}" class="${cls}"/>` : "";
}
// proposal `p` on the editor's chart: its evidence cells, then the WHOLE change Accept would make
// (cells added, cells removed, the redrawn outline). scX/scY are the editor's.
function sclRects(p) {
  const cells = (p && p.proposal && p.proposal.cells) || [];
  const pv = (p && p.proposal && p.proposal.preview) || {};
  let out = cells.map((c) => sclBox(c, "scl-cell")).join("");
  for (const c of Object.values(pv.change || {})) {
    out += (c.added_boxes || []).map((b) => sclBox(b, "scl-add")).join("");
    out += (c.lost_boxes || []).map((b) => sclBox(b, "scl-lost")).join("");
    if ((c.polygon || []).length > 2) out += `<polygon points="${scPts(c.polygon)}" class="scl-new"/>`;
  }
  return out;
}
// one dot per stretch: [{twa, tws, sail, r}], bigger for a longer stretch; null before a look
function sclDotsOf(d) {
  if (!d || !d.built || !Array.isArray(d.stretches) || !d.stretches.length) return null;
  return d.stretches.filter((s) => Number.isFinite(s.twa) && Number.isFinite(s.tws)).map((s) => ({
    twa: s.twa, tws: s.tws, sail: s.sail || null, r: Math.min(7, 3 + (s.seconds || 60) / 100),
  }));
}

/* ---------------------------------------------------------------- the editor's hooks */
function sclDots() { return SCL.bid === SCs.bid ? sclDotsOf(SCL.data) : null; }
function sclChartLayer() {
  if (SCL.bid !== SCs.bid || !SCL.data || SCL.sel == null) return "";
  const p = (SCL.data.proposals || []).find((x) => x.id === SCL.sel);
  return p ? sclRects(p) : "";
}
function sclMount() {
  sclStyle();
  const el = document.getElementById("scLearn");
  if (!el) return;
  if (SCL.bid !== SCs.bid) { SCL.bid = SCs.bid; SCL.data = null; SCL.sel = null; SCL.off = []; SCL.msg = ""; sclLoad(); }
  el.innerHTML = sclPanelHtml(SCL.data, SCL, typeof scDirty === "function" && scDirty());
}
function sclRepaint() {
  const el = document.getElementById("scLearn");
  if (el) el.innerHTML = sclPanelHtml(SCL.data, SCL, typeof scDirty === "function" && scDirty());
  if (typeof scPaintChart === "function") scPaintChart();
}
// Every load and look takes a ticket; an answer whose ticket a newer request has replaced is
// dropped, so a slow answer for races since unticked can't overwrite a newer one.
function sclTicket() { SCL.seq += 1; return SCL.seq; }
function sclCurrent(ticket, bid) { return ticket === SCL.seq && bid === SCL.bid; }
async function sclLoad() {
  const bid = SCL.bid, t = sclTicket();
  let data;
  try {
    const r = await apiGet(`/api/boats/${encodeURIComponent(bid)}/sail-chart/learn`);
    const j = await r.json();
    data = r.ok ? j : { error: j.detail || "Couldn't load." };
  } catch (e) { data = { error: "Couldn't load: " + (e.message || e) }; }
  if (!sclCurrent(t, bid)) return;
  SCL.data = data;
  if (!stale("sailchart")) sclRepaint();
}
async function sclLook(refresh) {
  const bid = SCL.bid, t = sclTicket();
  SCL.busy = true; SCL.msg = refresh ? "Reading the boat log… about 30 s." : "Looking…"; sclRepaint();
  let data = null, msg = "";
  try {
    const body = { recordings: sclRecordings((SCL.data || {}).races, SCL.off), refresh: !!refresh };
    const r = await apiPost(`/api/boats/${encodeURIComponent(bid)}/sail-chart/learn`, body);
    const j = await r.json();
    if (r.ok) data = j; else msg = j.detail || "Couldn't look.";
  } catch (e) { msg = "Couldn't look: " + (e.message || e); }
  if (!sclCurrent(t, bid)) return;               // a newer look owns the panel now
  SCL.busy = false; SCL.msg = msg;
  if (data) { SCL.data = data; SCL.sel = ((data.proposals || [])[0] || {}).id ?? null; }
  if (!stale("sailchart")) sclRepaint();
}
function sclPick(pid) { SCL.sel = SCL.sel === pid ? null : pid; sclRepaint(); }
function sclToggleRace(rec) {
  if (SCL.busy) return;                          // the boxes are off while a look runs
  SCL.off = SCL.off.includes(rec) ? SCL.off.filter((x) => x !== rec) : SCL.off.concat([rec]);
  sclLook(false);
}
async function sclDecide(pid, what) {
  const note = what === "reject" ? (prompt("Why not? (optional)") ?? null) : "";
  if (note === null) return;
  try {
    const r = await apiPost(`/api/sail-chart/proposals/${pid}/${what}`, { note });
    let j = {};
    try { j = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) { SCL.msg = j.detail || "Not done."; return sclRepaint(); }
    SCL.sel = null;
    if (what === "accept") {
      await scLoad(SCs.bid);                       // the editor shows the new version
      SCs.msg = j.note || "Saved."; if (typeof scPaint === "function") scPaint();
    }
    SCL.msg = what === "accept" ? (j.note || "Saved.") : "Rejected. It comes back only with more evidence.";
    await sclLoad();
  } catch (e) { SCL.msg = "Not done: " + (e.message || e); sclRepaint(); }
}
function sclStyle() {
  if (typeof document === "undefined" || document.getElementById("sclStyle")) return;
  const s = document.createElement("style");
  s.id = "sclStyle";
  s.textContent = `.sc-learn { margin-top: 14px; }
.scl-races { margin: 4px 0 10px; font-size: 13px; }
.scl-race { display: inline-flex; gap: 6px; align-items: center; }
.scl-prop { border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; margin: 8px 0; cursor: pointer; }
.scl-prop.sel { outline: 2px solid var(--cyan); }
.scl-text { font-size: 14px; margin-bottom: 4px; }
.scl-ev { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; color: var(--muted); margin-bottom: 6px; }
.scl-hist { margin-top: 10px; font-size: 12px; }
.scl-done { margin: 3px 0; }
.scl-ch { display: flex; flex-direction: column; gap: 2px; font-size: 12px; margin-bottom: 6px; }
.scl-cell { fill: none; stroke: var(--cyan); stroke-width: 1; stroke-dasharray: 2 2; pointer-events: none; }
.scl-add { fill: #36b9d6; fill-opacity: .45; stroke: #36b9d6; stroke-width: 1.5; pointer-events: none; }
.scl-lost { fill: #e04a5a; fill-opacity: .45; stroke: #e04a5a; stroke-width: 1.5; pointer-events: none; }
.scl-new { fill: none; stroke: #fff; stroke-width: 2; stroke-dasharray: 6 4; pointer-events: none; }`;
  document.head.appendChild(s);
}

/* Router check (#418): past races routed blind on the weather known at the gun, vs the times
   sailed. Shows the last run: each race, sailed vs routed, the error, and the spread over all of
   them (the Study card's tie threshold comes from that spread). Server: app/valsuite.py,
   GET /api/valsuite, POST /api/valsuite/run (a background job; the nightly runs the same thing).
   Uses app.js helpers at run time (apiGet, apiPost, esc, qhelp, stale). */
"use strict";

const Valsuite = (function () {
  const V = { data: null, running: false, jobId: null, msg: "" };

  function fmtH(h) {
    if (h == null) return "–";
    const m = Math.round(h * 60);
    return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}`;
  }
  function fmtMin(m) {
    if (m == null) return "–";
    const r = Math.round(m);
    return (r > 0 ? "+" : r < 0 ? "−" : "") + Math.abs(r) + " min";
  }
  function fmtPct(p) {
    if (p == null) return "–";
    return (p > 0 ? "+" : p < 0 ? "−" : "") + Math.abs(p).toFixed(1) + "%";
  }
  function fmtWhen(epoch) {
    if (!epoch) return "–";
    return new Date(epoch * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }
  const SOURCE = { fleet: "Fleet", own: "Us" };

  // one plain line on the spread
  function summaryText(s) {
    if (!s || !s.n) return "No races compared yet.";
    const parts = [`${s.n} race${s.n === 1 ? "" : "s"} compared.`];
    if (s.spread_pct != null) parts.push(`Range ±${s.spread_pct.toFixed(1)}%.`);
    if (s.bias_pct != null) parts.push(s.bias_pct < 0
      ? `Routes are ${Math.abs(s.bias_pct).toFixed(1)}% faster than boats sail (typical).`
      : `Routes are ${s.bias_pct.toFixed(1)}% slower than boats sail (typical).`);
    return parts.join(" ");
  }

  // our own races: the only spread that sets the Study tie (the fleet's holds crew speed)
  function ownText(o) {
    if (!o || (o.n || 0) < 3 || o.spread_pct == null)
      return `Our races: ${(o && o.n) || 0}. Too close to call stays at the default 5 min until 3 are checked.`;
    return `Our races: ${o.n}, range ±${o.spread_pct.toFixed(1)}%. Routes closer than this are too close to call (at most 3% of the route).`;
  }

  // re-routes that didn't go through, so stale routes aren't mistaken for today's router
  function refreshHtml(refreshed, esc) {
    const items = [];
    (refreshed || []).forEach((r) => {
      if (r.note) items.push(`<li>${esc(r.race)}: ${esc(r.note)}</li>`);
      (r.failed || []).forEach((f) => items.push(`<li>${esc(r.race)} · ${esc(f.boat || "")}: ${esc(f.note || "")}</li>`));
    });
    return items.length ? `<details class="vc-skip" open><summary>Re-route problems (${items.length})</summary>
      <div class="muted">These keep their older route.</div><ul>${items.join("")}</ul></details>` : "";
  }

  function resultsHtml(last, esc) {
    if (!last) return '<div class="muted">No results yet. Run the check.</div>';
    const s = last.summary || {};
    const rows = (last.cases || []).map((c) => `<tr>
        <td>${esc(SOURCE[c.source] || c.source)}</td><td>${esc(c.race)}</td><td>${esc(c.boat || "")}</td>
        <td class="num">${fmtH(c.sailed_h)}</td><td class="num">${fmtH(c.routed_h)}</td>
        <td class="num">${fmtMin(c.error_min)}</td><td class="num">${fmtPct(c.error_pct)}</td></tr>`).join("");
    const skipped = (last.skipped || []).map((k) =>
      `<li>${esc(SOURCE[k.source] || k.source)} · ${esc(k.race)}${k.boat ? " · " + esc(k.boat) : ""}: ${esc(k.note || "")}</li>`).join("");
    return `<div class="vc-sum"><b>${esc(summaryText(s))}</b>
        ${s.p10_pct != null ? `<span class="muted">Most fall between ${fmtPct(s.p10_pct)} and ${fmtPct(s.p90_pct)}.</span>` : ""}
        <span>${esc(ownText(last.summary_own))}</span>
        <span class="muted">The fleet's range includes crew speed, so it doesn't set "too close to call".</span>
        <span class="muted">Ran ${esc(fmtWhen(last.ran_at))}.</span></div>
      ${refreshHtml(last.refreshed, esc)}
      ${rows ? `<div class="vc-scroll"><table class="vc-table">
        <thead><tr><th>From</th><th>Race</th><th>Boat</th><th class="num">Sailed</th><th class="num">Routed</th>
        <th class="num">Error</th><th class="num">%</th></tr></thead><tbody>${rows}</tbody></table></div>` : ""}
      ${skipped ? `<details class="vc-skip"><summary>Left out (${(last.skipped || []).length})</summary><ul>${skipped}</ul></details>` : ""}`;
  }

  function pageHtml(esc, qhelp) {
    const d = V.data || {};
    return `<div class="card vc"><h3>Route vs real races</h3>
      <div class="t-sm muted">Past races routed on the forecast known at the gun, against the times sailed.
        ${qhelp("The route never sees the track. Fleet boats use their ORC polar; our own recordings use the active boat. Our races' range sets \"too close to call\": two routes closer than that can't be told apart. Runs nightly.")}</div>
      <div style="margin:8px 0"><button class="primary" ${V.running ? "disabled" : ""} onclick="Valsuite.run()">${V.running ? "Running…" : "Run now"}</button>
        <span class="muted vc-msg">${esc(V.msg || "")}</span></div>
      ${resultsHtml(d.last, esc)}
    </div>`;
  }

  async function render() {
    const view = document.getElementById("view");
    if (!V.data) view.innerHTML = '<div class="loading">Loading…</div>';
    try {
      V.data = await (await apiGet("/api/valsuite" + (V.jobId ? "?job_id=" + V.jobId : ""))).json();
    } catch (e) { V.data = V.data || {}; V.msg = "Couldn't load the results."; }
    if (stale("router")) return;
    const job = (V.data && V.data.job) || {};
    if (job.state === "running" && !V.running) { V.running = true; poll(); }
    paint();
  }

  function paint() {
    if (stale("router")) return;
    document.getElementById("view").innerHTML = pageHtml(esc, qhelp);
  }

  async function run() {
    V.msg = "";
    try {
      const r = await (await apiPost("/api/valsuite/run", { refresh: true })).json();
      if (!r.ok) { V.msg = r.note || "Couldn't start."; paint(); return; }
      V.jobId = r.job_id; V.running = true; V.msg = "Started.";
      paint(); poll();
    } catch (e) { V.msg = "Couldn't start."; paint(); }
  }

  async function poll() {
    while (V.running) {
      await new Promise((ok) => setTimeout(ok, 5000));
      try {
        V.data = await (await apiGet("/api/valsuite" + (V.jobId ? "?job_id=" + V.jobId : ""))).json();
      } catch (e) { continue; }
      const job = V.data.job || {};
      if (job.state === "running") {
        const p = job.progress || [];
        V.msg = p.length ? p[p.length - 1] : "Running…";
      } else {
        V.running = false;
        V.msg = job.state === "error" ? (job.error || "Failed.")
          : (job.result && job.result.ok === false) ? (job.result.note || "Didn't run.") : "Done.";
      }
      paint();
    }
  }

  return { render, run, resultsHtml, summaryText, ownText, refreshHtml, fmtH, fmtMin, fmtPct, V };
})();

function renderValsuite() { return Valsuite.render(); }

if (typeof module !== "undefined" && module.exports) module.exports = Valsuite;

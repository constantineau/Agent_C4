/* The sail chart's sails on other Lab screens (#544). The Sail chart tab holds the one sail chart;
   other screens take each sail's colour and order from it: the Polar tab's curves and legend, and
   the Boat model card's read-only view of the chart. A sail not on the chart keeps the Lab's
   per-family colour (app.js). Server: GET /api/boat-model (the active boat's chart, read only).
   Pure helpers + a tiny loader; app.js calls them at run time. */
"use strict";

const ChartSails = (function () {
  const key = (n) => String(n == null ? "" : n).trim().toUpperCase();

  // [{name, color}] in chart order, from a /api/boat-model answer (or a chart)
  function fromModel(m) {
    const c = (m && m.chart) || m || {};
    return (c.sails || []).filter((s) => s && s.name).map((s) => ({ name: String(s.name), color: s.color || null }));
  }
  function indexOf(name, sails) {
    const k = key(name);
    return (sails || []).findIndex((s) => key(s.name) === k);
  }
  // the chart's colour for a sail, or null (not on the chart)
  function colorOf(name, sails) {
    const i = indexOf(name, sails);
    return i >= 0 && /^#[0-9a-fA-F]{6}$/.test(sails[i].color || "") ? sails[i].color : null;
  }
  // A sail config's place ("J1", "J1+SS"): its first sail's place on the chart, single sails before
  // sets. A first sail not on the chart goes after every charted one, by `famRank` (its family's
  // place in the Lab's own order). → a number to sort by (lower first).
  function configRank(cfg, sails, famRank) {
    if (!cfg || cfg === "—") return 1e6;
    const parts = String(cfg).split("+"), n = Math.min(parts.length, 9);
    const i = indexOf(parts[0], sails);
    if (i >= 0) return i * 10 + n;
    const f = typeof famRank === "function" ? famRank(parts[0]) : 0;
    return ((sails || []).length + Math.max(0, f)) * 10 + n;
  }

  const fmt = (x) => (x == null ? "?" : String(Math.round(Number(x) * 10) / 10));
  // "0–10 kn, 30–90°" from a sail's ranges
  function rangeText(s) {
    if (!s || s.tws_min == null) return "";
    return `${fmt(s.tws_min)}–${fmt(s.tws_max)} kn, ${fmt(s.twa_min)}–${fmt(s.twa_max)}°`;
  }

  // The chart as a small read-only picture: TWA across (0–180°), TWS up. `esc` escapes text.
  function miniSvg(chart, esc) {
    const sails = (chart && chart.sails) || [];
    if (!sails.length) return "";
    const W = 360, H = 170, L = 38, B = 22, T = 8, R = 10;
    let top = 0;
    sails.forEach((s) => (s.polygon || []).forEach((p) => { top = Math.max(top, Number(p[1]) || 0); }));
    top = Math.max(10, Math.ceil(top / 10) * 10);
    const x = (a) => L + (Math.max(0, Math.min(180, a)) / 180) * (W - L - R);
    const y = (t) => H - B - (Math.max(0, Math.min(top, t)) / top) * (H - B - T);
    const shapes = sails.map((s) => {
      const pts = (s.polygon || []).map((p) => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ");
      const col = /^#[0-9a-fA-F]{6}$/.test(s.color || "") ? s.color : "#8899a6";
      return `<polygon points="${pts}" fill="${col}" fill-opacity="0.3" stroke="${col}" stroke-width="1.2"><title>${esc(s.name)}</title></polygon>`;
    }).join("");
    // the end labels sit inside the frame (the last one ends at the right edge, never clipped)
    const anchor = (a) => (a === 0 ? "start" : a === 180 ? "end" : "middle");
    const ax = [0, 45, 90, 135, 180].map((a) => `<text x="${x(a)}" y="${H - 5}" text-anchor="${anchor(a)}">${a}°</text>`).join("")
      + [0, top / 2, top].map((t) => `<text x="${L - 4}" y="${y(t) + 5}" text-anchor="end">${t}</text>`).join("");
    return `<svg class="bm-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Sail chart: wind angle across, wind speed up" style="width:100%;max-width:420px;height:auto;font-size:14px;fill:currentColor">
      <rect x="${L}" y="${T}" width="${W - L - R}" height="${H - B - T}" fill="none" stroke="currentColor" stroke-opacity="0.25"></rect>
      ${shapes}${ax}</svg>`;
  }

  // The Boat model card's chart section: the picture, each sail's colour and ranges, a link to edit.
  function cardHtml(m, esc) {
    const c = m && m.chart;
    if (!c || !(c.sails || []).length) {
      return `<h4>Sail chart</h4><div class="t-sm muted">${esc((m && m.note) || "No sail chart for this boat yet.")} <a href="#sailchart">Open Sail chart</a></div>`;
    }
    const rows = c.sails.map((s) => `<li><span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${/^#[0-9a-fA-F]{6}$/.test(s.color || "") ? s.color : "#8899a6"};margin-right:6px"></span><b>${esc(s.name)}</b> <span class="muted">${esc(rangeText(s))}</span></li>`).join("");
    return `<h4>Sail chart <span class="fw-400 muted">${esc(c.label || "")}</span></h4>
      <div class="t-sm mb-6 muted">Read only here. Edit it in <a href="#sailchart">Sail chart</a>.</div>
      ${miniSvg(c, esc)}
      <ul class="t-sm bm-chart-sails" style="list-style:none;padding:0;margin:6px 0">${rows}</ul>`;
  }

  // the active boat's chart sails, fetched fresh (the chart may have changed in Sail chart)
  async function load(apiGet) {
    try {
      const r = await apiGet("/api/boat-model");
      return r.ok ? fromModel(await r.json()) : [];
    } catch (e) { return []; }
  }

  return { fromModel, indexOf, colorOf, configRank, rangeText, miniSvg, cardHtml, load };
})();

if (typeof module !== "undefined" && module.exports) module.exports = ChartSails;

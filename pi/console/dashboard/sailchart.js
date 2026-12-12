/* The race-locked sail chart on the iPad (#501 part 2). View only: the chart is drawn and locked
   in the Lab and comes aboard with the Deploy push; the engine serves it with the live wind
   (averaged) and the chart's advice at GET /sail/chart (vps/agent/app/sailchart_aboard.py, the
   advice itself in shared/sail_chart.py so the agent can reuse it).

   This file turns that answer into
     - the chart: one see-through shape per sail on TWA 30-180 x TWS 0-40, the set sail drawn
       strongest, the sails in range lit, the rest dim; a dot with crosshairs at the live wind
       (grey at the last place when there is no live wind);
     - the sail buttons' state: lit (in range now) or dim (out of range), for chart sails only;
     - the advice line and the footer.
   With no chart aboard every function returns nothing, and the buttons are exactly as before.
   Loaded by index.html ahead of dashboard.js (window.C4SailChart) and required by
   pi/console/test_sailchart.js under node. Pure: no DOM. */
(function (root) {
  "use strict";

  const W = 600, H = 400, PADL = 34, PADB = 24, PADT = 8, PADR = 20;
  /* The axes: at least TWA 30-180 x TWS 0-40 (a typical chart, as the Lab draws it), widened to
     the chart's own shapes (TWA from 0, TWS to 60) and to the wind shown, so nothing is clamped
     flat against an edge. TWA steps of 10 deg, TWS of 4 kn. */
  function axes(v, dot) {
    let a0 = 30, t1 = 40;
    const see = (a, t) => {
      if (num(a)) a0 = Math.min(a0, Math.max(0, Math.floor(a / 10) * 10));
      if (num(t)) t1 = Math.max(t1, Math.ceil(t / 4) * 4);
    };
    (((v || {}).chart || {}).sails || []).forEach((sl) => (sl.polygon || []).forEach((p) => see(p[0], p[1])));
    if (dot) see(dot.twa, dot.tws);
    const A0 = a0, A1 = 180, T0 = 0, T1 = Math.min(t1, 100);
    return {
      a0: A0, a1: A1, t0: T0, t1: T1,
      X: (a) => PADL + (Math.max(A0, Math.min(A1, a)) - A0) * (W - PADL - PADR) / (A1 - A0),
      Y: (t) => H - PADB - (Math.max(T0, Math.min(T1, t)) - T0) * (H - PADB - PADT) / (T1 - T0),
    };
  }
  const num = (v) => typeof v === "number" && isFinite(v);
  const COLOR = /^#[0-9a-fA-F]{6}$/;

  function esc(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function has(v) { return !!(v && v.available && v.chart && Array.isArray(v.chart.sails) && v.chart.sails.length); }
  const up = (s) => String(s || "").trim().toUpperCase();
  function sets(v) {
    const a = (v && v.advice) || {};
    return { lit: new Set((a.lit || []).map(up)), set: up(a.set), names: new Set(v.chart.sails.map((s) => up(s.name))) };
  }

  /* "lit" | "dim" | "" for one sail button: "" when the sail is not on the chart, there is no chart,
     or there is no live wind (nothing to judge: the button looks as it always did). */
  function chipState(v, name) {
    if (!has(v) || !(v.wind && v.wind.live)) return "";
    const s = sets(v);
    const n = up(name);
    if (!s.names.has(n)) return "";
    return s.lit.has(n) ? "lit" : "dim";
  }

  /* {text, cls}: the advice line ("" with no chart). cls: "warn" (amber), "ok", or "none" (grey). */
  function advice(v) {
    if (!has(v)) return { text: "", cls: "" };
    const a = v.advice || {};
    if (!(v.wind && v.wind.live)) return { text: "No live wind", cls: "none" };
    return { text: a.line || "", cls: a.level === "warn" ? "warn" : a.level === "ok" ? "ok" : "none" };
  }

  function footer(v) {
    if (!has(v)) return "";
    return (v.label || ("Chart v" + v.chart.version)) + " · View only. Edit in the Lab.";
  }

  function centroid(p) {
    let x = 0, y = 0;
    p.forEach((q) => { x += q[0]; y += q[1]; });
    return [x / p.length, y / p.length];
  }

  /* The chart as SVG. `last` = {tws, twa} where the dot was last seen (drawn grey with no live
     wind), or null. */
  function svg(v, last) {
    if (!has(v)) return "";
    const s = sets(v);
    const live = !!(v.wind && v.wind.live && num(v.wind.tws) && num(v.wind.twa));
    const dot = live ? { tws: v.wind.tws, twa: v.wind.twa } : (last && num(last.tws) && num(last.twa) ? last : null);
    const ax = axes(v, dot), X = ax.X, Y = ax.Y, TWA0 = ax.a0, TWA1 = ax.a1, TWS0 = ax.t0, TWS1 = ax.t1;
    const lblEvery = TWS1 > 40 ? 8 : 4;
    let out = `<svg class="sc-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Sail chart">`;
    // grid + labels: TWA every 10 deg (labelled every 30), TWS every 4 kn
    for (let a = TWA0; a <= TWA1; a += 10) {
      out += `<line class="sc-grid" x1="${X(a).toFixed(1)}" y1="${Y(TWS1).toFixed(1)}" x2="${X(a).toFixed(1)}" y2="${Y(TWS0).toFixed(1)}"/>`;
      if (a % 30 === 0) out += `<text class="sc-lbl" x="${X(a).toFixed(1)}" y="${H - 6}" text-anchor="middle">${a}°</text>`;
    }
    for (let t = TWS0; t <= TWS1; t += 4) {
      out += `<line class="sc-grid" x1="${X(TWA0).toFixed(1)}" y1="${Y(t).toFixed(1)}" x2="${X(TWA1).toFixed(1)}" y2="${Y(t).toFixed(1)}"/>`;
      if (t % lblEvery === 0) out += `<text class="sc-lbl" x="${PADL - 5}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end">${t}</text>`;
    }
    // the set sail last, so it is drawn on top
    const order = v.chart.sails.slice().sort((p, q) => (up(p.name) === s.set) - (up(q.name) === s.set));
    const names = [];
    order.forEach((sl) => {
      if (!Array.isArray(sl.polygon) || sl.polygon.length < 3) return;
      const n = up(sl.name);
      const isSet = n === s.set && s.set !== "";
      const st = !live ? (isSet ? "set" : "dim") : isSet ? "set" : s.lit.has(n) ? "lit" : "dim";
      const col = COLOR.test(sl.color || "") ? sl.color : "#888888";
      const pts = sl.polygon.map((p) => X(p[0]).toFixed(1) + "," + Y(p[1]).toFixed(1)).join(" ");
      out += `<polygon class="sc-shape ${st}" points="${pts}" fill="${col}" stroke="${col}"/>`;
      const c = centroid(sl.polygon);
      names.push(`<text class="sc-name ${st}" x="${X(c[0]).toFixed(1)}" y="${(Y(c[1]) + 6).toFixed(1)}" text-anchor="middle">${esc(sl.name)}</text>`);
    });
    out += names.join("");
    if (dot) {
      const x = X(dot.twa).toFixed(1), y = Y(dot.tws).toFixed(1);
      const cls = live ? "sc-live" : "sc-live stale";
      out += `<g class="${cls}"><line class="sc-cross" x1="${x}" y1="${Y(TWS1).toFixed(1)}" x2="${x}" y2="${Y(TWS0).toFixed(1)}"/>`
        + `<line class="sc-cross" x1="${X(TWA0).toFixed(1)}" y1="${y}" x2="${X(TWA1).toFixed(1)}" y2="${y}"/>`
        + `<circle class="sc-halo" cx="${x}" cy="${y}" r="16"/><circle class="sc-dot" cx="${x}" cy="${y}" r="8"/></g>`;
    }
    return out + "</svg>";
  }

  /* "12.5 kn" / "45°" for the header, "—" with no live wind */
  function windText(v) {
    const w = (v && v.wind) || {};
    if (!w.live || !num(w.tws) || !num(w.twa)) return { tws: "—", twa: "—" };
    return { tws: (Math.round(w.tws * 2) / 2) + " kn", twa: Math.round(w.twa) + "°" };
  }

  const api = { has: has, chipState: chipState, advice: advice, footer: footer, svg: svg, windText: windText, axes: axes };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.C4SailChart = api;
})(typeof window !== "undefined" ? window : this);

/* chartread.js — what the chart reads out (redesign U2 part b, #372).

   The numbers under the chart: the boat on the route at the route time (time, speed, TWS, TWD,
   TWA, sail, distance and time to the next mark), a scale bar, and the pointer (lat/lon, plus the
   forecast wind there when the route has a wind grid). The top bar's forecast time slider and the
   model ages come from the same route result.

   Plain functions on the optimizer result, no DOM: node tests load this file
   (tools/lab-web/chart_read.test.mjs). shell.js draws them. */
"use strict";

const ChartRead = (function () {
  const NM = 1852;
  const rad = (d) => (d * Math.PI) / 180;
  const deg = (r) => (r * 180) / Math.PI;
  const wrap360 = (d) => ((d % 360) + 360) % 360;
  // Longitudes across the dateline (#438-#443): -180..180, and the short way from a to b.
  const wrapLon = (lon) => { const w = ((lon + 180) % 360 + 360) % 360 - 180; return w === -180 && lon > 0 ? 180 : w; };
  const dLon = (a, b) => wrapLon(b - a);

  function distNm(a, b) {
    const p1 = rad(a.lat), p2 = rad(b.lat), dp = p2 - p1, dl = rad(b.lon - a.lon);
    const h = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
    return (2 * 6371000 * Math.asin(Math.min(1, Math.sqrt(h)))) / NM;
  }
  function bearing(a, b) {
    const p1 = rad(a.lat), p2 = rad(b.lat), dl = rad(b.lon - a.lon);
    return wrap360(deg(Math.atan2(Math.sin(dl) * Math.cos(p2),
      Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl))));
  }

  // 44°02.1′N 82°31.4′W
  function fmtLatLon(lat, lon) {
    const one = (v, pos, neg, w) => {
      const a = Math.abs(v); let d = Math.floor(a); let m = Math.round((a - d) * 600) / 10;
      if (m >= 60) { d += 1; m = 0; }
      return String(d).padStart(w, "0") + "°" + m.toFixed(1).padStart(4, "0") + "′" + (v < 0 ? neg : pos);
    };
    if (lat == null || lon == null || !isFinite(lat) || !isFinite(lon)) return "";
    const lo = ((lon + 540) % 360) - 180;                      // a map panned past the dateline
    return one(lat, "N", "S", 2) + " " + one(lo, "E", "W", 3);
  }
  const fmtDeg = (d) => String(Math.round(wrap360(d)) % 360).padStart(3, "0") + "°";

  // The path segment around time t: {i, f} with t between path[i].t and path[i+1].t, f in [0, 1].
  function segAt(path, t) {
    if (!path || path.length < 2 || t == null) return null;
    if (t <= path[0].t) return { i: 0, f: 0 };
    const n = path.length;
    if (t >= path[n - 1].t) return { i: n - 2, f: 1 };
    let lo = 0, hi = n - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (path[m].t <= t) lo = m; else hi = m; }
    const dt = path[hi].t - path[lo].t;
    return { i: lo, f: dt > 0 ? (t - path[lo].t) / dt : 0 };
  }
  function posAt(path, t) {
    const s = segAt(path, t);
    if (!s) return null;
    const a = path[s.i], b = path[s.i + 1];
    return { lat: a.lat + (b.lat - a.lat) * s.f, lon: wrapLon(a.lon + dLon(a.lon, b.lon) * s.f) };
  }

  // Nearest forecast wind to (lat, lon) in the frame at time t (the frame at or before t).
  // null when the point is off the grid by more than one grid step.
  function frameAt(grid, t) {
    const times = (grid && grid.times) || [];
    if (!times.length) return -1;
    let k = 0;
    for (let i = 0; i < times.length; i++) if (times[i] <= t) k = i;
    return k;
  }
  function windAt(grid, t, lat, lon) {
    if (!grid || !grid.frames || !grid.frames.length || lat == null) return null;
    const k = t == null ? 0 : frameAt(grid, t);
    const frame = grid.frames[k] || [];
    const step = grid.step_deg || 0.25;
    let best = null, bd = Infinity;
    for (const p of frame) {
      if (!p || p.tws == null) continue;
      const d = (p.lat - lat) ** 2 + (dLon(lon, p.lon) * Math.cos(rad(lat))) ** 2;
      if (d < bd) { bd = d; best = p; }
    }
    if (!best || Math.sqrt(bd) > step * 1.5) return null;
    return { tws: best.tws, twd: best.twd };
  }

  // The leg the boat is on at t (legs end at eta_epoch).
  function legAt(R, t) {
    const legs = (R && R.legs) || [];
    for (let i = 0; i < legs.length; i++) if (legs[i].eta_epoch != null && t <= legs[i].eta_epoch) return i;
    return legs.length ? legs.length - 1 : -1;
  }
  // Path distance from time t to time t2 along the route.
  function pathNm(path, t, t2) {
    const p0 = posAt(path, t), p1 = posAt(path, t2);
    if (!p0 || !p1 || t2 <= t) return 0;
    let d = 0, prev = p0;
    for (const p of path) {
      if (p.t <= t || p.t >= t2) continue;
      d += distNm(prev, p); prev = p;
    }
    return d + distNm(prev, p1);
  }

  // The route step being sailed at t: the last step row at or before t (rows are the step LEAVING
  // their point; the last row is the finish and has no heading).
  function stepAt(steps, t) {
    if (!Array.isArray(steps) || !steps.length || t == null) return null;
    let best = null;
    for (const r of steps) { if (r && r.t != null && r.t <= t + 1) best = r; else if (r && r.t > t + 1) break; }
    return best;
  }
  // The sail at t: the latest sail-plan change at or before t (mid-leg peels), else the leg's sail.
  function sailAt(R, t, leg) {
    let sail = null;
    for (const s of (R && R.sail_plan) || []) { if (s && s.t != null && s.sail && s.t <= t + 1) sail = s.sail; }
    return sail || (leg && leg.sail) || null;
  }

  // The boat on the route at time t: the number strip.
  function stripAt(R, t) {
    const path = R && R.path;
    const s = segAt(path, t);
    if (!s) return null;
    const a = path[s.i], b = path[s.i + 1];
    const pos = posAt(path, t);
    const dt = b.t - a.t;
    const sog = dt > 0 ? distNm(a, b) / (dt / 3600) : null;
    const cog = distNm(a, b) > 1e-6 ? bearing(a, b) : null;   // over the ground
    const w = windAt(R.wind_grid, t, pos.lat, pos.lon);
    // TWA and VMG come from the router's own through-water heading and speed (#477 route steps),
    // never from the ground track: in current those differ. No steps: shown as "–".
    const st = stepAt(R.steps, t);
    let twa = null, side = null, vmg = null;
    if (st && st.twa != null) {
      twa = st.twa;
      side = st.tack === "stbd" || st.tack === "port" ? st.tack : null;
      if (st.bsp != null) vmg = Math.abs(st.bsp * Math.cos(rad(twa)));
    }
    const li = legAt(R, t);
    const leg = li >= 0 ? R.legs[li] : null;
    const sail = sailAt(R, t, leg);
    const eta = leg && leg.eta_epoch != null ? leg.eta_epoch : null;
    return {
      t, lat: pos.lat, lon: pos.lon, sog, cog,
      tws: w ? w.tws : null, twd: w ? w.twd : null, twa, side, vmg,
      sail: sail ? sail + (leg && leg.reef ? " +" + leg.reef : "") : null,
      mark: leg ? leg.to || null : null,
      toMarkNm: eta != null ? pathNm(path, t, eta) : null,
      eta,
    };
  }

  // A scale bar no wider than maxPx: {px, label}. mPerPx = metres per screen pixel.
  const STEPS_NM = [0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];
  function scaleBar(mPerPx, maxPx) {
    if (!(mPerPx > 0) || !(maxPx > 0)) return null;
    const maxNm = (mPerPx * maxPx) / NM;
    let nm = STEPS_NM[0];
    for (const s of STEPS_NM) if (s <= maxNm) nm = s;
    return { px: Math.round((nm * NM) / mPerPx), label: (nm < 1 ? String(nm) : String(Math.round(nm))) + " nm" };
  }

  // How old each weather model run in the route is: [{model, cycle, hours}], newest first.
  function cycleEpoch(c) {
    const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2})(?::?\d{2})?Z?$/.exec(String(c || "").trim());
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4]) / 1000 : null;
  }
  function modelAges(R, now) {
    const ms = ((R && R.windfield && R.windfield.models) || []).filter((m) => m && m.model && m.cycle && !m.note);
    return ms.map((m) => {
      const ep = cycleEpoch(m.cycle);
      return { model: String(m.model).toUpperCase(), cycle: m.cycle,
        run: ep != null ? String(new Date(ep * 1000).getUTCHours()).padStart(2, "0") + "Z" : String(m.cycle),
        hours: ep != null ? Math.max(0, (now - ep) / 3600) : null };
    }).sort((a, b) => (a.hours ?? 1e9) - (b.hours ?? 1e9));
  }
  function fmtAge(h) {
    if (h == null) return "";
    if (h < 1) return "under 1 h old";
    if (h < 48) return Math.round(h) + " h old";
    return Math.round(h / 24) + " days old";
  }

  return { wrapLon, dLon, distNm, bearing, fmtLatLon, fmtDeg, segAt, posAt, windAt, frameAt, legAt, pathNm, stripAt, stepAt, sailAt,
    scaleBar, cycleEpoch, modelAges, fmtAge };
})();

if (typeof module !== "undefined" && module.exports) module.exports = ChartRead;

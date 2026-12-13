/* routeline.js — the styled route line on the Gameplan map (#480), through the map layer hook.

   The look (dash + colour bands) is routestyle.js; this file only draws it on the Lab map and
   wires the "Route by" picker in the legend. It replaces the plain black route line while its
   checkbox is on (mapview keeps that line, invisible, for its hover tip). */
"use strict";

(function () {
  if (typeof MapView === "undefined" || typeof RouteStyle === "undefined") return;
  const KEY = "c4.routeColor";
  let mode = "tws";
  try { mode = RouteStyle.cleanMode(localStorage.getItem(KEY)); } catch (e) { /* private window */ }
  let lastR = null;
  const cache = new WeakMap();          // result -> its segments

  function theme() {
    const t = typeof document !== "undefined" && document.documentElement.getAttribute("data-theme");
    return t === "night" ? "night" : "day";
  }
  function segsOf(R) {
    if (!R || typeof R !== "object") return [];
    let s = cache.get(R);
    if (!s) { s = RouteStyle.segments(R); cache.set(R, s); }
    return s;
  }

  function draw(ctx, project, R) {
    lastR = R;
    const th = theme(), runs = RouteStyle.runs(segsOf(R), mode, th);
    if (!runs.length) return;
    const line = (pts) => {
      ctx.beginPath();
      pts.forEach((p, i) => { const q = project(p.lat, p.lon); if (i) ctx.lineTo(q.x, q.y); else ctx.moveTo(q.x, q.y); });
      ctx.stroke();
    };
    ctx.lineJoin = "round";
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    ctx.strokeStyle = RouteStyle.pal(th).halo;       // a casing so every colour reads on the chart
    ctx.lineWidth = 6.5;
    ctx.lineCap = "round";
    for (const r of runs) line(r.pts);
    ctx.lineWidth = 3.5;
    ctx.lineCap = "butt";
    for (const r of runs) {
      ctx.setLineDash(r.dashed ? RouteStyle.DASH : []);
      ctx.strokeStyle = r.color;
      line(r.pts);
    }
    ctx.setLineDash([]);
  }

  MapView.addLayer("routeline", {
    label: "Route colours",
    replacesRoute: true,
    when: (R) => !!(R && R.path && R.path.length > 1),
    draw,
    legend: (R) => { lastR = R; return RouteStyle.legendHtml(mode, theme(), segsOf(R)); },
  });

  if (typeof document !== "undefined") {
    document.addEventListener("change", (e) => {
      const el = e.target;
      if (!el || !el.matches || !el.matches("select[data-routecolor]")) return;
      mode = RouteStyle.cleanMode(el.value);
      try { localStorage.setItem(KEY, mode); } catch (err) { /* not kept: fine */ }
      const leg = el.parentElement && el.parentElement.querySelector(".rs-legbody");
      if (leg) leg.innerHTML = RouteStyle.legendBody(mode, theme(), segsOf(lastR));
      MapView.redrawLayer("routeline");
    });
  }
})();

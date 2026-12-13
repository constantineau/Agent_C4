/* reverselines.js — reverse isochrone lines on the Gameplan map (#479 part 1).

   With "Reverse lines" ticked, the optimizer (app/criticality.py) sends `reverse_lines`: per leg,
   lines of equal time to finish (every 15/30/60/120 min, by the route's length). Where the boat
   is on a line, it finishes that long after, sailing the best way from there. Shore only: the
   boat's re-route never asks for them.

   Drawing: through the map's layer hook (MapView.addLayer, maphooks.js, #513), with its own
   "Reverse lines" checkbox (independent of "Time lost") and a legend note.
   Pure helpers are tested by tools/lab-web/reverse_lines.test.mjs. */
"use strict";

const ReverseLines = (function () {
  const COLOR = "#0b6e75";

  function has(result) {
    const r = result && result.reverse_lines;
    return !!(r && r.legs && r.legs.some((l) => l.lines && l.lines.length));
  }

  // minutes -> "45 min", "2h", "1h30"
  function label(min) {
    const m = Math.round(Number(min) || 0);
    if (m < 60) return `${m} min`;
    const h = Math.floor(m / 60), r = m % 60;
    return r ? `${h}h${String(r).padStart(2, "0")}` : `${h}h`;
  }

  // the Route sidebar's checkbox (next to "Time-loss band")
  function optionHtml() {
    return `<label class="optchk"><input type="checkbox" id="optRevLines"> Reverse lines <span class="muted">(slower)</span></label>`;
  }

  // the help text app.js shows next to the checkbox
  const HELP = "Lines of equal time to finish. On a line, you finish that long after, sailing the best way from there.";

  function addToBody(body, doc) {
    const d = doc || (typeof document !== "undefined" ? document : null);
    const el = d && d.getElementById("optRevLines");
    if (el && el.checked) body.reverse_lines = true;
    return body;
  }

  // the point halfway along a path (by vertex count): where the label goes
  function mid(path) {
    return path[Math.floor((path.length - 1) / 2)];
  }

  // draw every leg's lines; project(lat, lon) -> {x, y} container pixels
  function draw(ctx, project, result) {
    if (!has(result)) return;
    ctx.save();
    ctx.strokeStyle = COLOR;
    ctx.lineWidth = 1.3;
    ctx.globalAlpha = 0.85;
    ctx.beginPath();
    for (const leg of result.reverse_lines.legs) {
      for (const ln of leg.lines || []) {
        ln.path.forEach(([la, lo], k) => {
          const p = project(la, lo);
          if (k) ctx.lineTo(p.x, p.y); else ctx.moveTo(p.x, p.y);
        });
      }
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
    ctx.font = "11px sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.lineWidth = 3;
    ctx.strokeStyle = "#fff";
    ctx.fillStyle = COLOR;
    for (const leg of result.reverse_lines.legs) {
      for (const ln of leg.lines || []) {
        if (ln.path.length < 4) continue;          // tiny bits: no label
        const [la, lo] = mid(ln.path);
        const p = project(la, lo), t = label(ln.min);
        ctx.strokeText(t, p.x, p.y);
        ctx.fillText(t, p.x, p.y);
      }
    }
    ctx.restore();
  }

  // the server's reason there are no lines ("Reverse lines need a complete route."), or ""
  function note(result) {
    const r = result && result.reverse_lines;
    return (r && !has(result) && r.note) ? String(r.note) : "";
  }

  function legend(result) {
    const n = note(result);
    if (n) return `<span class="cc-sep"></span><span class="mv-legnote">${n.replace(/[&<>"']/g, "")}</span>`;
    if (!has(result)) return "";
    const step = result.reverse_lines.step_min;
    return `<span class="cc-sep"></span><span class="mv-legnote" style="color:${COLOR}">Lines: time to finish${step ? `, every ${label(step)}` : ""}</span>`;
  }

  // the map's layer hook (#513), when it's on the page; true if registered
  function register(MV) {
    if (!MV || typeof MV.addLayer !== "function") return false;
    MV.addLayer("reverse-lines", { label: "Reverse lines", when: (R) => has(R) || !!note(R),
      draw, legend, pane: "under" });
    return true;
  }

  register(typeof MapView !== "undefined" ? MapView : null);

  return { has, label, optionHtml, HELP, addToBody, draw, legend, note, register };
})();

if (typeof module !== "undefined" && module.exports) module.exports = ReverseLines;

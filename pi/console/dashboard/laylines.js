/* Laylines on the course map (#390): the engine's laylines into the next mark, drawn as
     - a shaded fan per tack between the laylines at the low and high edge of the wind over the
       last N minutes (`bounds`): the range the laylines have swung through;
     - the plain laylines at the wind now, dashed;
     - the laylines over the ground with the measured current (`ground`), solid, in another colour.
   With no current (or none the boat can measure) there are no solid lines and the legend says why;
   with no fan the legend gives the engine's `bounds_note`. A current measured upwind with no
   leeway to take off is marked rough (#469).
   The map is north-up with equal nm scales on both axes, so a bearing draws as itself: the caller
   passes the mark's pixel point (already on the course's longitude axis, lonaxis.js, so 180° is
   handled there) and the ray length in pixels. Loaded by index.html ahead of dashboard.js
   (window.C4Laylines) and required by pi/console/test_laylines.js under node. Pure: no DOM. */
(function (root) {
  "use strict";

  function end(m, brg, len) {
    const r = brg * Math.PI / 180;
    return [m[0] + Math.sin(r) * len, m[1] - Math.cos(r) * len];   // screen y grows down
  }
  function num(v) { return typeof v === "number" && isFinite(v); }
  function f1(v) { return v.toFixed(1); }

  /* SVG for the laylines payload `lay` (navigator leg.laylines) into the mark at pixel `m`. */
  function svg(lay, m, len) {
    if (!lay || !m || !num(m[0]) || !num(m[1]) || !(len > 0)) return "";
    let out = "";
    const b = lay.bounds;
    if (b) {
      ["starboard_from_mark", "port_from_mark"].forEach((k) => {
        const r = b[k];
        if (!r || !num(r[0]) || !num(r[1])) return;
        const a = end(m, r[0], len), c = end(m, r[1], len);
        out += '<polygon class="ll-fan" points="' + f1(m[0]) + "," + f1(m[1]) + " " + f1(a[0]) + "," +
          f1(a[1]) + " " + f1(c[0]) + "," + f1(c[1]) + '" style="fill:var(--accent);opacity:.16;stroke:none" />';
      });
    }
    ["starboard_from_mark", "port_from_mark"].forEach((k) => {
      if (!num(lay[k])) return;
      const e = end(m, lay[k], len);
      out += '<line class="ll-plain" x1="' + f1(m[0]) + '" y1="' + f1(m[1]) + '" x2="' + f1(e[0]) + '" y2="' +
        f1(e[1]) + '" style="stroke:var(--text);stroke-width:1.5;stroke-dasharray:6 4;opacity:.6" />';
    });
    const g = lay.current && lay.ground;
    if (g) {
      ["starboard_from_mark", "port_from_mark"].forEach((k) => {
        if (!num(g[k])) return;
        const e = end(m, g[k], len);
        out += '<line class="ll-ground" x1="' + f1(m[0]) + '" y1="' + f1(m[1]) + '" x2="' + f1(e[0]) + '" y2="' +
          f1(e[1]) + '" style="stroke:var(--chart-current);stroke-width:2.6" />';   // not red: red means act (U1)
      });
    }
    return out;
  }

  /* The short legend under the map, or "" with nothing drawn. */
  function legend(lay) {
    if (!lay || !num(lay.starboard_from_mark)) return "";
    const parts = [];
    if (lay.bounds) parts.push("Shade = wind range, last " + Math.round(lay.bounds.window_min) + " min");
    else if (lay.bounds_note) parts.push(lay.bounds_note.replace(/\.$/, ""));   // why there is no shade (#469)
    parts.push("Dashed = laylines");
    const c = lay.current;
    if (c && lay.ground && (num(lay.ground.starboard_from_mark) || num(lay.ground.port_from_mark))) {
      parts.push("Solid = with current (" + c.drift_kn.toFixed(1) + " kn to " +
        String(Math.round(c.set_deg) % 360).padStart(3, "0") + "°" + (c.rough ? ", rough" : "") + ")");
    } else if (c) {
      parts.push("Current too strong to lay the mark");
    } else {
      parts.push((lay.current_note || "Current unknown.").replace(/\.$/, "") + ", laylines without current");
    }
    return parts.join(" · ");
  }

  const api = { svg: svg, legend: legend };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.C4Laylines = api;
})(typeof window !== "undefined" ? window : this);

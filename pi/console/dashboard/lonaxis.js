/* One longitude axis for the course map (#444). A course across 180° has marks at 179.9 and
   -179.9: drawn as they come, the map spreads them a whole globe apart. Every point the map draws
   is moved by 360° to within 180° of one reference (the course centre), so the course draws as
   one piece. The same rule as the engine's navigator.near_lon. A point already within 180° of the
   reference keeps its exact value, so a course away from 180° draws exactly as before.
   Loaded by index.html ahead of dashboard.js (window.C4LonAxis) and required by
   pi/console/test_lonaxis.js under node. Pure: no DOM, no fetch. */
(function (root) {
  "use strict";

  /* `lon` moved by 360° to within 180° of `ref`; within 180° already: returned as it is */
  function near(lon, ref) {
    if (typeof lon !== "number" || typeof ref !== "number" || !isFinite(lon) || !isFinite(ref)) return lon;
    const d = lon - ref;
    if (d >= -180 && d <= 180) return lon;
    return lon + 360 * Math.round((ref - lon) / 360);
  }

  /* the centre of a set of longitudes, taken round the globe (179 and -179 → 180), or null: the
     middle of the smallest arc holding them all (the biggest empty gap left out), so every point
     sits within half that arc of it (Codex on #445: a circular mean can leave one off-axis) */
  function centre(lons) {
    const a = (lons || []).filter((l) => typeof l === "number" && isFinite(l))
      .map((l) => ((l % 360) + 540) % 360 - 180).sort((p, q) => p - q);
    if (!a.length) return null;
    let gap = a[0] + 360 - a[a.length - 1], west = a[0];           // the gap across 180
    for (let i = 1; i < a.length; i++) {
      if (a[i] - a[i - 1] > gap) { gap = a[i] - a[i - 1]; west = a[i]; }
    }
    const mid = west + (360 - gap) / 2;
    return mid > 180 ? mid - 360 : mid;
  }

  /* copies of `points` ({lat, lon, ...}) with each lon on the axis around `ref` */
  function onAxis(points, ref) {
    return (points || []).map((p) => (p && typeof p.lon === "number" && ref != null
      ? Object.assign({}, p, { lon: near(p.lon, ref) }) : p));
  }

  const api = { near: near, centre: centre, onAxis: onAxis };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.C4LonAxis = api;
})(typeof window !== "undefined" ? window : this);

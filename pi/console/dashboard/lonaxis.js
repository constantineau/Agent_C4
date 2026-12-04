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

  /* the centre of a set of longitudes, taken round the globe (179 and -179 → 180), or null */
  function centre(lons) {
    let x = 0, y = 0, n = 0;
    (lons || []).forEach((lon) => {
      if (typeof lon !== "number" || !isFinite(lon)) return;
      const r = lon * Math.PI / 180;
      x += Math.cos(r); y += Math.sin(r); n++;
    });
    if (!n) return null;
    if (Math.abs(x) < 1e-12 && Math.abs(y) < 1e-12) return lons.find((l) => typeof l === "number" && isFinite(l));
    return Math.atan2(y, x) * 180 / Math.PI;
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

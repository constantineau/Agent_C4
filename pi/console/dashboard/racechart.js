/* The race chart (#391, UX U4): ONE drawing of the course, used twice — the chart beside the
   tiles on the main race screen, and the bigger map in the Time to Mark detail. It used to live
   in dashboard.js as courseMapHtml(); it moved here so it can be tested and drawn at any size.

   Layers, bottom to top:
     course legs (the leg being sailed highlighted), the plan route (the frozen optimizer route),
     the new route from the last Re-route now (GPU or sensor computer), our wake, the laylines
     into the next mark (laylines.js: shade = wind range, dashed = plain, solid = with current),
     the dashed line from us to the next mark, the marks, and our boat (pointing our heading).
   North up, equal nm scales on both axes (so a bearing draws as itself, which the laylines need),
   every point on one longitude axis round the course centre (lonaxis.js: 180° safe).
   No land and no map tiles: nothing on the console has a coastline offline, so the chart says so
   ("Shoreline not shown.").

   Views: "course" fits every mark and us; "leg" fits us and the next mark (the laylines read).

   Loaded by index.html after lonaxis.js and laylines.js (window.C4RaceChart) and required by
   pi/console/test_racechart.js under node. Pure: no DOM, no fetch. Text is 14 px or more in the
   SVG's own units: the main chart's viewBox is its size in CSS px, the detail map's is ~1:1. */
(function (root) {
  "use strict";

  const LONAXIS = (typeof module !== "undefined" && module.exports) ? require("./lonaxis.js") : root.C4LonAxis;
  const LAYLINES = (typeof module !== "undefined" && module.exports) ? require("./laylines.js") : root.C4Laylines;

  const MAX_LINE_PTS = 400;            // a long route is thinned to this many points before drawing
  const FS = 14;                       // the text floor (tokens.css --fs-sm)

  function num(v) { return typeof v === "number" && isFinite(v); }
  function okPos(p) { return !!p && num(p.lat) && num(p.lon) && Math.abs(p.lat) <= 90; }
  function f1(v) { return v.toFixed(1); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[<>&"]/g, (c) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;" }[c]));
  }
  /* every n-th point, always keeping the last, so a 2,000-point route costs what 400 do */
  function thin(pts, max) {
    if (pts.length <= max) return pts;
    const step = pts.length / max, out = [];
    for (let i = 0; i < max; i++) out.push(pts[Math.floor(i * step)]);
    out.push(pts[pts.length - 1]);
    return out;
  }
  /* round number of nm that fits in `px` pixels at `s` px per nm */
  function niceNm(s, px) {
    const steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200];
    let best = steps[0];
    for (const v of steps) if (v * s <= px) best = v;
    return best;
  }

  /* Mark labels that never pile up or run off the chart (#583). Each label is tried right of its
     mark, then left, then nudged up or down a line at a time; it takes the first spot that is on
     the canvas and clear of every label already placed and of `keep` (the marks themselves, the
     north arrow, the scale bar). The next mark goes first and always gets a spot (clamped onto the
     canvas if it must); another mark whose name finds no room is left unnamed rather than drawn
     over one. A mark off the canvas (Leg view) gets no label. Boxes are estimated from the text
     length: ~0.62 em per character at `fs` px, a little generous for the bold UI font.
       items: [{x, y, text, first}]  → [{x, y, anchor, text, first}] for the labels drawn */
  function placeLabels(items, W, H, keep, fs) {
    const lh = fs + 4, placed = (keep || []).slice(), out = [];
    const hit = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
    const order = items.filter((it) => it.first).concat(items.filter((it) => !it.first));
    for (const it of order) {
      if (it.x < 0 || it.x > W || it.y < 0 || it.y > H) continue;
      const w = Math.ceil(it.text.length * fs * 0.62) + 2;
      const prefer = it.x > W - 120 ? ["end", "start"] : ["start", "end"];
      let got = null;
      for (const dy of [0, -lh, lh, -2 * lh, 2 * lh]) {
        for (const anchor of prefer) {
          const x = it.x + (anchor === "start" ? 15 : -15), y = it.y + 5 + dy;   // y: the text's baseline
          const box = { x0: anchor === "start" ? x : x - w, x1: anchor === "start" ? x + w : x, y0: y - fs, y1: y + 4 };
          if (box.x0 < 2 || box.x1 > W - 2 || box.y0 < 2 || box.y1 > H - 2) continue;
          if (placed.some((b) => hit(b, box))) continue;
          got = { x: x, y: y, anchor: anchor, box: box };
          break;
        }
        if (got) break;
      }
      if (!got && it.first) {
        const anchor = prefer[0];
        let x = it.x + (anchor === "start" ? 15 : -15);
        x = anchor === "start" ? Math.min(x, W - 2 - w) : Math.max(x, w + 2);
        const y = Math.min(Math.max(it.y + 5, fs + 2), H - 6);
        got = { x: x, y: y, anchor: anchor, box: { x0: anchor === "start" ? x : x - w, x1: anchor === "start" ? x + w : x, y0: y - fs, y1: y + 4 } };
      }
      if (!got) continue;
      placed.push(got.box);
      out.push({ x: got.x, y: got.y, anchor: got.anchor, text: it.text, first: !!it.first });
    }
    return out;
  }

  /* The next mark's index into the course, or -1. The navigator and /course can disagree for a
     moment after a course change: an index past this course's marks draws no leg (#184-5). */
  function nextIndex(nav, marks) {
    const i = nav && nav.next_mark ? nav.next_mark.index : null;
    return num(i) && i >= 0 && i < marks.length ? i : -1;
  }

  /* The points the frame must hold. `view` "leg" = us + the next mark; "course" (or no next mark) =
     every mark, us, and every point of the lines drawn (the new route, the plan): a route that
     goes round an island outside the marks is never cut off at the chart's edge (Codex on #552). */
  function frame(marks, boat, ni, view, lines) {
    if (view === "leg" && ni >= 0) return [marks[ni], boat];
    let pts = marks.concat([boat]);
    for (const l of lines || []) if (l.length >= 2) pts = pts.concat(l);
    return pts;
  }

  /* Everything the chart needs → {svg, foot, key, empty}.
       o.course  GET /course ({marks:[{name, lat, lon}]})
       o.nav     GET /navigator (position, next_mark, leg.laylines)
       o.plan    the frozen plan route ({points:[{lat, lon}], variant_label}) or null
       o.route   the new route from the last Re-route now: {points, by: "GPU" | "sensor computer", age} or null
       o.wake    our recent positions [{lat, lon}], oldest first
       o.heading degrees true, or null (then the boat is a dot)
       o.posOld  true: the position is old — the boat draws grey
       o.view    "leg" | "course";  o.W, o.H  the size in SVG units;  o.labels  false: no mark names
       o.padTop  room to keep clear at the top (px), for buttons over the map
       o.padTopW how wide those buttons are from the right edge (px): no mark name goes under them
     `empty` is a plain reason when there is nothing to draw (no course, no position). */
  function build(o) {
    const c = o.course, nav = o.nav;
    if (!c || !Array.isArray(c.marks) || c.marks.filter(okPos).length < 2) return { empty: "No course aboard." };
    if (!nav || !okPos(nav.position)) return { empty: "No position." };
    const W = o.W, H = o.H;
    if (!(W > 40 && H > 40)) return { empty: "" };
    const ref = LONAXIS.centre(c.marks.map((m) => m.lon));
    const marks = LONAXIS.onAxis(c.marks.filter(okPos), ref);
    const boat = LONAXIS.onAxis([nav.position], ref)[0];
    const plan = thin(LONAXIS.onAxis(((o.plan && o.plan.points) || []).filter(okPos), ref), MAX_LINE_PTS);
    const route = thin(LONAXIS.onAxis(((o.route && o.route.points) || []).filter(okPos), ref), MAX_LINE_PTS);
    const wake = thin(LONAXIS.onAxis((o.wake || []).filter(okPos), ref), MAX_LINE_PTS);
    const ni = nextIndex(nav, marks);
    const view = o.view === "leg" && ni >= 0 ? "leg" : "course";

    const fr = frame(marks, boat, ni, view, [route, plan]);
    const lats = fr.map((m) => m.lat);
    const midLat = (Math.min.apply(null, lats) + Math.max.apply(null, lats)) / 2;
    const KX = Math.cos(midLat * Math.PI / 180) * 60;                // nm per ° of longitude here
    const nm = (lat, lon) => [lon * KX, -lat * 60];                  // planar nm, y down
    const fp = fr.map((m) => nm(m.lat, m.lon));
    const minX = Math.min.apply(null, fp.map((p) => p[0])), maxX = Math.max.apply(null, fp.map((p) => p[0]));
    const minY = Math.min.apply(null, fp.map((p) => p[1])), maxY = Math.max.apply(null, fp.map((p) => p[1]));
    const MIN_SPAN = view === "leg" ? 0.3 : 0.5;
    const spanX = Math.max(maxX - minX, MIN_SPAN), spanY = Math.max(maxY - minY, MIN_SPAN);
    // padding: room for the mark names, and at the top (o.padTop) for whatever sits over the map
    // (the main chart's Leg / Course buttons) and at the foot for the scale bar
    const PAD = Math.max(28, Math.min(W, H) * 0.1);
    const PB = PAD + 14;
    // the top pad only while it leaves most of the height to draw in: on a short map (portrait)
    // the buttons sit over the corner instead of taking ~40% of it (Gemini on #552)
    const want = Math.max(PAD, o.padTop || 0);
    const PT = H - want - PB >= 0.6 * H ? want : PAD;
    // too small to draw (the scale would go to ~0 and stack every mark on one point): say so
    if (H - PT - PB < 40 || W - 2 * PAD < 40) return { empty: "Chart too small." };
    const s = Math.min((W - 2 * PAD) / spanX, (H - PT - PB) / spanY);
    const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
    const oy = PT + (H - PT - PB) / 2;
    const P = (lat, lon) => { const q = nm(lat, lon); return [W / 2 + (q[0] - cx) * s, oy + (q[1] - cy) * s]; };
    const line = (pts) => pts.map((p) => { const q = P(p.lat, p.lon); return f1(q[0]) + "," + f1(q[1]); }).join(" ");

    let svg = "";
    // course legs: the one being sailed in the accent unless a route line owns the accent
    for (let i = 1; i < marks.length; i++) {
      const a = P(marks[i - 1].lat, marks[i - 1].lon), b = P(marks[i].lat, marks[i].lon);
      const on = i === ni && !plan.length && !route.length;
      svg += '<line class="rc-leg' + (on ? " on" : "") + '" x1="' + f1(a[0]) + '" y1="' + f1(a[1]) + '" x2="' + f1(b[0]) +
        '" y2="' + f1(b[1]) + '" style="stroke:var(--' + (on ? "accent" : "na") + ");stroke-width:" + (on ? 3 : 2) +
        ";opacity:" + (on ? 1 : 0.6) + '" />';
    }
    // the plan route: the accent on its own, grey and dashed once a newer route is drawn over it
    if (plan.length >= 2) {
      svg += '<polyline class="rc-plan" points="' + line(plan) + '" style="fill:none;stroke-linejoin:round;' +
        (route.length ? "stroke:var(--na);stroke-width:2;stroke-dasharray:7 5" : "stroke:var(--accent);stroke-width:2.5") + '" />';
    }
    if (route.length >= 2) {
      svg += '<polyline class="rc-route" points="' + line(route) + '" style="fill:none;stroke:var(--accent);' +
        'stroke-width:3.5;stroke-linejoin:round;stroke-linecap:round" />';
    }
    if (wake.length >= 2) {
      svg += '<polyline class="rc-wake" points="' + line(wake.concat([boat])) + '" style="fill:none;stroke:var(--muted);' +
        'stroke-width:2;stroke-dasharray:2 4;stroke-linecap:round" />';
    }
    const bp = P(boat.lat, boat.lon);
    const lay = nav.leg && nav.leg.laylines && ni >= 0 ? nav.leg.laylines : null;
    if (lay) {
      const dist = (nav.next_mark && num(nav.next_mark.distance_nm)) ? nav.next_mark.distance_nm : 1;
      const len = Math.min(Math.max(W, H) * 1.5, Math.max(60, (1.2 * dist + 0.3) * s));
      svg += LAYLINES.svg(lay, P(marks[ni].lat, marks[ni].lon), len);
    }
    if (ni >= 0) {                                                    // dashed: us → the next mark
      const t = P(marks[ni].lat, marks[ni].lon);
      svg += '<line class="rc-tomark" x1="' + f1(bp[0]) + '" y1="' + f1(bp[1]) + '" x2="' + f1(t[0]) +
        '" y2="' + f1(t[1]) + '" style="stroke:var(--text);stroke-width:1.5;stroke-dasharray:5 4;opacity:.7" />';
    }
    const lblItems = [], keep = [];
    marks.forEach((m, i) => {
      const p = P(m.lat, m.lon);
      const next = i === ni;
      svg += (next ? '<circle class="rc-next" cx="' + f1(p[0]) + '" cy="' + f1(p[1]) + '" r="11" style="fill:none;stroke:var(--text);stroke-width:2" />' : "") +
        '<circle class="rc-mark" cx="' + f1(p[0]) + '" cy="' + f1(p[1]) + '" r="5" style="fill:var(--panel);stroke:var(--text);stroke-width:2" />';
      const r = next ? 11 : 6;
      keep.push({ x0: p[0] - r, x1: p[0] + r, y0: p[1] - r, y1: p[1] + r });
      const name = String(m.name || "").length > 16 ? String(m.name).slice(0, 15) + "…" : String(m.name || "");
      if (name) lblItems.push({ x: p[0], y: p[1], text: name, first: next });
    });
    if (o.labels !== false) {
      // the north arrow (top left) and the scale bar (bottom left) are never written over
      keep.push({ x0: 0, x1: 48, y0: 0, y1: FS + 12 }, { x0: 0, x1: W / 3 + 70, y0: H - FS - 10, y1: H });
      // the buttons over the map's top-right corner (o.padTop tall, o.padTopW wide)
      if (o.padTop > 0 && o.padTopW > 0) keep.push({ x0: W - o.padTopW, x1: W, y0: 0, y1: o.padTop });
      for (const l of placeLabels(lblItems, W, H, keep, FS)) {
        svg += '<text class="rc-lbl" x="' + f1(l.x) + '" y="' + f1(l.y) + '" text-anchor="' + l.anchor +
          '" style="fill:var(--text);font:' + (l.first ? "700 " : "600 ") + FS + 'px var(--font-ui, system-ui)">' + esc(l.text) + "</text>";
      }
    }
    // our boat: a hull shape along the heading (a dot with none), grey while the fix is old
    const fill = o.posOld ? "var(--na)" : "var(--own)";
    if (num(o.heading)) {
      svg += '<g class="rc-boat" transform="translate(' + f1(bp[0]) + " " + f1(bp[1]) + ") rotate(" + Math.round(o.heading) + ')">' +
        '<path d="M0 -14 C6 -6 6 6 4 10 L-4 10 C-6 6 -6 -6 0 -14 Z" style="fill:' + fill + ';stroke:var(--bg);stroke-width:2" /></g>';
    } else {
      svg += '<circle class="rc-boat" cx="' + f1(bp[0]) + '" cy="' + f1(bp[1]) + '" r="8" style="fill:' + fill + ';stroke:var(--bg);stroke-width:2" />';
    }
    // north + a round-number scale bar
    const bar = niceNm(s, W / 3);
    svg += '<text class="rc-n" x="10" y="' + (FS + 6) + '" style="fill:var(--muted);font:700 ' + FS + 'px var(--font-ui, system-ui)">N ↑</text>' +
      '<line x1="12" y1="' + (H - 12) + '" x2="' + f1(12 + bar * s) + '" y2="' + (H - 12) + '" style="stroke:var(--muted);stroke-width:2" />' +
      '<text class="rc-scale" x="' + f1(18 + bar * s) + '" y="' + (H - 7) + '" style="fill:var(--muted);font:600 ' + FS +
      'px var(--font-ui, system-ui)">' + bar + " nm</text>";

    // the key: only what is drawn, in plain words
    const key = [];
    if (route.length >= 2) key.push({ k: "route", t: "New route" + (o.route.by ? ", " + o.route.by : "") + (o.route.age ? ", " + o.route.age : "") });
    if (plan.length >= 2) key.push({ k: route.length >= 2 ? "plan-old" : "plan", t: "Plan" });
    if (lay && num(lay.starboard_from_mark)) {
      key.push({ k: "lay", t: "Laylines" });
      if (lay.current && lay.ground && (num(lay.ground.starboard_from_mark) || num(lay.ground.port_from_mark)))
        key.push({ k: "lay-cur", t: "With current" });
    }
    if (wake.length >= 2) key.push({ k: "wake", t: "Our track" });

    // foot: the engine's range and bearing to the next mark
    let foot = "";
    if (nav.next_mark && num(nav.next_mark.distance_nm))
      foot = (Math.round(nav.next_mark.distance_nm * 10) / 10) + " nm at " + Math.round(nav.next_mark.bearing_deg) + "° to " +
        esc(ni >= 0 ? marks[ni].name : nav.next_mark.name || "next mark");
    return { svg: svg, foot: foot, key: key, view: view, scale: s, empty: null };
  }

  /* The SVG element around build()'s markup */
  function wrap(b, W, H, cls) {
    return '<svg class="' + (cls || "rc-svg") + '" viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="xMidYMid meet"' +
      ' role="img" aria-label="Chart: course, marks, laylines and our boat">' + b.svg + "</svg>";
  }

  /* The key as HTML (a small swatch before each word) */
  function keyHtml(key) {
    return (key || []).map((x) => '<span class="rc-key-i"><i class="rc-sw rc-sw-' + x.k + '"></i>' + esc(x.t) + "</span>").join("");
  }

  const api = { build: build, wrap: wrap, keyHtml: keyHtml, thin: thin, placeLabels: placeLabels, niceNm: niceNm, MAX_LINE_PTS: MAX_LINE_PTS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.C4RaceChart = api;
})(typeof window !== "undefined" ? window : this);

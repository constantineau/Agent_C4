// pi/console/dashboard/racechart.js (#391, UX U4): the race chart beside the tiles and in the
// Time to Mark detail. Pins: the layers (course, plan, new route, track, laylines plain and with
// current, boat), the key lists only what is drawn, the leg and course views, 180° safety, long
// routes thinned, text never under 14 px, and plain empty states.
// Run: node pi/console/test_racechart.js (no deps).
"use strict";
const RC = require("./dashboard/racechart.js");

let failed = 0;
function test(name, fn) {
  try { fn(); console.log("  ok  " + name); } catch (e) { failed++; console.log("  FAIL " + name + ": " + e.message); }
}
function ok(c, msg) { if (!c) throw new Error(msg); }
const count = (s, re) => (s.match(re) || []).length;

const COURSE = { available: true, marks: [
  { name: "Start", lat: 45.0, lon: -82.0 }, { name: "Top", lat: 45.1, lon: -82.0 }, { name: "Finish", lat: 45.0, lon: -82.05 }] };
const LAY = { starboard_from_mark: 135, port_from_mark: 225,
  bounds: { window_min: 10, starboard_from_mark: [127, 143], port_from_mark: [217, 233] },
  current: { set_deg: 90, drift_kn: 1.2 }, ground: { starboard_from_mark: 142.6, port_from_mark: 231 } };
const NAV = { position: { lat: 45.03, lon: -82.01 }, leg: { type: "beat", laylines: LAY },
  next_mark: { index: 1, name: "Top", distance_nm: 4.2, bearing_deg: 8 } };
const ROUTE = { points: [{ lat: 45.03, lon: -82.01 }, { lat: 45.06, lon: -82.03 }, { lat: 45.1, lon: -82.0 }], by: "GPU", age: "4 min ago" };
const PLAN = { points: [{ lat: 45.0, lon: -82.0 }, { lat: 45.05, lon: -81.98 }, { lat: 45.1, lon: -82.0 }] };
const base = (x) => Object.assign({ course: COURSE, nav: NAV, W: 360, H: 300, view: "course" }, x || {});

test("empty states say why, in plain words", () => {
  ok(RC.build(base({ course: null })).empty === "No course aboard.", "no course");
  ok(RC.build(base({ nav: { position: null } })).empty === "No position.", "no position");
  ok(RC.build(base({ course: { marks: [COURSE.marks[0]] } })).empty === "No course aboard.", "one mark is no course");
});

test("course, marks, laylines (plain + with current) and our boat are drawn", () => {
  const b = RC.build(base());
  ok(b.empty === null, "unexpected empty");
  ok(count(b.svg, /class="rc-mark"/g) === 3, "marks");
  ok(count(b.svg, /class="rc-leg/g) === 2, "legs");
  ok(count(b.svg, /class="rc-next"/g) === 1, "next mark ring");
  ok(count(b.svg, /ll-plain/g) === 2 && count(b.svg, /ll-ground/g) === 2 && count(b.svg, /ll-fan/g) === 2, "laylines");
  ok(/class="rc-boat"/.test(b.svg), "boat");
  ok(/4\.2 nm at 8° to Top/.test(b.foot), "foot: " + b.foot);
  const keys = b.key.map((k) => k.k);
  ok(keys.indexOf("lay") >= 0 && keys.indexOf("lay-cur") >= 0, "key: " + keys);
  ok(keys.indexOf("route") < 0 && keys.indexOf("plan") < 0, "key lists lines not drawn: " + keys);
});

test("no current: the solid current laylines and their key go", () => {
  const nav = Object.assign({}, NAV, { leg: { type: "beat", laylines: { starboard_from_mark: 135, port_from_mark: 225 } } });
  const b = RC.build(base({ nav: nav }));
  ok(!/ll-ground/.test(b.svg), "current lines drawn");
  ok(b.key.map((k) => k.k).indexOf("lay-cur") < 0, "current in the key");
});

test("the new route from the GPU draws over the plan; the plan goes grey and dashed", () => {
  const onlyPlan = RC.build(base({ plan: PLAN }));
  ok(/class="rc-plan"[^>]*stroke:var\(--accent\)/.test(onlyPlan.svg), "plan alone is the accent");
  const b = RC.build(base({ plan: PLAN, route: ROUTE }));
  ok(/class="rc-route"/.test(b.svg), "route line missing");
  ok(/class="rc-plan"[^>]*stroke:var\(--na\)[^>]*stroke-dasharray/.test(b.svg), "plan not greyed under a route");
  const r = b.key.find((k) => k.k === "route");
  ok(r && r.t === "New route, GPU, 4 min ago", "route key: " + JSON.stringify(b.key));
  ok(b.key.find((k) => k.k === "plan-old"), "old-plan key");
  ok(b.svg.indexOf("rc-route") > b.svg.indexOf("rc-plan"), "route not drawn over the plan");
});

test("a route with one point is not a line", () => {
  const b = RC.build(base({ route: { points: [ROUTE.points[0]], by: "GPU" } }));
  ok(!/rc-route/.test(b.svg) && !b.key.find((k) => k.k === "route"), "drew a one-point route");
});

test("our track and heading: the boat points where we head, grey when the fix is old", () => {
  const b = RC.build(base({ wake: [{ lat: 45.0, lon: -82.0 }, { lat: 45.02, lon: -82.005 }], heading: 33.4 }));
  ok(/class="rc-wake"/.test(b.svg) && b.key.find((k) => k.k === "wake"), "track");
  ok(/rotate\(33\)/.test(b.svg), "heading");
  ok(/var\(--own\)/.test(b.svg), "boat colour");
  ok(/var\(--na\)/.test(RC.build(base({ heading: 10, posOld: true })).svg.split("rc-boat")[1]), "old fix not grey");
});

test("leg view frames us and the next mark: a bigger scale than the course view", () => {
  const leg = RC.build(base({ view: "leg" })), course = RC.build(base({ view: "course" }));
  ok(leg.view === "leg" && course.view === "course", "views");
  ok(leg.scale > course.scale, "leg " + leg.scale + " vs course " + course.scale);
  const noNext = RC.build(base({ view: "leg", nav: Object.assign({}, NAV, { next_mark: null }) }));
  ok(noNext.view === "course", "leg view with no next mark should fall back to the course");
});

test("Codex #552: Course view holds a route that detours outside the marks (never cut at the edge)", () => {
  const detour = { points: [{ lat: 45.03, lon: -82.01 }, { lat: 45.05, lon: -82.3 }, { lat: 45.1, lon: -82.0 }], by: "GPU" };
  const W = 360, H = 300;
  const b = RC.build(base({ route: detour, W: W, H: H, view: "course" }));
  const pts = b.svg.match(/class="rc-route" points="([^"]+)"/)[1].split(" ").map((p) => p.split(",").map(Number));
  ok(pts.every(([x, y]) => x >= 0 && x <= W && y >= 0 && y <= H), "route off the chart: " + JSON.stringify(pts));
  const plan = RC.build(base({ plan: { points: detour.points }, W: W, H: H, view: "course" }));
  const pp = plan.svg.match(/class="rc-plan" points="([^"]+)"/)[1].split(" ").map((p) => p.split(",").map(Number));
  ok(pp.every(([x, y]) => x >= 0 && x <= W && y >= 0 && y <= H), "plan off the chart");
  // without the route the frame is the marks' (smaller span → bigger scale)
  ok(RC.build(base({ W: W, H: H })).scale > b.scale, "the frame did not grow for the route");
});

test("Gemini #552: a map too short to draw says so; a short map drops the button pad first", () => {
  ok(RC.build(base({ W: 360, H: 90, padTop: 56 })).empty === "Chart too small.", "90 px tall drew");
  ok(RC.build(base({ W: 60, H: 300 })).empty === "Chart too small.", "60 px wide drew");
  const short = RC.build(base({ W: 420, H: 170, padTop: 56 }));
  ok(short.empty === null, "a 170 px map should still draw");
  const tall = RC.build(base({ W: 420, H: 600, padTop: 56 }));
  const top = (b) => Math.min(...[...b.svg.matchAll(/class="rc-mark" cx="[\d.-]+" cy="([\d.-]+)"/g)].map((m) => +m[1]));
  ok(top(tall) >= 56, "a tall map keeps marks clear of the buttons: " + top(tall));
  ok(top(short) < 56, "a short map still reserved the button pad: " + top(short));
});

test("a next-mark index past the course draws no leg and does not throw (#184-5)", () => {
  const b = RC.build(base({ nav: Object.assign({}, NAV, { next_mark: { index: 9, name: "Mark 10", distance_nm: 3, bearing_deg: 90 } }) }));
  ok(b.empty === null && !/rc-next/.test(b.svg) && !/ll-/.test(b.svg), "drew a next mark that isn't there");
});

test("across 180° the chart is the same as the course moved to 0° (#444)", () => {
  const w = (x) => ((x + 180) % 360 + 360) % 360 - 180;
  const draw = (lon0) => RC.build({ W: 360, H: 300, view: "course",
    course: { marks: [{ name: "S", lat: 10, lon: w(lon0 - 0.1) }, { name: "T", lat: 10.15, lon: w(lon0 + 0.1) }] },
    nav: { position: { lat: 10.05, lon: w(lon0 + 0.02) }, leg: { laylines: LAY }, next_mark: { index: 1, name: "T", distance_nm: 6, bearing_deg: 40 } },
    route: { points: [{ lat: 10.05, lon: w(lon0 + 0.02) }, { lat: 10.15, lon: w(lon0 + 0.1) }], by: "GPU" } }).svg;
  ok(draw(180) === draw(0), "differs across 180°");
});

test("a long route is thinned before drawing (iPad stays smooth)", () => {
  const pts = [];
  for (let i = 0; i < 5000; i++) pts.push({ lat: 45.03 + i * 0.00001, lon: -82.01 });
  const b = RC.build(base({ route: { points: pts, by: "GPU" } }));
  const n = b.svg.match(/class="rc-route" points="([^"]+)"/)[1].split(" ").length;
  ok(n <= RC.MAX_LINE_PTS + 1, "drew " + n + " points");
  ok(RC.thin([1, 2, 3], 10).length === 3, "a short line is kept as is");
});

test("text in the chart is 14 px or more; names are escaped", () => {
  const c = { marks: [{ name: "<b>A</b>", lat: 45, lon: -82 }, { name: "B", lat: 45.1, lon: -82 }] };
  const b = RC.build(base({ course: c }));
  const sizes = [...b.svg.matchAll(/font:(?:\d+ )?(\d+)px/g)].map((m) => +m[1]);
  ok(sizes.length && sizes.every((s) => s >= 14), "sizes " + sizes);
  ok(!/<b>A/.test(b.svg) && /&lt;b&gt;A/.test(b.svg), "name not escaped");
});

test("wrap and the key HTML", () => {
  const b = RC.build(base({ route: ROUTE }));
  ok(/^<svg class="rc-svg" viewBox="0 0 360 300"/.test(RC.wrap(b, 360, 300)), "wrap");
  ok(/rc-sw-route/.test(RC.keyHtml(b.key)) && /New route, GPU/.test(RC.keyHtml(b.key)), "key html");
});

test("the scale bar is a round number that fits", () => {
  ok(RC.niceNm(100, 120) === 1, "1 nm at 100 px/nm in 120 px");
  ok(RC.niceNm(1, 120) === 100, "100 nm at 1 px/nm");
});

test("#583 mark labels: never on top of each other, never off the top edge, none for a mark off the chart", () => {
  const boxes = (ls) => ls.map((l) => { const w = Math.ceil(l.text.length * 14 * 0.62) + 2;
    return { x0: l.anchor === "start" ? l.x : l.x - w, x1: l.anchor === "start" ? l.x + w : l.x, y0: l.y - 14, y1: l.y + 4 }; });
  const hit = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
  // three marks a few px apart: each name gets its own line
  const ls = RC.placeLabels([{ x: 100, y: 150, text: "Gate W" }, { x: 104, y: 153, text: "Gate E", first: true },
    { x: 98, y: 147, text: "Pin" }], 360, 300, [], 14);
  ok(ls.length === 3 && ls[0].text === "Gate E", "all three named, the next mark first: " + JSON.stringify(ls));
  const b = boxes(ls);
  for (let i = 0; i < b.length; i++) for (let j = i + 1; j < b.length; j++) ok(!hit(b[i], b[j]), "labels overlap: " + JSON.stringify(ls));
  // a mark at the very top: its label sits inside the frame, clear of the north arrow
  const top = RC.placeLabels([{ x: 20, y: 3, text: "Finish" }], 360, 300, [{ x0: 0, x1: 48, y0: 0, y1: 26 }], 14);
  ok(top.length === 1 && boxes(top)[0].y0 >= 2 && !hit(boxes(top)[0], { x0: 0, x1: 48, y0: 0, y1: 26 }), "top label: " + JSON.stringify(top));
  // a mark off the chart (Leg view): no label at all
  ok(RC.placeLabels([{ x: 200, y: -40, text: "Finish" }], 360, 300, [], 14).length === 0, "off-chart mark labelled");
  // in the drawing: a Leg view never writes a label outside the frame
  const leg = RC.build(base({ view: "leg", W: 300, H: 200 }));
  for (const m of leg.svg.matchAll(/class="rc-lbl" x="([-0-9.]+)" y="([-0-9.]+)"/g))
    ok(+m[2] - 14 >= 0 && +m[2] <= 200 && +m[1] >= 0 && +m[1] <= 300, "label off the frame: " + m[0]);
});

test("#583 no mark name goes under the Leg / Course buttons over the map's top-right corner", () => {
  const C = { marks: [{ name: "Start", lat: 45.0, lon: -82.0 }, { name: "Cove", lat: 45.1, lon: -81.9 }] };
  const N = { position: { lat: 45.0, lon: -82.0 }, next_mark: { index: 1, name: "Cove", distance_nm: 6, bearing_deg: 30 } };
  const b = RC.build({ course: C, nav: N, W: 400, H: 260, view: "course", padTop: 56, padTopW: 170 });
  for (const m of b.svg.matchAll(/class="rc-lbl" x="([-0-9.]+)" y="([-0-9.]+)" text-anchor="(\w+)"[^>]*>([^<]*)</g)) {
    const w = Math.ceil(m[4].length * 14 * 0.62) + 2, x = +m[1], y = +m[2];
    const x1 = m[3] === "start" ? x + w : x;
    ok(!(x1 > 400 - 170 && y - 14 < 56), "label under the buttons: " + m[0]);
  }
});

test("Codex #596: the next mark's label never goes under the reserved corners; no clear spot = no name", () => {
  const btn = { x0: 400 - 170, x1: 400, y0: 0, y1: 56 };
  const hit = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
  const ls = RC.placeLabels([{ x: 350, y: 28, text: "Cove Island", first: true }], 400, 160, [btn], 14);
  ok(ls.length === 1, "a clear spot below the buttons exists: " + JSON.stringify(ls));
  const w = Math.ceil(11 * 14 * 0.62) + 2, l = ls[0];
  const box = { x0: l.anchor === "start" ? l.x : l.x - w, x1: l.anchor === "start" ? l.x + w : l.x, y0: l.y - 14, y1: l.y + 4 };
  ok(!hit(box, btn), "label under the buttons: " + JSON.stringify(l));
  // the whole canvas reserved: no label at all, not one clamped over the buttons
  const none = RC.placeLabels([{ x: 350, y: 28, text: "Cove Island", first: true }], 400, 160, [{ x0: 0, x1: 400, y0: 0, y1: 160 }], 14);
  ok(none.length === 0, "a label was forced over a reserved area: " + JSON.stringify(none));
});

if (failed) { console.log(failed + " failed"); process.exit(1); }
console.log("all passed");

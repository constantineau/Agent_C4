// Sail chart editor (#501): the pure logic in vps/lab/web/sailchart.js — coordinates, point in shape,
// overlaps, add / remove points, undo, the lock line and the logged-sailing dots.
// Run: node --test tools/lab-web/sail_chart.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "sailchart.js"), "utf8");

function lab() {
  const ctx = { window: { addEventListener: () => {} }, Opt: {}, esc: (s) => String(s) };
  vm.createContext(ctx);
  vm.runInContext(src + `\nthis.__f = { SCD, scX, scY, scFromXY, scInside, scSailsAt, scRanges,
    scOverlaps, scNearestEdge, scInsertPoint, scRemovePoint, scPush, scUndo, scLockState, scLogDots,
    scFold, scRouteLines, scRouteNote, scVsPolarHtml, scLegendHtml, scAddMidpoint };`, ctx);
  return ctx.__f;
}
const plain = (x) => JSON.parse(JSON.stringify(x));
const sq = (a0, a1, t0, t1) => [[a0, t0], [a0, t1], [a1, t1], [a1, t0]];

test("chart coordinates round-trip and snap to half units", () => {
  const f = lab();
  assert.equal(f.scX(30), 0);
  assert.equal(f.scX(180), f.SCD.W);
  assert.equal(f.scY(0), f.SCD.H);
  assert.equal(f.scY(40), 0);
  assert.deepEqual(plain(f.scFromXY(f.scX(92.3), f.scY(13.2))), [92.5, 13]);
  assert.deepEqual(plain(f.scFromXY(-9999, 9999)), [0, 0]);       // kept on the chart
});

test("point in shape: like shared/sail_chart.inside", () => {
  const f = lab();
  const box = sq(30, 90, 0, 14);
  assert.ok(f.scInside(box, 60, 7));
  assert.ok(!f.scInside(box, 100, 7));
  assert.ok(f.scInside(box, 90, 14));                 // a corner counts
  assert.ok(!f.scInside(box, 90, 14, false));
  const chart = { sails: [{ name: "J1", polygon: box }, { name: "C0", polygon: sq(60, 110, 0, 9) }] };
  assert.deepEqual(plain(f.scSailsAt(chart, 5, 75)), ["J1", "C0"]);
  assert.deepEqual(plain(f.scSailsAt(chart, 5, -45)), ["J1"]);    // port tack folds
});

test("ranges and overlaps", () => {
  const f = lab();
  const chart = { sails: [{ name: "J1", polygon: sq(30, 90, 0, 14) }, { name: "J2", polygon: sq(30, 90, 14, 20) },
    { name: "C0", polygon: sq(60, 110, 0, 9) }] };
  assert.deepEqual(plain(f.scRanges(chart.sails[0].polygon)), { twaMin: 30, twaMax: 90, twsMin: 0, twsMax: 14 });
  assert.deepEqual(plain(f.scOverlaps(chart, "J1")), ["C0"]);
  assert.deepEqual(plain(f.scOverlaps(chart, "J2")), []);          // touching is no overlap
});

test("double-click an edge adds a point on that edge; remove keeps at least 3", () => {
  const f = lab();
  const box = sq(30, 90, 0, 14);   // edges: left, top, right, bottom
  const r = f.scInsertPoint(box, 60, 14.2);
  assert.equal(r.index, 2);                                      // on the top edge (1 → 2)
  assert.deepEqual(plain(r.poly[2]), [60, 14]);
  assert.equal(r.poly.length, 5);
  assert.equal(box.length, 4);                                   // the original is untouched
  assert.equal(f.scInsertPoint(box, 60, 14, 4), null);           // at the cap
  const out = f.scRemovePoint(r.poly, 2);
  assert.deepEqual(plain(out), plain(box));
  assert.equal(f.scRemovePoint([[0, 0], [1, 0], [0, 1]], 0), null);
  assert.equal(f.scRemovePoint(box, 9), null);
});

test("undo walks back through the changes", () => {
  const f = lab();
  const st = { work: { sails: [{ name: "J1", polygon: sq(30, 90, 0, 14) }] }, undo: [], sel: "J1" };
  f.scPush(st); st.work.sails[0].polygon[0] = [40, 0];
  f.scPush(st); st.work.sails.push({ name: "A3", polygon: sq(90, 180, 0, 20) }); st.sel = "A3";
  assert.ok(f.scUndo(st));
  assert.equal(st.work.sails.length, 1);
  assert.equal(st.sel, "J1");                                    // the removed sail isn't selected
  assert.ok(f.scUndo(st));
  assert.deepEqual(plain(st.work.sails[0].polygon[0]), [30, 0]);
  assert.ok(!f.scUndo(st));
});

test("lock line", () => {
  const f = lab();
  const locks = [{ race_id: "r1", race_name: "Race 1", version: 3 }];
  const a = f.scLockState(locks, "r1", 3, false);
  assert.ok(a.locked);
  assert.match(a.text, /^Locked for Race 1 \(v3\)\./);
  assert.match(a.text, /Edits now make v4/);
  assert.ok(!f.scLockState(locks, "r1", 4, false).locked);        // edited since: not this version
  assert.match(f.scLockState(locks, "r1", 4, false).text, /Race 1 uses v3/);
  assert.ok(!f.scLockState(locks, "r1", 3, true).locked);         // unsaved edits
  assert.match(f.scLockState([], "r2", 1, false).text, /^Not locked/);
});

test("logged points take the crew's sail from the config", () => {
  const f = lab();
  const scatter = { fields: ["t", "tws", "twa", "stw", "config"],
    rows: [[0, 10, 45, 6, "J1+SS"], [1, 12, -120, 7, "A3"], [2, 8, 90, 6, null], [3, "x", 40, 5, "J1"]] };
  const d = plain(f.scLogDots(scatter, ["J1", "A3"]));
  assert.deepEqual(d, [{ twa: 45, tws: 10, sail: "J1" }, { twa: 120, tws: 12, sail: "A3" },
    { twa: 90, tws: 8, sail: null }]);
  assert.deepEqual(plain(f.scLogDots(null, [])), []);
});

test("lock and unlock say why when the server refuses", async () => {
  const replies = [];
  const ctx = { window: { addEventListener: () => {} }, Opt: {}, esc: (s) => String(s),
    apiPost: async () => replies.shift() };
  vm.createContext(ctx);
  vm.runInContext(src + "\nthis.__f = { scLockPost, SCs };", ctx);
  const { scLockPost } = ctx.__f;
  replies.push({ ok: true, json: async () => ({ saved: true }) });
  assert.equal(await scLockPost({ unlock: true }, "Not unlocked."), "");
  replies.push({ ok: false, json: async () => ({ detail: "unknown race" }) });
  assert.equal(await scLockPost({ unlock: true }, "Not unlocked."), "unknown race");
  replies.push({ ok: false, json: async () => { throw new Error("html"); } });
  assert.equal(await scLockPost({ unlock: true }, "Not unlocked."), "Not unlocked.");
  ctx.apiPost = async () => { throw new Error("offline"); };
  vm.runInContext("apiPost = this.apiPost", ctx);
  assert.equal(await scLockPost({ unlock: true }, "Not unlocked."), "Not unlocked. offline");
});

// #501 part 3: the route's chart line (Gameplan) and the "Chart vs polar" card
test("the Gameplan says what the chart cost, and nothing without one", () => {
  const f = lab();
  assert.equal(f.scRouteNote({}), "");
  assert.equal(f.scRouteNote({ sail_chart: null }), "");
  const sc = { version: 3, text: "Chart costs 11 min vs polar.",
    forced: [{ text: "J1 at 175–180° in 12 kn: polar says S1, 0.5 kn faster." }],
    notes: ["Chart has no sail at 26 kn / 170°."] };
  assert.deepEqual(plain(f.scRouteLines(sc)), ["Chart costs 11 min vs polar.",
    "J1 at 175–180° in 12 kn: polar says S1, 0.5 kn faster.", "Chart has no sail at 26 kn / 170°."]);
  const html = f.scRouteNote({ sail_chart: sc });
  assert.match(html, /Sail chart v3: Chart costs 11 min vs polar\. J1 at/);
  assert.match(f.scRouteNote({ sail_chart: { version: 2, forced: [], notes: [] } }), /v2: followed\./);
});

test("the route card says which chart it used: locked or the boat's current one (#501)", () => {
  const f = lab();
  assert.match(f.scRouteNote({ sail_chart: { version: 7, label: "Unlocked chart v7", forced: [], notes: [] } }),
    /Unlocked chart v7: followed\./);
  assert.match(f.scRouteNote({ sail_chart: { version: 3, label: "Locked for Race 1 (v3)", forced: [], notes: [] } }),
    /Locked for Race 1 \(v3\): followed\./);
});

test("the Chart vs polar card: last route, worst cells, counts", () => {
  const f = lab();
  assert.match(f.scVsPolarHtml(null, null), /Working it out/);
  assert.match(f.scVsPolarHtml({ error: "This boat has no sail polars to compare with." }, null), /no sail polars/);
  const vp = { worse: [{ text: "J3 at 95–110° in 14 kn: polar says C0, 0.2 kn faster." }], uncovered: [],
    cells: 300, worse_cells: 4, uncovered_cells: 0 };
  const html = f.scVsPolarHtml(vp, { text: "Chart costs 4 min vs polar.", version: 3 });
  assert.match(html, /Chart vs polar/);
  assert.match(html, /<b>Chart costs 4 min vs polar\.<\/b> <span class="muted">Last route, chart v3\./);
  assert.match(html, /J3 at 95–110° in 14 kn: polar says C0, 0\.2 kn faster\./);
  assert.match(html, /Slower than the polar in 4 of 300 spots\. No sail in 0\./);
  assert.match(f.scVsPolarHtml({ worse: [], uncovered: [], cells: 10, worse_cells: 0, uncovered_cells: 0 }, null),
    /polar's fastest sail everywhere/);
  const bad = f.scVsPolarHtml({ worse: [], uncovered: [], cells: 10, worse_cells: 0, uncovered_cells: 0,
    unsailable: [{ text: "Chart's A3 has no polar speed at 8 kn / 40°. Flew J1." }] }, null);
  assert.match(bad, /Chart's A3 has no polar speed at 8 kn \/ 40°\. Flew J1\./);
  assert.doesNotMatch(bad, /everywhere/);
});

test("legend explains the dashed target lines and the dots, only when shown", () => {
  const f = lab();
  const sails = [{ name: "J1", color: "#1f77b4" }, { name: "A2", color: "#d62728" }];
  assert.equal(f.scLegendHtml(false, "", sails), "", "nothing on screen, no legend");
  const t = f.scLegendHtml(true, "", sails);
  assert.match(t, /Target angles: the polar's best angle upwind and downwind/);
  assert.doesNotMatch(t, /Our sailing/);
  const log = f.scLegendHtml(false, "log", sails);
  assert.match(log, /one dot per sampled reading, in the colour of the sail that was up \(colours as in Sails\)/);
  assert.match(log, /fill="#1f77b4"/);
  assert.match(log, /Grey = no sail logged/);
  assert.match(f.scLegendHtml(true, "stretch", sails), /one dot per steady stretch, bigger = longer/);
  assert.match(f.scLegendHtml(false, "log", []), /fill="#8899a6"/, "no sails: a grey dot");
});

test("Add point: the middle of the edge after the picked point, else of the longest edge", () => {
  const f = lab();
  const poly = [[30, 0], [30, 10], [90, 10], [90, 0]];
  const r = f.scAddMidpoint(poly, 1);
  assert.deepEqual(plain(r.poly), [[30, 0], [30, 10], [60, 10], [90, 10], [90, 0]]);
  assert.equal(r.index, 2);
  // wraps from the last point back to the first
  assert.deepEqual(plain(f.scAddMidpoint(poly, 3).poly)[4], [60, 0]);
  // nothing picked: the longest edge (the 60 deg top or bottom, not the 10 kn sides)
  const n = f.scAddMidpoint(poly, null);
  assert.ok([[60, 10], [60, 0]].some((p) => JSON.stringify(p) === JSON.stringify(plain(n.poly)[n.index])));
  assert.equal(f.scAddMidpoint(poly, 0, 4), null, "at the point cap");
  // the true middle, so it stays on a short slanted edge (Codex #620)
  assert.deepEqual(plain(f.scAddMidpoint([[30, 10], [31, 10.5], [40, 0]], 0).poly)[1], [30.5, 10.25]);
  assert.deepEqual(plain(poly), [[30, 0], [30, 10], [90, 10], [90, 0]], "input untouched");
});

test("editing works by touch: pointer events, a finger-sized grab ring, no dblclick or mouse-only drag", () => {
  assert.doesNotMatch(src, /onmousedown="scDragStart|ondblclick=|addEventListener\("mousemove"|addEventListener\("mouseup"/);
  assert.match(src, /class="sc-hit" onpointerdown="scDragStart\(event,\$\{i\}\)"/);
  assert.match(src, /r="22" class="sc-hit"/);
  assert.match(src, /addEventListener\("pointercancel", up\)/);
  assert.match(src, /da: p0\[0\] - at\[0\], dt: p0\[1\] - at\[1\]/, "the grab keeps its offset from the point");
  assert.match(src, /onpointerup="scEdgeTap\(event\)"/);
  assert.match(src, /onclick="scAddPt\(\)"/);
  assert.match(src, /confirm\(`Remove \$\{SCs\.sel\} from the chart\?/);
  const css = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "styles.css"), "utf8");
  assert.match(css, /\.sc-hit \{[^}]*touch-action: none/);
});

test("the layout follows the pane's width, not the screen's (#616)", () => {
  const css = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "styles.css"), "utf8");
  assert.match(css, /\.sc-wrap \{ container-type: inline-size; \}/);
  assert.match(css, /@container \(max-width: 1100px\) \{[\s\S]*?\.sc-side \{ grid-column: 1 \/ -1;/);
  assert.match(css, /@container \(max-width: 800px\) \{[\s\S]*?\.sc-cols \{ grid-template-columns: 1fr; \}/);
  assert.doesNotMatch(css, /@media \(max-width: 1000px\) \{ \.sc-cols/, "no screen-width rule left");
  assert.match(src, /<div class="sc-wrap"><div class="sc-cols">/);
});

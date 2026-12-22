// Unit tests for the pure iPad-check rules (no browser): node --test tools/ipad-check/test/*.test.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { checkTimes, clipProblems, detailProblems, errorProblems, isClipped, isKnownGap, overflowProblems, pickMoments, requestProblems, routeExtras, NO_ROUTE, noticeProblems, spill, staleProblems, tapProblems } from "../src/checks.mjs";
import { groupProblems, reportMd } from "../src/report.mjs";

test("overflow: wider than the screen fails, sub-pixel rounding does not", () => {
  assert.deepEqual(overflowProblems({ scrollWidth: 820, viewportWidth: 820 }), []);
  assert.deepEqual(overflowProblems({ scrollWidth: 820.6, viewportWidth: 820 }), []);
  const p = overflowProblems({ scrollWidth: 900, viewportWidth: 820 });
  assert.equal(p.length, 1);
  assert.equal(p[0].check, "overflow");
  assert.match(p[0].what, /80 px wider/);
});

test("tap size: 44 px both ways passes; a short side is named", () => {
  assert.deepEqual(tapProblems([{ name: "ok", found: true, visible: true, width: 44, height: 44 }]), []);
  assert.deepEqual(tapProblems([{ name: "rounding", found: true, visible: true, width: 43.5, height: 60 }]), []);
  const [p] = tapProblems([{ name: "Brief me button", found: true, visible: true, width: 84, height: 35 }]);
  assert.equal(p.check, "tap-size");
  assert.equal(p.what, "Brief me button: 35 px tall (under 44 px)");
  const [q] = tapProblems([{ name: "x", found: true, visible: true, width: 30, height: 30 }]);
  assert.match(q.what, /30 px wide, 30 px tall/);
});

test("controls: missing, off screen and covered are reported before size", () => {
  const p = tapProblems([
    { name: "a", found: false },
    { name: "b", found: true, visible: false, width: 10, height: 10 },
    { name: "c", found: true, visible: true, covered: "#overlay", width: 10, height: 10 },
  ]);
  assert.deepEqual(p.map((x) => x.what), ["a: missing", "b: not visible on screen", "c: covered by #overlay"]);
  assert.ok(p.every((x) => x.check === "control"));
});

test("clip: content larger than its box (either way) is clipped", () => {
  assert.equal(isClipped({ scrollWidth: 100, clientWidth: 100, scrollHeight: 20, clientHeight: 20 }), false);
  assert.equal(isClipped({ scrollWidth: 101, clientWidth: 100, scrollHeight: 20, clientHeight: 20 }), false);
  assert.equal(isClipped({ scrollWidth: 140, clientWidth: 100, scrollHeight: 20, clientHeight: 20 }), true);
  assert.equal(isClipped({ scrollWidth: 100, clientWidth: 100, scrollHeight: 40, clientHeight: 20 }), true);
});

test("spill: how far a rect pokes out of another", () => {
  const box = { left: 0, top: 0, right: 100, bottom: 100 };
  assert.equal(spill({ left: 10, top: 10, right: 90, bottom: 90 }, box), 0);
  assert.equal(spill({ left: 10, top: 10, right: 90, bottom: 125 }, box), 25);
  assert.equal(spill({ left: -8, top: 10, right: 90, bottom: 90 }, box), 8);
});

test("clipProblems: clipped text and text spilling out of its tile; empty text ignored", () => {
  const fit = { scrollWidth: 50, clientWidth: 50, scrollHeight: 20, clientHeight: 20 };
  const box = { left: 0, top: 0, right: 100, bottom: 100 };
  const p = clipProblems([
    { name: "wind tile .t-val", text: "23 kts", ...fit, rect: { left: 5, top: 5, right: 55, bottom: 25 }, box },
    { name: "route tile .rt-say", text: "Waiting for the boat to answer", ...fit, scrollHeight: 36, rect: { left: 5, top: 5, right: 55, bottom: 25 }, box },
    { name: "eta tile .t-sub", text: "Cove Island", ...fit, rect: { left: 5, top: 90, right: 55, bottom: 110 }, box },
    { name: "empty", text: "  ", ...fit, scrollHeight: 99, rect: box, box },
  ]);
  assert.deepEqual(p.map((x) => x.what), [
    'route tile .rt-say: text cut off ("Waiting for the boat to answer")',
    'eta tile .t-sub: text spills 10 px out of its tile ("Cove Island")',
  ]);
});

test("requests: the replay's known gaps pass, anything else fails once", () => {
  assert.equal(isKnownGap("http://127.0.0.1:9/copilot/brief"), true);
  assert.equal(isKnownGap("http://127.0.0.1:9/favicon.ico"), true);
  assert.equal(isKnownGap("http://127.0.0.1:9/dashboard/plume.js"), false);
  assert.equal(isKnownGap("not a url"), false);
  const p = requestProblems([
    { url: "http://h/copilot/detail", status: 404 },
    { url: "http://h/dashboard/x.js", status: 404 },
    { url: "http://h/dashboard/x.js?v=2", status: 404 },
    { url: "http://h/sun.js", failure: "Load failed" },
  ]);
  assert.deepEqual(p.map((x) => x.what), ["/dashboard/x.js: HTTP 404", "/sun.js: Load failed"]);
});

test("errors: JS errors and console errors count; echoes of known gaps do not", () => {
  const p = errorProblems([
    { kind: "pageerror", text: "TypeError: undefined is not an object" },
    { kind: "console", text: "Failed to load resource: 404", url: "http://h/copilot/brief" },
    { kind: "console", text: "boom", url: "http://h/dashboard/dashboard.js" },
    { kind: "console", text: "boom", url: "http://h/dashboard/dashboard.js" },
  ]);
  assert.deepEqual(p.map((x) => x.what), ["JS error: TypeError: undefined is not an object", "console error: boom"]);
});

test("stale: a link banner or a held-value age fails; a healthy line passes", () => {
  assert.deepEqual(staleProblems({ link: "", focus: "3 items need attention.", aged: [] }), []);
  assert.equal(staleProblems({ link: "reconnecting", focus: "Reconnecting… showing last values." }).length, 1);
  assert.equal(staleProblems({ link: "", focus: "No live data from the boat." }).length, 1);
  assert.deepEqual(staleProblems({ link: "", focus: "ok", aged: ["wind"] }).map((x) => x.what), ["wind tile shows an old-value age while data flows"]);
});

test("pickMoments: start, mid and near the end of any timeline", () => {
  const times = Array.from({ length: 101 }, (_, i) => `t${i}`);
  assert.deepEqual(pickMoments(times).map((m) => [m.id, m.index]), [["start", 3], ["mid-race", 50], ["late-race", 97]]);
  assert.deepEqual(pickMoments([]), []);
  assert.deepEqual(pickMoments(["only"]).map((m) => m.index), [0, 0, 0]);
});

test("report: problems grouped across shots, PASS when none", () => {
  const rows = [
    { label: "a grid", file: "shots/a.png", frame_t: "T", problems: [{ check: "tap-size", what: "x" }] },
    { label: "b grid", file: "shots/b.png", frame_t: "T", problems: [{ check: "tap-size", what: "x" }, { check: "clip", what: "y" }] },
  ];
  const g = groupProblems(rows);
  assert.deepEqual(g.map((x) => [x.what, x.shots.length]), [["x", 2], ["y", 1]]);
  const meta = { started_at: "S", webkit: "1", timeline: "TL" };
  assert.match(reportMd({ rows, meta }), /\*\*FAIL\*\*: 2 problem/);
  assert.match(reportMd({ rows: [{ ...rows[0], problems: [] }], meta }), /\*\*PASS\*\*/);
});

test("checkTimes: an empty or broken timeline index is an error, a good one passes through", () => {
  const ok = ["2026-07-18T17:03:31Z", "2026-07-18T17:04:01Z"];
  assert.equal(checkTimes(ok), ok);
  assert.throws(() => checkTimes([]), /no frames/);
  assert.throws(() => checkTimes(undefined), /no frames/);
  assert.throws(() => checkTimes({ t: 1 }), /no frames/);
  assert.throws(() => checkTimes(["2026-07-18T17:03:31Z", "soon"]), /#1 is not a time/);
  assert.throws(() => checkTimes([null]), /#0/);
});

test("detailProblems: the tapped tile's detail must be open; closed or another tile is a problem", () => {
  assert.deepEqual(detailProblems({ visible: true, name: "Data" }, { tile: "data", name: "Data" }), []);
  assert.deepEqual(detailProblems({ visible: true, name: "TWS  Trend " }, { tile: "wind", name: "TWS Trend" }), []);
  assert.deepEqual(detailProblems({ visible: false, name: "Data" }, { tile: "data", name: "Data" }).map((p) => p.what), ["data tile: detail didn't open"]);
  const [p] = detailProblems({ visible: true, name: "Fleet" }, { tile: "eta", name: "Time to Mark" });
  assert.equal(p.check, "detail");
  assert.match(p.what, /eta tile: detail didn't open \(shows "Fleet", wanted "Time to Mark"\)/);
  assert.equal(detailProblems({ visible: true, name: "" }, { tile: "eta", name: "" }).length, 1);
});

test("routeExtras: a GPU route from the boat to the next mark, and a current on the laylines", () => {
  const frame = { data: {
    "/navigator": { position: { lat: 45, lon: -82 }, next_mark: { index: 1 }, leg: { laylines: { starboard_from_mark: 219, port_from_mark: 147 } } },
    "/course": { marks: [{ name: "S", lat: 44.9, lon: -82 }, { name: "T", lat: 45.3, lon: -81.9 }] } } };
  const x = routeExtras(frame);
  const pts = x["/reroute"].result.points;
  assert.equal(x["/reroute"].latest, "orin");
  assert.deepEqual(pts[0], { lat: 45, lon: -82 });
  assert.deepEqual(pts[pts.length - 1], { lat: 45.3, lon: -81.9 });
  assert.equal(x["/navigator"].leg.laylines.ground.starboard_from_mark, 225);
  assert.equal(frame.data["/navigator"].leg.laylines.ground, undefined, "the frame itself is not changed");
  assert.equal(routeExtras({ data: { "/navigator": { position: { lat: 45, lon: -82 } } } }), null);
  assert.equal(NO_ROUTE["/reroute"].latest, null);
});

test("noticeProblems: a notice missing, hidden or cut is a problem", () => {
  assert.deepEqual(noticeProblems([{ name: "n", found: true, visible: true, clipped: false, text: "Shoreline not shown." }]), []);
  assert.deepEqual(noticeProblems([{ name: "n", found: false }]).map((x) => x.what), ["n: missing"]);
  assert.deepEqual(noticeProblems([{ name: "n", found: true, visible: false }]).map((x) => x.what), ["n: not visible"]);
  assert.equal(noticeProblems([{ name: "n", found: true, visible: true, clipped: true, text: "Shoreline" }])[0].check, "notice");
  assert.deepEqual(noticeProblems(), []);
});

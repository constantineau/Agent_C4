// Reverse isochrone lines (#479 part 1): web/reverselines.js helpers and its wiring.
// Run: node --test tools/lab-web/reverse_lines.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const require = createRequire(import.meta.url);
const RL = require(path.join(web, "reverselines.js"));

const FIN = Date.UTC(2026, 6, 18, 14, 0) / 1000;        // 14:00 UTC
const R = { reverse_lines: { step_min: 30, finish_epoch: FIN, legs: [{ leg: 0, to: "Top",
  lines: [{ min: 90, path: [[44, -82], [44.1, -82], [44.2, -82], [44.3, -82]] },
          { min: 60, path: [[44, -81], [44.1, -81]] }] }] } };

test("has lines only when a leg has some", () => {
  assert.equal(RL.has(R), true);
  assert.equal(RL.has({}), false);
  assert.equal(RL.has({ reverse_lines: null }), false);
  assert.equal(RL.has({ reverse_lines: { legs: [{ lines: [] }] } }), false);
});

test("labels are short", () => {
  assert.equal(RL.label(45), "45 min");
  assert.equal(RL.label(60), "1h");
  assert.equal(RL.label(90), "1h30");
  assert.equal(RL.label(125), "2h05");
});

test("a line's label says when it holds, in the race's zone", () => {
  assert.equal(RL.lineLabel(90, FIN, ""), "1h30 · 12:30");
  assert.equal(RL.lineLabel(90, FIN, "America/Detroit"), "1h30 · 08:30", "EDT in July");
  assert.equal(RL.lineLabel(45, FIN, "Not/AZone"), "45 min · 13:15", "a bad zone falls back to UTC");
  assert.equal(RL.lineLabel(45, null, ""), "45 min", "no finish time: just the time left");
  assert.equal(RL.HELP, "Time left to finish, if you're on this line at the time shown.");
});

test("the checkbox asks for lines only when ticked", () => {
  const doc = (checked) => ({ getElementById: (id) => (id === "optRevLines" ? { checked } : null) });
  assert.deepEqual(RL.addToBody({}, doc(false)), {});
  assert.deepEqual(RL.addToBody({ a: 1 }, doc(true)), { a: 1, reverse_lines: true });
  assert.match(RL.optionHtml(), /id="optRevLines"/);
});

test("draws every line, labels the long ones", () => {
  const calls = [];
  const ctx = new Proxy({}, { get: (_t, k) => (typeof k === "string" && /^[a-z]/.test(k) &&
    !["strokeStyle", "lineWidth", "globalAlpha", "font", "textAlign", "textBaseline", "fillStyle"].includes(k)
    ? (...a) => calls.push([k, ...a]) : undefined), set: () => true });
  RL.draw(ctx, (la, lo) => ({ x: lo, y: la }), R);
  assert.equal(calls.filter((c) => c[0] === "moveTo").length, 2);
  assert.equal(calls.filter((c) => c[0] === "lineTo").length, 4);
  const texts = calls.filter((c) => c[0] === "fillText").map((c) => c[1]);
  assert.deepEqual(texts, ["1h30 · 12:30"], "time left, and when you'd be on the line (UTC: no race zone)");
  RL.draw(ctx, () => ({ x: 0, y: 0 }), {});        // nothing to draw: no throw
});

test("registers on the map's layer hook when there is one", () => {
  assert.equal(RL.register(null), false);
  assert.equal(RL.register({}), false);
  const got = {};
  assert.equal(RL.register({ addLayer: (id, spec) => { got[id] = spec; } }), true);
  const h = got["reverse-lines"];
  assert.ok(h && h.label && h.pane === "under");
  assert.equal(h.when(R), true);
  assert.equal(h.when({}), false);
  assert.match(h.legend(R), /Time left to finish, if you're on this line at the time shown\. Every 30 min\./);
  assert.equal(typeof h.draw, "function");
});

test("an incomplete route says why there are no lines", () => {
  const N = { reverse_lines: { note: "Reverse lines need a complete route.", legs: [] } };
  assert.equal(RL.has(N), false);
  assert.equal(RL.note(N), "Reverse lines need a complete route.");
  assert.equal(RL.note(R), "");
  const got = {};
  RL.register({ addLayer: (id, spec) => { got[id] = spec; } });
  const h = got["reverse-lines"];
  assert.equal(h.when(N), true, "the legend shows the note");
  assert.match(h.legend(N), /need a complete route/);
  const calls = [];
  h.draw(new Proxy({}, { get: () => (...a) => calls.push(a), set: () => true }), () => ({ x: 0, y: 0 }), N);
  assert.equal(calls.length, 0, "nothing drawn");
});

test("wired into the Lab", () => {
  const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
  assert.ok(html.indexOf("/mapview.js") < html.indexOf("/reverselines.js"),
    "loads after mapview.js (it registers on MapView.addLayer at load)");
  assert.doesNotMatch(fs.readFileSync(path.join(web, "reverselines.js"), "utf8"), /Criticality\.draw\s*=/,
    "no longer rides the band's layer");
  const app = fs.readFileSync(path.join(web, "app.js"), "utf8");
  assert.match(app, /ReverseLines\.optionHtml\(\)/);
  assert.match(app, /ReverseLines\.addToBody\(body\)/);
  const main = fs.readFileSync(path.join(web, "..", "app", "main.py"), "utf8");
  assert.match(main, /body\.get\("reverse_lines"\)/);
});

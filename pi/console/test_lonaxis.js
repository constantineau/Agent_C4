// One longitude axis for the course map (pi/console/dashboard/lonaxis.js) — #444.
// Pins: a point within 180° of the reference keeps its exact value (normal courses draw as before);
// across 180° it moves by 360° to the reference's side; the centre is taken round the globe; the
// same rule as the engine's navigator.near_lon (vps/agent/app/navigator.py).
// Run: node pi/console/test_lonaxis.js (no deps; tools/ci/run.sh runs it in node:22-alpine).
"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const LA = require(path.join(__dirname, "dashboard", "lonaxis.js"));

const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const close = (a, b, msg) => assert.ok(Math.abs(a - b) < 1e-9, (msg || "") + " " + a + " vs " + b);

test("within 180° of the reference: the exact value back", () => {
  for (const [lon, ref] of [[-82.5, -82.0], [0, 0], [179.9, 179.9], [-179.9, -179.0], [90, -90], [-90, 90]])
    assert.equal(LA.near(lon, ref), lon, lon + " near " + ref);
});

test("across 180°: moved to the reference's side, like navigator.near_lon", () => {
  close(LA.near(-179.9, 179.9), 180.1);
  close(LA.near(179.9, -179.9), -180.1);
  close(LA.near(-170, 175), 190);
  close(LA.near(540.5, 0), -179.5);  // more than one turn away
  close(LA.near(-539, 0), -179);
});

test("not a number: passed through", () => {
  assert.equal(LA.near(null, 10), null);
  assert.equal(LA.near(10, null), 10);
  assert.ok(Number.isNaN(LA.near(NaN, 0)));
});

test("the centre is taken round the globe", () => {
  close(Math.abs(LA.centre([179, -179])), 180);
  close(LA.centre([-83, -81]), -82);
  close(LA.centre([10]), 10);
  assert.equal(LA.centre([]), null);
  assert.equal(LA.centre([null, undefined]), null);
  const c = LA.centre([178, 179.5, -179.5]);
  assert.ok(c > 178 || c < -179, "centre " + c);
});

test("onAxis: a course across 180° comes back on one axis; a normal one unchanged", () => {
  const across = [{ name: "S", lat: 10, lon: 179.9 }, { name: "M", lat: 10.1, lon: -179.9 }, { name: "F", lat: 10, lon: 179.95 }];
  const out = LA.onAxis(across, LA.centre(across.map((p) => p.lon)));
  const lons = out.map((p) => p.lon);
  assert.ok(Math.max(...lons) - Math.min(...lons) < 1, "still split: " + lons);
  assert.equal(out[1].name, "M");
  assert.equal(across[1].lon, -179.9, "the input is not changed");
  const normal = [{ lat: 45, lon: -82 }, { lat: 45.1, lon: -81.9 }];
  assert.deepEqual(LA.onAxis(normal, LA.centre(normal.map((p) => p.lon))), normal);
  assert.deepEqual(LA.onAxis([null, { lat: 1 }], 0), [null, { lat: 1 }]);
});

test("the centre keeps every point of a lopsided course on one axis (Codex on #445)", () => {
  const lons = [10, 10, 10, 10, -175];
  const c = LA.centre(lons);
  const on = lons.map((l) => LA.near(l, c));
  assert.ok(Math.max(...on) - Math.min(...on) < 180, "spread " + on);
  close(LA.centre([0, 0, 0, 170]), 85);
});

let failed = 0;
for (const [name, fn] of cases) {
  try { fn(); console.log("ok   " + name); }
  catch (e) { failed++; console.log("FAIL " + name + "\n     " + e.message); }
}
console.log(cases.length - failed + " passed, " + failed + " failed");
process.exit(failed ? 1 : 0);

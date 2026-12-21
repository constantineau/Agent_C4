import { test } from "node:test";
import assert from "node:assert/strict";

import { vertexToken as _vt } from "../src/env.mjs";
test("vertexToken: gcloud's token, trimmed; a plain error when gcloud fails or is empty", () => {
  assert.equal(_vt(() => "abc\n"), "abc");
  assert.throws(() => _vt(() => { throw new Error("ENOENT"); }), /gcloud auth print-access-token/);
  assert.throws(() => _vt(() => "  "), /empty token/);
});

import { CostMeter, budgetedCall } from "../src/models.mjs";
test("budgetedCall: a failed token count throws its reason (not a silent cost-cap stop) and makes no call", async () => {
  let called = false;
  const model = {
    model: "gemini-3.8-flash",
    countInput: async () => { throw new Error("Vertex AI: no token"); },
    grill: async () => { called = true; return { text: "[]" }; },
  };
  const meter = new CostMeter("gemini-3.8-flash", 1);
  await assert.rejects(budgetedCall(meter, model, "grill", {}, { estInput: 10, minOut: 10, maxOut: 100 }), /token count failed.*no token/);
  assert.equal(called, false);
});

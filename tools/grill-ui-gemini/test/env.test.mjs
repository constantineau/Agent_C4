import { test } from "node:test";
import assert from "node:assert/strict";

import { vertexToken as _vt } from "../src/env.mjs";
test("vertexToken: gcloud's token, trimmed; a plain error when gcloud fails or is empty", () => {
  assert.equal(_vt(() => "abc\n"), "abc");
  assert.throws(() => _vt(() => { throw new Error("ENOENT"); }), /gcloud auth print-access-token/);
  assert.throws(() => _vt(() => "  "), /empty token/);
});

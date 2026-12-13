// Draft and Helm % save one field each through POST /api/boats/{id}/fields (#436): the server
// merges, so two quick edits can't overwrite each other with a stale whole profile.
// Run: node --test tools/lab-web/boat_fields.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const app = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "app.js"), "utf8");

// pull one top-level function out of app.js by name
function fn(name) {
  const m = app.match(new RegExp(`^(async )?function ${name}\\(`, "m"));
  assert.ok(m, `${name} in app.js`);
  let i = app.indexOf("{", m.index), depth = 0;
  for (let j = i; j < app.length; j++) {
    if (app[j] === "{") depth++;
    else if (app[j] === "}" && --depth === 0) return app.slice(m.index, j + 1);
  }
  throw new Error("unbalanced " + name);
}

function lab(unit = "ft") {
  const posted = [], got = [], vals = {};
  const ctx = {
    Opt: { activeBoat: "b 1" },
    document: { getElementById: (id) => ({ value: vals[id] ?? "" }) },
    depthUnit: () => unit,
    apiGet: async (u) => { got.push(u); return { json: async () => ({ boat: {} }) }; },
    apiPost: async (url, body) => { posted.push([url, JSON.parse(JSON.stringify(body))]); },
    reloadBoats: async () => {}, renderGameplan: () => {}, renderBoatFields: () => {},
  };
  vm.createContext(ctx);
  vm.runInContext([fn("optSaveBoatFields"), fn("optSaveDraft"), fn("optSaveHelm")].join("\n")
    + "\nthis.__f = { optSaveDraft, optSaveHelm };", ctx);
  return { ...ctx.__f, posted, got, vals };
}

test("Draft posts only draft_m (metres) to the field endpoint, no profile round trip", async () => {
  const t = lab("ft");
  t.vals.optDraft = "6";
  await t.optSaveDraft();
  assert.deepEqual(t.posted, [["/api/boats/b%201/fields", { draft_m: 1.8288 }]]);
  assert.equal(t.got.length, 0);

  const m = lab("m");
  m.vals.optDraft = "2.1";
  await m.optSaveDraft();
  assert.deepEqual(m.posted[0][1], { draft_m: 2.1 });

  const bad = lab();
  bad.vals.optDraft = "0";
  await bad.optSaveDraft();
  assert.equal(bad.posted.length, 0);
});

test("Helm % posts only helm_factor, clamped to 30–100 %", async () => {
  const t = lab();
  t.vals.optHelm = "93";
  await t.optSaveHelm();
  assert.deepEqual(t.posted, [["/api/boats/b%201/fields", { helm_factor: 0.93 }]]);
  assert.equal(t.got.length, 0);
  const hi = lab();
  hi.vals.optHelm = "140";
  await hi.optSaveHelm();
  assert.deepEqual(hi.posted[0][1], { helm_factor: 1 });
});

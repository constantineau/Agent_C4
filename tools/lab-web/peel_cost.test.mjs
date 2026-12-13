// Sail change cost field (#483): the boat's peel_cost_s, seconds, in Gameplan "Boat & charts".
// Run: node --test tools/lab-web/peel_cost.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const src = fs.readFileSync(path.join(web, "peelcost.js"), "utf8");

function lab() {
  const posted = [];
  const ctx = {
    Opt: { activeBoat: "b1" }, value: "",
    document: { getElementById: () => ({ value: ctx.value }) },
    apiPost: async (url, body) => { posted.push([url, body]); },
    reloadBoats: async () => {}, renderGameplan: () => {}, renderBoatFields: () => {},
  };
  vm.createContext(ctx);
  vm.runInContext(src + "\nthis.__f = { pcParse, pcControlHtml, optSavePeel };", ctx);
  return { ...ctx.__f, ctx, posted };
}

test("parse: blank = default, whole seconds in range, nonsense ignored", () => {
  const { pcParse } = lab();
  assert.equal(pcParse(""), null);
  assert.equal(pcParse(" "), null);
  assert.equal(pcParse("0"), 0);
  assert.equal(pcParse("120.4"), 120);
  assert.ok(Number.isNaN(pcParse("-5")));
  assert.ok(Number.isNaN(pcParse("601")));
  assert.ok(Number.isNaN(pcParse("abc")));
});

test("the field shows the boat's cost, or blank for the default", () => {
  const { pcControlHtml } = lab();
  assert.match(pcControlHtml({ peel_cost_s: 120 }), /Sail change cost \(s\)/);
  assert.match(pcControlHtml({ peel_cost_s: 120 }), /value="120"/);
  assert.match(pcControlHtml({ peel_cost_s: 0 }), /value="0"/);
  assert.match(pcControlHtml({}), /value=""/);
  assert.match(pcControlHtml(null), /id="optPeel"/);
});

test("saving sends only the cost to the field endpoint, or null to clear it", async () => {
  let t = lab();
  t.ctx.value = "150";
  await t.optSavePeel();
  assert.deepEqual(JSON.parse(JSON.stringify(t.posted)), [["/api/boats/b1/fields", { peel_cost_s: 150 }]]);
  t = lab();
  t.ctx.value = "";
  await t.optSavePeel();
  assert.deepEqual(JSON.parse(JSON.stringify(t.posted)), [["/api/boats/b1/fields", { peel_cost_s: null }]]);
  t = lab();
  t.ctx.value = "9999";
  await t.optSavePeel();
  assert.equal(t.posted.length, 0);
});

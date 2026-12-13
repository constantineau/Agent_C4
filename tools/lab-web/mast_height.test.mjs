// Masthead height field (#434): the boat's air_draft_m, metres, in Gameplan "Boat & charts".
// Run: node --test tools/lab-web/mast_height.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const src = fs.readFileSync(path.join(web, "mastheight.js"), "utf8");

function lab(boat = { boat_id: "b1", draft_m: 2 }) {
  const posted = [];
  const ctx = {
    Opt: { activeBoat: "b1" }, value: "",
    document: { getElementById: () => ({ value: ctx.value }) },
    apiGet: async () => ({ json: async () => ({ boat: { ...boat } }) }),
    apiPost: async (url, body) => { posted.push([url, body]); },
    reloadBoats: async () => {}, renderGameplan: () => {}, renderBoatFields: () => {},
  };
  vm.createContext(ctx);
  vm.runInContext(src + "\nthis.__f = { mhParse, mhControlHtml, optSaveMast };", ctx);
  return { ...ctx.__f, ctx, posted };
}

test("parse: blank clears, metres in range kept to 0.1, nonsense ignored", () => {
  const { mhParse } = lab();
  assert.equal(mhParse(""), null);
  assert.equal(mhParse("  "), null);
  assert.equal(mhParse("21.37"), 21.4);
  assert.ok(Number.isNaN(mhParse("1")));
  assert.ok(Number.isNaN(mhParse("200")));
  assert.ok(Number.isNaN(mhParse("abc")));
});

test("the field shows the stored height, or blank", () => {
  const { mhControlHtml } = lab();
  assert.match(mhControlHtml({ air_draft_m: 18.5 }), /Mast height \(m\)/);
  assert.match(mhControlHtml({ air_draft_m: 18.5 }), /value="18.5"/);
  assert.match(mhControlHtml({}), /value=""/);
  assert.match(mhControlHtml(null), /id="optMast"/);
});

test("saving sends only the height to the field endpoint, or null to clear it (#436)", async () => {
  let t = lab({ boat_id: "b1", draft_m: 2.1, helm_factor: 0.9 });
  t.ctx.value = "17";
  await t.optSaveMast();
  assert.equal(t.posted.length, 1);
  assert.equal(t.posted[0][0], "/api/boats/b1/fields");
  assert.deepEqual(JSON.parse(JSON.stringify(t.posted[0][1])), { air_draft_m: 17 });

  t = lab({ boat_id: "b1", air_draft_m: 17 });
  t.ctx.value = "";
  await t.optSaveMast();
  assert.deepEqual(JSON.parse(JSON.stringify(t.posted[0][1])), { air_draft_m: null });

  t = lab();
  t.ctx.value = "500";
  await t.optSaveMast();
  assert.equal(t.posted.length, 0);                       // out of range: nothing saved
});

test("Profile & limits shows it beside Draft and Helm %, and the page loads the module", () => {
  const app = fs.readFileSync(path.join(web, "app.js"), "utf8");
  assert.match(app, /mhControlHtml\(ab\)/);
  const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
  assert.match(html, /<script src="\/mastheight\.js"><\/script>/);
});

// Wind + wave limits (#474): the boat's and this race's, in Gameplan "Boat & charts", and the line
// under the route. Run: node --test tools/lab-web/route_limits.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const src = fs.readFileSync(path.join(web, "routelimits.js"), "utf8");

function lab(values = {}, reply = { ok: true }) {
  const posted = [];
  const ctx = {
    Opt: { activeBoat: "b1", def: { race_id: "r1" } },
    document: { getElementById: (id) => (id in values ? { value: values[id] } : null) },
    apiPost: async (url, body) => { posted.push([url, body]); return Object.assign({ json: async () => ({ detail: "nope" }) }, reply); },
    reloadBoats: async () => {}, renderGameplan: () => {}, renderBoatFields: () => {},
    esc: (s) => String(s).replace(/</g, "&lt;"),
  };
  vm.createContext(ctx);
  vm.runInContext(src + "\nthis.__f = { rlParse, rlControlHtml, rlSaveBoat, rlSaveRace, rlResultNote };", ctx);
  return { ...ctx.__f, ctx, posted };
}
const plain = (x) => JSON.parse(JSON.stringify(x));

test("parse: blank = not set, numbers in range, 'off' only for the race", () => {
  const { rlParse } = lab();
  assert.equal(rlParse("", 80, false), null);
  assert.equal(rlParse(" 25 ", 80, false), 25);
  assert.equal(rlParse("2.54", 20, false), 2.5);
  assert.equal(rlParse("off", 80, true), false);
  assert.ok(Number.isNaN(rlParse("off", 80, false)));
  assert.ok(Number.isNaN(rlParse("-1", 80, false)));
  assert.ok(Number.isNaN(rlParse("81", 80, false)));
  assert.ok(Number.isNaN(rlParse("lots", 80, true)));
});

test("the panel shows the boat's and the race's values", () => {
  const { rlControlHtml } = lab();
  const h = rlControlHtml({ route_limits: { max_tws_up_kn: 28 } },
                          { race_id: "r1", route_limits: { max_gust_kn: false, max_hs_m: 3 } });
  assert.match(h, /Wind limits \(3\)/);
  assert.match(h, /id="rlB_max_tws_up_kn"[^>]*value="28"/);
  assert.match(h, /id="rlR_max_gust_kn"[^>]*value="off"/);
  assert.match(h, /id="rlR_max_hs_m"[^>]*value="3"/);
  assert.match(rlControlHtml({}, null), /Wind limits</);
  assert.match(rlControlHtml({}, null), /disabled/);       // no race picked: the race column is off
});

test("saving the boat's sends only the set ones, or null for none", async () => {
  let t = lab({ rlB_max_tws_up_kn: "28", rlB_max_hs_m: "", rlB_min_tws_down_kn: "4" });
  await t.rlSaveBoat();
  assert.deepEqual(plain(t.posted), [["/api/boats/b1/route-limits",
    { limits: { max_tws_up_kn: 28, min_tws_down_kn: 4 } }]]);
  t = lab({});
  await t.rlSaveBoat();
  assert.deepEqual(plain(t.posted), [["/api/boats/b1/route-limits", { limits: null }]]);
  t = lab({ rlB_max_tws_up_kn: "500" });
  await t.rlSaveBoat();
  assert.equal(t.posted.length, 0);                        // out of range: not saved
});

test("saving the race's keeps 'off' and updates the race held in memory", async () => {
  const t = lab({ rlR_max_gust_kn: "off", rlR_max_tws_down_kn: "30" });
  await t.rlSaveRace();
  assert.deepEqual(plain(t.posted), [["/api/races/r1/route-limits",
    { limits: { max_tws_down_kn: 30, max_gust_kn: false } }]]);
  assert.deepEqual(plain(t.ctx.Opt.def.route_limits), { max_tws_down_kn: 30, max_gust_kn: false });
});

test("a refused save says why and changes nothing", async () => {
  const msg = { value: "" };
  const t = lab({ rlR_max_hs_m: "3" }, { ok: false });
  t.ctx.document.getElementById = (id) => (id === "rlMsg" ? msg : id === "rlR_max_hs_m" ? { value: "3" } : null);
  await t.rlSaveRace();
  assert.equal(t.ctx.Opt.def.route_limits, undefined);
  assert.equal(msg.textContent, "nope");
});

test("under the route: what the limits did, without repeating the warnings", () => {
  const { rlResultNote } = lab();
  assert.equal(rlResultNote({}), "");
  const r = { warnings: ["Breaks your limits: upwind over 25 kn for 2 h."],
              limits: { notes: ["Breaks your limits: upwind over 25 kn for 2 h.",
                                "Kept out of waves over 3 m.", "Gust limit not checked: no gust data yet."] } };
  const h = rlResultNote(r);
  assert.match(h, /Limits: Kept out of waves over 3 m\. Gust limit not checked/);
  assert.doesNotMatch(h, /Breaks/);
  assert.equal(rlResultNote({ warnings: ["x"], limits: { notes: ["x"] } }), "");
});

// Models vs our wind log (#383, vps/lab/web/ownskill.js): the debrief card and the Model skill line.
// Run: node --test tools/lab-web/own_skill.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const src = fs.readFileSync(path.join(web, "ownskill.js"), "utf8");
const app = fs.readFileSync(path.join(web, "app.js"), "utf8");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");

function load() {
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const ctx = { esc, attr: (s) => esc(s).replace(/'/g, "&#39;"), qhelp: () => "", Date, setTimeout: () => 0 };
  vm.createContext(ctx);
  vm.runInContext(src + "\nthis.ownSkillCard = ownSkillCard; this.ownSkillRail = ownSkillRail; this.osSpeed = osSpeed; this.osDir = osDir;", ctx);
  return ctx;
}

const REPORT = {
  own_skill: {
    available: true, trusted: true, hours: 3, area_key: "v44.0N083.0W",
    lines: ["GFS: wind 1.2 kn light, 8° left on average."],
    models: [{ model: "gfs", n: 18, coverage: 1, tws_bias_kn: -1.2, tws_rms_kn: 1.2, twd_bias_deg: -8, twd_rms_deg: 8 }],
    source: "Open-Meteo past forecasts", notes: [], run: { id: 7, use: true, enabled: false },
  },
};

test("plain words for the errors", () => {
  const c = load();
  assert.equal(c.osSpeed(-1.2), "1.2 kn light");
  assert.equal(c.osSpeed(0.3), "about right");
  assert.equal(c.osDir(8.4), "8° right");
  assert.equal(c.osDir(-8), "8° left");
  assert.equal(c.osDir(null), "—");
});

test("the debrief card shows the lines, the table and the weights switch", () => {
  const c = load();
  const h = c.ownSkillCard(REPORT);
  assert.match(h, /Forecasts vs our wind log/);
  assert.match(h, /GFS: wind 1.2 kn light, 8° left on average\./);
  assert.match(h, /<td>GFS<\/td>/);
  assert.match(h, /100%/);
  assert.match(h, /Use our log too/);
  const on = c.ownSkillCard({ own_skill: { ...REPORT.own_skill, run: { id: 7, use: true, enabled: true } } });
  assert.match(on, /Leave this race out/);
  const out = c.ownSkillCard({ own_skill: { ...REPORT.own_skill, run: { id: 7, use: false, enabled: true } } });
  assert.match(out, /Put it back/);
  const unchecked = c.ownSkillCard({ own_skill: { ...REPORT.own_skill, trusted: false } });
  assert.match(unchecked, /wind sensor wasn't checked/);
  assert.doesNotMatch(unchecked, /Use our log too/);
});

test("not scored: one plain line; no block: nothing", () => {
  const c = load();
  assert.match(c.ownSkillCard({ own_skill: { available: false, note: "Not enough logged wind." } }), /Not enough logged wind\./);
  assert.equal(c.ownSkillCard({}), "");
});

test("the Model skill line says which skill the weights used", () => {
  const c = load();
  const on = c.ownSkillRail({ venue_key: "v1", skill_source: "shore stations + our log",
    own_skill: { enabled: true, used: true, counted_runs: 2, hours: 14, runs: 2 } });
  assert.match(on, /shore stations \+ our log/);
  assert.match(on, /Our log: on · 2 races, 14 h/);
  assert.match(on, /Turn off/);
  const off = c.ownSkillRail({ venue_key: "v1", own_skill: { enabled: false, used: false, runs: 1 } });
  assert.match(off, /Our log: off · 1 race kept/);
  assert.match(off, /Turn on/);
  assert.equal(c.ownSkillRail({ venue_key: "v1" }), "");
});

test("wired into the Lab", () => {
  assert.match(html, /<script src="\/ownskill\.js"><\/script>/);
  assert.equal((app.match(/ownSkillCard\(r\)/g) || []).length, 2);
  assert.equal((app.match(/ownSkillRail\(s\)/g) || []).length, 2);
});

test("a saved debrief asks for the run's current state and repaints the weights line", async () => {
  const c = load();
  const host = { innerHTML: "" };
  const asked = [];
  c.document = { getElementById: (id) => (id === "ownSkillWeight" ? host : null) };
  c.apiGet = async (p) => { asked.push(p); return { ok: true, json: async () => ({ enabled: true, runs: [{ id: 7, use: false }] }) }; };
  const timers = [];
  c.setTimeout = (f) => timers.push(f);
  const r = JSON.parse(JSON.stringify(REPORT));     // saved: use true, area off
  c.ownSkillCard(r);
  c.ownSkillCard(r);                                // a repaint doesn't ask again
  assert.equal(timers.length, 1);
  await timers[0]();
  await new Promise((res) => setImmediate(res));
  assert.deepEqual(asked, ["/api/model-skill/own?area=v44.0N083.0W"]);
  assert.match(host.innerHTML, /Put it back/);
  assert.equal(r.own_skill.run.enabled, true);
});

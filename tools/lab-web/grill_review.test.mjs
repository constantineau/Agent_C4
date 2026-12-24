// Lab grill fixes on Fleet, Deploy, Monitor, Debrief, Learnings and Polar (#570 #572 #574 #564 #580).
// Run: node --test tools/lab-web/grill_review.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "app.js"), "utf8");
const css = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "styles.css"), "utf8");

function grab(name) {
  const m = new RegExp(`\\n((?:async )?function ${name}\\(|const ${name} |let ${name} )`).exec(src);
  assert.ok(m, `${name} found in app.js`);
  const rest = src.slice(m.index + 1);
  const end = /\n(?=(?:async )?function |const |let |var |window\.|document\.|\/\/|\/\*|\[)/.exec(rest.slice(1));
  return end ? rest.slice(0, end.index + 1) : rest;
}
function run(names, ctx) {
  vm.createContext(ctx);
  vm.runInContext(names.map(grab).join("\n") + "\nthis.__f = {" + names.join(",") + "};", ctx);
  return ctx.__f;
}
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const body = (name) => grab(name);

test("#570 our blank Sail # / MMSI are flagged, amber; nothing when both are set", () => {
  const f = run(["fleetOwnMissing"], { esc });
  const both = f.fleetOwnMissing({ boat: "C4" });
  assert.match(both, /banner warn/);
  assert.match(both, /Sail # and MMSI are blank/);
  assert.match(f.fleetOwnMissing({ sail: "CAN 1" }), /MMSI is blank/);
  assert.equal(f.fleetOwnMissing({ sail: "CAN 1", mmsi: "316000000" }), "");
  assert.ok(body("paintFleet").includes("${fleetOwnMissing(own)}"));
});

test("#570 the folded start times show our division's gun, zone named", () => {
  const ctx = { esc };
  const f = run(["_WALL_ISO", "tzOffsetMs", "zonedWallToEpoch", "gunEpoch", "epochToWall", "tzAbbr", "fleetGunText"], ctx);
  const e = Date.UTC(2026, 6, 18, 15, 40) / 1000;     // 11:40 EDT
  assert.equal(f.fleetGunText(e, "America/Detroit"), "2026-07-18 11:40 EDT");
  // An ISO start with no race zone still names this browser's zone (Codex #612).
  const g2 = run(["_WALL_ISO", "tzOffsetMs", "zonedWallToEpoch", "gunEpoch", "epochToWall", "tzAbbr", "localZone", "fleetGunText"], { esc });
  assert.match(g2.fleetGunText("2026-07-18T15:40:00Z", ""), / [A-Z][A-Za-z0-9+:-]+$/);
  const g = body("fleetGunsCard");
  assert.ok(g.includes("ours (${esc(ourDiv)})") && g.includes("ourGun"));
});

test("#570 handicap columns right-align; Saved shows an age", () => {
  assert.match(css, /table\.fleet-tbl th\.num, table\.fleet-tbl td\.num \{ text-align: right;/);
  assert.ok(body("fleetGlance").includes('<td class="num">'));
  assert.ok(body("paintFleet").includes("stampAgo(fleetSavedAt(d))"));
  const ctx = { Lab: {} };
  const f = run(["fleetSavedAt"], ctx);
  const d = { saved_at: 100 };
  assert.equal(f.fleetSavedAt(d), 100);
  ctx.Lab.savedNow = { d, at: 200 };
  assert.equal(f.fleetSavedAt(d), 200);
  assert.equal(f.fleetSavedAt({ saved_at: 5 }), 5);    // a save of another race's copy doesn't count
});

test("#572 #574 local time with zone and age", () => {
  const ctx = { Date };
  const f = run(["depAgo", "localZone", "localStamp", "stampAgo"], ctx);
  const e = Math.round(Date.now() / 1000) - 2 * 3600;
  const s = f.stampAgo(e);
  assert.match(s, /^[A-Z][a-z]{2} \d{1,2} \d{2}:\d{2} \S+ \(2 h ago\)$/);
  assert.equal(f.localStamp(null), "—");
  assert.equal(f.stampAgo(0), "—");
});

test("#572 Use this one asks first, naming both versions; Cancel posts nothing", async () => {
  const asked = [];
  let answer = "cancel";
  const posts = [];
  const ctx = {
    esc, Date,
    Dep: { raceId: "r", ready: { playbooks: [{ id: "a", rev: 3, signed_at: 1 }, { id: "b", rev: 5, signed_at: 2 }], lock_in: { playbook_id: "a" } } },
    askModal: async (title, html, btns) => { asked.push({ title, html, btns }); return answer; },
    apiPost: async (u, b) => { posts.push(b); return { ok: true }; },
    renderDeploy: () => {}, alert: () => {},
  };
  const f = run(["depAgo", "localZone", "localStamp", "stampAgo", "depConfirmSwitch", "depActivate"], ctx);
  await f.depActivate("b");
  assert.equal(asked[0].title, "Use v5 instead of v3?");
  assert.match(asked[0].html, /from <b>v3<\/b> to <b>v5<\/b>/);
  assert.match(asked[0].html, /next Send to boat/);
  assert.equal(posts.length, 0);
  answer = "yes";
  await f.depActivate("b");
  assert.equal(JSON.stringify(posts), JSON.stringify([{ race_id: "r", playbook_id: "b" }]));
});

test("#574 COG is three digits with a degree sign", () => {
  const f = run(["cog3"], {});
  assert.equal(f.cog3(81), "081°");
  assert.equal(f.cog3(0), "000°");
  assert.equal(f.cog3(359.6), "000°");
  assert.equal(f.cog3(-10), "350°");
  assert.ok(body("paintMonitor").includes("cog3(f.cog)") && body("paintMonitor").includes("cog3(own.cog)"));
});

test("#574 kn everywhere on these screens, never kts", () => {
  for (const name of ["paintMonitor", "monDrawOwn", "monLegend", "learnProposalReview", "learnConfigCard", "debTrackScore", "paintLearnings"]) {
    assert.ok(!/\bkts\b/.test(body(name)), `${name} has no "kts"`);
  }
});

test("#574 Monitor clock names its zone; polar labels are 14; built is not raw ISO", () => {
  assert.ok(body("paintMonitor").includes("monClock(Mon.lastAt)") && !body("paintMonitor").includes("toLocaleTimeString"));
  const svg = body("polSvg");
  assert.ok(!/font-size="1[0-3]"/.test(svg), "no SVG text under 14");
  assert.ok(svg.includes("if (v < maxV - 1e-9) out.push"), "no number on the outer ring, so it can't run into the 0° label (Gemini #612)");
  assert.ok(body("paintPolar").includes("stampAgo(d.generated_at)"));
  assert.ok(body("paintPolar").includes('<span class="nowrap"><span class="muted">lines by:</span>'));
});

test("#574 Learnings says when a suggestion's data was sailed", () => {
  const f = run(["isoDate", "depAgo", "learnRecDates"], { Date });
  const t = Date.UTC(2026, 6, 18, 17, 3) / 1000;
  const s = f.learnRecDates([{ window_start: t }, { window_start: t - 3 * 86400 }, { window_start: t }]);
  assert.match(s, /^ · sailed 2026-07-15, 2026-07-18 \(\d+ days ago\)$/);
  assert.equal(f.learnRecDates([]), "");
});

test("#564 routine values are not red", () => {
  assert.ok(!body("learnProposalReview").includes('"bad"'), "speed changes carry no red");
  assert.ok(body("paintMonitor").includes('<span class="pill">${fixes.length} boats</span>'));
  const f = run(["fcEndOf", "fcEndBanner"], { esc });
  const b = f.fcEndBanner(["Forecast ends 12:00Z, 6 h before the finish."]);
  assert.match(b, /banner warn fc-end/);
  assert.ok(!b.includes("pill bad"));
});

test("#580 the debrief report sits above Recordings and Practice sails", () => {
  const p = body("paintDebrief");
  const raced = p.slice(p.indexOf("<h3>Debrief"));
  assert.ok(raced.indexOf("${body}") < raced.indexOf("${debRecordingsCard()}"));
  assert.ok(raced.indexOf("${debRecordingsCard()}") < raced.indexOf("${debPracticeCard()}"));
  // practice sails fold when a race's report is on screen
  const ctx = { esc, Deb: { raceId: "r", report: { available: true }, practice: { recordings: [] }, job: {} },
    debRecRows: () => "", debProgress: () => "", debJobIsPractice: () => false };
  const f = run(["debPracticeCard"], ctx);
  assert.match(f.debPracticeCard(), /^<details class="card"/);
  ctx.Deb.report = null;
  assert.match(f.debPracticeCard(), /<h3>Practice sails/);
});

test("#574 #581 Recordings rows: plain words for the LOG time and measured spots", () => {
  const r = body("debRecRows");
  assert.ok(r.includes("LOG was on for") && r.includes("The debrief uses all"));
  assert.ok(!r.includes("measured points") && !r.includes("measured cells"));
});

test("#570 an offsetless ISO gun is the race's wall time, not the browser's (Codex #612)", () => {
  const f = run(["_WALL_ISO", "tzOffsetMs", "zonedWallToEpoch", "gunEpoch", "epochToWall", "tzAbbr", "localZone", "fleetGunText"], { esc });
  // the input box and the summary both read 11:40 in the race zone, whatever the browser zone
  assert.equal(f.epochToWall("2026-07-18T11:40", "America/Detroit"), "2026-07-18T11:40");
  assert.equal(f.fleetGunText("2026-07-18T11:40:00", "America/Detroit"), "2026-07-18 11:40 EDT");
  assert.equal(f.fleetGunText("2026-07-18 11:40:00", "America/Detroit"), "2026-07-18 11:40 EDT", "space separator (Codex #612)");
  assert.equal(f.epochToWall("2026-07-18 11:40", "America/Detroit"), "2026-07-18T11:40", "input value keeps the T");
  assert.equal(f.gunEpoch("2026-07-18T11:40", "America/Detroit"), Date.UTC(2026, 6, 18, 15, 40) / 1000);
  // a real instant still converts
  assert.equal(f.epochToWall("2026-07-18T15:40:00Z", "America/Detroit"), "2026-07-18T11:40");
});

test("#570 the blank Sail #/MMSI warning updates as you type (Codex #612)", () => {
  assert.ok(body("paintFleet").includes('id="fleet-own-missing"') || src.includes('<div id="fleet-own-missing">${fleetOwnMissing(own)}</div>'));
  assert.ok(body("fleetOwnSet").includes('getElementById("fleet-own-missing")'));
});

test("#570 a race wall-time gun with no or a bad race zone doesn't guess or crash (Codex #612)", () => {
  const f = run(["_WALL_ISO", "tzOffsetMs", "zonedWallToEpoch", "gunEpoch", "epochToWall", "tzAbbr", "localZone", "fleetGunText"], { esc });
  assert.equal(f.fleetGunText("2026-07-18T11:40", ""), "2026-07-18 11:40 (set the race's time zone)");
  assert.equal(f.gunEpoch("2026-07-18T11:40", ""), null);
  assert.doesNotThrow(() => f.fleetGunText("2026-07-18T11:40", "Not/AZone"));
  assert.equal(f.fleetGunText("2026-07-18T11:40", "Not/AZone"), "2026-07-18 11:40 (set the race's time zone)");
});

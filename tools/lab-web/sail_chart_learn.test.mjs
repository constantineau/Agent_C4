// "From our sailing" (#501 part 4): the pure logic of vps/lab/web/sailchart_learn.js — the summary
// line, per-race selection, the proposal rows with Accept / Reject, the highlighted cells and the
// per-stretch dots. Loaded together with sailchart.js (it draws on the editor's chart scale).
// Run: node --test tools/lab-web/sail_chart_learn.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const src = fs.readFileSync(path.join(web, "sailchart.js"), "utf8") + "\n"
  + fs.readFileSync(path.join(web, "sailchart_learn.js"), "utf8");

function lab(extra = {}) {
  const ctx = { ...extra, window: { addEventListener: () => {} }, Opt: {},
    esc: (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;") };
  vm.createContext(ctx);
  vm.runInContext(src + `\nthis.__f = { SCD, scX, scY, SCL, SCs, sclDur, sclRecordings, sclSummary,
    sclEvidence, sclChangeLines, sclBlock, sclProposalHtml, sclPanelHtml, sclRects, sclDotsOf, sclDots, sclChartLayer, sclTicket, sclCurrent, sclLook };`, ctx);
  return ctx.__f;
}
const plain = (x) => JSON.parse(JSON.stringify(x));

const PROP = {
  id: 7, status: "proposed", stale: false, chart_version: 1,
  text: "Move J2/J3 from 14 to 12 kn at 30–50°: 9 stretches, J3 0.4 kn faster (100% vs 94% of polar).",
  proposal: { sails: ["J3", "J2"], cells: [[40, 45, 12, 14], [45, 50, 12, 14]],
    evidence: { J3: { n: 5, seconds: 600, pct: 100 }, J2: { n: 4, seconds: 480, pct: 94.2 }, kn: 0.4 },
    preview: { problem: null, change: {
      J3: { added: [[6, 2], [6, 3]], lost: [], added_boxes: [[40, 45, 12, 14], [45, 50, 12, 14]], lost_boxes: [],
        polygon: [[30, 12], [30, 30], [100, 30], [100, 14], [50, 14], [50, 12]] },
      J2: { added: [], lost: [[6, 2], [6, 3], [6, 9]], added_boxes: [], lost_boxes: [[40, 45, 12, 14], [45, 50, 12, 14], [75, 80, 12, 14]],
        polygon: [[30, 0], [30, 12], [100, 12], [100, 0]] } } } },
};
const DATA = {
  built: true,
  races: [{ recording: 100.5, name: "Race A", stretches: 9, sail_taps: 4 },
    { recording: 200.5, name: "Race B", stretches: 0, sail_taps: 0 },
    { recording: 300.5, name: "Bench", skipped: "window derived from a source that is not this boat" }],
  counts: { stretches: 12, two_sails_one_slot: 3 },
  stretches: [{ twa: 45, tws: 13, sail: "J3", seconds: 120 }, { twa: 44, tws: 13.2, sail: null, seconds: 400 }],
  proposals: [PROP],
  decided: [{ status: "applied", applied_version: 2, decided_at: 1784000000, text: "Add A3 at 10–12 kn", decided_note: "ok" },
    { status: "rejected", decided_at: 1784000000, text: "Use J1, not J2", decided_note: "" }],
  rules: { min_seconds: 60, min_stretches: 3 },
};

test("durations in plain words", () => {
  const f = lab();
  assert.equal(f.sclDur(30), "30 s");
  assert.equal(f.sclDur(600), "10 min");
  assert.equal(f.sclDur(null), "");
});

test("per-race selection: all ticked asks for all, else the ticked ones", () => {
  const f = lab();
  assert.equal(f.sclRecordings(DATA.races, []), null);
  assert.deepEqual(plain(f.sclRecordings(DATA.races, [200.5])), [100.5]);
  assert.deepEqual(plain(f.sclRecordings(DATA.races, [100.5, 200.5])), []);
  assert.equal(f.sclRecordings(DATA.races, [300.5]), null);       // a skipped race isn't a choice
});

test("the summary says what was found and what was left out", () => {
  const f = lab();
  assert.equal(f.sclSummary(null), "Not looked yet.");
  assert.equal(f.sclSummary(DATA),
    "12 steady stretches in 2 races. 1 with no sail taps. 3 left out: two jibs or two kites up.");
});

test("a proposal shows its evidence and Accept / Reject", () => {
  const f = lab();
  assert.deepEqual(plain(f.sclEvidence(PROP)),
    ["J3: 5 stretches, 10 min, boat speed vs polar 100%", "J2: 4 stretches, 8 min, boat speed vs polar 94%"]);
  const h = f.sclProposalHtml(PROP, 7, false);
  assert.match(h, /Move J2\/J3 from 14 to 12 kn/);
  assert.match(h, /sclDecide\(7,'accept'\)/);
  assert.match(h, /sclDecide\(7,'reject'\)/);
  assert.match(h, /scl-prop sel/);
  assert.doesNotMatch(h, /disabled/);              // picked, change shown: Accept is on
});

test("Accept is off until the change is on the chart, and on a stale proposal or unsaved edits", () => {
  const f = lab();
  const stale = f.sclProposalHtml({ ...PROP, stale: true }, 7, false);
  assert.match(stale, /Accept<\/button>/);
  assert.match(stale, /disabled title="The chart changed. Look again."/);
  const dirty = f.sclProposalHtml(PROP, 7, true);
  assert.match(dirty, /disabled title="Save or undo your edits first."/);
  assert.equal((dirty.match(/disabled/g) || []).length, 1);
  const unpicked = f.sclProposalHtml(PROP, null, false);
  assert.match(unpicked, /disabled title="Pick it to see the change on the chart."/);
  assert.doesNotMatch(unpicked, /spots added/);
});

test("the picked proposal lists the whole change, the redraw's losses too", () => {
  const f = lab();
  assert.deepEqual(plain(f.sclChangeLines(PROP)), ["J3: 2 spots added", "J2: 3 spots removed"]);
  const h = f.sclProposalHtml(PROP, 7, false);
  assert.match(h, /J2: 3 spots removed/);
  assert.match(h, /redraws J3 and J2 in 5° and 2 kn steps/);
});

test("a change that can't be drawn says why and offers no Accept", () => {
  const f = lab();
  const bad = { ...PROP, proposal: { ...PROP.proposal, preview: { problem: "Can't add this to A3 as one shape: it isn't joined to the shape now. Draw it by hand.", change: null } } };
  const h = f.sclProposalHtml(bad, 7, false);
  assert.doesNotMatch(h, /Accept<\/button>/);
  assert.match(h, /Reject<\/button>/);
  assert.match(h, /isn't joined/);
  assert.deepEqual(plain(f.sclChangeLines(bad)), []);
});

test("the panel: races to tick, proposals, the decisions kept", () => {
  const f = lab();
  const h = f.sclPanelHtml(DATA, { off: [200.5], sel: null, busy: false, msg: "" }, false);
  assert.match(h, /From our sailing/);
  assert.match(h, /Look again/);
  assert.match(h, /onchange="sclToggleRace\(100\.5\)"/);
  assert.match(h, /<input type="checkbox" checked\s+onchange="sclToggleRace\(100\.5\)"/);
  assert.match(h, /<input type="checkbox"\s+onchange="sclToggleRace\(200\.5\)"/);
  assert.match(h, /Bench: not counted/);
  assert.match(h, /Accepted, saved as v2/);
  assert.match(h, /Rejected/);
  const none = f.sclPanelHtml({ ...DATA, proposals: [] }, { off: [] }, false);
  assert.match(none, /No changes to propose\. A proposal needs 3 stretches of each sail\./);
  const fresh = f.sclPanelHtml(null, { off: [] }, false);
  assert.match(fresh, /Look at our sailing/);
  assert.doesNotMatch(fresh, /Read the log again/);
});

test("the proposal's cells and its whole change are drawn on the editor's scale", () => {
  const f = lab();
  const r = f.sclRects(PROP);
  assert.equal((r.match(/class="scl-cell"/g) || []).length, 2);
  assert.equal((r.match(/class="scl-add"/g) || []).length, 2);
  assert.equal((r.match(/class="scl-lost"/g) || []).length, 3);
  assert.equal((r.match(/class="scl-new"/g) || []).length, 2);
  const x = f.scX(40).toFixed(1), y = f.scY(14).toFixed(1), w = (f.scX(45) - f.scX(40)).toFixed(1);
  assert.match(r, new RegExp(`x="${x}" y="${y}" width="${w}"`));
  assert.equal(f.sclRects({ proposal: { cells: [[0, 20, 0, 2]] } }), "");    // off the chart
  // the layer shows only the picked proposal of this boat
  f.SCs.bid = "b"; f.SCL.bid = "b"; f.SCL.data = DATA; f.SCL.sel = null;
  assert.equal(f.sclChartLayer(), "");
  f.SCL.sel = 7;
  assert.equal(f.sclChartLayer(), r);
  f.SCL.bid = "other";
  assert.equal(f.sclChartLayer(), "");
});

test("one dot per stretch, sized by its length; none before a look", () => {
  const f = lab();
  assert.equal(f.sclDotsOf(null), null);
  assert.equal(f.sclDotsOf({ built: true, stretches: [] }), null);
  const d = plain(f.sclDotsOf(DATA));
  assert.equal(d.length, 2);
  assert.deepEqual(d[0], { twa: 45, tws: 13, sail: "J3", r: 4.2 });
  assert.equal(d[1].r, 7);                                    // capped
  f.SCs.bid = "b"; f.SCL.bid = "b"; f.SCL.data = DATA;
  assert.equal(f.sclDots().length, 2);
});

test("the race boxes are off while a look runs", () => {
  const f = lab();
  const busy = f.sclPanelHtml(DATA, { off: [], busy: true }, false);
  assert.equal((busy.match(/type="checkbox" checked disabled/g) || []).length, 2);
  const idle = f.sclPanelHtml(DATA, { off: [], busy: false }, false);
  assert.doesNotMatch(idle, /checkbox[^>]*disabled/);
});

test("an answer a newer look replaced is dropped", async () => {
  const calls = [];
  const apiPost = (url, body) => new Promise((res) => calls.push({ body, answer: (j) => res({ ok: true, json: async () => j }) }));
  const document = { getElementById: () => null, head: { appendChild: () => {} } };
  const f = lab({ apiPost, document, stale: () => false });
  f.SCs.bid = "b"; f.SCL.bid = "b"; f.SCL.data = DATA;
  const first = f.sclLook(false);                   // all races
  f.SCL.busy = false; f.SCL.off = [100.5];          // (a box changed in between)
  const second = f.sclLook(false);                  // Race B only
  assert.equal(calls.length, 2);
  calls[1].answer({ ...DATA, counts: { stretches: 0 }, proposals: [] });
  await second;
  calls[0].answer({ ...DATA, counts: { stretches: 99 } });    // the older answer, late
  await first;
  assert.equal(f.SCL.data.counts.stretches, 0);
  assert.equal(f.SCL.busy, false);
  assert.equal(f.sclCurrent(f.SCL.seq, "b"), true);
  assert.equal(f.sclCurrent(f.SCL.seq - 1, "b"), false);
});

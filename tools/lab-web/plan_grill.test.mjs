// Lab Plan menu grill fixes: Course & marks (#578 #579 #567), Find route (#571 #581), Races (#568),
// Rules & checklist (#565). Pulls named top-level helpers out of vps/lab/web/app.js and runs them in
// a VM; markup-only fixes are checked as text. Run: node --test tools/lab-web/plan_grill.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const src = fs.readFileSync(path.join(web, "app.js"), "utf8");
const css = fs.readFileSync(path.join(web, "styles.css"), "utf8");
const ChartRead = createRequire(import.meta.url)(path.join(web, "chartread.js"));

function grab(name) {
  const m = new RegExp(`\\n((?:async )?function ${name}\\(|const ${name} |let ${name} )`).exec(src);
  assert.ok(m, `${name} found in app.js`);
  const rest = src.slice(m.index + 1);
  const end = /\n(?=(?:async )?function |const |let |var |window\.|document\.|\/\/|\/\*|\[)/.exec(rest.slice(1));
  return end ? rest.slice(0, end.index + 1) : rest;
}
function load(names, extra = {}) {
  const ctx = { console, ChartRead, Lab: {}, Opt: {}, Intl, Date, ...extra };
  vm.createContext(ctx);
  vm.runInContext(names.map(grab).join("\n").replace(/^(const|let) /gm, "var "), ctx);
  return ctx;
}

// ---------- Course & marks ----------
const COURSE = {
  start: { lat: 43, lon: -82.4 },
  marks: [
    { seq: 1, name: "Gate", type: "gate", lat: 45, lon: -81.9, lat2: 45, lon2: -81.7 },
    { seq: 2, name: "Island", type: "island", lat: 45.6, lon: -82.9 },
  ],
  finish: { points: [{ lat: 45.8, lon: -84.6 }, { lat: 45.8, lon: -84.62 }] },
};

test("legs: start → gate middle → mark → finish-line middle, with a total (#579)", () => {
  const ctx = load(["courseLegs"]);
  const { legs, total } = ctx.courseLegs(COURSE, ChartRead.distNm);
  assert.equal(legs.length, 3);
  const exp = ChartRead.distNm({ lat: 43, lon: -82.4 }, { lat: 45, lon: -81.8 });
  assert.ok(Math.abs(legs[0].nm - exp) < 1e-9, "gate leg ends at the gate's middle");
  assert.ok(legs[2].finish && !legs[0].finish);
  assert.ok(Math.abs(total - legs.reduce((a, l) => a + l.nm, 0)) < 1e-9);
});

test("legs: a missing position blanks its legs and the total (#579)", () => {
  const ctx = load(["courseLegs"]);
  const c = JSON.parse(JSON.stringify(COURSE));
  c.marks[1].lat = null;
  const { legs, total } = ctx.courseLegs(c, ChartRead.distNm);
  assert.equal(legs[1].nm, null);
  assert.equal(legs[2].nm, null);
  assert.equal(total, null);
  assert.equal(ctx.courseLegs({ ...COURSE, finish: null }, ChartRead.distNm).total, null, "no finish, no total");
});

test("the legs line reads in plain words, with the documents' distance when known (#579)", () => {
  const ctx = load(["esc", "courseLegs", "courseLegsLine"]);
  ctx.esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const h = ctx.courseLegsLine({ ...COURSE, distance_nm: 259 });
  assert.match(h, /Leg 1: \d+\.\d nm · Leg 2: \d+\.\d nm · To finish: \d+\.\d nm · <b>Total \d+\.\d nm<\/b>/);
  // the shown legs add up to the shown total, give or take the last decimal (Gemini: 139+49+65+8.5 ≠ 260)
  const shown = [...h.matchAll(/(?:Leg \d|To finish): (\d+\.\d) nm/g)].map((m) => Number(m[1]));
  const tot = Number(h.match(/Total (\d+\.\d) nm/)[1]);
  assert.ok(Math.abs(shown.reduce((a, b) => a + b, 0) - tot) <= 0.05 * shown.length + 1e-9);
  assert.match(h, /race documents say 259 nm/);
  const c = JSON.parse(JSON.stringify(COURSE)); c.start.lat = null;
  assert.match(ctx.courseLegsLine(c), /Leg 1: no position yet.*Total: set every position first/);
});

test("lat/lon boxes carry their name; the narrow table shows it, the wide one has the header (#578)", () => {
  const ctx = load(["esc", "latLonIn"]);
  ctx.esc = (s) => String(s == null ? "" : s);
  const h = ctx.latLonIn("Lat", 45.1, "editStart(0,'lat',this.value)");
  assert.match(h, /<label class="cll"><span>Lat<\/span><input class="cin" value="45.1"/);
  const card = grab("courseEditCard");
  assert.equal((card.match(/latLonIn\("Lat"/g) || []).length, 3, "start, mark, gate end 2");
  assert.ok(!card.includes('placeholder="start lat"'));
  assert.match(css, /\.marktable \.cll > span \{ display: none; \}/);
  assert.match(css, /@container pane \(max-width: 900px\) \{[^]*\.marktable \.cll > span \{ display: inline; \}/);
});

test("finish name grows, ✕ sits on the mark's first line with a 44 px tap (#578)", () => {
  const fin = grab("finishEditor");
  assert.ok(!fin.includes("width:160px") && fin.includes("fin-name"));
  assert.match(css, /\.finrow \.fin-name \{[^}]*flex: 1 1/);
  const card = grab("courseEditCard");
  assert.match(card, /<td class="mk-act">/);
  assert.match(css, /\.marktable td\.mk-act \{ grid-area: 1 \/ 5;/);
  assert.match(css, /\.mk-rm \{ min-width: 44px; \}/);
});

test("Save and the message ride in Find route's sticky bar, above the Unsaved bar (#579)", () => {
  const p = grab("paintCourse");
  assert.match(p, /<div class="opt-run course-run">[^]*saveCourseBtn[^]*saveAndGameplan[^]*id="courseMsg"/);
  assert.match(css, /\.pane \.opt-run \{ position: sticky; bottom: 0;/);
  assert.match(css, /body\.has-savebar \.pane \.course-run \{ bottom:/);
  assert.match(css, /\.coursemap \{ position: relative; z-index: 0; \}/);   // Leaflet stays under the bar
});

// A fake Leaflet: x = lon * 100 px, y = -lat * 100 px; labels are 8 px per letter.
function fakeLeaflet() {
  const markers = [];
  const map = {
    handlers: {}, on(ev, f) { for (const e of ev.split(" ")) this.handlers[e] = f; return this; },
    fitBounds() {}, setView() {}, invalidateSize() {}, remove() {},
    getContainer: () => ({ getBoundingClientRect: () => ({ left: -1e6, right: 1e6, top: -1e6, bottom: 1e6 }) }),
    latLngToContainerPoint: (ll) => {
      const x = ll[1] * 100, y = -ll[0] * 100;
      return { x, y, distanceTo: (o) => Math.hypot(o.x - x, o.y - y) };
    },
  };
  const layer = () => ({ addTo() { return this; } });
  const L = {
    map: () => map, tileLayer: layer, polyline: layer, circle: layer,
    popup: () => ({ setLatLng() { return this; }, setContent() { return this; }, openOn() {} }),
    circleMarker(ll) {
      const cls = new Set();
      const mk = {
        ll, getLatLng: () => ll, on() { return this; }, addTo() { return this; },
        bindTooltip(content, options) {
          const t = { content, options: { ...options },
            getContent() { return this.content; }, setContent(c) { this.content = c; }, update() {},
            el: { classList: { add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c) },
              getBoundingClientRect: () => {
                const p = map.latLngToContainerPoint(ll), w = t.content.length * 8;
                const left = t.options.direction === "right" ? p.x + 8 : p.x - 8 - w;
                return { left, right: left + w, top: p.y - 8, bottom: p.y + 8, width: w };
              } },
            getElement() { return this.el; } };
          this.tip = t; return this;
        },
        getTooltip() { return this.tip; },
        hidden: () => cls.has("cm-hidden"),
      };
      markers.push(mk); return mk;
    },
  };
  return { L, map, markers };
}
function drawFinish(dLon) {
  const { L, markers } = fakeLeaflet();
  const ctx = load(["esc", "PAIR_PX", "drawCourseMap"], {
    L, window: { L: true }, document: { getElementById: () => ({}) }, setTimeout: (f) => f(),
  });
  ctx.drawCourseMap("m", { start: { lat: 40, lon: -80 }, marks: [],
    finish: { points: [{ lat: 45, lon: -84 }, { lat: 45, lon: -84 + dLon }] } });
  return markers.slice(1);   // the two finish pins
}

test("two finish ends close together share one label, 'Finish line' (#567)", () => {
  const [a, b] = drawFinish(0.1);   // 10 px apart
  assert.equal(a.tip.getContent(), "Finish line");
  assert.ok(!a.hidden() && b.hidden(), "only the first end is labelled");
});

test("two finish ends far apart keep their own labels (#567)", () => {
  const [a, b] = drawFinish(3);     // 300 px apart
  assert.equal(a.tip.getContent(), "Finish");
  assert.equal(b.tip.getContent(), "Finish (2)");
  assert.ok(!a.hidden() && !b.hidden());
});

test("gate ends pair the same way; the second end is 'end 2', not a compass guess (#567)", () => {
  const d = grab("drawCourseMap");
  assert.match(d, /pair\(pin\(m\.lat, m\.lon, m\.name, [^)]*\), pin\(m\.lat2, m\.lon2, m\.name \+ " \(end 2\)"/);
  assert.ok(!d.includes('" (NE)"'));
});

// ---------- Find route ----------
test("each ? stays with its control; only Find route rides in the sticky bar (#571)", () => {
  const g = grab("renderGameplan");
  const opts = g.slice(g.indexOf('<div class="opt-opts">'), g.indexOf('<div class="opt-run">'));
  const run = g.slice(g.indexOf('<div class="opt-run">'), g.indexOf("Routes the course on live weather"));
  assert.equal((opts.match(/qhelp\(/g) || []).length, (opts.match(/<span class="optpair">[^]*?qhelp\([^]*?<\/span>/g) || []).length);
  for (const id of ["optAvoid", "optWaves", "optCurrent", "optPerModel", "optCrit", "optRes"]) assert.ok(opts.includes(`id="${id}"`), id);
  assert.ok(run.includes('id="optRun"') && !run.includes("qhelp(") && !run.includes("optchk"));
  assert.match(css, /\.optpair \{ display: inline-flex;/);
});

test("one tap puts the gun time in Start, in the race's zone (#571)", () => {
  const ctx = load(["esc", "epochToWall", "tzAbbr", "optTz", "optGunBtn", "optUseGun", "optWhen"]);
  const inp = { value: "" };
  ctx.document = { getElementById: (id) => (id === "optStart" ? inp : null) };
  let got = null; ctx.optStartInput = (v) => { got = v; };
  ctx.Opt = { def: { timezone: "America/Detroit" }, startDefault: null };
  assert.equal(ctx.optGunBtn(), "", "no gun time, no button");
  ctx.Opt.startDefault = { race_start: { epoch: Date.UTC(2026, 6, 18, 17, 0) / 1000, division: "E" } };
  assert.match(ctx.optGunBtn(), /Use gun time/);
  ctx.optUseGun();
  assert.equal(inp.value, "2026-07-18T13:00");
  assert.equal(got, "2026-07-18T13:00");
  assert.match(grab("renderGameplan"), /optGunBtn\(\)/);
});

test("start note dates read one way: 18 Jul 2026 13:00 EDT (#571 G158)", () => {
  const ctx = load(["esc", "epochToWall", "tzAbbr", "optWhen"]);
  const e = Date.UTC(2026, 6, 18, 17, 0) / 1000;
  assert.equal(ctx.optWhen(e, "America/Detroit"), "18 Jul 2026 13:00 EDT");
  assert.equal(ctx.optWhen(e, ""), "18 Jul 2026 17:00 UTC");
  assert.match(grab("optStartNote"), /optWhen\(/);
});

test("no-go depth says where the margin comes from (#571 G72)", () => {
  const ctx = load(["depthUnit", "depthVal", "depthTxt", "depthWhy"]);
  ctx.Opt = { depthUnit: "ft" };
  assert.equal(ctx.depthWhy({ draft_m: 2.1336, safety_depth_m: 2.62 }), " (7.0 ft draft + 1.6 ft margin)");
  assert.equal(ctx.depthWhy({ draft_m: 2, safety_depth_m: 2 }), "");
  assert.equal(ctx.depthWhy({ draft_m: null, safety_depth_m: 3 }), "");
  assert.match(grab("optChartControls"), /depthWhy\(ab\)/);
});

test("each weather model shows its newest run and age before a route (#581)", () => {
  const ctx = load(["optModelRun"]);
  const now = Date.UTC(2026, 11, 24, 16, 0) / 1000;
  assert.equal(ctx.optModelRun({ cycle: "2026-12-24T12:00Z" }, now), "12Z run, 4 h old");
  assert.equal(ctx.optModelRun({}, now), "");
  assert.equal(ctx.optModelRun({ cycle: "soon" }, now), "");
  assert.match(grab("optModelChecks"), /optModelRun\(m\[k\]/);
});

test("route-check lines wrap instead of running off the box (#571)", () => {
  assert.match(grab("safetyPanel"), /class="pill bad pill-block"/);
  assert.match(css, /\.pill\.pill-block \{[^}]*white-space: normal; overflow-wrap: anywhere;/);
});

test("the chart's zoom buttons follow the theme (#571 G160)", () => {
  assert.match(css, /\.leaflet-bar a, \.leaflet-bar a:hover \{ background: var\(--panel\); color: var\(--ink\);/);
});

// ---------- Races ----------
test("Approve with open warnings asks first, naming the count (#568)", async () => {
  const asked = [];
  const ctx = load(["approveOk"]);
  ctx.askModal = async (title) => { asked.push(title); return ctx.answer; };
  ctx.Lab = { editVal: { warnings: [] } };
  assert.equal(await ctx.approveOk(), true);
  assert.equal(asked.length, 0, "nothing open: no question");
  ctx.Lab.editVal.warnings = Array(8).fill("w");
  ctx.answer = "no";
  assert.equal(await ctx.approveOk(), false);
  assert.equal(asked[0], "Approve with 8 open warnings?");
  ctx.answer = "yes";
  assert.equal(await ctx.approveOk(), true);
  ctx.Lab.editVal.warnings = ["w"];
  await ctx.approveOk();
  assert.equal(asked.at(-1), "Approve with 1 open warning?");
  assert.match(grab("detailApprove"), /if \(approved && !\(await approveOk\(\)\)\) return;/);
});

test("warnings show as a list, one link each (#568)", () => {
  const ctx = load(["esc", "PYS", "pyUnq", "CHECK_WORDS", "CHECK_TAB", "plainCheck", "detailBanner"]);
  ctx.esc = (s) => String(s == null ? "" : s);
  ctx.Lab = { editDef: { courses: [] } };
  const h = ctx.detailBanner({ warnings: ["no requirements/checklist items", "tracker block has no provider"] });
  assert.match(h, /<b>Check these \(2\)<\/b><ul class="checks"><li>No checklist items yet\. <a href="#rules">Rules →<\/a><\/li><li>/);
  assert.ok(!h.includes(" · "));
  assert.match(ctx.detailBanner({ errors: ["x"] }), /1 error to fix/);
  assert.match(css, /\.banner ul\.checks li a \{[^}]*min-height: 44px/);
});

test("time zone is picked from real zone names; an unknown stored one stays (#568)", () => {
  const ctx = load(["esc", "attr", "ein", "tzSelect"]);
  const h = ctx.tzSelect("America/Detroit");
  assert.match(h, /<select class="esel"/);
  assert.match(h, /<option value="America\/Detroit" selected>America\/Detroit<\/option>/);
  assert.match(h, /<option value="Europe\/London">Europe\/London<\/option>/);
  assert.match(ctx.tzSelect("Mars/Olympus"), /<option value="Mars\/Olympus" selected>/);
  assert.match(ctx.tzSelect(""), /<option value="" selected>Not set<\/option>/);
  assert.match(grab("detailHead"), /tzSelect\(d\.timezone\)/);
});

test("race cards say what the numbers are (#568)", () => {
  const r = grab("raceItem");
  assert.match(r, /checklist items<\/span>/);
  assert.match(r, /pop up on the boat<\/span>/);
  assert.ok(!r.includes(" to iPad</span>"));
});

test("Read documents waits for a link or a PDF (#568 G180)", () => {
  const ctx = load(["ingReady"]);
  const btn = { textContent: "Read documents →", disabled: false }, need = { hidden: false }, files = { files: [] };
  ctx.document = { getElementById: (id) => ({ ingBtn: btn, ingNeed: need, ingFiles: files })[id] };
  ctx.Lab = { sources: [] };
  ctx.ingReady();
  assert.ok(btn.disabled && !need.hidden);
  ctx.Lab.sources = ["https://example.org/nor.pdf"];
  ctx.ingReady();
  assert.ok(!btn.disabled && need.hidden);
  ctx.Lab.sources = []; files.files = [{}];
  ctx.ingReady();
  assert.ok(!btn.disabled);
  btn.textContent = "Reading…"; btn.disabled = true; files.files = [];
  ctx.ingReady();
  assert.ok(btn.disabled, "a run in progress keeps its own state");
  assert.match(grab("ingestCard"), /id="ingBtn" disabled/);
});

test("the race picker shows you are on All races (#568 G110)", () => {
  assert.match(css, /body\[data-sec="races"\] \.race-pick \{/);
});

// ---------- Rules & checklist ----------
test("checklist filter: All, To iPad, Must do, Not ticked (#565)", () => {
  const ctx = load(["RULES_FILTERS"]);
  const reqs = [{ id: "a", deliver_to_ipad: true }, { id: "b", critical: true }, { id: "c" }];
  const n = (k, ck = {}) => reqs.filter((r) => ctx.RULES_FILTERS[k].keep(r, ck)).length;
  assert.deepEqual([n("all"), n("ipad"), n("crit"), n("open", { a: true })], [3, 1, 1, 2]);
  const p = grab("paintRules");
  assert.match(p, /\$\{filters\}/);
  assert.match(p, /aria-pressed/);
});

test("Rules header names the race and says what saves by itself (#565)", () => {
  const p = grab("paintRules");
  assert.match(p, /<h3>Rules &amp; Checklist <span class="fw-400 muted">— \$\{esc\(raceName\)\}<\/span><\/h3>/);
  assert.match(p, /Ticks save at once\. Other changes need <b>Save<\/b>\./);
  assert.match(p, /NOR = Notice of Race/);
  assert.match(grab("paintLearnings"), /Notes for this race <span class="fw-400 muted">— \$\{esc\(d\.name/);
});

test("legs: a gate or two-point finish with one end missing leaves the total open (Codex #613)", () => {
  const ctx = load(["courseLegs"]);
  const c = JSON.parse(JSON.stringify(COURSE));
  const fin = c.finish && c.finish.points;
  if (fin && fin.length > 1) { fin[1].lat = null; assert.equal(ctx.courseLegs(c, ChartRead.distNm).total, null, "finish half missing"); }
  const g = JSON.parse(JSON.stringify(COURSE));
  const gate = g.marks.find((m) => m.type === "gate");
  if (gate) { gate.lon2 = null; assert.equal(ctx.courseLegs(g, ChartRead.distNm).total, null, "gate half missing"); }
  const g2 = JSON.parse(JSON.stringify(COURSE));
  const gate2 = g2.marks.find((m) => m.type === "gate");
  if (gate2) { gate2.lat2 = null; gate2.lon2 = null; assert.equal(ctx.courseLegs(g2, ChartRead.distNm).total, null, "gate with no second end"); }
  assert.ok((fin && fin.length > 1) || gate, "fixture has a gate or a two-point finish");
});

test("Find route re-reads model runs on each visit and every 5 min while open (Codex #613)", () => {
  const src = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "app.js"), "utf8");
  const rg = src.slice(src.indexOf("async function renderGameplan"), src.indexOf("async function renderGameplan") + 1500);
  assert.match(rg, /else \{\s*await optRefreshModels\(\);/);
  assert.match(rg, /optRunTicker\(\);/);
  assert.match(src, /function optRunTicker\(\)[\s\S]{0,400}5 \* 60 \* 1000/);
});

test("Add item on a filtered checklist switches back to All so the blank item shows (Codex #613)", () => {
  const src = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "app.js"), "utf8");
  const ra = src.slice(src.indexOf("function reqAdd()"), src.indexOf("function reqRemove("));
  assert.match(ra, /Lab\.rulesFilter = "all"/);
});

test("Approve with unsaved edits saves first, so the warning count is current (Codex #613)", () => {
  const src = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "app.js"), "utf8");
  const da = src.slice(src.indexOf("async function detailApprove("), src.indexOf("async function approveOk("));
  const iSave = da.indexOf("await detailSave(true)"), iAsk = da.indexOf("await approveOk()");
  assert.ok(da.includes("if (approved && editDirty()) {"), "only when there are unsaved edits");
  assert.ok(iSave > 0 && iAsk > iSave, "save (fresh warnings) before the confirm");
});

test("Approve sends the snapshot it checked, repaints the warnings first, and stops if it changed (Codex #613)", () => {
  const src = fs.readFileSync(path.join(here, "..", "..", "vps", "lab", "web", "app.js"), "utf8");
  const da = src.slice(src.indexOf("async function detailApprove("), src.indexOf("async function approveOk("));
  assert.ok(da.indexOf("paintDetail();") < da.indexOf("await approveOk()"), "repaint before asking");
  // snapshot before the save; checked after the save and after the question
  assert.ok(da.indexOf("const snap = JSON.stringify(Lab.editDef);") < da.indexOf("await detailSave(true)"), "snapshot before saving");
  const afterSave = da.slice(da.indexOf("await detailSave(true)"));
  assert.match(afterSave, /if \(changed\(\)\) return stop\(\);[\s\S]*await approveOk\(\)[\s\S]*if \(changed\(\)\) return stop\(\);/);
  assert.match(da, /const sent = JSON\.parse\(snap\)/);
});

test("a gate across 180° has its middle at 180°, not 0° (Codex #613)", () => {
  const ctx = load(["courseLegs"]);
  const c = { start: { lat: 0, lon: 178 }, marks: [{ type: "gate", lat: 0, lon: 179, lat2: 0, lon2: -179 }],
    finish: { points: [{ lat: 0, lon: 178 }] } };
  const { legs, total } = ctx.courseLegs(c, ChartRead.distNm);
  assert.ok(legs[0].nm < 200, `start to the gate's middle is ~2° (${legs[0].nm} nm), not half the world`);
  assert.ok(total < 400);
});

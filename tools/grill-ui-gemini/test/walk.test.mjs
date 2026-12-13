// Personas, checklists, dedup, context, and the task walker (safety block, step cap, cost cap),
// the walker against a real headless browser on a tiny local page.
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { guard, launchBrowser } from "../src/capture.mjs";
import { describeBoat, loadContext, pickRace, raceForTimeline } from "../src/context.mjs";
import { estimateReview, estimateWalk } from "../src/estimate.mjs";
import { FindingsError, checkFindings, parseFindings, parseStep, reportMd } from "../src/findings.mjs";
import { CostMeter, FakeWalker, budgetedCall, costUsd } from "../src/models.mjs";
import { CHECKLIST_TEXT, PERSONAS, canonHeuristic, dedupFindings, personasFor, similarity } from "../src/personas.mjs";
import { systemPrompt, walkStepPrompt, walkSystem } from "../src/prompts.mjs";
import { SCREENS } from "../src/screens.mjs";
import { guardWalk, loadTasks, perform, pickTasks, runWalkthroughs, screenFor, startTime, visibleControls, walkTask } from "../src/walk.mjs";

const screen = (id) => SCREENS.find((s) => s.id === id);

test("persona routing: Lab = navigator + new crew; console = helm + trimmer + new crew", () => {
  assert.deepEqual(personasFor(screen("lab-gameplan")).map((p) => p.id), ["navigator", "newcrew"]);
  assert.deepEqual(personasFor(screen("console")).map((p) => p.id), ["helm", "trimmer", "newcrew"]);
  assert.deepEqual(personasFor(screen("console"), "helm,navigator").map((p) => p.id), ["helm"]);
  assert.deepEqual(personasFor(screen("lab-polar"), "helm"), []);
  assert.throws(() => personasFor(screen("console"), "skipper"), /--personas skipper/);
  for (const p of Object.values(PERSONAS)) assert.ok(p.brief.includes("misread"), `${p.id} names what they'd misread`);
});

test("prompts: the boat comes from the Lab, never hard-coded; checklists and persona in", () => {
  const ctx = { boatText: '"Fast", a 40-foot (12.2 m) X 40 monohull racing yacht', raceText: "Some Race, starts 2027-01-01" };
  const s = systemPrompt(ctx, PERSONAS.helm);
  assert.match(s, /40-foot/);
  assert.match(s, /Some Race/);
  assert.match(s, /Helm glancing/);
  assert.doesNotMatch(s, /33-foot/);
  for (const id of ["N1", "N10", "WCAG-1.4.3", "WCAG-2.5.8", "HIG-44", "C4-RED", "C4-14PX", "C4-WIND", "C4-PLAIN"]) assert.ok(CHECKLIST_TEXT.includes(`- ${id}:`), id);
  assert.doesNotMatch(systemPrompt({}, PERSONAS.navigator), /undefined/);
  const w = walkSystem(ctx, PERSONAS.trimmer, { goal: "Find X", success: "you see X" });
  assert.match(w, /YOUR TASK: Find X/);
  assert.match(w, /give_up/);
});

test("heuristics: model spellings map to the checklist ids", () => {
  assert.equal(canonHeuristic("N4"), "N4");
  assert.equal(canonHeuristic("Nielsen #9 - error recovery"), "N9");
  assert.equal(canonHeuristic("wcag 1.4.3 contrast"), "WCAG-1.4.3");
  assert.equal(canonHeuristic("WCAG 2.2 SC 2.5.8"), "WCAG-2.5.8");
  assert.equal(canonHeuristic("Apple HIG 44pt"), "HIG-44");
  assert.equal(canonHeuristic("c4-red"), "C4-RED");
  assert.equal(canonHeuristic("vibes"), "other");
  assert.equal(canonHeuristic(""), "other");
});

test("findings name their persona (the call's, not the model's) and heuristic", () => {
  const reply = JSON.stringify({ findings: [{ title: "BSP tiny", evidence: "'7.2' is 12 px", severity: "major", persona: "someone", heuristic: "C4 14px", security: false }] });
  const [f] = parseFindings(reply, "console", { persona: "trimmer" });
  assert.deepEqual([f.persona, f.heuristic, f.task], ["trimmer", "C4-14PX", ""]);
  const [g] = checkFindings([{ title: "t", evidence: "e", heuristic: "N1" }], "lab-home", { persona: "navigator", task: "nav-route", state: "task nav-route step 2" });
  assert.deepEqual([g.task, g.state], ["nav-route", "task nav-route step 2"]);
});

test("dedup: the same defect from two personas is one finding, worst severity, both personas", () => {
  const base = { screen: "console", size: "all", state: "all", suggested_fix: "", security: false, file: "", line: 0, task: "" };
  const merged = dedupFindings([
    { ...base, title: "Boat speed number too small to read in glare", evidence: "BSP tile: '7.2' at 14 px", severity: "minor", persona: "trimmer", heuristic: "other" },
    { ...base, title: "Boat speed number is too small to read", evidence: "the BSP tile '7.2' is 14 px grey", severity: "blocker", persona: "helm", heuristic: "C4-14PX" },
    { ...base, title: "Red used for a normal state", evidence: "TWS tile red at 12 kn", severity: "major", persona: "helm", heuristic: "C4-RED" },
    { ...base, screen: "lab-polar", title: "Boat speed number too small to read in glare", evidence: "BSP tile: '7.2' at 14 px", severity: "minor", persona: "newcrew", heuristic: "N1" },
    { ...base, title: "Boat speed number too small to read in glare", evidence: "BSP tile: '7.2' at 14 px", severity: "minor", persona: "newcrew", heuristic: "N1", task: "helm-next-mark" },
  ]);
  assert.equal(merged.length, 4);
  const bsp = merged[0];
  assert.deepEqual([bsp.severity, bsp.personas, bsp.persona, bsp.heuristic, bsp.merged], ["blocker", ["trimmer", "helm"], "trimmer, helm", "C4-14PX", 2]);
  assert.equal(bsp.evidence, "the BSP tile '7.2' is 14 px grey"); // the fuller evidence wins
  assert.ok(similarity("boat speed", "Boat speed!") === 1 && similarity("", "x") === 0);
});

test("dedup: different defects on the same thing stay apart, from one persona or two", () => {
  const base = { screen: "console", size: "all", state: "all", severity: "major", suggested_fix: "", security: false, file: "", line: 0, task: "", heuristic: "N1" };
  const small = { ...base, title: "Boat speed too small", evidence: "BSP tile '7.2' at 12 px", persona: "helm" };
  const missing = { ...base, title: "Boat speed missing", evidence: "BSP tile '7.2' has no target next to it", persona: "trimmer" };
  assert.equal(dedupFindings([small, missing]).length, 2); // two personas, different complaint
  assert.equal(dedupFindings([small, { ...small, title: "Boat speed too small at night" }]).length, 2); // one persona: never merged
  // same complaint, different element (evidence)
  assert.equal(dedupFindings([small, { ...small, persona: "trimmer", evidence: "the TWS tile '18.4' at 12 px" }]).length, 2);
  assert.equal(dedupFindings([small, { ...small, persona: "trimmer" }]).length, 1);
});

test("walker replies: actions checked, a bad one is an error", () => {
  const s = parseStep('```json\n{"thought":"tap Route","action":"Click","target":"e3","problems":[{"title":"x"}]}\n```');
  assert.deepEqual([s.action, s.target, s.problems.length, s.direction], ["click", "e3", 1, "down"]);
  assert.equal(parseStep('{"thought":"","action":"give up","answer":"no way"}').action, "give_up");
  assert.throws(() => parseStep('{"action":"teleport"}'), FindingsError);
  assert.throws(() => parseStep('{"action":"click"}'), /without a target/);
  const p = walkStepPrompt({ step: 2, cap: 15, url: "#races", history: [{ n: 1, action: "click", target_label: "Route", thought: "t" }], elements: [{ id: "e1", role: "combobox", label: "Race", value: "A", options: ["A", "B"] }] });
  assert.match(p, /STEP 2 of at most 15/);
  assert.match(p, /1\. click "Route"/);
  assert.match(p, /e1 \| combobox \| Race \| value: A \| options: A \/ B/);
});

test("context: boat and race from the Lab, any boat", async () => {
  assert.equal(describeBoat({ name: "Fast", loa_m: 12.19, boat_class: "X 40", hull_type: "mono" }), '"Fast", a 40-foot (12.2 m) X 40 monohull racing yacht');
  assert.equal(describeBoat(null), "a racing yacht");
  const races = [{ name: "Old", start_date: "2026-01-01" }, { name: "Next", start_date: "2026-12-20" }, { name: "Later", start_date: "2027-05-01" }];
  assert.equal(pickRace(races, "2026-12-13").name, "Next");
  assert.equal(pickRace(races, "2028-01-01").name, "Later");
  const dir = mkdtempSync(join(tmpdir(), "tl-"));
  writeFileSync(join(dir, "manifest.json"), JSON.stringify({ start: "2026-01-01T17:00:00Z" }));
  assert.equal(raceForTimeline(races, dir).name, "Old");
  // no Lab: a generic context, no throw
  const ctx = await loadContext({ labUrl: "http://127.0.0.1:9", token: "x" });
  assert.equal(ctx.source, "generic");
  assert.equal(ctx.boatText, "a racing yacht");
});

test("cost: each call priced by its own model; estimates; one cap for both", async () => {
  const m = new CostMeter("gemini-4-argon", 1);
  m.add({ input: 1e6, output: 0 }, "gemini-3.5-flash-lite");
  m.add({ input: 1e6, output: 0 });
  assert.equal(Number(m.usd.toFixed(4)), 4.3);
  assert.equal(m.summary().model, "gemini-3.5-flash-lite + gemini-4-argon");
  const cheap = { model: "gemini-3.5-flash-lite", countInput: async () => 1000, walk: async () => ({ text: "{}", usage: { input: 1000, output: 10 } }) };
  const meter = new CostMeter("gemini-4-argon", 0.01);
  await budgetedCall(meter, cheap, "walk", {}, { estInput: 1000, minOut: 300, maxOut: 3000 });
  assert.equal(meter.byModel["gemini-3.5-flash-lite"].calls, 1);
  assert.ok(Math.abs(meter.usd - costUsd("gemini-3.5-flash-lite", 1000, 10)) < 1e-12);
  const w = estimateWalk([{ step_cap: 6 }, {}], { model: "gemini-4-argon", cap: 15 });
  assert.ok(w.expected > 0 && w.worst > w.expected);
  const r = estimateReview([screen("console")], { repoDir: "/nonexistent", sizes: ["1024x1366"], model: "gemini-4-argon" });
  assert.equal(r.calls, 3);
});

test("tasks file: valid, every persona known; picking by exact id first", () => {
  const tasks = loadTasks();
  assert.ok(tasks.length >= 8);
  assert.deepEqual(pickTasks("nav-route", tasks, []).map((t) => t.id), ["nav-route"]);
  assert.ok(pickTasks("nav-", tasks, []).length >= 5);
  assert.deepEqual(pickTasks(undefined, tasks, ["console"]).map((t) => t.app), ["console", "console"]);
  assert.deepEqual(pickTasks("none", tasks, ["lab"]), []);
  assert.throws(() => pickTasks("nope", tasks, []), /no task matches/);
  assert.deepEqual(tasks.find((t) => t.app === "console").post_reads, ["POST /copilot/"]);
  assert.equal(screenFor("http://x/#gameplan/abc", "lab"), "lab-gameplan");
  assert.equal(screenFor("http://x/", "lab"), "lab-home");
  const times = ["2026-07-18T17:00:00Z", "2026-07-18T18:00:00Z", "2026-07-18T19:00:00Z"];
  assert.equal(startTime({ start: { at: "2026-07-18T18:00:00Z" } }, times), "2026-07-18T18:00:00Z");
  assert.equal(startTime({ start: { at: "2030-01-01T00:00:00Z", at_frac: 1 } }, times), "2026-07-18T19:00:00Z");
});

test("safety block: every non-GET is blocked; only a step's own writes end a task", async () => {
  let handler;
  const page = { on() {}, route: async (_p, h) => (handler = h) };
  const writes = [];
  let acting = false;
  await guardWalk(page, { writes, errors: [], acting: () => acting, postReads: ["POST /copilot/"], routeFixture: { eta: "x" } });
  const req = (method, url) => {
    const r = { done: "" };
    handler({ request: () => ({ method: () => method, url: () => url }), abort: () => (r.done = "abort"), continue: () => (r.done = "continue"), fulfill: (x) => ((r.done = "fulfill"), (r.body = x.body)) });
    return r;
  };
  assert.equal(req("GET", "http://l/api/races").done, "continue");
  assert.equal(req("POST", "http://l/api/feedback").done, "abort"); // no step acting: background
  acting = true;
  assert.equal(req("POST", "http://l/api/feedback").done, "abort"); // same endpoint, during a step: counts
  assert.equal(req("POST", "http://l/copilot/detail").done, "abort");
  assert.equal(req("DELETE", "http://l/api/races/x").done, "abort");
  assert.equal(req("PUT", "http://l/api/boats").done, "abort");
  assert.equal(req("POST", "http://l/api/optimize").done, "fulfill"); // the canned route, in the browser
  assert.equal(JSON.parse(req("GET", "http://l/api/optimize/status?job_id=fixture").body).result.eta, "x");
  assert.deepEqual(writes.filter((w) => w.after_action).map((w) => w.what), ["POST /api/feedback", "DELETE /api/races/x", "PUT /api/boats"]);
});

// ---- the walker in a real browser, against a tiny page ----

const PAGE = `<!doctype html><meta name=viewport content="width=device-width">
<body style="height:3000px"><h1 id=h>Home</h1>
<button id=go onclick="location.hash='#gameplan';document.getElementById('h').textContent='Route 12h 30m'">Route</button>
<button id=save onclick="fetch('/api/deploy/push',{method:'POST',body:'{}'})">Push to boat</button>
<select id=race aria-label=Race><option>A</option><option>Big race</option></select>
<input id=name placeholder="Race name">
<script>fetch('/api/hello',{method:'POST'})</script>`;

let server;
let base;
let pageHtml = PAGE;
let browser;
const posts = [];
before(async () => {
  server = createServer((req, res) => {
    if (req.method !== "GET") posts.push(`${req.method} ${req.url}`);
    res.writeHead(200, { "Content-Type": "text/html" });
    // a popup / new tab that writes as soon as it opens
    res.end(req.url.startsWith("/popup") ? "<!doctype html><script>fetch('/api/deploy/push',{method:'POST',body:'{}'}); navigator.sendBeacon('/api/beacon','x')</script>popup" : pageHtml);
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  base = `http://127.0.0.1:${server.address().port}`;
  try {
    browser = await launchBrowser();
  } catch {
    browser = null; // no Chromium here: the browser tests skip
  }
});
after(async () => {
  await browser?.close();
  server?.close();
});

/** A scripted walker: replies in order, then repeats the last one. */
const scripted = (replies) => {
  let i = 0;
  return { model: "fake", countInput: async () => 1000, walk: async () => ({ text: JSON.stringify(replies[Math.min(i++, replies.length - 1)]), usage: { input: 1000, output: 50 } }) };
};
const run = async (task, model, meter = new CostMeter("fake", 10), cap = 15, html = PAGE) => {
  pageHtml = html;
  return walkTask({ browser, task: { app: "lab", persona: "navigator", start: { hash: "" }, ...task }, model, meter, ctx: {}, dir: mkdtempSync(join(tmpdir(), "walk-")), labUrl: base, token: "t", cap, size: "820x1180" });
};

test("walk: success, with the check passed, and the controls the walker saw", async (t) => {
  if (!browser) return t.skip("no Chromium");
  const r = await run({ id: "go", goal: "Find the route", success: "route shown", check: { hash: ["#gameplan"], text: "12h 30m" } }, scripted([
    { thought: "tap Route", action: "click", target: "e1", problems: [{ title: "Route button tiny", severity: "minor", evidence: "Route at 20 px tall", heuristic: "HIG-44" }] },
    { thought: "got it", action: "done", answer: "12h 30m" },
  ]));
  assert.equal(r.status, "success");
  assert.equal(r.steps, 2);
  assert.equal(r.path[0].target_label, "Route");
  assert.equal(r.findings[0].heuristic, "HIG-44");
  assert.equal(r.findings[0].screen, "lab-home");
  assert.equal(r.findings[0].task, "go");
  assert.deepEqual(r.background_writes, ["POST /api/hello"]);
});

test("walk: a write ends the task, and nothing reaches the server", async (t) => {
  if (!browser) return t.skip("no Chromium");
  posts.length = 0;
  const r = await run({ id: "push", goal: "Push it", success: "pushed" }, scripted([
    { thought: "pick race", action: "select", target: "e3", option: "big race" },
    { thought: "type", action: "type", target: "e4", text: "x" },
    { thought: "push", action: "click", target: "e2" },
    { thought: "never asked", action: "done" },
  ]));
  assert.equal(r.status, "reached-write");
  assert.equal(r.reached_write, "POST /api/deploy/push");
  assert.equal(r.steps, 3);
  assert.deepEqual(posts, []);
});

test("walk: the step cap ends a task; a said-done on the wrong page fails", async (t) => {
  if (!browser) return t.skip("no Chromium");
  const capped = await run({ id: "loop", goal: "x", success: "y", step_cap: 3 }, scripted([{ thought: "scroll", action: "scroll", direction: "down" }]));
  assert.equal(capped.status, "failed");
  assert.equal(capped.steps, 3);
  assert.match(capped.error, /step cap \(3\)/);
  assert.equal(capped.findings.at(-1).severity, "major"); // the task failing is a finding
  const wrong = await run({ id: "wrong", goal: "x", success: "y", check: { hash: ["#debrief"] } }, scripted([{ thought: "done", action: "done" }]));
  assert.equal(wrong.status, "failed");
  assert.match(wrong.error, /not #debrief/);
  const bad = await run({ id: "bad", goal: "x", success: "y" }, scripted([{ thought: "", action: "click", target: "e99" }, { action: "give_up", thought: "", answer: "lost" }]));
  assert.equal(bad.status, "gave-up");
  assert.match(bad.path[0].error, /no control e99/);
});

test("walk: the cost cap stops a task before any call", async (t) => {
  if (!browser) return t.skip("no Chromium");
  let calls = 0;
  const model = { model: "gemini-4-argon", countInput: async () => 5000, walk: async () => (calls++, { text: "{}", usage: {} }) };
  const r = await run({ id: "broke", goal: "x", success: "y" }, model, new CostMeter("gemini-4-argon", 0.001));
  assert.equal(r.status, "stopped");
  assert.equal(calls, 0);
});

test("the fake walker clicks toward the goal, reports once, then says done", async () => {
  const fw = new FakeWalker({ doneAfter: 2 });
  const els = [{ id: "e1", role: "button", label: "Sign out" }, { id: "e2", role: "button", label: "Debrief" }, { id: "e3", role: "link", label: "Polar" }];
  const a = parseStep((await fw.walk({ text: "", task: { goal: "Find the debrief" }, elements: els, history: [] })).text);
  assert.deepEqual([a.action, a.target, a.problems.length], ["click", "e2", 1]);
  const b = parseStep((await fw.walk({ text: "", task: { goal: "x" }, elements: els, history: [{ target_label: "Debrief" }] })).text);
  assert.equal(b.target, "e3");
  assert.equal(parseStep((await fw.walk({ text: "", task: {}, elements: els, history: [{}, {}] })).text).action, "done");
});

test("report: a task table row per task", () => {
  const md = reportMd({
    findings: [],
    summary: { started_at: "t", dry_run: true, screens_grilled: 0, shots: 0, tasks_run: 2, cost: { model: "fake", usd: 0, cap_usd: 1 } },
    tasks: [
      { id: "a", goal: "Do A", persona: "navigator", status: "success", steps: 3, answer: "12h", hesitations: [{ n: 2, text: "two Route buttons" }] },
      { id: "b", goal: "Do B | pipe", persona: "helm", status: "reached-write", reached_write: "POST /api/deploy/push", steps: 4, hesitations: [] },
    ],
  });
  assert.match(md, /Task walkthroughs \(1 of 2 succeeded\)/);
  assert.match(md, /\| `a` Do A \| navigator \| success \| 3 \| 12h; step 2: two Route buttons \|/);
  assert.match(md, /reached the write step \(POST \/api\/deploy\/push\)/);
  assert.match(md, /Do B \/ pipe/);
});

test("a reply cut off by the output cap keeps the findings before the cut", () => {
  const cut = '{\n "findings": [\n  {"title": "A {x}", "evidence": "quote \\" and }", "severity": "major", "heuristic": "N1"},\n  {"title": "B", "evidence": "e", "severity": "minor"},\n  {"title": "C", "evidence": "HOUSE BANK 11.75 V (min 1';
  const f = parseFindings(cut, "console", { persona: "helm" });
  assert.deepEqual(f.map((x) => x.title), ["A {x}", "B"]);
  assert.equal(f[0].salvaged, true);
  assert.throws(() => parseFindings('{"findings": [ {"title": "C", "evid', "c"), FindingsError);
});


test("walk: a control the page re-rendered is still tapped where it was", async (t) => {
  if (!browser) return t.skip("no Chromium");
  // the page swaps its button for a fresh one every 100 ms, like the console's poll
  const page = await browser.newPage();
  await page.setContent(`<div id=box></div><script>
    let n = 0; window.taps = 0;
    const draw = () => { document.getElementById('box').innerHTML = '<button style="width:200px;height:80px" onclick="taps++">Data ' + (n++) + '</button>'; };
    draw(); setInterval(draw, 100);</script>`);
  const els = await visibleControls(page);
  await page.waitForTimeout(250); // the tagged button is gone
  await perform(page, { action: "click", target: els[0].id }, els);
  assert.equal(await page.evaluate(() => window.taps), 1);
  await page.close();
});

test("report: a task's words are withheld when they tie to a security finding", () => {
  const sum = { started_at: "t", dry_run: true, screens_grilled: 0, shots: 0, tasks_run: 2, cost: { model: "fake", usd: 0, cap_usd: 1 } };
  const md = reportMd({
    findings: [{ id: "G1", title: "SECRET-T", screen: "lab-home", size: "all", state: "s", severity: "major", evidence: "SECRET-E", security: true, task: "a", persona: "navigator", heuristic: "other" }],
    summary: sum,
    tasks: [
      { id: "a", goal: "Do A", persona: "navigator", status: "gave-up", steps: 2, answer: "SECRET-ANSWER", hesitations: [{ n: 1, text: "SECRET-HES" }] },
      { id: "b", goal: "Do B", persona: "navigator", status: "failed", steps: 1, answer: "I saw the team password in the URL", hesitations: [] },
      { id: "c", goal: "Do C", persona: "navigator", status: "success", steps: 1, answer: "12h", hesitations: [] },
    ],
  });
  assert.doesNotMatch(md, /SECRET|team password/);
  assert.match(md, /withheld: security-related, see G1/);
  assert.match(md, /\| 1 \| 12h \|/);
});

test("walk: a write a step causes ends the task even if the page sent it on its own before", async (t) => {
  if (!browser) return t.skip("no Chromium");
  posts.length = 0;
  // the page POSTs /api/hello at load (background); the walker then taps a button posting the same endpoint
  const r = await run({ id: "same", goal: "x", success: "y" }, scripted([{ thought: "tap", action: "click", target: "e1" }]), undefined, 15, `<!doctype html><button onclick="fetch('/api/hello',{method:'POST'})">Hello</button><script>fetch('/api/hello',{method:'POST'})</script>`);
  assert.equal(r.status, "reached-write");
  assert.equal(r.reached_write, "POST /api/hello");
  assert.deepEqual(r.background_writes, ["POST /api/hello"]);
  assert.deepEqual(posts, []);
});

test("walkthroughs: a setup failure after the review is recorded, not thrown", async () => {
  let closed = false;
  const res = await runWalkthroughs({
    tasks: [{ id: "c", app: "console", persona: "helm" }],
    replayUrl: "http://127.0.0.1:9",
    launch: async () => ({ close: async () => (closed = true) }),
  });
  assert.deepEqual(res.walked, []);
  assert.match(res.error, /walkthroughs stopped/);
  const res2 = await runWalkthroughs({ tasks: [{ id: "c", app: "console" }], getTimes: async () => ["t"], launch: async () => { throw new Error("no chromium"); } });
  assert.match(res2.error, /no chromium/);
  assert.equal(closed, false); // never launched in the first case
  assert.deepEqual(await runWalkthroughs({ tasks: [] }), { walked: [], error: null });
});

const POPUP_PAGE = `<!doctype html><button style="width:200px;height:60px" onclick="window.open('/popup')">Open</button>
<a href="/popup?tab" target="_blank" style="display:block;width:200px;height:60px">New tab</a>`;

test("walk: a popup or new tab a tap opens can't write either", async (t) => {
  if (!browser) return t.skip("no Chromium");
  for (const target of ["e1", "e2"]) {
    posts.length = 0;
    const r = await run({ id: `popup-${target}`, goal: "x", success: "y" }, scripted([{ thought: "tap", action: "click", target }, { thought: "", action: "done" }]), undefined, 15, POPUP_PAGE);
    await new Promise((res) => setTimeout(res, 300));
    assert.deepEqual(posts, [], `${target}: nothing reaches the server`);
    assert.equal(r.status, "reached-write", target);
    assert.match(r.reached_write, /POST \/api\/deploy\/push/);
  }
});

test("capture guard: popups and new tabs are blocked too; service workers off", async (t) => {
  if (!browser) return t.skip("no Chromium");
  posts.length = 0;
  pageHtml = POPUP_PAGE;
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  const blocked = [];
  await guard(ctx, { blocked, errors: [] });
  const page = await ctx.newPage();
  await page.goto(base);
  const popup = ctx.waitForEvent("page");
  await page.click("button");
  await (await popup).waitForLoadState();
  await page.click("a");
  await page.waitForTimeout(800);
  await ctx.close();
  assert.deepEqual(posts, []);
  assert.ok(blocked.includes("POST /api/deploy/push"), blocked.join(","));
});

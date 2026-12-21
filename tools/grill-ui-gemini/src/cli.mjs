#!/usr/bin/env node
// Gemini grills the Lab and the race console: a static review per screen x persona, then task
// walkthroughs where a persona drives a real (read-only) browser. See README.md.
import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { capture, labToken, launchBrowser, startReplay } from "./capture.mjs";
import { contextSummary, loadContext } from "./context.mjs";
import { REPO_DIR, geminiKey, labPassword, vertexConfig, vertexToken } from "./env.mjs";
import { REVIEW_OUT_MAX, estimateReview, estimateWalk } from "./estimate.mjs";
import { FindingsError, numberFindings, parseFindings, reportMd } from "./findings.mjs";
import { CostMeter, DEFAULT_MODEL, FakeModel, FakeWalker, GeminiModel, IMAGE_TOKENS, PRICES, budgetedCall, resolveModel, textTokens } from "./models.mjs";
import { dedupFindings, personasFor } from "./personas.mjs";
import { caption, screenPrompt, systemPrompt } from "./prompts.mjs";
import { SCREENS, SIZES, pickScreens, sourceBlock } from "./screens.mjs";
import { DEFAULT_STEP_CAP, TASKS_FILE, loadTasks, pickTasks, runWalkthroughs } from "./walk.mjs";

const DEFAULT_TIMELINE = "/home/constantineau/backups/replay-jul18/timeline-fullrace";
const CAP_REVIEW = 1.0;
const CAP_WITH_TASKS = 10.0;

const HELP = `Usage: run.sh [options]

  --only LIST          screens whose id contains any of these (comma-separated), e.g. lab-polar,console
                       (default all: ${SCREENS.map((s) => s.id).join(", ")})
  --personas LIST      only these personas (navigator,helm,trimmer,newcrew); default: each screen's own
  --tasks LIST         walkthrough tasks: ids (comma-separated, substring match) | all | none
                       (default: the tasks of the apps being reviewed; see tasks.json)
  --tasks-only         skip the static review, only walk the tasks
  --tasks-file FILE    task list (default ${TASKS_FILE})
  --task-model NAME    model for the walkthroughs (default: same as --model), e.g. cheap
  --task-thinking LVL  thinking for the walkthroughs (default low)
  --task-size SIZE     iPad size for the walkthroughs (default 1024x1366)
  --step-cap N         most steps per task (default ${DEFAULT_STEP_CAP}; a task's own step_cap can be lower)
  --route-fixture FILE canned route JSON: the Find route POST is answered from it in the browser
                       (nothing reaches the Lab); without it, Find route ends the task as a write
  --sizes LIST         iPad sizes for the static review, comma-separated (default ${Object.keys(SIZES).join(",")})
  --model NAME         cheap | mid | strong (${DEFAULT_MODEL}, default) | any Gemini model id
  --max-usd X          hard cost cap for the whole run, review and walkthroughs together
                       (default $${CAP_WITH_TASKS} with walkthroughs, $${CAP_REVIEW} without)
  --thinking LEVEL     minimal|low|medium|high (default medium: low gave the cheap model 0 findings)
  --resolution LEVEL   screenshot detail sent to Gemini: low|medium|high (default high)
  --source-chars N     most front-end source characters sent per screen (default 120000)
  --lab-url URL        the Lab (default http://localhost:8103, the standing dev stack)
  --timeline DIR       Race Rewind timeline for the console (default ${DEFAULT_TIMELINE});
                       a replay server is started on a free port and stopped at the end
  --replay-url URL     use an already-running replay server instead of starting one
  --shots DIR          reuse an earlier run's screenshots (its manifest.json) instead of capturing
  --capture-only       take the screenshots and stop (no model call)
  --out DIR            where runs go (default /mnt/data/c4/ui-grill)
  --dry-run            canned fake reviewer and walker: no API key, no cost (the browser is still real)
`;

function args() {
  const { values } = parseArgs({
    options: {
      only: { type: "string" },
      personas: { type: "string" },
      tasks: { type: "string" },
      "tasks-only": { type: "boolean", default: false },
      "tasks-file": { type: "string", default: TASKS_FILE },
      "task-model": { type: "string" },
      "task-thinking": { type: "string", default: "low" },
      "task-size": { type: "string", default: "1024x1366" },
      "step-cap": { type: "string", default: String(DEFAULT_STEP_CAP) },
      "route-fixture": { type: "string" },
      sizes: { type: "string", default: Object.keys(SIZES).join(",") },
      model: { type: "string" },
      "max-usd": { type: "string" },
      thinking: { type: "string", default: "medium" },
      resolution: { type: "string", default: "high" },
      "source-chars": { type: "string", default: "120000" },
      "lab-url": { type: "string", default: "http://localhost:8103" },
      timeline: { type: "string", default: DEFAULT_TIMELINE },
      "replay-url": { type: "string" },
      shots: { type: "string" },
      "capture-only": { type: "boolean", default: false },
      out: { type: "string", default: "/mnt/data/c4/ui-grill" },
      "dry-run": { type: "boolean", default: false },
      help: { type: "boolean", default: false },
    },
  });
  return values;
}

const stamp = () => new Date().toISOString().replace(/[-:]/g, "").replace(/\..*$/, "").replace("T", "-");

async function main() {
  const o = args();
  if (o.help) {
    process.stdout.write(HELP);
    return;
  }
  if (!IMAGE_TOKENS[o.resolution]) throw new Error(`--resolution ${o.resolution}?`);
  const sizes = o.sizes.split(",").map((s) => s.trim()).filter(Boolean);
  for (const s of sizes) if (!SIZES[s]) throw new Error(`--sizes ${s}? (have ${Object.keys(SIZES).join(", ")})`);
  if (!SIZES[o["task-size"]]) throw new Error(`--task-size ${o["task-size"]}?`);
  const review = !o["tasks-only"];
  const screens = review ? pickScreens(o.only) : [];
  for (const s of screens) personasFor(s, o.personas); // validates --personas
  const apps = [...new Set(pickScreens(o.only).map((s) => s.app))];
  const wantPersona = (t) => !o.personas || o.personas.split(",").map((p) => p.trim()).includes(t.persona);
  const tasks = o["capture-only"] ? [] : pickTasks(o.tasks, loadTasks(o["tasks-file"]), apps).filter(wantPersona);
  const capUsd = Number(o["max-usd"] ?? (tasks.length ? CAP_WITH_TASKS : CAP_REVIEW));
  if (!(capUsd >= 0)) throw new Error(`--max-usd ${o["max-usd"]}?`);
  const sourceChars = Number(o["source-chars"]);
  const stepCap = Number(o["step-cap"]);
  const routeFixture = o["route-fixture"] ? JSON.parse(readFileSync(o["route-fixture"], "utf8")) : null;

  let model;
  let walker;
  if (o["dry-run"]) {
    model = new FakeModel({ resolution: o.resolution });
    walker = new FakeWalker({ resolution: o.resolution });
  } else if (!o["capture-only"]) {
    // Vertex AI when C4_VERTEX_PROJECT is set (the Developer API refuses some server
    // locations), else the Developer API key.
    const vx = vertexConfig();
    const vertex = vx ? { ...vx, token: () => vertexToken() } : null;
    if (vertex) vertex.token(); // fail now, with the reason, not later as "cost cap reached"
    const apiKey = vertex ? undefined : geminiKey();
    if (!vertex && !apiKey) throw new Error("no C4_VERTEX_PROJECT or C4_GEMINI_API_KEY (export it or put it in the repo's .env); or use --dry-run");
    console.log(`  Gemini via ${vertex ? `Vertex AI (${vertex.location})` : "the Developer API"}`);
    const id = resolveModel(o.model);
    const tid = resolveModel(o["task-model"] ?? o.model);
    for (const m of new Set([id, tid])) if (!PRICES[m]) console.warn(`! ${m} is not in the price list; the cost is estimated at the strongest model's prices`);
    model = new GeminiModel({ apiKey, vertex, model: id, thinking: o.thinking, resolution: o.resolution });
    walker = new GeminiModel({ apiKey, vertex, model: tid, thinking: o["task-thinking"], resolution: o.resolution });
  }
  const meter = new CostMeter(model?.model ?? "none", capUsd);

  // What it will cost, before anything is spent.
  if (model) {
    const r = estimateReview(screens, { repoDir: REPO_DIR, sizes, personas: o.personas, model: model.model, resolution: o.resolution, sourceChars });
    const w = estimateWalk(tasks, { model: walker.model, resolution: o.resolution, cap: stepCap });
    console.log(`expected cost: about $${(r.expected + w.expected).toFixed(2)} (worst case $${(r.worst + w.worst).toFixed(2)}), cap $${capUsd}${o["dry-run"] ? " (dry run: nothing is spent)" : ""}`);
    console.log(`  review: ${r.calls} calls on ${model.model}, about $${r.expected.toFixed(2)}; walkthroughs: ${tasks.length} tasks on ${walker.model}, about $${w.expected.toFixed(2)}`);
    if (r.expected + w.expected > capUsd) console.log("  ! the cap is below the expected cost: the run will stop early");
  }

  // Two runs started in the same second must not share a folder: a short random tail.
  mkdirSync(o.out, { recursive: true });
  const dir = mkdtempSync(join(o.out, `${stamp()}${o["dry-run"] ? "-dry" : ""}-`));
  mkdirSync(join(dir, "shots"), { recursive: true });
  const startedAt = new Date().toISOString();
  console.log(`ui grill -> ${dir}`);

  const labUrl = o["lab-url"].replace(/\/$/, "");
  const needLab = (review && !o.shots && screens.some((s) => s.app === "lab" && !s.signedOut)) || tasks.some((t) => t.app === "lab");
  const consoleTasks = tasks.some((t) => t.app === "console");
  const needReplay = consoleTasks || (review && !o.shots && screens.some((s) => s.app === "console"));
  // A read token (POST /api/auth is a login, not a write). Without a Lab, the prompts get a generic boat.
  let token;
  try {
    token = await labToken(labUrl, labPassword());
  } catch (e) {
    if (needLab) throw e;
  }
  const ctx = await loadContext({ labUrl, token, timeline: screens.some((s) => s.app === "console") || consoleTasks ? o.timeline : null });
  console.log(`  boat: ${ctx.boatText}${ctx.raceText ? `; race: ${ctx.raceText}` : ""}${ctx.error ? ` (Lab not read: ${ctx.error})` : ""}`);

  let replay;
  try {
    if (needReplay && !o["replay-url"]) {
      replay = await startReplay(o.timeline);
      console.log(`  replay server ${replay.url} (${o.timeline})`);
    }
    const replayUrl = (o["replay-url"] ?? replay?.url ?? "").replace(/\/$/, "");

    // 1. Screenshots (or an earlier run's).
    let manifest = { started_at: startedAt, lab_url: o["lab-url"], sizes, shots: [] };
    let shotsDir = dir;
    if (review && o.shots) {
      shotsDir = resolve(o.shots);
      manifest = JSON.parse(readFileSync(join(shotsDir, "manifest.json"), "utf8"));
      manifest.shots = manifest.shots.filter((r) => screens.some((s) => s.id === r.screen) && sizes.includes(r.size));
      console.log(`  reusing ${manifest.shots.length} screenshots from ${shotsDir}`);
    } else if (review) {
      const shots = await capture({ screens, sizes, dir, labUrl, token, replayUrl, say: console.log });
      manifest = { started_at: startedAt, lab_url: o["lab-url"], timeline: needReplay ? o["replay-url"] ?? o.timeline : null, sizes, shots };
    }
    writeFileSync(join(dir, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`);
    const okShots = manifest.shots.filter((r) => r.ok);
    if (review) console.log(`  ${okShots.length} of ${manifest.shots.length} screenshots ok`);
    if (o["capture-only"]) return;

    // 2. One reviewer call per screen x persona.
    const logFile = join(dir, "log.jsonl");
    const log = (row) => appendFileSync(logFile, `${JSON.stringify(row)}\n`);
    const raw = [];
    const errors = [];
    let grilled = 0;
    for (const screen of screens) {
      const rows = okShots.filter((r) => r.screen === screen.id);
      if (!rows.length) {
        errors.push({ screen: screen.id, error: "no screenshots" });
        continue;
      }
      const images = rows.map((r) => ({ b64: readFileSync(join(shotsDir, r.file)).toString("base64"), caption: caption(r), size: r.size, state: r.state }));
      const text = screenPrompt(screen, rows, sourceBlock(REPO_DIR, screen, sourceChars), ctx);
      for (const persona of personasFor(screen, o.personas)) {
        const system = systemPrompt(ctx, persona);
        const estInput = textTokens(system) + textTokens(text) + images.length * (IMAGE_TOKENS[o.resolution] + 30);
        const who = `${screen.id} as ${persona.id}`;
        let res;
        try {
          res = await budgetedCall(meter, model, "grill", { system, text, images, screen, persona }, { estInput, minOut: 800, maxOut: REVIEW_OUT_MAX });
        } catch (e) {
          errors.push({ screen: who, error: e.message });
          log({ screen: screen.id, persona: persona.id, error: e.message });
          console.log(`  ${who}: FAILED ${e.message}`);
          continue;
        }
        if (!res) {
          errors.push({ screen: who, error: `cost cap reached ($${meter.usd.toFixed(3)} of $${capUsd})` });
          console.log(`  ${who}: skipped, cost cap reached`);
          continue;
        }
        grilled += 1;
        let got = [];
        try {
          got = parseFindings(res.text, screen.id, { persona: persona.id });
        } catch (e) {
          if (!(e instanceof FindingsError)) throw e;
          errors.push({ screen: who, error: `unreadable reply: ${e.message}` });
        }
        raw.push(...got);
        log({ screen: screen.id, persona: persona.id, images: rows.length, usage: res.usage, usd: Number(meter.usd.toFixed(4)), findings: got.length, reply: res.text });
        console.log(`  ${who}: ${rows.length} shots, ${got.length} findings, $${meter.usd.toFixed(4)} so far`);
      }
    }

    // 3. Walkthroughs, inside the same cap.
    const { walked, error: walkError } = await runWalkthroughs({
      tasks, replayUrl, launch: launchBrowser, model: walker, meter, ctx, dir, labUrl, token,
      size: o["task-size"], cap: stepCap, resolution: o.resolution, routeFixture, say: console.log,
      onTask: (t) => {
        raw.push(...t.findings);
        log({ task: t.id, status: t.status, steps: t.steps, usd: Number(meter.usd.toFixed(4)), path: t.path });
      },
    });
    if (walkError) {
      errors.push({ screen: "walkthroughs", error: walkError });
      log({ task: "(setup)", error: walkError });
      console.log(`  ${walkError}`);
    }

    // 4. Outputs: findings merged across personas, numbered by severity.
    const numbered = numberFindings(dedupFindings(raw));
    const summary = {
      started_at: startedAt,
      dry_run: o["dry-run"],
      context: contextSummary(ctx),
      screens: screens.map((s) => s.id),
      screens_grilled: grilled,
      shots: okShots.length,
      shots_failed: manifest.shots.filter((r) => !r.ok).map((r) => ({ file: r.file, error: r.error })),
      blocked_writes: [...new Set(manifest.shots.flatMap((r) => r.blocked ?? []))],
      tasks_run: walked.length,
      tasks: walked.map((t) => ({ id: t.id, persona: t.persona, status: t.status, steps: t.steps, reached_write: t.reached_write ?? null, error: t.error ?? null })),
      findings_raw: raw.length,
      findings: numbered.length,
      security_findings: numbered.filter((f) => f.security).length,
      by_severity: Object.fromEntries(["blocker", "major", "minor"].map((s) => [s, numbered.filter((f) => f.severity === s).length])),
      by_persona: Object.fromEntries([...new Set(numbered.flatMap((f) => f.personas ?? []))].map((p) => [p, numbered.filter((f) => f.personas?.includes(p)).length])),
      errors,
      cost: meter.summary(),
    };
    writeFileSync(join(dir, "findings.json"), `${JSON.stringify(numbered, null, 2)}\n`);
    writeFileSync(join(dir, "tasks.json"), `${JSON.stringify(walked.map(({ findings, ...t }) => ({ ...t, findings: findings.length })), null, 2)}\n`);
    writeFileSync(join(dir, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
    writeFileSync(join(dir, "report.md"), reportMd({ findings: numbered, summary, errors, tasks: walked }));
    const c = meter.summary();
    console.log(`  findings: ${numbered.length} after merging ${raw.length} (${summary.by_severity.blocker} blocker, ${summary.by_severity.major} major, ${summary.by_severity.minor} minor; ${summary.security_findings} security)`);
    if (walked.length) console.log(`  tasks: ${walked.map((t) => `${t.id} ${t.status}`).join(", ")}`);
    console.log(`  cost: ${c.calls} calls, ${c.input_tokens} in + ${c.output_tokens} out tokens = $${c.usd.toFixed(4)}${o["dry-run"] ? " (estimate; dry run spent nothing)" : ""}`);
    console.log(`  report: ${join(dir, "report.md")}`);
  } finally {
    replay?.stop();
  }
}

main().catch((e) => {
  console.error(`ui grill failed: ${e.message}`);
  process.exit(1);
});

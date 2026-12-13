// Task walkthroughs (after UXAgent, arXiv 2504.09407): a persona drives a real browser through
// a task. Each step the walker gets the screenshot and a compact list of the visible controls,
// and picks one action. Everything stays read-only: every non-GET request from the page is
// blocked, and the first write a step triggers ends the task as "reached the write step".
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { nearestFrame, pushFrame } from "../../replay/rig.mjs";
import { FindingsError, STEP_SCHEMA, checkFindings, parseStep } from "./findings.mjs";
import { DEFAULT_STEP_CAP, STEP_OUT_MAX } from "./estimate.mjs";
import { IMAGE_TOKENS, budgetedCall, textTokens } from "./models.mjs";
import { PERSONAS } from "./personas.mjs";
import { walkStepPrompt, walkSystem } from "./prompts.mjs";
import { SIZES } from "./screens.mjs";

export const TASKS_FILE = join(dirname(fileURLToPath(import.meta.url)), "..", "tasks.json");
export { DEFAULT_STEP_CAP };
export const MAX_ELEMENTS = 80;

const IPAD_UA = "Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";

/** The tasks file, checked: every task has an id, a known app and persona, a goal and a success check. */
export function loadTasks(file = TASKS_FILE) {
  const data = JSON.parse(readFileSync(file, "utf8"));
  const list = data.tasks.map((t) => ({ ...t, post_reads: data.post_reads?.[t.app] ?? [] }));
  const seen = new Set();
  for (const t of list) {
    for (const k of ["id", "app", "persona", "goal", "success"]) if (!t[k]) throw new Error(`task ${t.id ?? "?"}: no ${k}`);
    if (!["lab", "console"].includes(t.app)) throw new Error(`task ${t.id}: app ${t.app}?`);
    if (!PERSONAS[t.persona]) throw new Error(`task ${t.id}: persona ${t.persona}?`);
    if (seen.has(t.id)) throw new Error(`task ${t.id} twice`);
    seen.add(t.id);
  }
  return list;
}

/**
 * Which tasks run. `spec`: "none", "all", or comma-separated ids (substring match). Unset: the
 * tasks of the apps whose screens are being reviewed.
 */
export function pickTasks(spec, tasks, apps) {
  if (spec === "none") return [];
  if (!spec) return tasks.filter((t) => apps.includes(t.app));
  if (spec === "all") return tasks;
  const want = spec.split(",").map((s) => s.trim()).filter(Boolean);
  // an exact id wins; else every id containing the word
  const out = tasks.filter((t) => want.some((w) => t.id === w || (!tasks.some((x) => x.id === w) && t.id.includes(w))));
  if (!out.length) throw new Error(`--tasks ${spec}: no task matches (have: ${tasks.map((t) => t.id).join(", ")})`);
  return out;
}

/** The screen id a page is on: lab-<tab> from the hash, lab-home with none, console for the console. */
export function screenFor(url, app) {
  if (app === "console") return "console";
  const h = (new URL(url).hash || "").replace(/^#/, "").match(/^[a-z0-9_-]*/i)[0];
  return h ? `lab-${h}` : "lab-home";
}

/**
 * The guard for a walk, on the whole browser context: GETs go through (mocks answered), every other request is blocked
 * and recorded. With a route fixture, the Find route POST and its status poll are answered from
 * it instead (still nothing reaches the Lab).
 */
export async function guardWalk(context, { writes, errors, routeFixture = null, acting, postReads = [] }) {
  // On the CONTEXT, before any page opens: popups and new tabs get the same block. (Service
  // workers, which could send past it, are blocked when the context is made.)
  context.on("page", (p) => p.on("pageerror", (e) => errors.push(e.message.slice(0, 300))));
  await context.route("**/*", (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const m = req.method();
    if (routeFixture && m === "POST" && url.pathname === "/api/optimize") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ok: true, job_id: "fixture" }) });
    }
    if (routeFixture && m === "GET" && url.pathname === "/api/optimize/status") {
      const body = routeFixture.state ? routeFixture : { state: "done", result: routeFixture };
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    }
    if (m !== "GET" && m !== "HEAD") {
      // Blocked, always. It ends a task when it is sent while a step's action is in progress
      // (the action and the settle after it), unless it is a read sent as a POST. What the page
      // sends on its own between steps is background; the same endpoint hit by a step still counts.
      const what = `${m} ${url.pathname}`;
      const quiet = postReads.some((p) => what.startsWith(p));
      writes.push({ what, after_action: acting() && !quiet });
      return route.abort();
    }
    return route.continue();
  });
}

/** The visible, on-screen, not-covered controls, each tagged data-walk="eN" so a step can name it. */
export async function visibleControls(page, max = MAX_ELEMENTS) {
  return page.evaluate((max) => {
    for (const el of document.querySelectorAll("[data-walk]")) el.removeAttribute("data-walk");
    const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=tab],[role=link],[role=checkbox],[role=radio],[role=switch],[role=menuitem],[role=option],[onclick],[tabindex]:not([tabindex="-1"])';
    const roleOf = (el) => {
      const r = el.getAttribute("role");
      if (r) return r;
      const t = el.tagName.toLowerCase();
      if (t === "a") return "link";
      if (t === "select") return "combobox";
      if (t === "textarea") return "textbox";
      if (t === "summary") return "disclosure";
      if (t === "input") {
        const ty = (el.getAttribute("type") || "text").toLowerCase();
        return { checkbox: "checkbox", radio: "radio", range: "slider", button: "button", submit: "button", file: "file" }[ty] || "textbox";
      }
      return t === "button" ? "button" : "clickable";
    };
    const clean = (s) => String(s || "").replace(/\s+/g, " ").trim();
    const labelOf = (el) => {
      const by = el.getAttribute("aria-labelledby");
      const fromBy = by ? by.split(/\s+/).map((i) => document.getElementById(i)?.innerText).join(" ") : "";
      const forLabel = el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.innerText : "";
      const wrapLabel = el.closest("label")?.innerText;
      const isField = ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName);
      return clean(el.getAttribute("aria-label") || fromBy || forLabel || (isField ? wrapLabel : "") || (isField ? "" : el.innerText) || el.getAttribute("placeholder") || el.getAttribute("title") || el.getAttribute("name") || el.id).slice(0, 70);
    };
    const out = [];
    for (const el of document.querySelectorAll(sel)) {
      if (out.length >= max) break;
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2 || r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === "hidden" || cs.display === "none" || Number(cs.opacity) === 0) continue;
      const cx = Math.min(Math.max(r.left + r.width / 2, 0), innerWidth - 1);
      const cy = Math.min(Math.max(r.top + r.height / 2, 0), innerHeight - 1);
      const top = document.elementFromPoint(cx, cy);
      if (top && !(top === el || el.contains(top) || top.contains(el) || (el.tagName === "INPUT" && top.tagName === "LABEL"))) continue;
      const id = `e${out.length + 1}`;
      el.setAttribute("data-walk", id);
      const row = { id, role: roleOf(el), label: labelOf(el) || "(no label)", size: `${Math.round(r.width)}x${Math.round(r.height)}`, at: [Math.round(cx), Math.round(cy)] };
      if (el.tagName === "SELECT") {
        row.value = clean(el.selectedOptions[0]?.text).slice(0, 50);
        row.options = [...el.options].slice(0, 12).map((o) => clean(o.text).slice(0, 40));
      } else if (["INPUT", "TEXTAREA"].includes(el.tagName) && !["checkbox", "radio", "password"].includes(el.type)) row.value = clean(el.value).slice(0, 40);
      else if (["checkbox", "radio"].includes(el.type)) row.value = el.checked ? "on" : "off";
      if (el.disabled || el.getAttribute("aria-disabled") === "true") row.disabled = true;
      if (el.id) row.dom_id = el.id;
      out.push(row);
    }
    return out;
  }, max);
}

async function scrollPage(page, direction) {
  await page.evaluate((dir) => {
    const dy = (dir === "up" ? -0.8 : 0.8) * innerHeight;
    // the biggest visible scrolling box (the Lab's pane), else the window
    let best = null;
    let area = 0;
    for (const el of document.querySelectorAll("*")) {
      if (el.scrollHeight <= el.clientHeight + 20) continue;
      const oy = getComputedStyle(el).overflowY;
      if (oy !== "auto" && oy !== "scroll") continue;
      const r = el.getBoundingClientRect();
      const a = Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0));
      if (a > area) [best, area] = [el, a];
    }
    if (best) best.scrollBy(0, dy);
    else window.scrollBy(0, dy);
  }, direction);
}

/** Do one action on the page. Throws a short message when it can't. */
export async function perform(page, step, elements) {
  // (the walker sees id/role/label; `at` is the control's centre, for the re-render fallback)
  if (["click", "type", "select"].includes(step.action) && !elements.some((e) => e.id === step.target)) {
    throw new Error(`no control ${step.target} on this screen`);
  }
  const loc = page.locator(`[data-walk="${step.target}"]`).first();
  switch (step.action) {
    case "click":
      try {
        return await loc.click({ timeout: 2500 });
      } catch (e) {
        // A page that re-renders on every poll (the console) drops the data-walk tag: tap
        // where the control was when the walker saw it.
        const at = elements.find((x) => x.id === step.target)?.at;
        if (!at) throw e;
        return page.mouse.click(at[0], at[1]);
      }
    case "type":
      return loc.fill(step.text, { timeout: 5000 });
    case "select": {
      const opts = await loc.evaluate((el) => [...(el.options ?? [])].map((o) => ({ label: o.text.trim(), value: o.value })));
      const want = step.option.toLowerCase();
      const o = opts.find((x) => x.label.toLowerCase() === want) ?? opts.find((x) => x.label.toLowerCase().includes(want) || x.value === step.option);
      if (!o) throw new Error(`no option "${step.option}"`);
      return loc.selectOption({ value: o.value }, { timeout: 5000 });
    }
    case "scroll":
      return scrollPage(page, step.direction);
    case "wait":
      return page.waitForTimeout(2000);
    default:
      return undefined;
  }
}

/**
 * A console task's start time: `start.at` when the timeline covers it, else `start.at_frac` of
 * the way through (so a task still starts sensibly on another race's timeline).
 */
export function startTime(task, times) {
  const at = task.start?.at;
  const ms = Date.parse(at);
  if (at && times.length && ms >= Date.parse(times[0]) && ms <= Date.parse(times.at(-1))) return at;
  const frac = Math.min(Math.max(task.start?.at_frac ?? 0.1, 0), 1);
  return times[Math.round(frac * (times.length - 1))];
}

async function settle(page, app) {
  if (app === "lab") {
    try {
      await page.waitForLoadState("networkidle", { timeout: 4000 });
    } catch {
      // map tiles keep loading
    }
  }
  await page.waitForTimeout(app === "lab" ? 700 : 1200);
}

/** Does the page pass the task's machine check (if it has one)? Returns a reason when not. */
export async function checkSuccess(page, task) {
  const c = task.check;
  if (!c) return null;
  if (c.hash) {
    const h = new URL(page.url()).hash;
    if (!c.hash.some((x) => h.startsWith(x))) return `said done on ${h || "the home page"}, not ${c.hash.join(" or ")}`;
  }
  if (c.text) {
    const body = await page.evaluate(() => document.body.innerText);
    if (!new RegExp(c.text, "i").test(body)) return `said done, but "${c.text}" is not on the page`;
  }
  return null;
}

/**
 * Walk one task. Returns { id, persona, goal, status, steps, path, hesitations, answer,
 * reached_write, findings, ... }. status: success | failed | gave-up | reached-write | stopped
 * (cost cap). Screenshots go to `dir/tasks/<id>/step-NN.png`.
 */
export async function walkTask({ browser, task, model, meter, ctx, dir, labUrl, token, replayUrl, times, size = "1024x1366", cap = DEFAULT_STEP_CAP, resolution = "high", routeFixture = null, say = () => {} }) {
  const persona = PERSONAS[task.persona];
  const stepCap = Math.min(task.step_cap ?? cap, cap);
  const out = { id: task.id, app: task.app, persona: task.persona, goal: task.goal, success_check: task.success, size, status: "failed", steps: 0, path: [], hesitations: [], findings: [], writes_blocked: [], background_writes: [], page_errors: [] };
  const taskDir = join(dir, "tasks", task.id);
  mkdirSync(taskDir, { recursive: true });
  const system = walkSystem(ctx, persona, task);
  const writes = [];
  let acting = false;
  const bctx = await browser.newContext({ viewport: SIZES[size], deviceScaleFactor: 1, isMobile: true, hasTouch: true, userAgent: IPAD_UA, serviceWorkers: "block" });
  try {
    await guardWalk(bctx, { writes, errors: out.page_errors, routeFixture, acting: () => acting, postReads: task.post_reads ?? [] });
    const page = await bctx.newPage();
    if (task.app === "lab") {
      await bctx.addInitScript((t) => sessionStorage.setItem("c4lab.token", t), token);
      await page.goto(`${labUrl}/${task.start?.hash ?? ""}`, { waitUntil: "domcontentloaded", timeout: 30000 });
    } else {
      await page.goto(`${replayUrl}/dashboard/`, { waitUntil: "domcontentloaded", timeout: 30000 });
      await page.waitForTimeout(1000);
      const f = nearestFrame(times, startTime(task, times));
      out.frame_t = f.t;
      await pushFrame(page, f.index);
      await page.waitForTimeout(2500);
    }
    await settle(page, task.app);
    const history = [];
    let unreadable = 0;
    let note = "";
    for (let n = 1; n <= stepCap; n++) {
      const shot = `tasks/${task.id}/step-${String(n).padStart(2, "0")}.png`;
      const png = await page.screenshot({ type: "png" });
      writeFileSync(join(dir, shot), png);
      const elements = await visibleControls(page);
      const url = page.url();
      const screen = screenFor(url, task.app);
      const text = walkStepPrompt({ step: n, cap: stepCap, url: task.app === "lab" ? new URL(url).hash || "(home)" : "race console", history, elements, note });
      note = "";
      const images = [{ b64: png.toString("base64"), caption: `[screenshot] step ${n}, ${screen}, ${size}`, size, state: `step ${n}` }];
      const estInput = textTokens(system) + textTokens(text) + IMAGE_TOKENS[resolution] + 200;
      let res;
      try {
        res = await budgetedCall(meter, model, "walk", { system, text, images, schema: STEP_SCHEMA, task, elements, history }, { estInput, minOut: 300, maxOut: STEP_OUT_MAX });
      } catch (e) {
        Object.assign(out, { status: "failed", error: `model call failed: ${e.message}` });
        break;
      }
      if (!res) {
        Object.assign(out, { status: "stopped", error: "cost cap reached" });
        break;
      }
      out.steps = n;
      let step;
      try {
        step = parseStep(res.text);
        unreadable = 0;
      } catch (e) {
        if (!(e instanceof FindingsError)) throw e;
        out.path.push({ n, screen, shot, error: `unreadable reply: ${e.message}` });
        history.push({ n, action: "(unreadable reply)", error: e.message });
        if (++unreadable >= 2) {
          Object.assign(out, { status: "failed", error: "two unreadable replies in a row" });
          break;
        }
        note = "Your last reply was not valid. Reply with JSON matching the schema.";
        continue;
      }
      const el = elements.find((e) => e.id === step.target);
      const rec = { n, screen, shot, action: step.action, target: step.target, target_label: el?.label ?? "", text: step.text || step.option || (step.action === "scroll" ? step.direction : ""), thought: step.thought, hesitation: step.hesitation };
      if (step.hesitation) out.hesitations.push({ n, text: step.hesitation });
      const found = checkFindings(step.problems, screen, { persona: task.persona, task: task.id, state: `task ${task.id} step ${n}` });
      for (const f of found) f.size = size;
      out.findings.push(...found);
      if (step.action === "done" || step.action === "give_up") {
        out.answer = step.answer;
        out.path.push(rec);
        history.push(rec);
        if (step.action === "give_up") out.status = "gave-up";
        else {
          const why = await checkSuccess(page, task);
          Object.assign(out, why ? { status: "failed", error: why } : { status: "success" });
        }
        break;
      }
      const before = writes.length;
      acting = true;
      try {
        await perform(page, step, elements);
        await settle(page, task.app);
      } catch (e) {
        rec.error = e.message.split("\n")[0].slice(0, 200);
        out.hesitations.push({ n, text: `went wrong: ${rec.error}` });
      } finally {
        acting = false;
      }
      out.path.push(rec);
      history.push(rec);
      const hit = writes.slice(before).filter((w) => w.after_action);
      if (hit.length) {
        writeFileSync(join(dir, `tasks/${task.id}/step-${String(n).padStart(2, "0")}-write.png`), await page.screenshot({ type: "png" }));
        Object.assign(out, { status: "reached-write", reached_write: hit.map((w) => w.what).join(", ") });
        break;
      }
      if (n === stepCap) Object.assign(out, { status: "failed", error: `step cap (${stepCap}) reached` });
    }
  } catch (e) {
    Object.assign(out, { status: "failed", error: e.message.split("\n")[0].slice(0, 300) });
  } finally {
    out.writes_blocked = [...new Set(writes.filter((w) => w.after_action).map((w) => w.what))];
    out.background_writes = [...new Set(writes.filter((w) => !w.after_action).map((w) => w.what))];
    await bctx.close();
  }
  // A task the persona could not finish is a finding in itself.
  if (["failed", "gave-up"].includes(out.status) && out.steps > 0) {
    const last = out.path.at(-1);
    out.findings.push(
      ...checkFindings(
        [
          {
            title: `${persona.name} could not: ${task.goal}`,
            severity: "major",
            evidence: `${out.status} after ${out.steps} steps${out.error ? ` (${out.error})` : ""}${out.answer ? `; said: ${out.answer}` : ""}; path: ${out.path.map((p) => `${p.action}${p.target_label ? ` "${p.target_label}"` : ""}`).join(" > ")}`,
            suggested_fix: "Make the way to this task visible from where the persona started.",
            heuristic: "N6",
            security: false,
          },
        ],
        last?.screen ?? (task.app === "lab" ? "lab-home" : "console"),
        { persona: task.persona, task: task.id, state: `task ${task.id} end` },
      ).map((f) => ({ ...f, size })),
    );
  }
  say(`  task ${task.id} (${task.persona}): ${out.status}${out.reached_write ? ` at ${out.reached_write}` : ""} in ${out.steps} steps, ${out.findings.length} findings`);
  return out;
}

/**
 * Walk every task in one browser. Never throws: a setup failure (the replay index, the browser)
 * comes back as `error`, so a run that already paid for its static review still writes its
 * outputs. `launch` and `getTimes` can be swapped in tests.
 */
export async function runWalkthroughs({ tasks, replayUrl, launch, getTimes = defaultTimes, onTask = () => {}, ...walkArgs }) {
  const walked = [];
  if (!tasks.length) return { walked, error: null };
  let browser;
  try {
    const times = tasks.some((t) => t.app === "console") ? await getTimes(replayUrl) : [];
    browser = await launch();
    for (const task of tasks) {
      const t = await walkTask({ ...walkArgs, browser, task, replayUrl, times });
      walked.push(t);
      onTask(t);
    }
    return { walked, error: null };
  } catch (e) {
    return { walked, error: `walkthroughs stopped: ${String(e?.message ?? e).split("\n")[0].slice(0, 300)}` };
  } finally {
    await browser?.close().catch(() => {});
  }
}

async function defaultTimes(replayUrl) {
  const r = await fetch(`${replayUrl}/replay/index`);
  if (!r.ok) throw new Error(`replay index: HTTP ${r.status}`);
  return (await r.json()).t;
}

// What a reviewer reply must look like, how a reply becomes checked findings, and the
// report written from them. Security findings are kept apart: the repo is public.
import { HEURISTICS, canonHeuristic } from "./personas.mjs";

export const SEVERITIES = ["blocker", "major", "minor"];

export const FINDINGS_SCHEMA = {
  type: "object",
  properties: {
    findings: {
      type: "array",
      items: {
        type: "object",
        properties: {
          title: { type: "string", description: "One line, plain words: what is wrong." },
          screen: { type: "string", description: "The screen id you were given." },
          size: { type: "string", description: "Which iPad size(s) it shows on, e.g. 1024x1366, or 'all'." },
          state: { type: "string", description: "Which state/moment it shows in (a caption's state), or 'all'." },
          severity: { type: "string", enum: SEVERITIES, description: "blocker = wrong call or unreadable on deck; major = slows or misleads a crew member; minor = polish." },
          evidence: { type: "string", description: "What exactly is on the screenshot that shows it (the text, number, colour, position)." },
          suggested_fix: { type: "string", description: "A concrete change." },
          security: { type: "boolean", description: "true if this is about secrets, auth, tokens, exposed data or anything an attacker could use." },
          persona: { type: "string", description: "The persona id you are reviewing as." },
          heuristic: { type: "string", description: "The checklist id it breaks, e.g. N1, WCAG-1.4.3, HIG-44, C4-RED." },
          file: { type: "string", description: "Source file it comes from, if you can tell, else empty." },
          line: { type: "integer", description: "Line number in that file, if you can tell, else 0." },
        },
        required: ["title", "screen", "size", "severity", "evidence", "suggested_fix", "security", "heuristic"],
      },
    },
  },
  required: ["findings"],
};

// One walkthrough step: the persona's next action, plus any UI problems seen on this screen.
export const STEP_ACTIONS = ["click", "type", "select", "scroll", "wait", "done", "give_up"];
const PROBLEM = FINDINGS_SCHEMA.properties.findings.items;
export const STEP_SCHEMA = {
  type: "object",
  properties: {
    thought: { type: "string", description: "One short sentence: what you see and why this action." },
    hesitation: { type: "string", description: "What confused you or nearly sent you wrong on this screen; empty if nothing." },
    action: { type: "string", enum: STEP_ACTIONS },
    target: { type: "string", description: "click/type/select: the control's id from the list, e.g. e12." },
    text: { type: "string", description: "type: the text to type." },
    option: { type: "string", description: "select: the option's visible text." },
    direction: { type: "string", enum: ["up", "down"], description: "scroll: which way." },
    answer: { type: "string", description: "done/give_up: what you found, or why you gave up." },
    problems: {
      type: "array",
      items: {
        type: "object",
        properties: {
          title: PROBLEM.properties.title,
          severity: PROBLEM.properties.severity,
          evidence: PROBLEM.properties.evidence,
          suggested_fix: PROBLEM.properties.suggested_fix,
          heuristic: PROBLEM.properties.heuristic,
          security: PROBLEM.properties.security,
        },
        required: ["title", "severity", "evidence", "heuristic"],
      },
    },
  },
  required: ["thought", "action"],
};

export class FindingsError extends Error {}

/** The first JSON object in a reply (models sometimes wrap it in ``` fences). */
export function extractJson(text) {
  if (typeof text !== "string" || !text.trim()) throw new FindingsError("empty reply");
  const fenced = text.match(/```(?:json)?\s*([\s\S]*?)```/);
  const body = fenced ? fenced[1] : text;
  const start = body.indexOf("{");
  const end = body.lastIndexOf("}");
  if (start < 0 || end < start) throw new FindingsError("no JSON object in reply");
  try {
    return JSON.parse(body.slice(start, end + 1));
  } catch (e) {
    throw new FindingsError(`bad JSON: ${e.message}`);
  }
}

/** A walker reply -> a checked step. An unknown action is an error (the walker counts it as a wasted step). */
export function parseStep(text) {
  const obj = extractJson(text);
  const action = str(obj.action).toLowerCase().replace(/[ -]/g, "_");
  if (!STEP_ACTIONS.includes(action)) throw new FindingsError(`unknown action "${str(obj.action)}"`);
  if (["click", "type", "select"].includes(action) && !str(obj.target)) throw new FindingsError(`${action} without a target`);
  return {
    action,
    thought: str(obj.thought),
    hesitation: str(obj.hesitation),
    target: str(obj.target),
    text: str(obj.text),
    option: str(obj.option),
    direction: str(obj.direction).toLowerCase() === "up" ? "up" : "down",
    answer: str(obj.answer),
    problems: Array.isArray(obj.problems) ? obj.problems : [],
  };
}

const str = (v) => (typeof v === "string" ? v.trim() : v == null ? "" : String(v).trim());

/**
 * A reply -> checked findings for one screen. Drops entries with no title or evidence (a
 * finding nobody can verify is noise), forces the screen id, defaults a bad severity to minor,
 * and treats anything that smells of secrets as security even if the model said false.
 */
/**
 * The complete objects of a `"findings": [` array in a reply that was cut off (the output cap
 * ran out mid-finding): every finding before the cut is kept, the broken one is dropped.
 */
export function salvageFindings(text) {
  const at = typeof text === "string" ? text.indexOf('"findings"') : -1;
  const open = at < 0 ? -1 : text.indexOf("[", at);
  if (open < 0) return null;
  const out = [];
  let depth = 0;
  let start = -1;
  let inStr = false;
  let esc = false;
  for (let i = open + 1; i < text.length; i++) {
    const c = text[i];
    if (inStr) {
      if (esc) esc = false;
      else if (c === "\\") esc = true;
      else if (c === '"') inStr = false;
      continue;
    }
    if (c === '"') inStr = true;
    else if (c === "{") {
      if (depth++ === 0) start = i;
    } else if (c === "}" && depth > 0 && --depth === 0) {
      try {
        out.push(JSON.parse(text.slice(start, i + 1)));
      } catch {
        // a malformed one: skip it
      }
    } else if (c === "]" && depth === 0) break;
  }
  return out;
}

export function parseFindings(text, screenId, meta = {}) {
  let obj;
  try {
    obj = extractJson(text);
  } catch (e) {
    const saved = salvageFindings(text);
    if (!saved?.length) throw e;
    return checkFindings(saved, screenId, meta).map((f) => ({ ...f, salvaged: true }));
  }
  const list = Array.isArray(obj) ? obj : obj.findings;
  if (!Array.isArray(list)) throw new FindingsError("no findings array");
  return checkFindings(list, screenId, meta);
}

/**
 * Raw finding objects -> checked findings. `meta.persona` (the persona the call was made as)
 * wins over what the model says; `meta.task` names the walkthrough task, "" for static review.
 */
export function checkFindings(list, screenId, { persona, task = "", state } = {}) {
  const out = [];
  for (const f of list) {
    if (!f || typeof f !== "object") continue;
    const title = str(f.title);
    const evidence = str(f.evidence);
    if (!title || !evidence) continue;
    const severity = SEVERITIES.includes(str(f.severity).toLowerCase()) ? str(f.severity).toLowerCase() : "minor";
    const line = Number.isInteger(f.line) ? f.line : /^\d+$/.test(str(f.line)) ? Number(str(f.line)) : 0;
    const finding = {
      title,
      screen: screenId,
      size: str(f.size) || "all",
      state: state ?? (str(f.state) || "all"),
      severity,
      evidence,
      suggested_fix: str(f.suggested_fix),
      security: f.security === true || f.security === "true" || looksSecurity(`${title} ${evidence} ${str(f.suggested_fix)}`),
      file: str(f.file),
      line: line > 0 ? line : 0,
      persona: persona ?? (str(f.persona) || "reviewer"),
      heuristic: canonHeuristic(f.heuristic),
      task,
    };
    out.push(finding);
  }
  return out;
}

// Words that mean "don't put this on a public tracker" whatever the model's flag says.
const SECURITY_WORDS = /\b(password|passwd|secret|api[ -_]?key|(?:auth|access|api|bearer|session|lab|github|gh) ?tokens?|bearer|credential|auth(?:entication|orization)?|session ?storage|local ?storage|xss|injection|csrf|cors|leak|innerhtml|unauthenticated|0\.0\.0\.0)\b/i;
export const looksSecurity = (text) => SECURITY_WORDS.test(text ?? "");

const RANK = { blocker: 0, major: 1, minor: 2 };
export const bySeverity = (a, b) => RANK[a.severity] - RANK[b.severity] || a.screen.localeCompare(b.screen);

/** Number the findings (G1, G2…) in severity order so the verify step can name them. */
export function numberFindings(findings) {
  return findings.slice().sort(bySeverity).map((f, i) => ({ id: `G${i + 1}`, ...f }));
}

/** The human report: public findings by severity, then only a count of security ones. */
const cell = (s, n = 140) => String(s ?? "").replace(/\s+/g, " ").replace(/\|/g, "/").slice(0, n);

/**
 * The walkthrough table: one row per task. report.md is the public report, so a task's own words
 * (answer, hesitations, errors) are withheld when the task raised a security finding or the
 * words themselves read like one; they stay in tasks.json.
 */
export function taskTable(tasks = [], findings = []) {
  if (!tasks.length) return [];
  const lines = [
    `## Task walkthroughs (${tasks.filter((t) => t.status === "success").length} of ${tasks.length} succeeded)`,
    "",
    "| Task | Persona | Result | Steps | What they found / where it went wrong |",
    "|---|---|---|---|---|",
  ];
  for (const t of tasks) {
    const words = [t.answer, ...(t.hesitations ?? []).map((h) => `step ${h.n}: ${h.text}`), t.error].filter(Boolean);
    const secIds = findings.filter((f) => f.security && f.task === t.id).map((f) => f.id);
    const withhold = secIds.length > 0 || words.some((w) => looksSecurity(w)) || looksSecurity(t.reached_write);
    const result = t.status === "reached-write" ? (withhold ? "reached the write step" : `reached the write step (${cell(t.reached_write, 60)})`) : t.status;
    const trouble = withhold
      ? `(withheld: security-related${secIds.length ? `, see ${secIds.join(", ")}` : ""}; details in tasks.json and findings.json only)`
      : words.map((x) => cell(x)).join("; ");
    lines.push(`| \`${t.id}\` ${cell(t.goal, 80)} | ${t.persona} | ${result} | ${t.steps} | ${trouble} |`);
  }
  lines.push("", "Each task's path (a screenshot per step) is in `tasks/<task>/`, its steps in `tasks.json`.", "");
  return lines;
}

export function reportMd({ findings, summary, errors = [], tasks = [] }) {
  const pub = findings.filter((f) => !f.security);
  const sec = findings.filter((f) => f.security);
  const lines = [
    `# UI grill: ${summary.started_at}`,
    "",
    `${summary.dry_run ? "DRY RUN (canned fake reviewer, no Gemini). " : ""}Model ${summary.cost.model}, ${summary.screens_grilled} screens, ${summary.shots} screenshots${summary.tasks_run ? `, ${summary.tasks_run} tasks` : ""}, $${summary.cost.usd.toFixed(4)} (cap $${summary.cost.cap_usd}).`,
    `${findings.length} findings: ${SEVERITIES.map((s) => `${findings.filter((f) => f.severity === s).length} ${s}`).join(", ")}. ${sec.length} flagged security (kept out of this file's body: see findings.json, never post them publicly).`,
    "",
    "These are unverified model output. Check each against its screenshot and the code before filing.",
    "",
  ];
  for (const sev of SEVERITIES) {
    const group = pub.filter((f) => f.severity === sev);
    if (!group.length) continue;
    lines.push(`## ${sev[0].toUpperCase()}${sev.slice(1)} (${group.length})`, "");
    for (const f of group) {
      lines.push(`### ${f.id}. ${f.title}`);
      lines.push(`- Screen: \`${f.screen}\`, size ${f.size}, state ${f.state}${f.task ? `, task \`${f.task}\`` : ""}`);
      lines.push(`- Persona: ${f.persona || "reviewer"}; breaks ${f.heuristic || "other"}${HEURISTICS[f.heuristic] ? ` (${HEURISTICS[f.heuristic]})` : ""}`);
      lines.push(`- Evidence: ${f.evidence}`);
      if (f.suggested_fix) lines.push(`- Fix: ${f.suggested_fix}`);
      if (f.file) lines.push(`- Code: \`${f.file}${f.line ? `:${f.line}` : ""}\``);
      lines.push("");
    }
  }
  lines.push(...taskTable(tasks, findings));
  if (sec.length) lines.push(`## Security (${sec.length})`, "", `Ids: ${sec.map((f) => f.id).join(", ")}. Details in findings.json only. They go to the private c4-ops file, never GitHub.`, "");
  if (errors.length) lines.push("## Screens that failed", "", ...errors.map((e) => `- \`${e.screen}\`: ${e.error}`), "");
  return `${lines.join("\n")}\n`;
}

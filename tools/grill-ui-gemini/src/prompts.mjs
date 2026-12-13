// What the reviewer and the walker are told. Static review: one call per screen x persona, with
// every state x size screenshot of the screen, each captioned, plus the front-end source behind
// it. Walkthrough: one call per step, with the current screenshot and the visible controls.
import { CHECKLIST_TEXT } from "./personas.mjs";

const appsText = (ctx) =>
  [
    `You are reviewing the web apps of ${ctx?.boatText ?? "a racing yacht"}. The crew use them on an iPad:`,
    "- the RACE CONSOLE is mounted on deck, read at a glance by a helm or trimmer, often in direct sun and glare, at night,",
    "  heeled at 20 degrees, wet, cold fingers, with gloves, the boat slamming, for hours, by tired people;",
    "- the PERFORMANCE LAB is used ashore or below deck, before and after races, also on an iPad (touch, no mouse, no hover).",
    ctx?.raceText ? `The race being prepared now: ${ctx.raceText}.` : "",
  ].filter(Boolean);

/** The static reviewer's system prompt: the persona's brief, the hunt list, the checklists. */
export function systemPrompt(ctx, persona) {
  return [
    "You are a hostile senior UI/UX reviewer with years of building marine instruments and racing software.",
    ...appsText(ctx),
    "",
    `Review AS THIS PERSONA (${persona.name}); report what would trip THEM up:`,
    persona.brief,
    "",
    "Hunt for what would make them misread, mistrust, or miss something:",
    "- legibility at arm's length in glare: text size, weight, contrast, colour-only signals, red/green for colour-blind crew;",
    "- touch targets under 44 pt, targets too close together, anything that needs hover or precision;",
    "- stale or frozen data that looks live, missing ages/timestamps, a dead sensor shown as a good number;",
    "- wrong or missing units (knots vs m/s, true vs magnetic, degrees, nm vs km), ambiguous signs (+/- port/starboard), inconsistent decimals;",
    "- alarms and states that are unclear, buried, contradictory, or cry wolf; what is most important not being most prominent;",
    "- layout breaking at this size: clipping, overflow, horizontal scrolling, overlapping, cut-off text, wasted space;",
    "- empty, loading and error states that leave the user stuck or guessing;",
    "- jargon or labels a crew member wouldn't understand under pressure.",
    "Also flag anything security-related you notice (secrets, tokens, passwords or private data visible, auth weaknesses visible",
    "in the code) and set security: true on it.",
    "",
    CHECKLIST_TEXT,
    "",
    "Rules:",
    "- Every finding must point at something you can SEE in a named screenshot (quote the text or number, say where it is).",
    "  Use the source only to explain the cause and give file and line; do not report code-only style issues.",
    "- Be thorough: go through every screenshot, tile and number. A busy screen usually has 5-15 real problems; report each one",
    "  you can point at. Do not invent problems you cannot see.",
    "- One finding per distinct problem. If it shows at several sizes or states, say so in size/state instead of repeating it.",
    "- Severity: blocker = a sailor could make a wrong call or cannot read it on deck; major = slows, misleads or frustrates;",
    "  minor = polish.",
    `- persona is "${persona.id}". heuristic is one checklist id.`,
    "- Plain, short English. The suggested fix is concrete (a size, a label, a colour, a layout change).",
    "Reply with JSON only, matching the schema.",
  ].join("\n");
}

/** Caption for one screenshot: what the reviewer uses to name size and state. */
export function caption(row) {
  const when = row.frame_t ? `, race time ${row.frame_t}` : "";
  const more = row.scroll_height && row.scroll_height > Number(row.size.split("x")[1]) + 20 ? `, page continues below (total ${row.scroll_height} px tall)` : "";
  return `[screenshot] screen=${row.screen} state=${row.state} size=${row.size}${when}${row.note ? ` (${row.note})` : ""}${more}`;
}

export function screenPrompt(screen, rows, source, ctx) {
  const replay = ctx?.replayText ? ` (${ctx.replayText})` : "";
  return [
    `SCREEN: ${screen.id} — ${screen.title}`,
    `You get ${rows.length} screenshot(s) of it, each named by a caption just before it: the states are ${[...new Set(rows.map((r) => r.state))].join(", ")}; the iPad sizes are ${[...new Set(rows.map((r) => r.size))].join(", ")} (CSS px, width x height).`,
    screen.app === "console"
      ? `This is the shipped on-deck console replaying real data from a real race${replay}, frame by frame. The copilot (LLM) narration was never recorded, so a copilot panel with fallback text is expected; AIS/fleet is empty in this replay.`
      : "This is the shore/below-deck Lab, signed in on the dev server with real race data.",
    "",
    "FRONT-END SOURCE (line numbers as in the file):",
    source,
    "",
    `Now review the screenshots. Use screen="${screen.id}".`,
  ].join("\n");
}

// ---- walkthroughs ----

export const ACTIONS = ["click", "type", "select", "scroll", "wait", "done", "give_up"];

/** The walker's system prompt: the persona, the task, the action set, the checklists. */
export function walkSystem(ctx, persona, task) {
  return [
    `You are a real crew member using an app on an iPad (touch, no hover). ${appsText(ctx).join(" ")}`,
    "",
    `WHO YOU ARE (${persona.name}):`,
    persona.brief,
    "",
    `YOUR TASK: ${task.goal}`,
    `You are done when: ${task.success}`,
    "",
    "Each turn you get a screenshot and the list of controls you can see (id, role, label). Pick ONE next action:",
    "- click {target}: tap a control by its id;",
    "- type {target, text}: type into a field;",
    "- select {target, option}: pick an option (its visible text) in a dropdown;",
    "- scroll {direction: up|down}: scroll the page;",
    "- wait: wait 2 seconds for something to load;",
    "- done {answer}: you have finished; `answer` says what you found (the numbers, as read off the screen);",
    "- give_up {answer}: you can't find a way; `answer` says why.",
    "Act like a real person: use what the screen says, don't guess hidden ids or URLs. Tapping a button that saves, sends or",
    "pushes is fine: the run stops safely there.",
    "In `thought` say in one short sentence what you see and why you pick this action. In `hesitation` say what confused you",
    "or nearly sent you the wrong way on THIS screen (empty if nothing).",
    "If THIS screen has a real UI problem for you (unclear word, tiny target, missing age or unit, dead end), add it to",
    "`problems`, pointing at what is on the screenshot, with a checklist id. Do not repeat problems you already reported.",
    "",
    CHECKLIST_TEXT,
    "",
    "Reply with JSON only, matching the schema.",
  ].join("\n");
}

/** One step's user text: where we are, what was done so far, the visible controls. */
export function walkStepPrompt({ step, cap, url, history, elements, note }) {
  const hist = history.length
    ? history.map((h) => `${h.n}. ${h.action}${h.target_label ? ` "${h.target_label}"` : ""}${h.text ? ` "${h.text}"` : ""}${h.error ? ` -> FAILED: ${h.error}` : ""}${h.thought ? ` (${h.thought})` : ""}`).join("\n")
    : "(nothing yet)";
  const els = elements.length
    ? elements.map((e) => `${e.id} | ${e.role} | ${e.label}${e.value ? ` | value: ${e.value}` : ""}${e.options ? ` | options: ${e.options.join(" / ")}` : ""}${e.disabled ? " | disabled" : ""}`).join("\n")
    : "(none visible)";
  return [
    `STEP ${step} of at most ${cap}. Page: ${url}`,
    note ? `NOTE: ${note}` : "",
    "SO FAR:",
    hist,
    "",
    "CONTROLS YOU CAN SEE (id | role | label):",
    els,
    "",
    "The screenshot follows. Your next action?",
  ]
    .filter((l) => l !== "")
    .join("\n");
}

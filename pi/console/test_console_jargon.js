// The iPad console speaks plain words (the jargon pass, Cole's naming of 2026-12-13).
// Scans every user-visible string in pi/console/dashboard — JS string and template literals
// (comments stripped) and the HTML's text, title, aria-label and placeholder — for the banned
// words below. Internal values that never reach the screen (API paths, tile keys, enum values the
// code compares against) are listed in ALLOW with the reason; nothing else may use a banned word.
//
// The naming: the Pi is the "sensor computer", the Orin is the "GPU", the copilot / coach / AI /
// llm-live is the "Boat Agent", plays are "what-ifs" (armed → ready, arming → getting close,
// firing → kicking in), the playbook is the "plan" (OFF-BOOK → OFF PLAN), the plume is "All
// forecasts", frozen → locked, Helm % → "% of Polar", GARMIN 943 → plotter, steer-to → GPS route.
// Run: node pi/console/test_console_jargon.js (no deps; tools/ci/run.sh runs it in node:22-alpine).
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const DIR = path.join(__dirname, "dashboard");

/* [pattern, what to say instead] — case matters where an enum spells the same word in lowercase */
const BANNED = [
  [/\bPi engine\b/i, "sensor computer"],
  [/\bPi\b/, "sensor computer (or say what it does: simple route)"],
  [/\bOrin\b|\bORIN\b/, "GPU"],
  [/copilot/i, "Boat Agent"],
  [/\bcoach\b/i, "Boat Agent"],
  [/\bAI\b/, "Boat Agent (or drop the label)"],
  [/llm-live|engine read/i, "Live / Basic"],
  [/helm ?%|helm factor/i, "% of Polar"],
  [/off-book|off the playbook/i, "OFF PLAN / off plan"],
  [/playbook/i, "plan"],
  [/\bplays?\b(?! the shifts)/i, "what-if(s)"],
  [/\barm(ed|ing|s)?\b/i, "ready / getting close"],
  [/\bfir(ing|ed|es)\b/i, "kicks in / switch now"],
  [/plume/i, "All forecasts"],
  [/\bfrozen\b/i, "locked"],
  [/steer-to/i, "GPS route"],
  [/garmin/i, "plotter"],
  [/\bconf\b/i, "sure / fairly sure / unsure"],
  [/redeploy/i, "send again from the Lab"],
];

/* exact strings that carry a banned word but never reach the screen, and why */
const ALLOW = {
  "/copilot": "API path: nginx proxies it to the Boat Agent",
  "onboard-copilot": "the Boat Agent's service id in its /health answer",
  "llm-live": "brief mode enum the code compares against (shown as Live / Basic)",
  "coach": "the Boat Agent window's key (NAME.coach is the label)",
  "/coach": "API path",
  "playbook": "the Plan tile's key and a GPS source enum",
  "/playbook/track": "API path",
  "playbook:forecast_fingerprint": "grounding ref, shown as \"plan forecast\" (basedTxt)",
  "playbook:": "grounding ref prefix, shown as \"plan\" (basedTxt)",
  "play:": "grounding ref prefix, shown as \"what-if\" (basedTxt)",
  "plays": "data key / poll source name",
  "/plays": "API path",
  "armed": "matcher status enum, and a CSS class",
  " armed": "CSS class on a two-tap button",
  "arming": "matcher status enum",
  "off-book": "vs_playbook enum",
  "off_playbook": "selector / suggestion enum",
  "No zones or rounding sides aboard. Redeploy the course.":
    "matched (not shown) in a warning from a sensor computer or GPU still on the older words",
  "/plume": "API path",
  "plume": "poll source name",
  " plume": "CSS class on the forecast chart svg",
  "Collision watch OFF|Collision risk|Traffic closing|Contact, motion unknown": "not banned",
};

/* ---- JS: every string / template literal, comments and regex literals skipped ---- */
function jsStrings(src) {
  const out = [];
  let i = 0, prev = "";
  const n = src.length;
  while (i < n) {
    const c = src[i], d = src[i + 1];
    if (c === "/" && d === "/") { while (i < n && src[i] !== "\n") i++; continue; }
    if (c === "/" && d === "*") { const e = src.indexOf("*/", i + 2); i = e < 0 ? n : e + 2; continue; }
    if (c === "/" && /[(,=:[!&|?{};+\-*%<>~^]|^$/.test(prev)) {        // a regex literal
      i++; let cls = false;
      while (i < n) {
        const ch = src[i];
        if (ch === "\\") { i += 2; continue; }
        if (ch === "[") cls = true; else if (ch === "]") cls = false;
        else if (ch === "/" && !cls) { i++; break; }
        i++;
      }
      while (/[a-z]/.test(src[i] || "")) i++;
      prev = "x"; continue;
    }
    if (c === '"' || c === "'" || c === "`") {
      let j = i + 1, s = "";
      while (j < n && src[j] !== c) {
        if (src[j] === "\\") { s += src[j + 1]; j += 2; continue; }
        if (c === "`" && src[j] === "$" && src[j + 1] === "{") {   // ${...}: split the text there
          out.push(s); s = "";
          let depth = 1; j += 2;
          while (j < n && depth) { if (src[j] === "{") depth++; else if (src[j] === "}") depth--; j++; }
          continue;
        }
        s += src[j]; j++;
      }
      out.push(s); i = j + 1; prev = "x"; continue;
    }
    if (!/\s/.test(c)) prev = c;
    i++;
  }
  return out;
}

/* ---- HTML: text nodes and the attributes a person reads (scripts and comments stripped) ---- */
function htmlStrings(src) {
  const s = src.replace(/<!--[\s\S]*?-->/g, "").replace(/<script[\s\S]*?<\/script>/g, "");
  const out = [];
  for (const m of s.matchAll(/\b(?:title|aria-label|placeholder)="([^"]*)"/g)) out.push(m[1]);
  for (const m of s.matchAll(/>([^<]+)</g)) if (m[1].trim()) out.push(m[1].trim());
  return out;
}

/* a literal that holds markup: check only its visible text, not its tags / classes / handlers */
function visible(lit) {
  if (!/[<>]/.test(lit)) return [lit];
  const out = [];
  for (const m of lit.matchAll(/\b(?:title|aria-label|placeholder)="([^"]*)"/g)) out.push(m[1]);
  const text = lit.replace(/<[^>]*>?/g, " ").replace(/^[^<]*>/, " ");
  if (text.trim()) out.push(text);
  return out;
}

function hits(file, strings) {
  const found = [];
  for (const lit of strings) {
    if (Object.prototype.hasOwnProperty.call(ALLOW, lit)) continue;
    for (const part of visible(lit)) {
      for (const [re, use] of BANNED) {
        if (re.test(part)) found.push(`${file}: ${JSON.stringify(part.trim().slice(0, 90))} → use "${use}"`);
      }
    }
  }
  return found;
}

function scanAll() {
  const found = [];
  for (const f of fs.readdirSync(DIR).sort()) {
    const src = fs.readFileSync(path.join(DIR, f), "utf8");
    if (f.endsWith(".js")) found.push(...hits(f, jsStrings(src)));
    else if (f.endsWith(".html")) found.push(...hits(f, htmlStrings(src)));
  }
  return found;
}

const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test("the extractor finds strings, skips comments and regex literals", () => {
  const got = jsStrings('const a = "one"; // "two"\n/* "three" */ const r = /["x]/g; const b = `four ${x} five`;');
  assert.deepEqual(got, ["one", "four ", " five"]);
  assert.deepEqual(htmlStrings('<b title="tip">Hi</b><!-- Orin --><script>"Pi"</script>'), ["tip", "Hi"]);
  assert.deepEqual(visible('<span class="armed" title="Ready">Go</span>'), ["Ready", " Go "]);
});

test("the banned words are caught", () => {
  for (const s of ["Can't reach the Orin.", "Asking the Pi…", "COPILOT", "AI", "OFF-BOOK", "ARMED",
    "CLOSE TO FIRING", "Helm %", "llm-live mode", "Forecast plume", "conf: high", "No plays armed."])
    assert.ok(hits("x.js", [s]).length, s);
  for (const s of ["Can't reach the GPU.", "Routing (simple)…", "BOAT AGENT", "OFF PLAN", "READY",
    "CLOSE TO KICKING IN", "% of Polar", "Night: % of Polar", "All forecasts", "sure",
    "Stay with left, play the shifts.", "pi"])
    assert.deepEqual(hits("x.js", [s]), [], s);
});

test("no console string the crew sees uses a banned word", () => {
  const found = scanAll();
  assert.deepEqual(found, [], "\n" + found.join("\n"));
});

let failed = 0;
for (const [name, fn] of cases) {
  try { fn(); console.log("ok  ", name); }
  catch (e) { failed++; console.log("FAIL", name, "\n", e.message); }
}
if (failed) { console.log(failed + " failed"); process.exit(1); }
console.log("all passed");

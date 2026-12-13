// Who reviews what. Each persona is a short brief (goals, context, what they'd misread); each
// screen is reviewed once per persona it matters to. Plus the named checklists every finding
// must cite, and the dedup that merges what several personas found on the same screen.

export const PERSONAS = {
  navigator: {
    id: "navigator",
    name: "Navigator ashore, the night before",
    apps: ["lab"],
    brief: [
      "You are the boat's navigator, ashore the night before a race, on an iPad (touch, no hover), tired after a long day.",
      "Goals: pick the race, get the best route and the finish time, and decide whether to TRUST it: which weather model, how old",
      "it is, what changed since the last run, what the route assumes about the boat. Then lock it and get it to the boat.",
      "You would misread: a stale forecast shown without its age; a route that silently changed; numbers without units or",
      "without a time zone; a state that looks saved or sent when it isn't; buttons whose effect (write, push to the boat) is unclear.",
    ].join("\n"),
  },
  helm: {
    id: "helm",
    name: "Helm glancing at the deck console",
    apps: ["console"],
    brief: [
      "You are the helm. The iPad is mounted on deck, two metres away. You glance at it for ONE SECOND between waves,",
      "in direct sun and glare or at night, heeled 20 degrees, wet, with gloves.",
      "Goals: the next mark and how far, the heading or angle to steer, and whether anything needs action NOW.",
      "You would misread: small or thin numbers; a colour that means 'act' when nothing needs acting; two numbers that look alike;",
      "a dead sensor shown as a good number; anything that needs reading a sentence; anything that moves around between glances.",
    ].join("\n"),
  },
  trimmer: {
    id: "trimmer",
    name: "Trimmer reading the numbers",
    apps: ["console"],
    brief: [
      "You are the main or headsail trimmer. You read the console for several seconds at a time to trim to target.",
      "Goals: boat speed vs target, polar %, target angle, true wind speed and angle, the sail to use; and whether the data is good.",
      "You would misread: target vs actual swapped or unlabelled; polar % without a reference; knots vs m/s, true vs apparent,",
      "magnetic vs true; inconsistent decimals; a warning whose cause you cannot find; stale numbers that still look live.",
    ].join("\n"),
  },
  newcrew: {
    id: "newcrew",
    name: "New crew member, first time",
    apps: ["lab", "console"],
    brief: [
      "You are new to this boat and this software. You sail, but you have never seen this app.",
      "Goals: work out where things are and what each screen is for, without anyone explaining it.",
      "You would misread: jargon and abbreviations (TWA, VMG, polar %, ENC, GRIB, playbook, lock-in) with no plain words;",
      "icons with no label; empty screens that do not say what to do next; two names for the same thing.",
    ].join("\n"),
  },
};

/** The personas that review a screen: Lab screens navigator + new crew; console helm + trimmer + new crew. */
export const ROUTING = { lab: ["navigator", "newcrew"], console: ["helm", "trimmer", "newcrew"] };

export function personasFor(screen, only) {
  const want = only ? only.split(",").map((s) => s.trim()).filter(Boolean) : null;
  if (want) for (const w of want) if (!PERSONAS[w]) throw new Error(`--personas ${w}? (have ${Object.keys(PERSONAS).join(", ")})`);
  return (ROUTING[screen.app] ?? ["newcrew"]).filter((p) => !want || want.includes(p)).map((p) => PERSONAS[p]);
}

// The checklists, by id. A finding's `heuristic` is one of these ids.
export const HEURISTICS = {
  N1: "Nielsen 1: visibility of system status (ages, loading, saved/sent states)",
  N2: "Nielsen 2: match the real world (sailors' words, units, conventions)",
  N3: "Nielsen 3: user control and freedom (undo, back, cancel)",
  N4: "Nielsen 4: consistency and standards (same word, colour, place for the same thing)",
  N5: "Nielsen 5: error prevention (confirm writes, safe defaults)",
  N6: "Nielsen 6: recognition rather than recall (labels, not memory)",
  N7: "Nielsen 7: flexibility and efficiency (shortcuts for the expert)",
  N8: "Nielsen 8: aesthetic and minimalist design (most important thing most prominent)",
  N9: "Nielsen 9: help users recognise, diagnose and recover from errors",
  N10: "Nielsen 10: help and documentation (plain hints where needed)",
  "WCAG-1.4.3": "WCAG 2.2 1.4.3: text contrast at least 4.5:1 (3:1 for 24 px, or 19 px bold, and up)",
  "WCAG-1.4.11": "WCAG 2.2 1.4.11: icons, borders, chart lines and control states at least 3:1",
  "WCAG-1.4.1": "WCAG 2.2 1.4.1: colour is never the only signal",
  "WCAG-2.5.8": "WCAG 2.2 2.5.8: touch targets at least 24x24 CSS px with spacing",
  "HIG-44": "Apple HIG: touch targets at least 44x44 pt (wet fingers, gloves: more)",
  "C4-RED": "C4: red only means 'act now'; never decoration, never for a normal state",
  "C4-14PX": "C4: no text under 14 px",
  "C4-WIND": "C4: say 'wind shifted right/left', never veered/backed",
  "C4-PLAIN": "C4: very short, plain copy; no jargon without plain words",
};

/** The checklist block for the prompt. */
export const CHECKLIST_TEXT = [
  "CHECKLISTS. Every finding cites ONE id from this list in `heuristic` (the rule it breaks most):",
  ...Object.entries(HEURISTICS).map(([k, v]) => `- ${k}: ${v.replace(/^[^:]+: /, "")}`),
].join("\n");

/** A model's heuristic -> a known id ("Nielsen 1", "n1", "WCAG 1.4.3", "HIG 44pt" all map); unknown -> "other". */
export function canonHeuristic(h) {
  const s = String(h ?? "").trim();
  if (!s) return "other";
  const up = s.toUpperCase();
  if (HEURISTICS[up]) return up;
  let m = up.match(/^(?:N|NIELSEN)\s*#?\s*(\d{1,2})\b/);
  if (m && HEURISTICS[`N${Number(m[1])}`]) return `N${Number(m[1])}`;
  m = up.match(/(?:WCAG[^\d]*)?\b(1\.4\.3|1\.4\.11|1\.4\.1|2\.5\.8)\b/);
  if (m) return `WCAG-${m[1]}`;
  if (/HIG|44\s*PT/.test(up)) return "HIG-44";
  m = up.match(/^C4[- ]?(RED|14PX|WIND|PLAIN)/);
  if (m) return `C4-${m[1]}`;
  return "other";
}

// ---- dedup across personas ----

const STOP = new Set("a an the is are be to of in on at for and or not no it its this that with as by from too very".split(" "));
// Words every UI finding uses. They say nothing about WHICH thing is wrong, so the evidence
// comparison leaves them out; the title comparison keeps them, because they say WHAT is wrong
// ("boat speed too small" and "boat speed missing" are two defects).
const GENERIC = new Set("small tiny large big number numbers text label labels button buttons tile tiles shows shown show display displayed missing low contrast unclear hard read readable unreadable size font color colour hidden screen px pt".split(" "));
const words = (s, dropGeneric) => new Set(String(s ?? "").toLowerCase().replace(/[^a-z0-9%°.]+/g, " ").split(" ").filter((w) => w.length > 1 && !STOP.has(w) && !(dropGeneric && GENERIC.has(w))));

/** Jaccard overlap of two texts' words, 0..1. `dropGeneric` leaves out the generic UI words. */
export function similarity(a, b, dropGeneric = false) {
  const A = words(a, dropGeneric);
  const B = words(b, dropGeneric);
  if (!A.size || !B.size) return 0;
  let n = 0;
  for (const w of A) if (B.has(w)) n += 1;
  return n / (A.size + B.size - n);
}

const RANK = { blocker: 0, major: 1, minor: 2 };

/**
 * Merge what several personas found as ONE defect. Only findings from different personas merge
 * (one persona's findings are already one per problem), and only on the same screen and task
 * when both the titles (the complaint, all words) and the evidence (the element, generic words
 * left out) are alike. The merged one keeps the worst severity and the fullest evidence, and
 * lists every persona that found it.
 */
export function dedupFindings(findings, { titleMin = 0.6, evidenceMin = 0.3 } = {}) {
  const out = [];
  for (const f of findings) {
    const fp = f.personas ?? (f.persona ? [f.persona] : []);
    const twin = out.find(
      (g) =>
        g.screen === f.screen &&
        (g.task ?? "") === (f.task ?? "") &&
        !fp.some((p) => g.personas.includes(p)) &&
        similarity(g.title, f.title) >= titleMin &&
        similarity(g.evidence, f.evidence, true) >= evidenceMin,
    );
    if (!twin) {
      out.push({ ...f, personas: [...new Set(fp)] });
      continue;
    }
    twin.personas = [...new Set([...twin.personas, ...fp])];
    if (RANK[f.severity] < RANK[twin.severity]) {
      Object.assign(twin, { title: f.title, severity: f.severity, suggested_fix: f.suggested_fix || twin.suggested_fix });
    }
    if ((f.evidence ?? "").length > (twin.evidence ?? "").length) twin.evidence = f.evidence;
    if (twin.heuristic === "other" && f.heuristic && f.heuristic !== "other") twin.heuristic = f.heuristic;
    if (!twin.file && f.file) Object.assign(twin, { file: f.file, line: f.line });
    twin.security = twin.security || f.security;
    twin.merged = (twin.merged ?? 1) + 1;
  }
  for (const f of out) f.persona = f.personas.join(", ");
  return out;
}

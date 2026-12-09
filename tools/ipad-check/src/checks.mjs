// The pure half of the iPad check: numbers measured in the page in, problems out. No browser,
// no DOM, so every rule here is unit-tested (test/checks.test.mjs).
//
// A problem is { check, what }: `check` is one of the names below, `what` a plain sentence.

export const MIN_TAP_PX = 44; // Apple's minimum tap target
const TOL = 1; // sub-pixel rounding

/** The page is wider than the screen: the crew can drag it sideways. */
export function overflowProblems({ scrollWidth, viewportWidth }) {
  const extra = Math.round(scrollWidth - viewportWidth);
  return extra > TOL ? [{ check: "overflow", what: `page is ${extra} px wider than the screen (${scrollWidth} vs ${viewportWidth})` }] : [];
}

/**
 * Key controls: each must be on the page, visible (on screen, not hidden, not covered) and at
 * least MIN_TAP_PX in both directions.
 * `controls`: [{ name, found, visible, covered, width, height }]
 */
export function tapProblems(controls, min = MIN_TAP_PX) {
  const out = [];
  for (const c of controls) {
    if (!c.found) out.push({ check: "control", what: `${c.name}: missing` });
    else if (!c.visible) out.push({ check: "control", what: `${c.name}: not visible on screen` });
    else if (c.covered) out.push({ check: "control", what: `${c.name}: covered by ${c.covered}` });
    else {
      const under = [c.width + TOL < min && `${Math.round(c.width)} px wide`, c.height + TOL < min && `${Math.round(c.height)} px tall`].filter(Boolean);
      if (under.length) out.push({ check: "tap-size", what: `${c.name}: ${under.join(", ")} (under ${min} px)` });
    }
  }
  return out;
}

/** One text box's content does not fit it (cut off, ellipsis, or a line clamp). */
export function isClipped({ scrollWidth, clientWidth, scrollHeight, clientHeight }) {
  return scrollWidth > clientWidth + TOL || scrollHeight > clientHeight + TOL;
}

/** `inner` pokes out of `outer` (rects as { left, top, right, bottom }), by how many px. */
export function spill(inner, outer) {
  return Math.max(0, outer.left - inner.left, inner.right - outer.right, outer.top - inner.top, inner.bottom - outer.bottom);
}

const short = (s, n = 40) => {
  const t = String(s ?? "").replace(/\s+/g, " ").trim();
  return t.length > n ? `${t.slice(0, n - 1)}…` : t;
};

/**
 * Key tile text that does not fit: clipped inside its own box, or spilling out of its tile.
 * `texts`: [{ name, text, scrollWidth, clientWidth, scrollHeight, clientHeight, rect, box }]
 * where `box` is the tile's rect (absent for text outside a tile).
 */
export function clipProblems(texts) {
  const out = [];
  for (const t of texts) {
    if (!t.text || !String(t.text).trim()) continue; // empty boxes cannot clip
    if (isClipped(t)) out.push({ check: "clip", what: `${t.name}: text cut off ("${short(t.text)}")` });
    else if (t.box && spill(t.rect, t.box) > TOL)
      out.push({ check: "clip", what: `${t.name}: text spills ${Math.round(spill(t.rect, t.box))} px out of its tile ("${short(t.text)}")` });
  }
  return out;
}

/*
 * Requests the replay cannot answer, by design: the Orin copilot was never archived (the server
 * 404s /copilot/*, and the console keeps its deterministic text), and the browser asks for a
 * favicon nobody serves. Anything else that fails is a problem.
 */
const KNOWN_GAPS = [/^\/copilot\//, /^\/favicon\.ico$/];

export function isKnownGap(url) {
  let path;
  try {
    path = new URL(url).pathname;
  } catch {
    return false;
  }
  return KNOWN_GAPS.some((re) => re.test(path));
}

/** `requests`: [{ url, status, failure }] (status >= 400, or a network failure). */
export function requestProblems(requests) {
  const out = [];
  const seen = new Set();
  for (const r of requests) {
    if (isKnownGap(r.url)) continue;
    let path = r.url;
    try {
      path = new URL(r.url).pathname;
    } catch {
      // keep the raw url
    }
    const what = `${path}: ${r.failure || `HTTP ${r.status}`}`;
    if (seen.has(what)) continue;
    seen.add(what);
    out.push({ check: "request", what });
  }
  return out;
}

/**
 * Page JS errors and console errors. A console "Failed to load resource" line for a known gap is
 * the browser's echo of a request already judged above, so it is dropped.
 * `errors`: [{ kind: "pageerror" | "console", text, url }]
 */
export function errorProblems(errors) {
  const out = [];
  const seen = new Set();
  for (const e of errors) {
    if (e.kind === "console" && e.url && isKnownGap(e.url)) continue;
    const what = `${e.kind === "pageerror" ? "JS error" : "console error"}: ${short(e.text, 160)}`;
    if (seen.has(what)) continue;
    seen.add(what);
    out.push({ check: "error", what });
  }
  return out;
}

const LINK_TROUBLE = /reconnect|connecting|no link|no live data/i;

/**
 * Stale or "Reconnecting" while frames are flowing. The replay answers every poll from memory,
 * so a link banner or a held-value age on a tile means the console thinks data stopped.
 * `link`: the commentary's data-link ("" when fine); `focus`: its text; `aged`: tile names
 * showing a "last value, N s old" stamp.
 */
export function staleProblems({ link, focus, aged = [] }) {
  const out = [];
  if (link || LINK_TROUBLE.test(focus || "")) out.push({ check: "stale", what: `link banner while data flows: "${short(focus, 80)}"` });
  for (const name of aged) out.push({ check: "stale", what: `${name} tile shows an old-value age while data flows` });
  return out;
}

/**
 * After tapping a tile: the detail slide-over must be open and be that tile's. The tile face's
 * name (read before the tap) and the detail title are the same label, compared ignoring case
 * and spacing (the face is upper-cased by CSS only).
 * `detail`: { visible, name }; `want`: { tile, name }.
 */
export function detailProblems(detail, want) {
  const norm = (s) => String(s ?? "").replace(/\s+/g, " ").trim().toLowerCase();
  if (!detail.visible) return [{ check: "detail", what: `${want.tile} tile: detail didn't open` }];
  if (!norm(want.name) || norm(detail.name) !== norm(want.name))
    return [{ check: "detail", what: `${want.tile} tile: detail didn't open (shows "${short(detail.name)}", wanted "${short(want.name)}")` }];
  return [];
}

/** The timeline's frame times, or a plain error: an empty or broken index must not "pass". */
export function checkTimes(times) {
  if (!Array.isArray(times) || !times.length) throw new Error("the timeline has no frames (replay /replay/index gave no times)");
  const bad = times.findIndex((t) => typeof t !== "string" || Number.isNaN(Date.parse(t)));
  if (bad >= 0) throw new Error(`the timeline's frame time #${bad} is not a time: ${JSON.stringify(times[bad])}`);
  return times;
}

/**
 * Three race moments from the timeline's frame times: just after the start, mid-race, and near
 * the end (the run-in to a mark or the finish). Fractions, not clock times, so any recorded race works.
 */
export function pickMoments(times, fractions = { start: 0.03, "mid-race": 0.5, "late-race": 0.97 }) {
  if (!times.length) return [];
  return Object.entries(fractions).map(([id, f]) => {
    const index = Math.min(times.length - 1, Math.max(0, Math.round(f * (times.length - 1))));
    return { id, index, t: times[index] };
  });
}

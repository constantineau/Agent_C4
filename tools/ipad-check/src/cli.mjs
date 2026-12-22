// iPad check: the real race console in Safari's engine (Playwright WebKit) on iPad device
// profiles, fed by a Race Rewind timeline. Walks screens x race moments x devices, measures
// each, saves a screenshot, and fails with a plain list of what is wrong.
import { mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { devices, webkit } from "playwright";
import { pushFrame, startReplay } from "../../replay/rig.mjs";
import { checkTimes, clipProblems, detailProblems, errorProblems, NO_ROUTE, noticeProblems, overflowProblems, pickMoments, requestProblems, routeExtras, staleProblems, tapProblems } from "./checks.mjs";
import { reportHtml, reportMd } from "./report.mjs";

const DEFAULT_TIMELINE = "/home/constantineau/backups/replay-jul18/timeline-fullrace";
const DEFAULT_OUT = "/mnt/data/c4-wt/ipad-check-out";

// Playwright has no iPad Air / 10th gen profile: it is the Pro 11's browser at the Air's
// 820x1180 CSS pixels (the 10.9" screen).
const air = { ...devices["iPad Pro 11"], viewport: { width: 820, height: 1180 } };
const flip = (d) => ({ ...d, viewport: { width: d.viewport.height, height: d.viewport.width } });
export const DEVICES = {
  "pro11-portrait": devices["iPad Pro 11"],
  "pro11-landscape": devices["iPad Pro 11 landscape"],
  "air-portrait": air,
  "air-landscape": flip(air),
  // the 12.9" / 13" Pro, landscape only: the widest screen, where the side column (26vw) is widest
  "pro13-landscape": { ...devices["iPad Pro 11 landscape"], viewport: { width: 1366, height: 1024 } },
};

// The tiles a race console must always show (the rest are probed when present).
const MUST_TILES = ["wind", "playbook", "sail", "eta", "data"];
// (SRC is hidden on the boat by design: it only shows with ?demo.)
const GRID_CONTROLS = [
  ["LOG button", "#recBtn"],
  ["theme button", "#themeBtn"],
  ["alert button", "#alertBtn"],
  ["Brief me button", "#briefBtn"],
  // the race chart beside the tiles (#391)
  ["chart Leg button", '.rch-view[data-view="leg"]'],
  ["chart Course button", '.rch-view[data-view="course"]'],
  ["chart", "#rchMap"],
];
const GRID_TEXTS = [["commentary line", "#commFocus"], ["chart position age", "#rchAge"]];
// must be on screen in full on every grid screen, both orientations, day and night (#391)
const GRID_NOTICES = [["chart shoreline notice", "#rchNoLand"]];
const DETAIL_CONTROLS = [
  ["detail back button", "#detBack"],
  ["detail ask box", "#detAsk"],
  ["detail send button", "#detSend"],
];

// the text on a tile face that must fit: name, value, status word, sub line, and the ROUTE
// tile's status lines
const TILE_TEXTS = [".t-name", ".t-val", ".t-word", ".t-sub", ".rt-say", ".rt-land", ".rt-last"];

// grid, then the detail slide-over of three tiles that carry the most text, then the race-locked
// sail chart (#501: the timeline has none, so the check adds SAIL_CHART to the frame)
// then the race chart (#391) with a made-up GPU route and current (routeExtras), in day and in
// night; the route screens come last so the next moment starts clean (NO_ROUTE)
export const STATES = [{ id: "grid" }, { id: "detail-wind", tile: "wind" }, { id: "detail-data", tile: "data" }, { id: "detail-eta", tile: "eta" }, { id: "sail-chart", chart: true },
  { id: "route-day", route: true }, { id: "route-night", route: true, night: true }];

// a made-up locked chart in the shape GET /sail/chart answers (sail names as the replayed boat's)
const sq = (a0, a1, t0, t1) => [[a0, t0], [a0, t1], [a1, t1], [a1, t0]];
export const SAIL_CHART = {
  available: true, label: "Chart v3 · locked for Check race",
  chart: { version: 3, locked: { race_id: "check", race_name: "Check race" }, sails: [
    { name: "J1", color: "#4f6bed", polygon: sq(30, 95, 0, 14) },
    { name: "J2", color: "#3fbf5f", polygon: sq(30, 90, 12, 20) },
    { name: "C0", color: "#f2c230", polygon: [[55, 3], [60, 10], [95, 13], [110, 6], [90, 2]] },
    { name: "A3", color: "#e04a5a", polygon: sq(95, 180, 0, 22) },
    { name: "S1", color: "#b36ad9", polygon: sq(130, 180, 4, 30) }] },
  wind: { tws: 13, twa: 52, live: true, window_s: 30 }, flying: ["J1"],
  advice: { line: "J1 or J2: either is fine.", level: "ok", lit: ["J1", "J2"], set: "J1", overlap: true },
};
const CHART_CONTROLS = [["sail chart back button", "#scBack"]];

const HELP = `iPad check: the race console in WebKit on iPad profiles, on a Race Rewind replay.

  bash tools/ipad-check/run.sh [options]

  --timeline DIR     Race Rewind timeline (default ${DEFAULT_TIMELINE}); read only
  --replay-url URL   use a replay server that is already running instead of starting one
  --out DIR          where runs go (default ${DEFAULT_OUT}); each run gets its own folder
  --help

Exit 0 = pass, 1 = problems found (listed), 2 = the check itself broke.
`;

/** Measure one screen in the page. Runs in the browser: self-contained. */
function probe({ controls, tileSel, texts, tileTexts, innerControls, notices = [] }) {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const R = (el) => {
    const r = el.getBoundingClientRect();
    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
  };
  const desc = (el) => el.id ? `#${el.id}` : `${el.tagName.toLowerCase()}${el.className && typeof el.className === "string" ? `.${el.className.trim().split(/\s+/)[0]}` : ""}`;
  const control = (name, el) => {
    if (!el) return { name, found: false };
    const r = R(el);
    const cs = getComputedStyle(el);
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const onScreen = r.width > 0 && r.height > 0 && cx >= 0 && cy >= 0 && cx <= vw && cy <= vh;
    const visible = onScreen && cs.visibility !== "hidden" && cs.display !== "none" && Number(cs.opacity) > 0 && !el.closest("[hidden]");
    let covered = "";
    if (visible) {
      const hit = document.elementFromPoint(cx, cy);
      if (hit && hit !== el && !el.contains(hit)) covered = desc(hit);
    }
    return { name, found: true, visible, covered, width: r.width, height: r.height };
  };
  const out = { controls: [], texts: [], aged: [], notices: [] };
  for (const [name, sel] of notices) {
    const el = document.querySelector(sel);
    if (!el) { out.notices.push({ name, found: false }); continue; }
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const visible = r.width > 0 && r.height > 0 && r.top >= 0 && r.left >= 0 && r.bottom <= vh + 1 && r.right <= vw + 1 &&
      cs.visibility !== "hidden" && cs.display !== "none" && Number(cs.opacity) > 0 && !el.closest("[hidden]");
    // cut by its own box, or by a parent that hides overflow
    let clipped = el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1;
    for (let p = el.parentElement; p && !clipped; p = p.parentElement) {
      if (getComputedStyle(p).overflow === "visible") continue;
      const q = p.getBoundingClientRect();
      if (r.bottom > q.bottom + 1 || r.right > q.right + 1 || r.top < q.top - 1 || r.left < q.left - 1) clipped = true;
    }
    out.notices.push({ name, found: true, visible, clipped, text: el.textContent });
  }
  for (const [name, sel] of controls) out.controls.push(control(name, document.querySelector(sel)));
  if (tileSel) {
    for (const t of document.querySelectorAll(tileSel)) {
      const key = t.dataset.tile || "?";
      out.controls.push(control(`${key} tile`, t));
      const box = R(t);
      for (const sel of tileTexts) {
        for (const el of t.querySelectorAll(sel)) {
          if (!el.getClientRects().length) continue;   // display:none (e.g. the ROUTE tile's last line in portrait)
          out.texts.push({ name: `${key} tile ${sel}`, text: el.textContent, scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight, rect: R(el), box });
        }
      }
      for (const b of t.querySelectorAll(innerControls)) out.controls.push(control(`${key} tile button "${b.textContent.trim().slice(0, 30)}"`, b));
      // a value the LINK held (#391: a sensor the engine calls late is the timeline's truth, not a stall)
      if (t.querySelector('.t-age[data-why="link"]')) out.aged.push(key);
    }
    out.tiles = [...document.querySelectorAll(tileSel)].map((t) => t.dataset.tile);
  }
  for (const [name, sel] of texts) {
    const el = document.querySelector(sel);
    if (el && !el.closest("[hidden]")) out.texts.push({ name, text: el.textContent, scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight, rect: R(el) });
  }
  const focus = document.getElementById("commFocus");
  out.link = focus ? focus.dataset.link || "" : "";
  out.focus = focus ? focus.textContent : "";
  out.scrollWidth = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth);
  out.viewportWidth = vw;
  return out;
}

/*
 * A finger tap at the element's centre. Not locator.tap(): the console rebuilds the whole grid
 * on every poll (400 ms under the replay shim), so Playwright's "wait until stable" never
 * settles on a tile.
 */
async function tapCenter(page, sel) {
  const r = await page.evaluate((s) => {
    const el = document.querySelector(s);
    if (!el) return null;
    const b = el.getBoundingClientRect();
    return { x: b.left + b.width / 2, y: b.top + b.height / 2 };
  }, sel);
  if (!r) throw new Error(`${sel} not on the page`);
  await page.touchscreen.tap(r.x, r.y);
}

/** What the detail slide-over shows right now. Runs in the browser: self-contained. */
function readDetail() {
  const d = document.getElementById("detail");
  const r = d ? d.getBoundingClientRect() : null;
  const visible = !!d && !d.hidden && r.width > 0 && r.height > 0 && getComputedStyle(d).visibility !== "hidden";
  return { visible, name: document.getElementById("detName")?.textContent ?? "" };
}

/** Tap the theme button until its label starts with `want` ("NIGHT", "AUTO"); at most 3 taps. */
async function setTheme(page, want) {
  for (let i = 0; i < 3; i++) {
    const lbl = await page.evaluate(() => document.getElementById("themeLbl")?.textContent ?? "");
    if (lbl.toUpperCase().startsWith(want)) return;
    await tapCenter(page, "#themeBtn");
    await page.waitForTimeout(300);
  }
}

function judge(state, m) {
  const problems = [...overflowProblems(m)];
  if (state.id === "grid" || state.route) {
    const have = new Set(m.tiles);
    const missing = MUST_TILES.filter((k) => !have.has(k)).map((k) => ({ name: `${k} tile`, found: false }));
    problems.push(...tapProblems([...missing, ...m.controls]));
    problems.push(...staleProblems(m));
  } else problems.push(...tapProblems(m.controls));
  problems.push(...clipProblems(m.texts), ...noticeProblems(m.notices));
  return problems;
}

async function main() {
  const { values: o } = parseArgs({
    options: {
      timeline: { type: "string", default: DEFAULT_TIMELINE },
      "replay-url": { type: "string" },
      out: { type: "string", default: DEFAULT_OUT },
      help: { type: "boolean", default: false },
    },
  });
  if (o.help) return void process.stdout.write(HELP);

  const startedAt = new Date().toISOString();
  const dir = join(resolve(o.out), startedAt.replace(/[:.]/g, "-").slice(0, 19));
  mkdirSync(join(dir, "shots"), { recursive: true });

  let replay;
  if (o["replay-url"]) replay = { url: o["replay-url"].replace(/\/$/, ""), stop: () => {} };
  else {
    replay = await startReplay(o.timeline);
    console.log(`replay server ${replay.url} (${o.timeline})`);
  }
  const rows = [];
  const meta = { started_at: startedAt, webkit: "?", timeline: o["replay-url"] ?? o.timeline };
  let browser;
  try {
    // inside the try: a failed launch must still stop the replay server
    browser = await webkit.launch({ headless: true });
    meta.webkit = browser.version();
    const times = checkTimes((await (await fetch(`${replay.url}/replay/index`)).json()).t);
    const moments = pickMoments(times);
    console.log(`WebKit ${meta.webkit}; ${Object.keys(DEVICES).length} devices x ${moments.length} moments x ${STATES.length} screens`);
    for (const [devId, dev] of Object.entries(DEVICES)) {
      const ctx = await browser.newContext({ ...dev });
      const page = await ctx.newPage();
      let errors = [];
      let requests = [];
      page.on("pageerror", (e) => errors.push({ kind: "pageerror", text: e.message }));
      page.on("console", (m) => {
        if (m.type() === "error") errors.push({ kind: "console", text: m.text(), url: m.location()?.url });
      });
      page.on("response", (r) => {
        if (r.status() >= 400) requests.push({ url: r.url(), status: r.status() });
      });
      page.on("requestfailed", (r) => {
        if (!r.blockedWrite) requests.push({ url: r.url(), failure: r.failure()?.errorText || "failed" });
      });
      // Read only: the replay server appends notes on a POST; nothing here may write.
      await page.route("**/*", (route) => {
        const req = route.request();
        if (req.method() === "GET" || req.method() === "HEAD") return route.continue();
        req.blockedWrite = true;
        return route.abort();
      });
      try {
        await page.goto(`${replay.url}/dashboard/`, { waitUntil: "load", timeout: 30000 });
        await page.waitForTimeout(1000);
        for (const mo of moments) {
          await pushFrame(page, mo.index);
          await page.waitForTimeout(2500);
          for (const state of STATES) {
            if (state.chart) {
              await pushFrame(page, mo.index, { "/sail/chart": SAIL_CHART });
              // the console reads /sail/chart on its own 5 s poll: wait for the CHART button
              // (longer than the poll), never a fixed time; a miss is reported by the tap below
              await page.waitForSelector("#sbChart:not([hidden])", { state: "visible", timeout: 12000 }).catch(() => {});
            }
            let routeProblem = null;
            if (state.route) {
              const frame = await (await fetch(`${replay.url}/replay/frame?i=${mo.index}`)).json();
              const extra = routeExtras(frame);
              if (!extra) routeProblem = { check: "chart", what: "no position or next mark in this frame: no route to draw" };
              else {
                await pushFrame(page, mo.index, extra);
                // the console reads /reroute on its own ~10 s timer, then the route's line once
                const shown = await page.waitForSelector("#rchMap .rc-route", { timeout: 20000 }).then(() => true, () => false);
                if (!shown) routeProblem = { check: "chart", what: "the GPU route never appeared on the chart (20 s)" };
              }
              if (state.night) await setTheme(page, "NIGHT");
              await page.waitForTimeout(1200);
            }
            const label = `${devId} ${mo.id} ${state.id}`;
            const file = `shots/${devId}__${mo.id}__${state.id}.png`;
            const row = { label, device: devId, moment: mo.id, state: state.id, frame: mo.index, frame_t: mo.t, file, problems: [] };
            try {
              let opened = null;
              if (state.tile) {
                const sel = `#grid .tile[data-tile="${state.tile}"]`;
                const want = await page.evaluate((s) => document.querySelector(`${s} .t-name`)?.textContent ?? "", sel);
                await tapCenter(page, sel);
                await page.waitForTimeout(1200);
                opened = detailProblems(await page.evaluate(readDetail), { tile: state.tile, name: want });
              }
              if (state.chart) {
                await tapCenter(page, "#sbChart");
                await page.waitForTimeout(1200);
                const shown = await page.evaluate(() => {
                  const p = document.getElementById("scPanel");
                  return !!p && !p.hidden && p.getBoundingClientRect().width > 0 && !!p.querySelector("svg");
                });
                if (!shown) opened = [{ check: "tap", what: "the CHART button did not open the sail chart" }];
              }
              if (opened?.length) {
                // the tap did not open this tile's detail: measuring would judge the wrong screen
                row.problems.push(...opened);
                writeFileSync(join(dir, file), await page.screenshot({ type: "png" }));
                await page.evaluate(() => document.getElementById("detBack")?.click()).catch(() => {});
                await page.waitForTimeout(500);
              } else {
                const chips = state.chart ? await page.evaluate(() => document.querySelectorAll("#scChips .sb-chip").length) : 0;
                const m = await page.evaluate(probe, state.chart
                  ? { controls: [...CHART_CONTROLS, ...Array.from({ length: chips }, (_, i) => [`sail chart button ${i + 1}`, `#scChips .sb-chip:nth-child(${i + 1})`])], tileSel: null, texts: [["sail chart advice", "#scAdvice"], ["sail chart footer", "#scFoot"]], tileTexts: [], innerControls: "" }
                  : state.tile
                  ? { controls: DETAIL_CONTROLS, tileSel: null, texts: [["detail title", "#detName"], ["detail status", "#detStatus"]], tileTexts: [], innerControls: "" }
                  : { controls: GRID_CONTROLS, tileSel: "#grid .tile", texts: GRID_TEXTS, tileTexts: TILE_TEXTS, innerControls: ".rt-btn", notices: GRID_NOTICES });
                row.problems = judge(state, m);
                writeFileSync(join(dir, file), await page.screenshot({ type: "png" }));
                if (state.tile) {
                  await tapCenter(page, "#detBack");
                  await page.waitForTimeout(500);
                }
                if (state.chart) {
                  await tapCenter(page, "#scBack");
                  await page.waitForTimeout(500);
                }
              }
            } catch (e) {
              row.problems.push({ check: "broke", what: `could not walk this screen: ${e.message.split("\n")[0].slice(0, 200)}` });
              // get back to the grid for the next screen
              await page.evaluate(() => document.getElementById("detBack")?.click()).catch(() => {});
              await page.evaluate(() => document.getElementById("scBack")?.click()).catch(() => {});
            }
            if (state.chart) {
              // back to no chart aboard, so the next moment's screens are judged as the timeline is
              await page.evaluate(() => document.getElementById("scBack")?.click()).catch(() => {});
              await pushFrame(page, mo.index, { "/sail/chart": { available: false, note: "No sail chart aboard." } });
              await page.waitForTimeout(800);
            }
            if (state.route) {
              if (state.night) await setTheme(page, "AUTO");
              if (state.id === STATES[STATES.length - 1].id) {
                await pushFrame(page, mo.index, NO_ROUTE);
                await page.waitForSelector("#rchMap .rc-route", { state: "detached", timeout: 20000 }).catch(() => {});
              }
            }
            if (routeProblem) row.problems.push(routeProblem);
            row.problems.push(...errorProblems(errors), ...requestProblems(requests));
            errors = [];
            requests = [];
            rows.push(row);
            console.log(`  ${row.problems.length ? "FAIL" : "ok  "} ${label}${row.problems.length ? ` (${row.problems.length})` : ""}`);
          }
        }
      } finally {
        await ctx.close();
      }
    }
  } finally {
    if (browser) await browser.close();
    replay.stop();
  }

  if (!rows.length) throw new Error("0 screenshots taken: nothing was checked");
  writeFileSync(join(dir, "results.json"), JSON.stringify({ meta, rows }, null, 2));
  const md = reportMd({ rows, meta });
  writeFileSync(join(dir, "index.md"), md);
  writeFileSync(join(dir, "index.html"), reportHtml({ rows, meta }));
  const bad = rows.some((r) => r.problems.length);
  console.log(`\n${md.split("## Shots")[0].trim()}\n\n${rows.length} screenshots in ${dir} (open index.html)`);
  process.exitCode = bad ? 1 : 0;
}

main().catch((e) => {
  console.error(`ipad-check broke: ${process.env.DEBUG ? e.stack : e.message}`);
  process.exitCode = 2;
});

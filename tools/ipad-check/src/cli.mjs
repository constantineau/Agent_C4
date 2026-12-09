// iPad check: the real race console in Safari's engine (Playwright WebKit) on iPad device
// profiles, fed by a Race Rewind timeline. Walks screens x race moments x devices, measures
// each, saves a screenshot, and fails with a plain list of what is wrong.
import { mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { devices, webkit } from "playwright";
import { pushFrame, startReplay } from "../../replay/rig.mjs";
import { checkTimes, clipProblems, detailProblems, errorProblems, overflowProblems, pickMoments, requestProblems, staleProblems, tapProblems } from "./checks.mjs";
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
};

// The tiles a race console must always show (the rest are probed when present).
const MUST_TILES = ["wind", "playbook", "sail", "eta", "data"];
// (SRC is hidden on the boat by design: it only shows with ?demo.)
const GRID_CONTROLS = [
  ["LOG button", "#recBtn"],
  ["theme button", "#themeBtn"],
  ["alert button", "#alertBtn"],
  ["Brief me button", "#briefBtn"],
];
const DETAIL_CONTROLS = [
  ["detail back button", "#detBack"],
  ["detail ask box", "#detAsk"],
  ["detail send button", "#detSend"],
];

// the text on a tile face that must fit: name, value, status word, sub line, and the ROUTE
// tile's status lines
const TILE_TEXTS = [".t-name", ".t-val", ".t-word", ".t-sub", ".rt-say", ".rt-land", ".rt-last"];

// grid, then the detail slide-over of three tiles that carry the most text
export const STATES = [{ id: "grid" }, { id: "detail-wind", tile: "wind" }, { id: "detail-data", tile: "data" }, { id: "detail-eta", tile: "eta" }];

const HELP = `iPad check: the race console in WebKit on iPad profiles, on a Race Rewind replay.

  bash tools/ipad-check/run.sh [options]

  --timeline DIR     Race Rewind timeline (default ${DEFAULT_TIMELINE}); read only
  --replay-url URL   use a replay server that is already running instead of starting one
  --out DIR          where runs go (default ${DEFAULT_OUT}); each run gets its own folder
  --help

Exit 0 = pass, 1 = problems found (listed), 2 = the check itself broke.
`;

/** Measure one screen in the page. Runs in the browser: self-contained. */
function probe({ controls, tileSel, texts, tileTexts, innerControls }) {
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
  const out = { controls: [], texts: [], aged: [] };
  for (const [name, sel] of controls) out.controls.push(control(name, document.querySelector(sel)));
  if (tileSel) {
    for (const t of document.querySelectorAll(tileSel)) {
      const key = t.dataset.tile || "?";
      out.controls.push(control(`${key} tile`, t));
      const box = R(t);
      for (const sel of tileTexts) {
        for (const el of t.querySelectorAll(sel)) {
          out.texts.push({ name: `${key} tile ${sel}`, text: el.textContent, scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight, rect: R(el), box });
        }
      }
      for (const b of t.querySelectorAll(innerControls)) out.controls.push(control(`${key} tile button "${b.textContent.trim().slice(0, 30)}"`, b));
      if (t.querySelector(".t-age")) out.aged.push(key);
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

function judge(state, m) {
  const problems = [...overflowProblems(m)];
  if (state.id === "grid") {
    const have = new Set(m.tiles);
    const missing = MUST_TILES.filter((k) => !have.has(k)).map((k) => ({ name: `${k} tile`, found: false }));
    problems.push(...tapProblems([...missing, ...m.controls]));
    problems.push(...staleProblems(m));
  } else problems.push(...tapProblems(m.controls));
  problems.push(...clipProblems(m.texts));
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
              if (opened?.length) {
                // the tap did not open this tile's detail: measuring would judge the wrong screen
                row.problems.push(...opened);
                writeFileSync(join(dir, file), await page.screenshot({ type: "png" }));
                await page.evaluate(() => document.getElementById("detBack")?.click()).catch(() => {});
                await page.waitForTimeout(500);
              } else {
                const m = await page.evaluate(probe, state.tile
                  ? { controls: DETAIL_CONTROLS, tileSel: null, texts: [["detail title", "#detName"], ["detail status", "#detStatus"]], tileTexts: [], innerControls: "" }
                  : { controls: GRID_CONTROLS, tileSel: "#grid .tile", texts: [["commentary line", "#commFocus"]], tileTexts: TILE_TEXTS, innerControls: ".rt-btn" });
                row.problems = judge(state, m);
                writeFileSync(join(dir, file), await page.screenshot({ type: "png" }));
                if (state.tile) {
                  await tapCenter(page, "#detBack");
                  await page.waitForTimeout(500);
                }
              }
            } catch (e) {
              row.problems.push({ check: "broke", what: `could not walk this screen: ${e.message.split("\n")[0].slice(0, 200)}` });
              // get back to the grid for the next screen
              await page.evaluate(() => document.getElementById("detBack")?.click()).catch(() => {});
            }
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

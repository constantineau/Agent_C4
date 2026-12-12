// Race Rewind from Node: start tools/replay/server.py on a free port and push a frame into the
// console. Shared by the browser tools (tools/grill-ui-gemini, tools/ipad-check). No npm deps:
// `pushFrame` takes a Playwright page but never imports Playwright.
import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SERVER = join(dirname(fileURLToPath(import.meta.url)), "server.py");
export const REPO_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "../..");

/** A TCP port nothing is listening on right now. */
export function freePort() {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

/** Start the replay server on a free port; resolves once /replay/index answers. */
export async function startReplay(timeline, { port } = {}) {
  const p = port ?? (await freePort());
  const child = spawn("python3", [SERVER, "--timeline", timeline, "--port", String(p)], { stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  child.stdout.on("data", (d) => (log += d));
  child.stderr.on("data", (d) => (log += d));
  const url = `http://127.0.0.1:${p}`;
  // Loading ~100 MB of frames takes a few seconds.
  for (let i = 0; i < 120; i++) {
    if (child.exitCode !== null) throw new Error(`replay server exited: ${log.trim().split("\n").slice(-3).join(" | ")}`);
    try {
      const r = await fetch(`${url}/replay/index`);
      if (r.ok) return { url, stop: () => child.kill("SIGTERM"), log: () => log };
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  child.kill("SIGTERM");
  throw new Error("replay server did not come up in 60 s");
}

/** Nearest frame index for an ISO time. */
export function nearestFrame(times, iso) {
  const want = Date.parse(iso);
  let best = 0;
  let bestD = Infinity;
  times.forEach((t, i) => {
    const d = Math.abs(Date.parse(t) - want);
    if (d < bestD) {
      bestD = d;
      best = i;
    }
  });
  return { index: best, t: times[best], off_s: Math.round(bestD / 1000) };
}

/**
 * Show frame `index` in a console page opened at `<replay>/dashboard/`. The console runs
 * top-level there (no review page around it), so the frame is posted to the window itself;
 * the shim only checks the message type.
 */
export async function pushFrame(page, index, extra = null) {
  // `extra`: endpoint answers to add to this frame ({"/sail/chart": {...}}), for a screen the
  // timeline never captured
  await page.evaluate(async ({ i, extra }) => {
    const frame = await (await fetch(`/replay/frame?i=${i}`)).json();
    if (extra) frame.data = Object.assign({}, frame.data, extra);
    window.postMessage({ type: "replay:frame", frame }, "*");
  }, { i: index, extra });
}

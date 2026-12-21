# iPad check

The race console runs in Safari on an iPad. This runs the real console (`pi/console/dashboard`,
served by the Race Rewind replay server `tools/replay/server.py`) in Safari's engine, Playwright
WebKit, on iPad profiles, and fails with a plain list of what is wrong.

```bash
bash tools/ipad-check/run.sh                      # default timeline, output under /mnt/data/c4-wt/ipad-check-out
bash tools/ipad-check/run.sh --out DIR --timeline DIR
bash tools/ipad-check/run.sh --replay-url http://127.0.0.1:PORT   # a replay server already running (no timeline needed)
```

It runs inside the official Playwright docker image (`mcr.microsoft.com/playwright:v<version>-noble`,
version from `package.json`), so the host needs no WebKit libraries. The first run installs
`node_modules/` (gitignored), and reinstalls it whenever its playwright is not the pinned version. The repo and the timeline are mounted read only; the page may not
send anything but GET. Each run takes about 4 minutes.

**What it walks:** 5 iPad profiles (Pro 11 and Air 10.9", portrait and landscape; Pro 13" landscape at 1366; touch) ×
3 race moments (3 %, 50 % and 97 % through the timeline) × 7 screens (the tile grid, the
detail slide-over of WIND, DATA and ETA, and the sail chart opened from the sails bar's CHART
button, then the race chart beside the tiles with a route, in day and in night) = 105 screenshots.
The timeline has no sail chart, so the check adds a made-up locked one (`SAIL_CHART` in
`src/cli.mjs`) to the frame for that screen only. It has no Re-route now result and no measured
current either, so the two chart screens add a made-up GPU route and current (`routeExtras` in
`src/checks.mjs`) and take them off again after.

**What fails a shot:**

- a page JS error or a console error
- a tile tap that does not open that tile's detail (then the shot is not measured)
- a failed request, other than the replay's known gaps (`/copilot/*`: never archived)
- the page wider than the screen
- a key control missing, off screen, covered, or under 44 px (LOG, theme, alert, Brief me,
  every tile, Re-route now; in the detail: back, ask box, send)
- tile text cut off or spilling out of its tile (name, value, status, sub line, route lines)
- a "Reconnecting" / "No live data" line, or a tile age the LINK held (`.t-age[data-why="link"]`),
  while frames flow (a sensor the engine calls late is the timeline's truth and is not failed)
- the chart's Leg / Course buttons or the chart itself missing, covered or under 44 px
- the chart's "No land on this chart." notice missing, hidden, off screen or cut off (every grid
  screen: portrait and landscape, day and night)

**Output:** `<out>/<time>/index.html` (shots with their problems), `index.md`, `results.json`,
`shots/*.png`. Exit 0 = pass, 1 = problems, 2 = the check broke (including an empty or broken
timeline, or a run that took no screenshots).

Exit 1 is expected while the console has open problems: read the list, not the exit code alone.

The replay helpers (free port, start the server, push a frame) are shared with
`tools/grill-ui-gemini` in `tools/replay/rig.mjs`.

Unit tests for the pure rules (`src/checks.mjs`, `src/report.mjs`), no browser needed:

```bash
docker run --rm -v $PWD:/repo -w /repo node:22-alpine sh -c 'node --test tools/ipad-check/test/*.test.mjs'
```

These unit tests run in CI (plain node, no npm deps). The browser run itself is dev tooling and
not run in CI.

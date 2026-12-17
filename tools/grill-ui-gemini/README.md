# Gemini UI griller

Google Gemini reviews the C4 Lab and the on-deck race console like a hostile senior UI/UX
reviewer, for a racing sailor on an iPad: glare, wet fingers, glance-reading, stale data, wrong
units. Built like Tramp's `tools/playtest-gemini/` (same SDK, model tiers, cost cap, dry run).

Two parts, one run, one cost cap:

1. **Static review**: screenshots of each screen, judged once per persona it matters to.
2. **Task walkthroughs** (after UXAgent, arXiv 2504.09407): a persona drives a real, read-only
   browser through a task, one action per step.

The boat and race in the prompts come from the Lab at run time (`GET /api/boats/active`,
`/api/boats/<id>`, `/api/races`: the next race by start date), so it fits any boat and regatta.
The console's race is the Lab race starting on the replay timeline's day.

## Personas and checklists

`src/personas.mjs`. Each persona is a short brief: goals, context, what they'd misread.

| Persona | Reviews | Brief |
|---|---|---|
| `navigator` | Lab screens | ashore the night before: trust in the route, model ages, what changed |
| `helm` | console | glances for 1 second: glare, heel, gloves |
| `trimmer` | console | reads numbers: targets, polar %, units |
| `newcrew` | Lab and console | first time: jargon, where things are, empty states |

Every finding cites one checklist id in `heuristic`: Nielsen's 10 (`N1`-`N10`), WCAG 2.2
(`WCAG-1.4.3` text contrast 4.5:1, `WCAG-1.4.11` 3:1 for UI, `WCAG-1.4.1` colour not alone,
`WCAG-2.5.8` target size), `HIG-44` (44 pt targets), and the C4 rules: `C4-RED` (red only means
act), `C4-14PX` (no text under 14 px), `C4-WIND` ("wind shifted right/left", never
veered/backed), `C4-PLAIN` (very short plain copy). Findings from several personas that are the
same problem on the same screen are merged before `findings.json` is written (worst severity
kept; `personas` lists all who found it).

## Task walkthroughs

Tasks live in `tasks.json` (add more there): id, app, persona, start (a Lab hash, or a replay
time for the console), the goal, how the persona knows they are done, and an optional machine
check (`hash`, `text`) the page must pass when they say done.

Each step the walker gets the screenshot plus a compact list of the visible controls (id, role,
label, value, options) and picks one action: click, type, select, scroll, wait, done, give up.
Steps are capped (`--step-cap`, default 15; a task can set a lower `step_cap`).

Results per task: `success`, `failed` (step cap, failed check, errors), `gave-up`,
`reached-write`, or `stopped` (cost cap). Plus the path (a screenshot per step in
`tasks/<task>/`), where the persona hesitated or an action went wrong, and findings in the same
shape as the static review (with `persona`, `heuristic`, `task`). A task that fails is itself a
finding. `report.md` gets a task table.

**Read-only, always.** Every non-GET request from the page is blocked in the browser. The first
write a step causes (push, save, Find route) ends the task as "reached the write step"; nothing
is sent. Writes the page sends by itself before the first step, and `post_reads` (the console
POSTs its tiles to the copilot to ask for commentary), are blocked too but don't end a task.
With `--route-fixture FILE`, Find route's POST and its status poll are answered in the browser
from that canned route JSON, so the navigator can read a route; without it, Find route ends the
task.

It takes screenshots of every Lab tab and of the console at three iPad sizes (1024x1366,
1366x1024, 820x1180) in several states, then sends each screen's screenshots plus the
front-end source behind it to Gemini in one call. Gemini answers with structured JSON findings:
title, screen, size, state, severity (blocker/major/minor), evidence on the screenshot,
suggested fix, `security`, and file/line when it can tell.

What it captures:

- **Lab** (`lab-*`): the standing dev stack on :8103, signed in with a token from
  `POST /api/auth`. States: `loaded`; `empty` (the browser answers `/api/races` with an empty
  library, nothing is written); `filtered` (Races: the second race; Polar: split by race and one
  race picked). Every non-GET request from the page is blocked, so a capture can't write to the
  Lab. Plus the signed-out gate (`lab-signin`).
- **Console** (`console`): the shipped iPad console replaying the Jul 18 Race Rewind timeline
  (`tools/replay/server.py`, started on a free port and stopped at the end). Moments: early race,
  22:08:31Z heading WATCH, 22:59:01Z GPS kick, 23:56:10Z compass out, 00:25Z "-90° off GPS
  course", and the same moment with the DATA tile's detail open.

States and source slices live in `src/screens.mjs`. Sources are cut by section-header text,
not line numbers; `npm test` fails if a header is renamed.

## Run it

```sh
tools/grill-ui-gemini/run.sh --dry-run                          # canned fake reviewer + walker, no key, no cost
tools/grill-ui-gemini/run.sh --model cheap --only lab-polar,console --tasks none --max-usd 0.5
tools/grill-ui-gemini/run.sh --only lab-gameplan,console --tasks nav-route,trimmer-data-warning \
    --model mid --task-model cheap --max-usd 1                  # small mixed run
tools/grill-ui-gemini/run.sh --tasks-only --tasks nav- --task-model cheap   # Lab walkthroughs only
tools/grill-ui-gemini/run.sh                                     # everything, strong model, $10 cap
tools/grill-ui-gemini/run.sh --shots /mnt/data/c4/ui-grill/<run> # re-grill old screenshots
tools/grill-ui-gemini/run.sh --help
```

Each run goes to `/mnt/data/c4/ui-grill/<time>/`: `shots/<screen>__<state>__<size>.png`,
`manifest.json` (every shot: URL, replay frame and its time, blocked writes, page errors),
`findings.json` (numbered G1, G2… by severity, merged across personas), `tasks.json` (each
walkthrough's status, steps and path), `tasks/<task>/step-NN.png`, `report.md` (public findings
only, security ones by id, plus the task table), `summary.json` (boat/race used, cost per model,
counts, failures), `log.jsonl` (raw replies).

The findings are unverified model output. The `/grill-ui` skill verifies each one before
anything is filed. Security findings never go to GitHub (the repo is public).

## Model and cost

The key is `C4_GEMINI_API_KEY`, exported or in the repo's `.env` (the main checkout's, from a
worktree). It is never printed or written to a run. The Lab password comes from
`C4_LAB_PASSWORD`, `LAB_PASSWORD` in a `.env`, the running `sr33-dev-lab-1`, or the compose
default, in that order.

| `--model` | Model | $ per 1M in / out |
|---|---|---|
| `cheap` | gemini-3.5-flash-lite | 0.30 / 2.50 |
| `mid` | gemini-3.8-flash | 0.75 / 3.75 |
| `strong` (default) | gemini-4-argon | 4.00 / 20.00 |

Prices in `src/models.mjs`, read 2026-12-13 (argon doubled on 2026-12-01 and routes to
gemini-4-carbon after 2026-12-15, same price). A screen costs about 20-45k input tokens (source
plus 3-18 screenshots at `--resolution high`), once per persona; a walkthrough step about 5k.
`--task-model` lets the walkthroughs use a cheaper tier.

The run prints the expected and worst-case cost before it starts, then tokens and cost per
model at the end. `--max-usd` caps review and walkthroughs together (default $10 with
walkthroughs, $1 without): each call is counted by the API first and its output capped to what
is left.

## Tests

`npm test` in this directory (findings and step parsing, the security split, persona routing,
dedup, cost cap across models, the read-only block, step cap, .env reading, source markers; the
walker tests drive headless Chromium against a tiny local page). Not in `make ci`: it needs this directory's own `npm ci`.

## Vertex AI

If the Developer API answers "User location is not supported" (it refuses some server
locations), set `C4_VERTEX_PROJECT` (a Google Cloud project with the Vertex AI API on) and,
optionally, `C4_VERTEX_LOCATION` (default `global`) in `.env`. The tool then calls the same
Gemini models through Vertex AI, with gcloud's current token (`gcloud auth print-access-token`) on every call; the run
stops at the start with the reason if gcloud can't give one. The project id stays in `.env`, not the repo.

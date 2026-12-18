# Agent_C4 — SR33 AI Navigator

Race strategy, onboard navigation, and post-race learning for the SR33 "C4".
The vocabulary below is the project's shared language — CLAUDE.md holds the
operational detail; this file only settles what words mean.

## Language

### Rules & architecture framing

**Bright line**:
The RRS-41 compliance boundary: all frontier/cloud computation happens pre-start and
is frozen at the gun; in-race work runs onboard on own sensors + public data. Never
crossed, never argued with.

**Homework**:
Everything the boat needs in-race, compiled ashore and loaded frozen: playbook,
obstacles, fleet roster, forecast fingerprint, venue stats, course, checklists.
_Avoid_: pre-race data, bundle contents

**Race-gated**:
Cloud advice tools withheld while racing, fail-closed — missing race-mode state means
RACING, and the tools refuse.

**Tier 1 / Tier 2 / Tier 3**:
Onboard deterministic engine (the Pi, shown to the crew as the "sensor computer"; no LLM,
legal in-race) / onboard LLM copilot (the Orin, shown as the "GPU"; the copilot itself is
the "Boat Agent"; narrates and condition-matches, never originates strategy) / cloud (Lab +
agent, between races only).

### Strategy objects

**Playbook**:
The signed, frozen bundle of pre-authored strategy — variants, plays, venue stats,
forecast fingerprint — loaded aboard via `/playbook/load` before the gun. On screen: "plan" (iPad), "race plan" (Lab).

**Play**:
One pre-authored conditional recommendation: predicates over live signals, arm-slow /
clear-fast hysteresis, per-leg applicability, a narrative. Plays arm; they never
originate aboard. On screen a play is a "what-if": armed → "ready", arming → "getting close",
firing → "kicks in" / "switch now".

**Variant**:
A pre-computed route alternative in the playbook (e.g. a side variant). The selector
switches between variants; anything outside them is off-script.

**Scenario fan**:
Routes computed across perturbed forecasts (rotation, pressure, timing, sea state)
to locate the decision boundaries the plays encode.

**Forecast fingerprint**:
The frozen forecast the plan was routed on — the "promise" that live signals compare
reality against.
_Avoid_: baseline forecast

**Venue stats**:
Seasonal/historical statistics for the racing venue, frozen from the retro archive
into the homework.

**Course revision**:
Which version of the course is aboard: a number that only goes up, a time, and where it
came from — the Lab's Deploy (`lab`) or a change made aboard (`boat`). A boat revision is
the Lab's course plus the crew's edits (skip to a mark, finish at a mark, change a side).
Every re-route names the revision it sailed. `course_revision` in the RaceDefinition.
On screen: "Course v4" (never "Course rev 4").
_Avoid_: course update

**Chart waypoint**:
A point the team puts on the Lab chart for a race (a shoal to check, a turn to look at),
with a name. Kept per race (`waypoints` in the RaceDefinition), never a course mark: the
router, the course hash and the boat don't read it. Its own write changes it, no other save.
_Avoid_: user mark, custom mark

### Live signals (the executor stack)

**Deviation**:
Live position vs the frozen recommended track: XTE and side, along-track progress,
time behind plan.

**Drift**:
The live forecast re-sampled at the fingerprint, vs the fingerprint — a
forecast-vs-forecast signal (same source, no cross-model bias).

**Plangap**:
Own observed wind vs the fingerprint's promise for here/now — the obs-vs-forecast
signal drift can't produce.

**Selector**:
The single unified verdict over shift + deviation + drift across the frozen variants:
HOLD / SWITCH → variant / OFF-SCRIPT, with confidence. On screen: HOLD / SWITCH / OFF PLAN,
confidence as "fairly sure" / "unsure" (nothing when sure).

**Off-script**:
Conditions outside every frozen variant. Triggers the onboard re-route fallback
(own polars + live public forecast + frozen obstacles), always flagged off plan.
On screen: "OFF PLAN" / "off plan". `off_script` / `off-book` / `off_playbook` stay as code and
API values only.
_Avoid_ on screen: off-book, OFF-BOOK, off-script, off the playbook

**Watchlist**:
The quiet-but-close plays: per-predicate distance-to-trigger surfaced as "what flips
the plan," each with live number vs threshold.

**Corroborator**:
An up-course buoy/station/METAR observation that raises a play's confidence but never
gates it.

**Matcher**:
The Tier-1 engine module that evaluates play predicates against live signals. (The
Orin's fine-tuned model condition-matches narratively on top; the engine's matcher is
the authority.)

### Data & learning

**Collect everything**:
The data doctrine: every sensor reading, per source, raw SI, all sources kept visible;
readers cross-check rather than pre-filtering.

**Session**:
An owner-declared race-log window (the ⏺ LOG switch). Only session windows are kept
long-term and backfilled to the cloud; everything else prunes on the boat.
_Avoid_: recording, trip

**Sail configuration**:
The crew-logged SET of flying sails plus reef state (e.g. C0+J2, kite+staysail).
The unit that config-polars and sail-log debriefs attribute performance to.

**Config polar**:
An observed performance curve grown per sail configuration from debrief data — for
combinations the crossover chart doesn't rate.

**Crossover**:
The sail-selection boundary chart: which sail wins at a given TWS/TWA.

**Sail chart**:
The boat's ONE sail-selection chart (#501): one drawn shape per sail over TWA x TWS. Every boat
with sail polars has one (built from its polar as v1 if it never had one). The router follows the
race's **locked** copy, else the boat's **current** (unlocked) chart. The CALL at a wind: in an
overlap the fastest allowed sail, each on its own polar curve (chart order on a tie); in a cell no
shape covers, the polar's fastest sail. The sail FLOWN: the sail up is held while the chart
allows it (anything is allowed in an uncovered cell) and it is within the boat's hold tolerance
of the call (#483 hysteresis: no change for a smaller gain, no flapping across an edge); past
that, or outside the allowed set, it changes to the call and pays the peel cost. The old crossover
table (+ jib change-downs, Code 0 band) no longer picks a sail where a chart applies.

**Oracle re-route**:
The hindsight-optimal route computed for the conditions that actually occurred; the
debrief scores the sailed track against it (regret, XTE, % of Polar).

**Learning loop**:
Debrief → score vs the oracle → proposed polar/helm/wave-coefficient refinements —
every proposal human-approved before it touches the boat model.

### Crew-facing words (UI copy, Cole 2026-12-13)

The code keeps its names (Pi, Orin, copilot, playbook, play, plume); what the crew READS is:

| Code / internal | On screen |
|---|---|
| Pi, Pi engine | sensor computer (its route: "simple route") |
| Orin, Orin copilot, Orin optimizer | GPU (its route: "full route") |
| copilot, coach, AI, llm-live | Boat Agent |
| playbook | plan (iPad), race plan (Lab) |
| play / armed / arming / firing | what-if / ready / getting close / kicks in |
| OFF-SCRIPT, off-book | OFF PLAN, off plan |
| Helm %, helm factor | % of Polar (a night figure: "Night: % of Polar") |
| plume | All forecasts / forecast chart |
| frozen | locked |
| course revision N | Course vN |
| GARMIN 943, steer-to | plotter, GPS route |
| house bank | battery |

`pi/console/test_console_jargon.js` fails the build if a banned word reaches the iPad console.

### Crew & ops

**Watch system**:
The crew-rotation block schedule: who's on, countdown, hold/swap/all-hands edits;
authored ashore, edited live on the CREW tile.

**Race checklist**:
The SI/NOR requirement subset delivered aboard in the homework, evaluated
deterministically at its trigger (sunset, mark proximity, finish approach) and
latched until the crew acks.

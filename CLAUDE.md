# Agent_C4 — SR33 AI Navigator

LLM-powered navigator/coach/strategy-lab for the SR33 racing yacht "C4" (sail CAN100).
Boat NMEA 2000 → Raspberry Pi (Signal K) → telemetry to this VPS (TimescaleDB + Claude
agent) → crew web apps; a cloud **C4 Performance Lab** does pre-race strategy + post-race
learning; an onboard deterministic engine + a Jetson-Orin LLM copilot work the race itself.

This file is the **operational reference** — how the system works today and how to run it.
- `CONTEXT.md` — the domain glossary (what words mean); read it before design work.
- `DESIGN.md` — product design: architecture + built-vs-planned.
- `docs/HISTORY.md` — the chronological development record (what shipped when, and the
  decisions that shaped it). Session narratives that used to live here are outlined there.
- `docs/` — per-arc design docs (playbook v2, strategy synthesis, RRS-41 memo, model-skill,
  retro study, optimizer UI study…). Some are explicitly marked superseded — kept as history.
- Per-component READMEs: `vps/lab/README.md` (the Lab, detailed), `pi/*/README.md` (onboard).
- `docs/REMOTE_OPS.md` — working on the boat remotely (access paths, hardening, session rules).
- Project brief: Google Doc `1lUqXt3JZ8Cao467CfGT9CP3O75wtuO6z3CvoMr56v5Y`.

## Architecture — three tiers (driven by RRS 41)

The 2026 Bayview Mackinac NOR §2.1(d) makes customized advice arriving from off the boat
while racing prohibited outside help; the boat's own computer crunching its own sensors is
Expedition-class and legal (full memo: `docs/RRS41_COMPLIANCE.md`). So the deterministic
computation is separated from the LLM across three tiers:

- **Tier 1 — onboard deterministic engine (Pi 4):** Signal K decodes N2K; a full-res local
  archive + an uplink push 15-s aggregates to the cloud; the deterministic modules
  (navigator/routing/tactics/sails/fatigue/AIS/fleet/deviation/drift/selector/reoptimize/
  strategy/matcher — plain physics, no LLM) run here, legal in-race. The iPad talks to the
  Pi over boat-local Wi-Fi in race mode; the Pi and the Orin also share a DIRECT ethernet
  link (10.10.10.1 ↔ 10.10.10.2, plugged 2026-07-08) so the engine↔copilot leg has no Wi-Fi
  dependency at all.
- **Tier 2 — onboard LLM copilot (Jetson Orin Nano 8GB):** Qwen2.5-7B via Ollama narrates
  the engine's facts and **condition-matches** the live picture against the pre-authored
  playbook. **It never originates strategy** (product decision 2026-07-06,
  `docs/PLAYBOOK_V2.md` §7) — the engine does the math; off-book verdicts are the
  deterministic engine's call; ungrounded LLM output is dropped.
- **Tier 3 — cloud (this VPS):** nginx → ingestion → TimescaleDB → agent (Opus tool-use,
  alerting, summarizer) → crew web app. Between races it is the **C4 Performance Lab**
  (strategy studio → signed playbook; debrief → human-approved learning). In a race the
  cloud is **race-gated, fail-closed** and the boat doesn't use it.

```
  BOAT (in-race, legal)                         CLOUD (between races / practice)
  NMEA2000 → Pi4: SignalK + archive + uplink ──telemetry push──► ingestion → TimescaleDB
              │  + ONBOARD ENGINE (T1, no LLM)                         │  → agent (Opus, RACE-GATED)
              │  + Orin LLM copilot (T2)        ◄──playbook (frozen────┤  → alerting/summarizer → web
   iPad ──boat-local Wi-Fi──┘  Pi═══ethernet═══Orin     at the gun)        ▼
   public data IN: GRIB + NOAA/GLOS buoys (avail. to all)         C4 PERFORMANCE LAB (T3):
                                                                  studio→playbook · learning→polars
```

**Standing decisions (all binding):**
- **Bright line:** all frontier/cloud work pre-start, frozen at the gun; in-race runs
  onboard on own data + common public data; never phone the cloud mid-race for a route.
- **Homework pattern:** everything the boat needs in-race (playbook, obstacles, fleet
  roster, forecast fingerprint, venue stats, course) is compiled ashore and loaded frozen.
- **Frozen at the gun, enforced:** every endpoint that takes shore homework refuses while the
  boat is racing (an unreadable state counts as racing), via ONE helper, `vps/agent/app/racegate.py`. The Orin copilot takes a playbook only from the Pi
  engine over the cable (stage + time-bounded commit, under the lock), and USES it only if its
  hash is the one the Pi approved (`GET /playbook/copilot`); else it runs without a playbook.
  The Lab's Deploy checks the race start before every post. Per-endpoint list:
  `docs/RRS41_COMPLIANCE.md` §8. A new homework load MUST use `racegate.hold()`. Racing is
  its own persisted state (#241), not the LOG session: a Race LOG start starts it, only the
  iPad's **Race over** (`POST /race/over`) ends it, or 24 h of unbroken stopped readings.
  Ending the LOG leaves shore loading blocked.
- **Human-in-the-loop learning:** Lab proposals never mutate the boat model; a person
  approves every polar/helm/wave-coefficient change.
- **Collect everything:** every sensor reading, per source, raw SI; readers cross-check.
- **Glass box:** rationale is pre-authored and surfaced (Strategy card, briefings) — never
  an unexplained verdict.

## Repo layout (monorepo)

```
pi/                 Signal K config, systemd units, uplink + full-res archiver, bench tools
pi/engine/          onboard deterministic engine service (Tier 1) — no LLM, :8200
pi/n2kout/          N2K route BROADCASTER (127.0.0.1:8210, host net) — the iPad's "show on GPS"
                    button: 129285 route + LIVE 129284/129283 (waypoint advance, signed XTE, ETA
                    from the engine's GET /gps/fix) for the Garmin 943; a proper bus device
                    (claim, 126996/126464/126993); dockside checklist in pi/n2kout/README.md
pi/console/         onboard race console + crew dashboard (iPad, served from the Pi, :8091)
pi/orin/            onboard LLM copilot (Tier 2) — Ollama+Qwen2.5-7B :11434; copilot/ svc :8300
pi/orin/plume/      onboard forecast plume (Orin timer): public model GRIBs → plume → engine /plume/onboard
vps/ingestion/      FastAPI ingestion API (token-auth → TimescaleDB)
vps/agent/          Claude tool-use agent + the shared deterministic engine modules
vps/web/            crew web app (nginx static, no build step)
vps/lab/            C4 Performance Lab (browser prep/debrief app + optimizer), :8103
vps/db/             schema + migrations + seeds (polars, crossovers, sail polars)
shared/             units, tool contracts, race_def (RaceDefinition), boat_profile, windphrase
deploy/             deploy_prod.sh (cloud), init_tls.sh (one-time TLS issuance)
compose.dev.yml     dev cloud stack · compose.prod.yml prod (managed, leave alone)
compose.pi.yml      Pi stack (boat or bench) · compose.pi.sample.yml bench sample-data overlay
```

**Isolation:** two compose projects, separate ports and DBs (`sr33_prod` vs `sr33_dev` on this
VPS); develop on `dev`, ff-merge to `main`, deploy `main`. **Stack names (#314):** a new install
gets neutral defaults (projects `c4-dev`/`c4-prod`/`c4-boat`/`c4-bench`, DBs `c4_dev`/`c4_prod`,
user `c4`, in-container data under `/var/lib/c4/`); the live boxes keep their `sr33-*` names
through pins in their `.env` (`C4_DEV_PROJECT`, `C4_PROD_PROJECT`, `C4_DEV_PGDATA`,
`C4_PROD_PGDATA`, `C4_BOAT_PROJECT`, `POSTGRES_DB/USER`; `.env.example`). `docker compose -f
<file> config` shows the names a box will use; check them against `docker ps`/`docker volume ls`
before any rebuild. The only bench↔boat difference is
`CAN_IFACE` (`vcan0` vs `can0`).

## Dev environments — ports & commands

| Service | Host port | | Service | Host port |
|---|---|---|---|---|
| TimescaleDB | **5433** | | Signal K (host net) | **3010** |
| ingestion | **8101** | | onboard engine | **8200** |
| n2kout (route→GPS) | **8210** | | | |
| agent | **8102** | | onboard console + dashboard | **8091** |
| lab | **8103** | | copilot (on the Orin) | **8300** |
| web | **8090** | | Ollama (on the Orin) | **11434** |

```bash
cd ~/Agent_C4
docker compose -f compose.dev.yml up -d --build          # cloud dev stack
python3 vps/db/seed/fake_telemetry.py                    # fake raw readings → /ingest/raw (boat id demo-boat)
python3 vps/db/seed/ais_inject.py                        # deterministic AIS scenario (demo-boat; own ship + closing target)
# seeds refuse a real boat id or a non-local URL without --allow-real; BOAT_ID=demo-boat to see them
# web http://localhost:8090 (pw: your BOAT_PASSWORD) · lab http://localhost:8103 (pw lab-dev)
```

**Bench Pi stack is DOWN by default** (policy 2026-07-08 — its archiver records the sample
replay ~2 GB/day). Bring it up only when a test needs the engine/console/archiver:

```bash
docker compose -f compose.pi.yml -f compose.pi.sample.yml up -d --build   # bench w/ sample N2K
docker compose -f compose.pi.yml -f compose.pi.sample.yml down            # take it back down
# real boat:  CAN_IFACE=can0 docker compose -f compose.pi.yml up -d
```

**Deploys.** Cloud prod: `deploy/deploy_prod.sh` (gated on a prod `.env` + domain; TLS via
`deploy/init_tls.sh`, nginx+certbot scaffolding is built). **Pi** (ssh over Tailscale,
`sr33-pi@100.79.180.102`): never pull or reset there. Copy single files after a diff and a
backup, rebuild only the changed services (`build` + `up -d --no-deps`), keep the rollback:
`pi/deploy/README.md` (archiver/uplink: `pi/deploy/deploy-data-path.sh`). **Orin**
(`agent-c4@100.70.110.72`): tag the old HEAD, `git merge --ff-only origin/main`, restart
`c4-orin-copilot` (runtime as-built: `pi/orin/DEPLOYMENT.md`; rules: `docs/REMOTE_OPS.md`).
Every deploy ends with `pi/deploy/record-deployed.sh`, which writes what landed to the box's
`~/DEPLOYED`. Tailscale SSH may require a fresh browser check-mode approval (~12 h validity).

**Migrations auto-run only on first DB init.** Apply to a running DB by hand:
`docker compose -f compose.dev.yml exec -T timescaledb sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < vps/db/migrations/<file>.sql`
(001 init · 002 telemetry_raw · 003 source_priority · 004 alerts · 005 race_mode+audit ·
006 drops the legacy wide `telemetry` table).

## Data paradigm — collect everything, per source

The uplink forwards **every** Signal K `(source, path)` reading verbatim to `/ingest/raw`
→ **`telemetry_raw(time, boat_id, source, path, value)`** (raw SI). AIS targets go to
`/ingest/ais` → `ais_targets` (best-effort, not queued — stale positions must not replay).
`source_priority` (003) ranks a preferred source per channel with automatic failover
(preferred stale >45 s → next rank, flagged `fell_back`); all sources stay visible. The
agent is prompted to sensor skepticism: cross-check redundant sources, flag disagreement/
staleness, never trust a lone value. `source_notes` carries curated per-device reliability.

The Pi also keeps its own **full-res archive** (a second, independent Signal K subscriber →
crash-safe SQLite on the `sk_archive` volume; `pi/archiver/backfill.py` pushes it to the
cloud post-passage, resumable). Link outage loses nothing — the boat is the source of truth.

## Cloud agent (Tier 3)

`vps/agent/app/agent.py` runs the real Claude tool-use loop (`ANTHROPIC_MODEL`, currently
`claude-opus-4-8`) over **17 tools** (`shared/tool_contracts.py` is canonical): conditions/
sources/history (multi-source instrument reads), sail advice + crossovers, navigator,
tactics, route (isochrone on live/forecast wind), polar target + polar analysis (archive
mining), AIS targets, fleet (handicap tactics), alerts, summaries, forecast, route status,
fatigue, log note. A deterministic no-LLM fallback answers every tool intent when no API
key is set. The boat's ORC Speed Guide is cached system context (each boat its own, #306);
regenerate a boat's four artifacts after a cert update with
`python3 vps/agent/knowledge/build_speed_guide.py <cert.md> <boat_id> [--wardrobe W.json]`, e.g. sr33:
`python3 vps/agent/knowledge/build_speed_guide.py vps/agent/knowledge/C4_boatspeed_gospel.md sr33 --wardrobe vps/agent/knowledge/sr33_wardrobe.json`.

- **Alerting** (`alerts.py`, migration 004): debounced rules — closing AIS (CPA/TCPA),
  persistent shift, polar deficit, stale telemetry, shoaling, helm `rotate_now` — evaluated
  every ~15 s, **raise slow / clear fast**, pushed live over `/ws`; cleared rows retained as
  debrief history. `ALERT_*` env tunables.
- **Summaries/debrief** (`summarizer.py`): on-demand only — `POST /summary` (~20 min) /
  `POST /debrief` (~120), stored in `agent_summaries`, LLM narrative w/ deterministic
  template fallback.
- **Polar mining** (`polar_tool.py`, cloud-only): archive → observed p90 STW vs ORC target
  by TWS/TWA bin → `GET /polar-analysis`. >100% usually = current or a soft rating.
- **Helm fatigue** (`fatigue.py`): anonymous multi-signal composite (heading stability,
  reversal rate, heel, TWD-detrended AWA wander, speed deficit) vs the boat's own trailing
  baseline; maneuver-aware; `fresh/watch/rotate_soon/rotate_now`; `FATIGUE_*` tunables.
- **Web auth** (`auth.py`): one shared boat password → stateless signed bearer
  (HMAC-SHA256, `AUTH_TTL_HOURS` 720); middleware gates all REST but `/health`+`/auth`;
  `/ws` checks `?token=`. Crew pw: `BOAT_PASSWORD`, no default. TLS: nginx+certbot webroot scaffolding with an
  entrypoint template selector — prod starts HTTP-first and flips HTTPS once the cert lands.
- **Race-mode gate** (`race_mode.py`, migration 005): server-side, **fail-closed** (missing
  state ⇒ RACING; `RACE_MODE_DEFAULT` dev=practice, prod omits ⇒ race). `GATED_TOOLS`
  (tactics, route, polar analysis/target, sail, fatigue, navigator, route-status, fleet)
  are withheld from the LLM loop AND refused at dispatch while racing; the advice REST
  endpoints 403 `{withheld}`; own-data/safety/verbatim-forecast/recall stay allowed.
  `audit_log` records every mode change and refusal. This is the cloud stopgap — the real
  in-race surface is the onboard engine.

## Onboard Tier 1 — engine, console, crew dashboard

**Data-access seam:** engine modules read via `datasource.active()` (`DATA_SOURCE=cloud|
onboard`). `CloudSource` = TimescaleDB; `OnboardSource` (`datasource_onboard.py`) = the
full-res SQLite archive + an in-process Signal K live cache + polars parsed from the
committed seed + a local marks/kv store on the `engine_state` volume. Same interface, raw
SI, byte-identical module behavior. The onboard image ships no psycopg.

**Engine service** (`pi/engine/`, **:8200**, no LLM, no auth, no race gate — the boat's own
computer is legal in-race). Endpoints:
`/health · /conditions[/full] · /sources · /series · /fatigue · /sail · /sail/chart (the
sail chart the playbook froze, race lock or the boat's chart then, + its advice, #501) · /sails/state
(GET+POST — the crew-set sail CONFIGURATION: a SET of flying sails (C0 alone · C0+J2 ·
kite+staysail), main reef, out-of-service gear; every change appends to the onboard
/sails/log with a timestamp) · /watch (GET+POST — the WATCH SYSTEM: crew-rotation block
schedule from `shared/watchplan.py`, kv-persisted; POST takes {plan} (Lab homework /
block editor), {action: hold|swap|all_hands, minutes} (the iPad quick edits) or {clear};
authored in the Lab Races-tab Watch-plan card, delivered in the homework `watch_load`,
edited live on the CREW tile) · /checklist (GET) + POST /checklist/load + POST /checklist/ack
(the RACE CHECKLIST: the SI/NOR `deliver_to_ipad` requirement subset from the homework
`checklist_load`, evaluated deterministically at its trigger — sunset→sunrise via a NOAA solar
calc on live position, mark-name proximity (the Cove Island gate photo), finish approach — and
LATCHED active until the crew acks; acks are per-window, so a sunset item re-arms the next
evening; kv-persisted; `CHECKLIST_*` tunables) · /session + POST /session/start|end (the RACE LOG — see
below) · /course · POST /course/practice · POST /course/load (RaceDefinition course →
marks) · /navigator · /tactics · /forecast · /route · /ais · POST /fleet/load · /fleet ·
POST /playbook/load (freeze the signed bundle aboard; clears trigger/matcher state) · GET /playbook
(which bundle is aboard: race, id, variants/plays, signature prefix — the Lab Deploy tab reads it) ·
/deviation · /drift · /plangap · /trend · /selector · /reoptimize (+ POST /reoptimize/run) ·
POST /reroute/run · /reroute · /reroute/history · /strategy · /plays · /buoys ·
POST /gps/show + /gps/clear + GET /gps/status (the CHARTPLOTTER push: assembles the frozen
variant's path — or the onboard re-route — and drives the `pi/n2kout` broadcaster, which
transmits 129285 route chunks + live 129284/129283 nav data on the boat's own N2K bus for the
Garmin 943; no fresh fix → refused / nav data stops; expires after 6 h; any course change ends
it with "navigation terminated"; GET /gps/fix is n2kout's once-a-second position feed;
encodings verified round-trip through canboatjs on vcan0; **the route has never appeared on
the 943 on the water — see the dockside checklist in pi/n2kout/README.md**)`.

**Race log (sessions)** — the owner's record switch, fully standalone (no Lab prep, no
RaceDefinition, no cloud): the dashboard's ⏺ LOG button starts a session with one more tap on
Race or Practice (Race pre-selected when Deploy homework is aboard; the kind is always sent, and a
RACE session is what closes the homework gate) and ends it with a double tap (name defaults to the
date; a loaded playbook's race_id is picked up automatically). The
archiver records everything all the time, but only SESSION windows are kept long-term and
backfilled — outside them, readings are pruned after `ARCHIVE_RETAIN_DAYS` (7 on the boat since 2026-10; bench
overlay 0) and never leave the boat, so day sails/deliveries don't accumulate anywhere.
`backfill.py` defaults to session mode (+ pushes the sail log as `crew.sail.state` and a
`crew.session` marker per closed window; `--all` restores everything-mode); the cloud
agent serves them back (`GET /racelog/sessions`, `GET /racelog/track`) and the Lab
Debrief's "boat's own log" track source builds the debrief track from them — full-res,
with the sail changes riding along. Prune is fail-safe: engine store unreadable ⇒ nothing
deleted. The dashboard **CURRENT SAILS bar** (chips + R1 reef) is the crew's logging surface — and
the per-config polar-development input: boat-log debriefs attribute every fix to the active
configuration (track.config_at), the learning archive stores performance bins per config, and
`GET /api/learning/config-polars` + the Learnings "Observed by sail configuration" card grow
observed curves for combinations the crossover chart doesn't rate (C0+J2, kite+staysail…).

The **executor stack** (all deterministic, Schmitt-hysteretic — consider/commit bands,
raise slow / clear fast):
- `deviation.py` — live position vs the frozen recommended track: XTE + side, along-track
  %, time-behind-plan, VMC vs plan pace. `DEV_*` tunables.
- `drift.py` — live Open-Meteo re-sampled at the bundle's frozen `forecast_fingerprint`
  (same-source, no cross-model bias): signed TWD/TWS drift. `DRIFT_*` tunables.
- `plangap.py` — own OBSERVED wind vs the fingerprint's promise for here/now (the read drift's
  forecast-vs-forecast design can't make); windowed obs mean, time-interpolated promise,
  position-honesty caveat. `PLANGAP_*` tunables.
- `trend.py` — 1 h/3 h TWS build/fade + TWD walk rates from the own archive (bucket means, no
  alarm status); feeds play predicates + the strategy picture + the copilot's briefs.
- `selector.py` — unifies shift + deviation + drift over the frozen variants into ONE call:
  **HOLD / SWITCH → variant / OFF-SCRIPT** + confidence (concordance raises it).
- `reoptimize.py` — the Pi's own small re-route, the fallback when the Orin can't be reached:
  a fresh route onboard (own polars + Open-Meteo + the bundle's frozen island/zone obstacles),
  flagged off-book, with a hoistable sail plan. **Button only (#125):** computed only on
  `POST /reoptimize/run` (the iPad's Route tile); `GET /reoptimize` returns the last one made.
- `orinroute.py` — the Orin's full re-route (#124): `POST /reroute/run`, `GET /reroute` (both
  engines' state + last route + which is newest). Button only, like the Pi's. Every press and
  route is logged by `reroutelog.py` (`GET /reroute/history`, for #127).
- `strategy.py` — the cross-signal synthesis: concordance (strong/split/weak) over
  shift/drift/deviation/fleet-lean + one grounded recommendation; on an off-book
  verdict (or our wind / the forecast well off the plan) it SUGGESTS a re-route
  (`reroute_suggest`, never computes one); works with no playbook (tactics-only read).
- `matcher.py` — the Playbook-v2 **play matcher**: every play's predicates vs live signals
  (deviation/drift/tactics/fatigue/TWS/sail state/**polar_pct** — a windowed ~10-min mean
  of STW vs the polar target so a tack can't reset a sustain/**current_leg** — the
  navigator's next-mark index). Arm-slow (per-play `sustain_min`) / clear-fast;
  `applicability.legs` gating (hard for pace plays — leg N arrives at course marks[N];
  advisory never gates; unknown leg fails open); buoy **corroborators** raise confidence
  but never gate. **Distance-to-trigger**: per-predicate `closeness` (normalized gap to the
  threshold) → the quiet-but-close plays ride `/plays` + the strategy digest as the
  `watchlist` ("what flips the plan", live number vs threshold). `MATCHER_*` tunables.
- `buoys.py` — live NDBC/GLOS/ECCC buoy+light observations AND airport METARs (shore-flagged:
  direction/trend indicators, pressure under-reads); the up-course station as a leading
  indicator (over-water preferred for the headline). The bundle's `buoys` block is LIVE-PROBED
  at synthesis (seasonal buoys — 45003/45008 were dark for Mackinac 2026) and carries a
  per-station `promise` series sampled from the routed blend → every obs gets a `vs forecast`
  delta (actuals-vs-plan, the spatial plangap); surfaced on the wind tile's up-course ladder.

**Onboard console** (`pi/console/`, **:8091**): nginx serving the same web app pointed only
at the engine (`/api` → :8200, no cloud, no auth, no chat; `config.js` → `C4_ONBOARD=
true`, every panel ungated). In a race the iPad uses `http://<pi>:8091`; between races the
cloud app.

**Crew dashboard** (`pi/console/dashboard/`, at `:8091/dashboard/`): **8 higher-order tiles
on a 4×2 grid** — wind, playbook, forecast, sail, eta, ais, crew (energy + the WATCH
SYSTEM: who's on, countdown, T-15/T-5 escalation; detail = schedule + hold/swap/all-hands
quick edits; internal tile id stays `charge`), data —
each LLM-scorable green/yellow/red with tap-to-detail; the **Strategy strip** above them =
SYNTHESIS apex (LLM/ENGINE mode pill, OFF-BOOK badge, Tier-2 `play_matches`) → selector
banner → deviation/drift triggers → armed PLAYS (+ gear toggle) → the ⟳ off-book re-route
line. The playbook tile reads the engine `/selector` (single source of truth — the old
copilot `/adherence` fallback is retired). A **RACE CHECKLIST bar** (under the sails bar)
appears when a requirement comes due — engine `/checklist` triggers — with per-item ✓ DONE
acks + a full-list tap-detail; new-active items also fire a coach callout + the alert tone.
Copilot commentary + coach line poll the Orin;
narration is **visual-only + an audio attention tone** for safety/urgent callouts (🔔
toggle, iOS-unlock aware). Demo scenarios (SRC button: live → calm → escalated) exercise
every state without a boat.

## Onboard Tier 2 — the Orin copilot

Runtime as-built (`pi/orin/DEPLOYMENT.md`): JetPack 7.2/R39, **from-source Ollama
(cuda_v13 @ sm_87) on :11434** (OpenAI `/v1`), ~12 tok/s, 100% GPU, systemd-persistent
appliance. **Deployed model (2026-07-11): `qwen2.5-matcher:7b-q4_K_M`** — the stock
`qwen2.5:7b-instruct-q4_K_M` fine-tuned for playbook condition-matching (QLoRA;
results + known /brief-forgetting caveat in `docs/MATCHER_LORA_PLAN.md`; eval harness
`pi/orin/copilot/eval/`, GPU runbook `training/matcher_lora/`). Stock model stays installed;
**rollback = flip `LLM_MODEL` in `/etc/c4/copilot.env` + restart**. (The original
MLC-on-:9000 plan is superseded history — `pi/orin/SETUP.md`/`models.md` are kept but
marked.) The copilot only sees the OpenAI contract, so the runtime stays swappable.

**Copilot service** (`pi/orin/copilot/`, **:8300**; reached from the iPad via the console's
`/copilot/*` proxy, which rides the **direct Pi↔Orin ethernet** — `COPILOT_UPSTREAM` defaults
to `http://10.10.10.2:8300/`, the bench overlay overrides to the Orin's Tailscale IP): `GET /health · GET /tools · POST
/brief · POST /narrate · POST /narrate/reset · GET /coach · GET /briefs/{kind} · GET /adherence
· GET /snapshot · POST /strategy · POST /dashboard · POST /detail`.
**CREW BRIEFS** (`briefs.py`): handover (T-15, incl. the sail-window clock) · recap (hourly
while racing) · mark (~T-20) · watchlist ("what flips the plan") — deterministic sections from
engine numbers, LLM rephrase on top, data-honesty notes lead; the auto-coach timer schedules
them show-once and holds them on `GET /coach` (the iPad's COACH WINDOW = the commentary
panel's tap-detail). `COPILOT_BRIEF*` tunables. Guardrails are structural: a closed set
of read-only engine-fact tools; every factor/recommendation must be `grounded_in` a tool
actually used or it is dropped; caveats computed by the engine; deterministic fallback on
any LLM trouble. The **auto-coach** timer (30 s) drives the narration engine and holds the
latest callouts (safety/collision top priority, rounding prep 15/10/5 min, playbook branch,
sail change-down, deviation/drift, fleet rival, plays) — show-once dedup, priority-sorted.
`POST /strategy` returns the engine digest by default (no LLM — the iPad's 15 s polls must not
queue on Ollama, #29). With `use_llm: true` it phrases the digest + **ranks `play_matches`**
against the play library narratives (validated ids only); automatic narrative matching on the
iPad is deferred to #53. Engine addressing is boat-local-first with
`ENGINE_URL_FALLBACK`. Exit test: `python3 -m copilot.bench_copilot [--llm]`.

## C4 Performance Lab (Tier 3, `vps/lab/`, :8103)

The between-races strategy studio + debrief surface (detail: `vps/lab/README.md`; shared
team login `LAB_PASSWORD`). Hash-routed tabs: PREP (Races, Course & Marks, Rules/Safety/
Checklists, Fleet, Learnings, Gameplan, Lock-in & Deploy) · RACE (Monitor) · DEBRIEF.

- **Lab-0 ingestion:** NOR/SI/SER (auto-discover / URL / PDF) → Opus extraction → a draft
  **RaceDefinition** (`shared/race_def.py`: courses/marks/gates, comprehensive requirements
  checklists, rules_profile, fleet, tracker) → human review (editable form, geocoding,
  approve/sign-off) → save. Coordinates only when stated, never guessed.
- **Optimizer:** multi-model wind field (GFS/HRRR/GEFS/ECMWF(+ENS) GRIB + RRFS/ICON/GEM via
  the Open-Meteo regrid — RRFS in the default blend with GFS/HRRR, ICON/GEM opt-in A/B
  checkboxes, DWD's own ICON feed is icosahedral-only;
  key-free sources, lag-aware freshest-cycle pick, cycle fallback, coverage gate,
  crash-isolated cfgrib parse) blended with **venue model-skill weights** (measured
  forecast-vs-observed accuracy, METAR+NDBC, deep GRIB to 2005 — `docs/MODEL_SKILL_
  WEIGHTING.md`); **currents** (NOAA LMHOFS: drift + wind-over-water correction); **waves**
  (NOAA GLWU → conservative realized-speed model + per-boat calibrated coefficients);
  **obstacles** (GSHHG full-res coastline backstop + NOAA ENC draft-aware shoals + race
  islands/zones + island rounding-side barriers); a sail-aware isochrone (per-sail polars,
  peel cost/hysteresis, VMG gate, cone prune, cumulative tack cost, layline commit,
  mark-position prune, adaptive endgame, monotone gate — `ROUTE_*` env knobs, all
  A/B-able) → route + per-leg sail plan/reefs + confidence + briefing; Gameplan map
  cockpit (Leaflet, wind/current/wave overlays, per-model route fan, isochrones, laylines).
  **Share player** (`app/share.py`): the 🔗 button (and the PDF report automatically, with a
  QR) mints a public read-only `/share/<token>` route-player link — the MapView with the
  boat animating through the forecast — for the crew, no Lab login; frozen snapshot on the
  `lab_shares` volume; `LAB_PUBLIC_URL` sets the link base.
- **Playbook:** per-model fan → side variants (v1) + the **v2 play library**
  (`docs/PLAYBOOK_V2.md`): external scenario fan (rotations/pressure/timing/sea-state
  through the SAME blended field, boundary bisection, fan-depth tiers) + internal plays
  (pace re-routes per mark, gear-loss re-runs, sail-guidance, low-maneuver,
  rejoin-vs-continue) + corridor verdict + venue stats frozen from the retro archive →
  Fable-primary/Opus-fallback synthesis (`ANTHROPIC_MODEL_CHAIN`) as a background job →
  **signed** (`sign_bundle`, sha256 canonical) → frozen aboard via `/playbook/load`.
- **Lab-4 learning loop:** Debrief ingests the real track (GPX or the YB AllPositions3
  binary), scores it vs the oracle re-route (regret, XTE, helm % — wave- and
  current-corrected `helm_pct`), archives every debrief, and **proposes** helm/polar/
  wave-coefficient refinements a human approves or rejects. Multi-race trend view.
- **Fleet retro study** (`docs/RETRO_STUDY.md`): whole-fleet backtest on own-ORC polars vs
  real tracks (2025: execution beat geometry — the Playbook-v2 threshold source).
- **Fleet auto-import:** YB entry list / regatta websites (YachtScoring API, iframe-follow)
  + the ORC public cert DB → reviewed draft roster with corrected-time handicaps.

## Verification & tests

- **`make ci` = `make lint` (ruff, `ruff.toml`) + every test file**, and GitHub CI runs exactly
  that on every push/PR to `dev`/`main` (`.github/workflows/ci.yml`). Tests (`tools/ci/run.sh`): each in a throwaway container off its
  own service's image, built fresh from the tree as `c4-ci-*` (never the standing stack's
  images; `C4_CI_PREFIX=<x>` gives a checkout its own tags so parallel runs don't collide). `make ci ONLY=<path part>` runs a subset. Add a new test file's image/path there if
  the defaults don't fit. Build agents follow `tools/agents/agent-rules.md`.
- One file by hand: `PYTHONPATH=vps/agent:. python3 vps/agent/test_<x>.py` (agent tests; the
  system python lacks some deps, so prefer `make ci ONLY=test_<x>`).
- Copilot exit test: `python3 -m copilot.bench_copilot` (pure) / `--llm` (on the Orin).
- Playwright harness: reuse DreamCRM's `playwright-core` (CJS default import
  `import pkg from '…/index.js'`) + the chromium-1228 binary, `--no-sandbox`; dashboard at
  `:8091/dashboard/`; use `domcontentloaded` (the dashboard polls forever, `networkidle`
  never settles).
- iPad check (Safari engine): `bash tools/ipad-check/run.sh` runs the real console in Playwright
  WebKit on iPad profiles against a `tools/replay/` (Race Rewind) timeline, in the Playwright
  docker image; fails on JS errors, overflow, small tap targets, clipped tile text. The browser run is not in
  CI; its unit tests are.

## Gotchas

- **Every image BAKES its source** — rebuild after ANY change: `docker compose -f
  compose.dev.yml up -d --build <lab|agent|web|ingestion>` / `-f compose.pi.yml -f
  compose.pi.sample.yml up -d --build <engine|console>`.
- **Bench archive timestamps:** the sample stack replays a 2014 log, so archive-window
  reads (fatigue/tactics history) look empty on the bench even though live reads work;
  `/sources` merges the live cache. Real-boat timestamps are current.
- **`extract(epoch …)` returns `Decimal`** in psycopg — cast `::float8` in SQL or it
  poisons float math (the 6.4 alerts bug; fatigue/tactics guard it).
- **Long Lab jobs** (synthesis fan ~10 min, retro batch, AND live optimize since 2026-07-14)
  run as background jobs with status polling — the nginx gateway 504s past ~300 s. Optimize is
  ~60–70 s cached-warm, but a rate-limited GRIB source can blow past the cap, hence the job.
- **Passwords:** the crew web password `BOAT_PASSWORD` has no default (set it in `.env`; the agent won't start without it, #307); lab compose default `lab-dev`. The standing
  lab.racertracer.net password lives in the dev stack env, not in the repo.
- **`.env` safety:** copy it outside the tree before any risky branch op
  (`cp .env ~/agentc4.env.bak`) — a `git rm --cached` + branch switch once overwrote it.
- **Don't `compose down` the standing lab container** without restarting it
  (lab.racertracer.net rides on it).
- The optimizer falls back to a constant wind where the field has no coverage — trust the
  `wind_coverage`/`degraded` flags, not a pretty route.

## Database safety

Never run destructive DB ops or migrations against the prod DB (`sr33_prod` here) without
explicit go-ahead. The dev DB (`sr33_dev` here) is disposable. `.env` is gitignored — keep it that way.

## Open items still owed (don't guess)

Domain name + prod `.env` → first cloud prod deploy + 48-h soak · confirm RRS-41 posture
with the OA/RC in writing + re-check the SIs (~July 2026) before race use · plug the N2K
cable into the Pi (bus not yet physically connected) · record a real `candump -l can0`
dockside as the gold-standard replay fixture · the Phase-6 exit test proper (alert
false-positive rate over 2 real practice sails) awaits real sailing.

## Agent skills

### Issue tracker

Local markdown under `.scratch/<feature>/` (committed, not ignored — tickets ride the
repo). `docs/V2_BACKLOG.md` stays the triage inbox; specs and tracer-bullet tickets
graduate into `.scratch/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary, recorded as `Status:` lines in ticket files.
See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` at the repo root, ADRs in `docs/adr/`. The per-arc
design docs in `docs/` predate ADRs and stay where they are.
See `docs/agents/domain.md`.

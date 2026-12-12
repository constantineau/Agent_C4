# Onboard engine (Phase 9.1)

The **in-race-legal** tier of the three-tier architecture (see `docs/RRS41_COMPLIANCE.md` and
`docs/ONBOARD_ENGINE_SCOPING.md`). A small FastAPI service that runs **on the boat** (Pi 4) and
serves the same nav/sail/plot/tactics/route endpoints the iPad uses against the cloud — but
computed **onboard from the boat's own data**, with **no LLM and no cloud round-trip**. The
boat's own computer crunching its own sensors is Expedition-class and not an "outside source"
under RRS 41, so all of these are legal while racing.

## How it works

`engine_app.py` reuses the cloud agent's deterministic modules unchanged
(`app.navigator` / `app.tactics` / `app.routing` / `app.fatigue` / `app.sails` / `app.weather`).
Those read through `datasource.active()`; with `DATA_SOURCE=onboard` that resolves to
**`OnboardSource`** (`vps/agent/app/datasource_onboard.py`), which reads:

- **telemetry history** — the Phase-2 full-resolution SQLite archive (`sk_archive` volume,
  written by `pi/archiver`), mounted **read-only**;
- **freshest live value** — an in-process Signal K WS cache (lower latency than the ~2-s archive
  flush; the engine still works if the WS is down — it falls back to the archive);
- **polars** — the polar of the boat BEING SAILED (#320, `app/boatlib.py`): the open LOG
  session's boat (picked on the iPad), else the last boat used (the newer of the last session's
  and the last Deploy push's), else this kit's `BOAT_ID`. Its block comes from the Lab's Deploy
  push when that is the same boat and newer, else from the **boat library aboard**: every Lab
  profile + its polar, pulled by the engine from `<LAB_URL>/api/boats/library` whenever the Pi
  has internet (bearer: the Pi's `INGEST_TOKEN`), kept in `boat-library.json` on `engine_state`
  (works offline), never fetched or replaced while racing. The image has no boat data. A boat
  with no polar (an "Other boat") → "No polar for this boat." on the polar and sail tiles, never
  another boat's numbers. `GET /boats` shows the library, the current boat and the sync state.
  Recorded rows stay tagged by the kit (`BOAT_ID`); only the session names the boat sailed;
- **course marks** — a small local SQLite store on the `engine_state` volume (the boat has no
  `waypoints` Postgres table); holds the generated practice course.

The instrument strip / multi-source view is built by `app.onboard_conditions` (the cloud builds
it off Postgres in `tools.py`). No psycopg, no Anthropic key, no `/auth`, no `/ws` chat, no
alerting/summarizer/polar-analysis (those are cloud / C4 Performance Lab), and **no race gate**
(everything here is legal in-race).

## Endpoints (port 8200)

`/health` · `/conditions` · `/conditions/full` · `/sources` · `/series` · `/fatigue` · `/sail` ·
`/sail/chart` (the race-locked sail chart from the Deploy push, averaged live wind, the chart's advice; #501) ·
`/sails/state` (GET+POST — crew-set hoisted sail + out-of-service gear) · `/course` ·
`POST /course/practice` · `POST /course/load` · `/navigator` · `POST /navigator/start` ·
`POST /navigator/undo` · `POST /navigator/mark {index}` (the crew's Start / Undo / pick-a-mark) · `/tactics` · `/forecast` · `/route` ·
`/ais` · `POST /fleet/load` · `/fleet` · `POST /playbook/load` · `/deviation` · `/drift` ·
`/selector` · `/reoptimize` · `/strategy` (the cross-signal synthesis digest) · `/plays` (the
Playbook-v2 matcher: armed/arming plays vs live signals) · `/buoys` (live NDBC + the up-course
leading indicator)

`POST /playbook/load` freezes the Lab-2 playbook bundle aboard; the two Lab-3 branch triggers read
from it: `GET /deviation` (route-deviation — boat vs the active variant's optimal track: XTE /
along-track / time-behind / VMC) and `GET /drift` (forecast-drift — the live common forecast vs the
plan's frozen forecast reference: veered/backed + speed change). `GET /selector` unifies those two
plus the on-water wind shift into ONE recommendation — HOLD the recommended variant / SWITCH to a
pre-authored variant / OFF-SCRIPT (no branch aboard for the favoured side), with confidence. When it
says off-script, `/strategy` SUGGESTS a re-route (`reroute_suggest`, quiet text on the iPad's Route
tile). Nothing computes a route until a crew member presses Re-route now (#125): `POST /reroute/run`
asks the Orin for the full optimizer; when the Orin can't be reached the same button offers the Pi's
own route, `POST /reoptimize/run` — a FRESH route from the live position through the remaining marks
on own polars + the common Open-Meteo forecast (reuses the onboard isochrone, no GRIB), flagged
OFF-PLAYBOOK. `GET /reroute` reports both (state, progress, last route, which is newest); `GET
/reoptimize` returns the Pi's last route; `GET /reroute/history` lists every press and route.

Parity reference: `vps/agent/app/main.py` (the cloud serves the same paths, plus auth/chat/
alerts and the RRS-41 race gate).

## Run (bench or boat)

The engine is part of `compose.pi.yml`, so it comes up with the rest of the Pi stack:

```bash
# bench, with sample N2K data (archiver fills the archive the engine reads):
docker compose -f compose.pi.yml -f compose.pi.sample.yml up -d --build
curl -s localhost:8200/health
curl -s localhost:8200/conditions
curl -s -X POST localhost:8200/course/practice   # drop a W/L course from live pos+wind
curl -s localhost:8200/navigator
curl -s "localhost:8200/route?target=finish"

# on the Pi:  CAN_IFACE=can0 docker compose -f compose.pi.yml up -d
```

### Own MMSI (collision watch)

Our own AIS transmission can come back as a target and raise "Collision risk" against ourselves
(the copilot then shows "Possible own-ship echo: MMSI …. Set own MMSI if it's us."). Set our MMSI
once and the engine drops that target. One line, either place:

- env on the Pi: `OWN_MMSI=316053364` in the stack's `.env` (read by `compose.pi.yml`), then
  `docker compose -f compose.pi.yml up -d engine`; or
- the boat profile: `"mmsi": "316053364"` in `vps/lab/boats/sr33.json` (aboard once the Lab's
  Deploy pushes the profile).

Env wins, then the boat profile, then the race's `own.mmsi`. Only this MMSI is ever dropped; a
target that merely looks like us still gets the full CPA check. 316053364 is C4's MMSI (confirmed by
the owner, 2026-11-02) and is set in the boat profile.

In race mode the iPad points at this service over boat-local Wi-Fi instead of the cloud
(channel separation — Phase 9.2's iPad-side half). CORS is open so a browser can hit the engine
directly without a proxy.

# Onboard re-route (Orin)

The Lab's full multi-model route optimizer, run on the boat's Orin from the boat's position to the
remaining marks. Issue #124. The crew's "Re-route now" button (#125) will call it through the Pi.

- **Runs only when asked.** One HTTP request starts one run. No timer, no triggers. One run at a
  time; a second request while one is running gets "busy" plus progress.
- **Same code as the Lab.** `vps/lab/app/routerun.py` is the Lab's own route run (wind field, boat
  overlays, optimizer). The Lab's Optimize button and this service both call it.
- **One download layer.** It reads the onboard plume's GRIB cache (`pi/orin/plume`). Offline it uses
  what's cached. Online it may download what's missing, within a time budget.
- **Legal in-race (RRS 41):** the boat's own computer, own position and its own polar, public forecasts.
  The result is labelled "Off the playbook", like the Pi's small re-route.

The Pi's small re-router (`vps/agent/app/reoptimize.py`) stays as the fallback when the Orin is down.

## How a run goes

```
iPad ──POST /api/reroute/run──▶ Pi engine ──POST /run──▶ Orin service ──spawns──▶ job.py
                                 (orinroute.py)            (service.py)            (one run)
iPad ──GET /api/reroute───────▶ Pi engine ──GET /status, /result──▶ Orin
```

1. The Pi builds the request: boat position, the deployed course (the RaceDefinition the Lab's
   Deploy push sent to `/course/load`) and which mark is next, the plan's track, who asked.
2. `job.py` cuts the course to what's left: it starts at the boat and runs from the next mark to the
   finish. Every island stays an obstacle (its disk) and every zone stays; islands already rounded lose only their rounding side, so their barrier is gone. Islands still to round keep their side and their leg's bearing as deployed (previous mark to next mark), so putting the boat in as the start never turns the barrier. Bearings are kept per occurrence: an island passed twice, once each way, keeps both. The route
uses one obstacle mask per leg: land, zones and island disks on every leg, an island's rounding
barrier only on the leg that rounds it (otherwise two opposite barriers on the same island would
wall off its meridian). The Lab still routes every leg on one course-wide mask (#141).
3. Obstacles: the race's zones, islands and rounding barriers, rebuilt for the remaining course.
   Land: the Lab's land-only mask for the course, carried by the Deploy push (see "Chart and boat
   profile" below), used only if it was built from the course aboard. Without one, the run avoids the race's
   islands and zones only, and the result says "No chart aboard. Route doesn't check the shore."
   (or "Chart is out of date. …" for a mask built from an older course).
4. Weather (`orin_weather.py`): the Lab's wind loader runs unchanged on wrapped model sources.
   Cached file first. Download only while online and inside the budget (20 s a request, 180 s in
   all). Offline it picks the cached cycle that covers the run best and doesn't step back cycles.
   Cache files are keyed by download box, so the run uses a box the cache already holds when one
   covers the course: the plume's box (the plan's route + 0.5°), or one an earlier re-route used.
   Files from any cached box that holds the run's box count too.
   If the internet probe passes but a model's download fails or runs out of time, that model
   steps back to its best cached cycle inside the same load (not a second run): everything else
   that loaded (ICON/GEM, current, sea state) is kept. The result lists those models
   (`weather.from_cache_after_failed_download`) and gives their real age.
   The weather block also says which requested models gave nothing (`missing`, plus a warning),
   which loaded only part of their frames (`partial`), and how far the GRIB forecast reaches
   (`forecast_until`); a finish later than that warns "Forecast ends before the finish. Later legs
   use its last hour." The boat profile is the Lab's reviewed one from the Deploy push; `boat` names
   the one used (id, version, source). Without it a profile copied aboard by hand (the Orin's
   `INGESTED_DIR/boats/`) is used and the result warns "Boat profile not from Deploy."; with
   neither the run is refused: "No boat profile aboard. Deploy from the Lab." The repo's bundled
   profile (`BOATS_DIR`) is never used on its own (#483). With a profile but no polar: "No polar
   for this boat. Re-route not run." The polar is the deployed boat's own (#304), carried with the profile;
   `polar` in the result names it (boat, source `files`/`cert`, version, and `from`: `deploy`, or
   `orin` for the profile's own files in this checkout, with "Boat polar not from Deploy.").
   A Pi from #320 on names the boat being sailed (`assets.session_boat`: the LOG session's boat,
   which may not be this Orin's `REROUTE_BOAT`) and sends that boat's profile + polar, from the
   Deploy push or its boat library (`from`: `deploy` | `library`). The Orin then routes on exactly
   those and never on its own files; no profile or polar (an "Other boat") → "No polar for this
   boat. Re-route not run."
5. `routerun.run_course` routes it (Lab defaults; no Opus briefing, no map grids, no venue model
   skill, current and sea state off unless enabled and online).
6. The result goes to `last_result.json`. The Pi fetches it once, stores it, and serves it to the
   console even with the Orin off.

## API (Orin, `http://10.10.10.2:8210`, from the Pi only)

| | |
|---|---|
| `POST /run` | body: the run request → `202 {ok, job_id}`; `409 {busy, job_id, progress, detail}` while running; `400 {detail}` |
| `GET /status` | `{state: idle\|running\|done\|error, job_id, asked_by, progress, last, result_job_id}`; `result_job_id` is the job behind `/result` (a later failed run changes `last`, not this) |
| `GET /result` | the last finished route, `404` if none yet |
| `GET /health` | `{ok: true}` |

`progress`: `{phase, step, note, elapsed_s, expected_s, pct}`. `step` is crew text ("Loading
forecasts", "Finding the fastest route"). `expected_s` is the last run's time.

Pi engine (`vps/agent/app/orinroute.py`, through the console's `/api/`):

| | |
|---|---|
| `POST /reroute/run` | body `{device?: "iPad 1"}` → `202` started, `409` busy (with progress) or nothing to route, `503 {detail: "Can't reach the Orin. Re-route not started."}` |
| `GET /reroute` | `{orin: {reachable}, state, progress, result, note?, result_stale?}`; `result` is the stored route with `age_s`; `result_stale` when the Orin has a newer route the Pi couldn't fetch yet |

Run request (Pi → Orin):

```json
{"device": "iPad 1", "asked_at": 1793552400,
 "position": {"lat": 44.4, "lon": -81.85, "t": 1793552400},
 "route": "bayview-mackinac-2026", "next_index": 1,
 "marks": [{"seq": 1, "name": "Start", "lat": 43.07, "lon": -82.42}, "..."],
 "definition": {"race_id": "...", "courses": ["the deployed course"], "zones": []},
 "course_id": "cove_island",
 "revision": {"number": 4, "at": 1793552000, "origin": "boat", "base": 3},
 "base_definition": {"race_id": "...", "courses": ["the Lab's course, only when edited aboard"]},
 "plan": {"variant": "left", "variant_label": "Left side", "points": [{"lat": 0, "lon": 0, "t": 0}]},
 "overrides": [{"mark": "Finish", "by": "Cole", "at": 1793500000, "why": "chart artefact"}],
 "models": ["gfs", "hrrr"],
 "corrections": {"gfs": {"rotate_deg": 10, "scale_pct": 80, "shift_h": 1, "fade_min": 120, "fade_from": 0}},
 "assets": {"chart": {"kind": "land-v2", "fingerprint": "...", "...": "the land mask"},
            "boat": {"boat_id": "sr33", "helm_factor": 0.931, "...": "the reviewed profile"},
            "boat_version": "3f2a9c1b7d4e", "race_id": "...", "course_id": "...", "received_at": 0}}
```

`assets` is what the Lab's Deploy push left on the Pi (see "Chart and boat profile"). The chart is
there only when it was pushed for the course aboard, else null. A Pi from before this build sends
no `assets`; the Orin then reads its own files, as before.

`definition` is null when the course aboard was loaded before this build; the run then uses the
navigator's marks (no islands, no rounding sides) and says so. `models` is optional.

`corrections` is optional (#384): per-model manual corrections, the same ones the Lab's Gameplan
sends (`vps/lab/app/wind/corrections.py`). `rotate_deg` + = wind shifted right, `scale_pct` = speed
as % of the forecast, `shift_h` + = the weather comes that many hours later, optional `fade_min`
back to the raw forecast from `fade_from` (epoch s; null = now). They are applied in the shared wind
field before the blend. The result's `corrections` names them in words, and the route warns
"Corrected forecast: …". Offline, a time-shifted model picks its saved cycle by the frames in its
shifted window (#401). The Pi doesn't send any yet (iPad controls are a follow-up).

Result (`c4.reroute/v1`):

```json
{"schema": "c4.reroute/v1", "label": "Off the playbook", "off_playbook": true, "source": "orin",
 "job_id": "...", "asked_by": "iPad 1", "asked_at": 0, "computed_from": 0, "finished_at": 0,
 "run_s": 11.2, "peak_rss_mb": {"process": 55, "parser": 149},
 "from": {"lat": 44.4, "lon": -81.85}, "marks": ["Cove Island Virtual Gate", "Finish"],
 "course_revision": {"number": 4, "at": 1793552000, "origin": "boat"},
 "available": true, "complete": true, "degraded": false,
 "finish_eta": 0, "total_hours": 33.3, "sailed_nm": 181.3, "tacks": 2, "first_heading": 351,
 "confidence": 0.74, "wind_coverage": 1.0, "timed_out": false,
 "points": [{"lat": 0, "lon": 0, "t": 0}], "leg_end_idx": [12, 35],
 "legs": [{"to": "...", "eta": 0, "leg_minutes": 0, "sailed_nm": 0, "tacks": 0, "sail": "J1",
           "point_of_sail": "beat", "first_heading": 0, "reached": true}],
 "sail_plan": ["S1", "J1"], "warnings": [],
 "vs_plan": {"available": true, "gain_min": -239, "plan_left_min": 1758, "new_left_min": 1998,
             "off_plan_nm": 1.4, "plan_finish_eta": 0, "variant": "left", "plan_label": "Left side"},
 "weather": {"models": [{"model": "gfs", "cycle": "2026-11-01 12Z", "cycle_epoch": 0,
                         "age_h": 5.0, "frames": 21, "expected_frames": 21}],
             "newest_age_h": 5.0, "oldest_age_h": 5.0, "online": false, "downloads": 0,
             "download_budget_spent": false, "box": "cache"},
 "chart": {"land": true, "source": "enc"},
 "checks": [{"id": "land", "label": "Land", "state": "checked", "texts": []},
            {"id": "depth", "label": "Depth", "state": "not_checked",
             "texts": ["Depths not checked aboard. Check the paper chart."]},
            {"id": "zones", "...": "..."}, {"id": "marks", "...": "..."}, {"id": "chart", "...": "..."}],
 "boat": {"boat_id": "sr33", "version": "3f2a9c1b7d4e", "source": "deploy", "received_at": 0,
          "helm_factor": 0.931, "polar_cells": 24, "draft_m": 2.1336},
 "polar": {"boat_id": "sr33", "source": "files", "label": "polars_sr33.sql",
           "version": "9c0e1d2a3b4f", "from": "deploy"}}
```

`boat.version` is a short hash of the profile's content: any edit gives a new one. `source` is
`deploy` (the Lab's reviewed profile, pushed) or `orin` (a copy put aboard by hand, with a warning).

`limits` (#474) is null unless wind or wave limits are set: the boat's (`route_limits` in the
Deploy's profile) with the race's override on top (`route_limits` in the deployed definition, kept
by the Pi). It is the Lab's block: `set`, `from` (boat or race per limit), `kept_out`, `broken`
(seconds outside each), `no_route_inside` (legs routed breaking them) and `notes` in words. A route
that breaks a limit also says so in `warnings`. Gusts are never checked (no gust data), and the
wave limit only with wave data.

If the optimizer stalls short of the finish, `complete` is false, `finish_eta` and `total_hours`
are null, `vs_plan` is `{"available": false, "note": "Route incomplete."}` and the first warning is
"Route incomplete." A partial route never claims a finish time or a gain.

`checks` (#405) lists land, depth, race zones, marks and sides, and whether the chart covers the
route, each `checked`, `not_checked` or `failed` (`app/routesafety.py`). They only report: a
re-route is never refused for them. Land is checked when the carried chart was used (`chart.land`).
Depth is never checked aboard (the carried mask doesn't say which water a chart gave depths for).
No course aboard leaves zones and sides not checked. The iPad shows every check that didn't pass
and keeps a red "Land not checked" line up while land wasn't checked.

`vs_plan.gain_min` > 0 means the new route is faster. It is the plan's own time left from the
boat's nearest point on the plan, minus the new route's time left. The plan's times come from the
forecast it was built on, so this is a rough guide. Beyond 20 nm off the plan: "Too far off the
plan to compare."

## Chart and boat profile (from the Lab's Deploy push)

The Orin has no GDAL and no shoreline data, so it can't build the land mask itself. Nothing is
copied aboard by hand: the Lab's **Deploy → Push** builds both and the Pi carries them.

```
Lab Deploy push ──POST /course/load──────▶ Pi engine (the course + definition)
                ──POST /reroute/assets───▶ Pi engine (chart + boat profile, one file)
iPad Re-route ──▶ Pi ──POST /run {…, definition, assets}──▶ Orin (routes on what it was sent)
```

- **Chart:** the land mask the Lab's own optimizer routes on (its chart source, ENC or GSHHG),
  built for the deployed course with the carried boat's draft (`vps/lab/app/orinassets.py`).
- **Boat profile:** the Lab's reviewed one from its volume (helm factor, approved polar cells,
  draft), with its version, for the boat the locked playbook was built with (its
  `boat_model.boat_id`; `DEPLOY_BOAT_ID`, no default, only when the bundle doesn't say). If
  that boat has no profile, nothing is sent for it (never another boat's) and the step is red.
- **Boat polar (#304):** that boat's own polar block (`shared/boat_polar.py`: envelope, per-sail
  curves, crossover table, speed guide), resolved from its profile's `polar_files` or inline ORC
  cert. A boat with no polar sends none and the step is red. The Pi engine's % of polar, targets
  and sail dial read the same block; nothing polar is baked into the engine image.
- **Grid checked first:** the Pi and the Orin derive the chart's grid from its box and cell size,
  require it to match the stated size and stay under 20 M cells, before anything is allocated.
- The Pi keeps them (`orin-assets.json` next to the engine store, atomic replace) and puts them
  in every re-route request. The Orin keeps nothing, so it can't hold an older chart or profile
  than the Pi's, and it needn't be on when the owner pushes.
- **Pre-race only.** The Pi refuses new ones while a race session is running ("Racing now. Not
  loaded."), with the same check and lock as the shore forecast plume. The ones already aboard
  stay in use.
- A push sends the pair whole. A part that couldn't be built (the shoreline didn't load) goes as
  null, so the Pi drops the older one, and the Deploy step shows red with the reason.
- The Deploy tab's boat check shows what the Pi holds: "re-route: chart for <course> · boat sr33
  <version>".
- The Orin uses the carried profile only if it is this boat's (`REROUTE_BOAT`), valid, and matches
  its version. Otherwise a copy put aboard by hand (`INGESTED_DIR/boats/`), and the result says
  so; with none, no re-route. Never the repo's bundled profile.

`prep_chart.py` prints the same chart from the Lab container, for a look or a test:

```bash
docker exec -i sr33-dev-lab-1 python - bayview-mackinac-2026 cove_island \
  < pi/orin/reroute/prep_chart.py > /tmp/chart.json
```

The file is LAND ONLY (`"kind": "land-v2"`): shoreline, shoals, rocks, with no pockets at the
marks (a pocket at a near-shore mark would clear that shore for every later leg; the Orin opens
the boat's pocket, and a mark's only with the Lab's signed override, each run). Files from older builds count as out
of date. The race's zones, island
disks and rounding-side barriers are rebuilt on the Orin from what's left of the course, so the
barrier of an island already rounded never blocks a later leg (pure Python, no shoreline data).
The Lab won't build a mask with no land in it (the shoreline didn't load); the Pi refuses one
not flagged open water; the Orin also refuses it ("Chart has no land in it. Route doesn't check
the shore."). The Deploy never flags open water; `prep_chart.py --open-water` can.

The boat is a new start point, so the run opens the Lab's usual start pocket (0.5 nm) around it in
the land mask before the race layer goes on: a boat close to shore is never boxed in by a
shoreline cell. At a mark the Orin never opens land itself (#242): a mark still to sail gets the
same land-only pocket only when the Lab signed a chart override for it. Those come from the frozen
playbook aboard (`safety.overrides`); the Pi sends them as the request's `overrides`, and only from
a playbook routed on this exact course (its course hash matches). No playbook, or another
course's: no mark pockets. Zones, island disks
and rounding barriers are never opened, for the boat or any mark, however close (the race layer
is built with `carve_waypoints=False`). If the boat is inside an exclusion zone or an island's
disk, the run doesn't route: "Boat is inside an exclusion zone. Re-route not run." (or "…inside an
island's keep-out…"). If a mark still to sail is inside one: "Mark <name> is inside a no-go zone.
Re-route not run."

Without a usable land file the run uses those race obstacles alone. Island disks are always
built for them, whatever the coastline source (under ENC the Lab leaves them to ENC land).

The chart also carries a fingerprint
of what it was built from: the course (marks, islands, rounding sides), the race's zones and the
no-go depth. The Orin checks it against the definition aboard. If the course was re-deployed since
(a new exclusion zone, a moved mark, another draft), the mask is not used: the run avoids the
current islands and zones only, and says "Chart is out of date. Route doesn't check the shore."
Push from Deploy after every course change; it rebuilds the chart. The mask must also cover what's left of
the course with the boat in it (padded 0.5°). If the boat has sailed outside it, the mask is not
used either: "Chart doesn't cover the boat. Route doesn't check the shore." The islands and zones
are then built over the wider area.

On the Pi, `/course/load` writes the definition to a temp file, saves the marks, then puts the
definition live, all under one lock (two loads never interleave, and `/reroute/run` reads the course
under it too). Each load gets a load id, stored with the marks and the definition; a definition is
only used with its own load. If any step fails it answers `loaded: false` ("Couldn't save the course. Try
again.") and drops the old definition. The stored definition carries a hash of the marks (names
and positions); the Pi only sends it to the Orin when that matches the marks the navigator holds.

## A course changed aboard (#406)

Offshore there is often no internet, so the crew can change the course on the iPad (the
Time-to-Mark detail, "Course rev …"): pick a mark, then **Skip to**, **Finish here** (a shortened
course; a gate becomes a finish line), **Port** / **Stbd** (the rounding side, islands too) or
**Undo change**. The second tap saves. The Pi keeps it (`POST /course/edit`,
`vps/agent/app/courserev.py`); it is the crew's own change, so it is taken while racing.

- **Revisions.** Every Deploy load is a course revision from the Lab; every change aboard is a
  new, higher one from the boat (`shared/courseedit.py`). The number never goes back, Undo
  included. A new Deploy starts the edits over. `GET /course/revision` says which is aboard.
- **What's kept.** The Lab's course stays aboard as the base; the course aboard is always the base
  with the list of edits applied. Edits name a mark by its place in the course AND its name, so
  lap 2's Windward is never lap 1's, and a stale edit is refused.
- **The navigator.** Skip moves the next mark. A shortened course rewrites the navigator's marks
  (the finish moves) and keeps the run on the mark it was on. A finish behind the boat is refused.
  Every change, Skip and its undo included, counts as a new course: older routes show as "for an
  old course" (a route made through skipped marks must never look current).
  Undo of a Skip puts the next mark back where it was, unless the boat has moved on from the
  skipped-to mark ("Boat has moved on. Next mark not changed.").
- **Power cuts.** An edit writes three stores in turn (navigator marks, load id, course record).
  Both records, the run before the edit and the next mark the edit sets (a Skip or its undo) go
  to a journal on disk first; the next read finishes the edit (the marks aboard
  are already the new ones) or puts the old course back, so the course record always pairs with
  the marks and the re-route never loses the zones and sides. Files are fsynced before rename.
- **The request** carries `revision` (`{number, at, origin, base}`) and, when there are edits,
  `base_definition` (the Lab's course). The chart overrides signed in the playbook are checked
  against the Lab's course.
- **The result** names it: `course_revision: {number, at, origin}` (null from a Pi before #406).
  The console's Route tile shows "Course rev 4 · changed aboard".
- **Land.** The chart's fingerprint is checked as before. If it is the Lab's course's, and the
  edits cover no new water (`courseedit.same_geography`: no point moved, no zone or island
  changed, only which marks are sailed and on which side), the mask is used: it is land only, the
  race layer is rebuilt from the edited course, and it must still cover what's left of the course.
  The result then says `chart.built_for_revision`. Edits that do cover new water (moving or adding
  marks and zones, a follow-up) get "Course changed aboard. Route doesn't check the shore." The
  Pi's GPS export decides the same way.

Not yet: moving or adding a mark or a zone on a map, and sending the boat's revision back to the
Lab (with a prompt when the Lab changed the course too).

## Measured on the Orin (2026-11-01)

Bayview Mackinac, Cove Island course, boat mid-race at 44.40N 81.85W (12 h into the plan), next mark
the Cove Island gate, then the finish. Same request, same GRIB files, same chart on both machines.

| | VPS | Orin |
|---|---|---|
| gfs + nam + hrrr, cached, warm (measured before NAM's retirement) | 6.4 s | 11–12 s |
| gfs + nam + hrrr, cached, first run (cold disk/imports) | — | 74 s |
| + ecmwf, cached | 9.7 s | 27–28 s |
| online, downloading all (gfs+nam+hrrr, 112 files) | 98 s | not run |
| peak memory, process + GRIB parser | 182 MB (291 MB with ecmwf) | 206 MB (330 MB with ecmwf) |
| route | 33.3 h, 181.3 nm, 2 tacks | identical (every point) |

Most of the Orin's time is the GRIB parser. The optimizer itself is ~6.5 s (VPS ~4.4 s).

## Install (owner, with his go — nothing here is installed by a script)

On the Orin, as `agent-c4`, from an up-to-date `~/Agent_C4` checkout. It uses the plume's venv
(`~/plume-venv`, same packages; see `pi/orin/plume/README.md`), so set that up first.

```bash
mkdir -p ~/c4-reroute
# the chart and the reviewed boat profile come with the Deploy push (see "Chart and boat profile")

# the boat this Orin re-routes (its boat profile id); the service won't start without it
sudo mkdir -p /etc/c4 && echo 'REROUTE_BOAT=<boat-id>' | sudo tee -a /etc/c4/reroute.env
sudo cp ~/Agent_C4/pi/systemd/c4-orin-reroute.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now c4-orin-reroute
journalctl -u c4-orin-reroute -n 20    # "listening on 10.10.10.2:8210; runs only when asked"
# then, from the Pi:  curl -s http://10.10.10.2:8210/status   → {"state": "idle", ...}
```

The Pi engine needs this build (the `/reroute` endpoints, `/reroute/assets`, and `/course/load`
keeping the definition). Push from the Lab's Deploy tab once after the engine update, so the
definition, the chart and the boat profile are aboard.

Remove: `sudo systemctl disable --now c4-orin-reroute`, delete the unit, `rm -rf ~/c4-reroute`.

## Settings (env, or `/etc/c4/reroute.env`)

| var | default | |
|---|---|---|
| `REROUTE_MODELS` | `gfs,hrrr,rrfs` | the Lab's default blend (NAM retired by NOAA 2026-11-03; RRFS replaced it). RRFS, like `icon,gem`, comes from Open-Meteo: online only, about 0.1-0.3 MB gzipped per run. Add `ecmwf` (+16 s on the Orin) |
| `REROUTE_BIND` / `REROUTE_PORT` | `10.10.10.2` / `8210` | the cable address |
| `REROUTE_ALLOW_FROM` | `10.10.10.1,127.0.0.1` | who may call it |
| `GRIB_CACHE` | `~/c4-plume/gribcache` | the plume's cache |
| `REROUTE_DIR` | `~/c4-reroute` | state, jobs, last result |
| `REROUTE_CHART_DIR` | `$REROUTE_DIR/chart` | only for a Pi from before the Deploy carried the chart: `<race_id>__<course_id>.json` |
| `REROUTE_BOAT` | required (no default) | boat profile id; missing → the service won't start; a carried profile for another boat isn't used |
| `REROUTE_DOWNLOAD_BUDGET_S` / `REROUTE_REQUEST_TIMEOUT_S` | `180` / `20` | downloads, when online |
| `REROUTE_API_TIMEOUT_S` | `60` | one ICON/GEM load, in all (capped by what's left of the budget) |
| `REROUTE_ROUTE_BUDGET_S` | `300` | optimizer time cap; a long course gets more (`ROUTE_BUDGET_REF_NM`, #483) |
| `REROUTE_JOB_TIMEOUT_S` | `600` | a run is killed after this, with its whole process group (job.py + its GRIB parser); no new run starts until that group is gone |
| `REROUTE_CURRENT` / `REROUTE_WAVES` | `0` / `0` | Water current / sea state, online only, from the source that covers the course (LMHOFS or HYCOM ESPC; GLWU or GFS-Wave, #308). Offline the route says "No current data: no internet." |
| Pi: `ORIN_REROUTE_URL` | `http://10.10.10.2:8210` | |

## Tests

`pi/orin/reroute/test_reroute.py` (Lab image): the weather rules, the remaining course, one full
offline run from a fixture GRIB, the job lifecycle (busy, done, error, too long), the HTTP API.
`vps/agent/test_orinroute.py`: the Pi side, including refusal with the Orin unreachable.
`vps/agent/test_orinassets.py` and `vps/lab/test_deploy_orin_assets.py`: the chart and boat
profile from the Deploy push (#139, #140).
`vps/lab/test_routerun.py`: the Lab's route is unchanged by the factoring. All run in `make ci`.

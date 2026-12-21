# C4 Performance Lab (cloud) — Lab-0 race ingestion + Lab-1 GRIB optimizer

The C4 Performance Lab is the between-races, frontier-model side of the project (strategy studio +
learning loop). **Lab-0** is its foundation: turn a race's published documents into a structured,
reusable **RaceDefinition** (from NOR + SI + **SER**) that feeds three consumers —

- the **optimizer / navigator**: course geometry (marks/gates/finish in WGS84), zones the route
  must respect, the scoring objective, and the fleet;
- the **race checklists** (`requirements`): the **comprehensive** set of things the boat must do or
  carry — safety/SER equipment, registration, navigation lights, the gate/finish procedures — each
  tagged with the phase + trigger it applies at. Pre-race items are the **prep checklist** the team
  works through; race-time items (`deliver_to_ipad=true`) are compiled into the playbook and
  **surfaced on the onboard console at the right moment** (nav lights at sunset; the GPS photo +
  displaying registration/sail numbers at the finish);
- the **rules / scoring layer** (`rules_profile`): rule modifications + scoring. The **RRS-41**
  carve-out (NOR §2.1(d)) is just *one* modification the race gate reads — comprehensive
  requirement-checking is the point, not RRS-41.

One ingestion, three consumers. Full design: `docs/ONBOARD_ENGINE_SCOPING.md` §4.7-6 and
`docs/RRS41_COMPLIANCE.md`.

## Dual input (required) + human review

Users ingest a race either way:
- **(a) auto-find** — give a race URL; the Lab crawls/fetches the NOR/SI/course/entry docs. Works
  for static-doc sites (e.g. `bycmack.com`).
- **(b) paste a link / upload a PDF** — for JS-rendered race hubs where a crawler can't reach the
  files (e.g. Mills Trophy on YachtScoring), the user supplies the direct PDF link or uploads it.

Either way, Opus extracts the RaceDefinition and a **mandatory human-review step** signs off the
geometry/rules before the definition is activated — a wrong waypoint is dangerous, and NOR/SI
coordinate formats vary. (Validator warnings flag the review items; see below.)

## Layout

- `shared/race_def.py` — the **schema** (dataclasses) + a dependency-free validator + a CLI.
  Coordinates are decimal degrees, WGS84 (matches the engine). `dm_to_dd()` documents the
  degrees-decimal-minutes → decimal-degrees conversion NORs use.
- `vps/lab/races/<race_id>.json` — extracted RaceDefinition instances.

Validate an instance:

```bash
python3 -m shared.race_def vps/lab/races/bayview_mackinac_2026.json
# errors block activation; warnings are the human-review items (e.g. null island coords)
```

## Race ingestion & review (Lab-0)

Dual input → Opus extraction → a **draft** RaceDefinition → human review → save:
- **Ingest** (Races tab): auto-find PDFs on a race page (`POST /api/ingest/discover`), paste
  direct links (`POST /api/ingest`), or upload PDFs (`POST /api/ingest/upload`); `app/extract.py`
  (its own chain, `ANTHROPIC_IMPORT_MODEL_CHAIN`, default Opus 5.5 → Fable 5.1, via
  `app/llm.complete_json`; every other Lab AI call stays on `ANTHROPIC_MODEL_CHAIN`) emits a schema-conformant draft —
  coordinates only when the docs state them (else `needs_review`), a comprehensive `requirements`
  checklist with race-time items flagged `deliver_to_ipad`, and the `rules_profile`. Drafts are
  always machine-extracted → **human review before use**.
- **How the documents reach the model** (2026-11-02): PDFs are sent as PDFs (the model sees tables
  and scanned pages) up to `LAB_PDF_MAX_PAGES` (100) / `LAB_PDF_MAX_BYTES` (32 MB) per ingest; past
  that, and for web pages, the pypdf/HTML text goes instead, shared fairly within
  `LAB_MAX_DOC_CHARS`. The reply is constrained to `extract.RACE_SCHEMA` (structured outputs,
  streamed), with a JSON check + one retry as backstop. Nothing is dropped silently: a link that
  won't download, a trimmed or unreadable document, or a PDF read only as text becomes the first
  "Check these" item in the review; failures come back as one plain sentence (what, and what to do).
- **Runs as a background job** (2026-11-02; same pattern as the Debrief): the page POSTs
  `/api/ingest/run` (URLs) or `/api/ingest/run/upload` (files) → `{job_id}`, then polls
  `/api/ingest/run/status?job_id=…` for a progress line ("Reading documents… / Building the course
  and the checklist… / Course done.") and finally the draft or the plain error. One ingest at a
  time (a second start gets a plain "already running"). A Lab restart mid-job answers "Ingest was
  interrupted. Run it again." The one-request `/api/ingest` + `/api/ingest/upload` stay for scripts.
- **Review + sign-off**: the Races tab renders an inline-editable review form (header, marks,
  requirements, rules & scoring, tracker, provenance) bound to the in-memory definition; **Save**
  (`POST /api/races`) persists to the `lab_ingested` volume (overrides the bundled seed) +
  re-validates; **Approve & sign off** (`POST /api/races/{id}/approve`) stamps `reviewed` and is
  refused while blocking errors remain. Library API: `GET /api/races[/{id}]`, `/validate`.
- **Course & Marks tab**: schematic + real map per course, editable marks, **Geocode** (Nominatim,
  human-confirmed), Save.
- **Weather stations** (Races tab card, #309): the observed-wind stations the playbook freezes for
  the boat. **Find stations** lists what every station source knows around the race's courses
  (`app/obsarea.finder`, `POST /api/races/{id}/stations/find`): curated list, METAR airports, NDBC
  buoys, nearest first, the automatic picks marked `auto` and ticked. **Add** takes one id
  (`/stations/lookup`), **Check live** says which reported wind in the last 3 h (`/stations/check`,
  the same probe the freeze uses), **Save picks** stores them (`POST /api/races/{id}/stations`).
  Stored on the race as `stations: {"picked": [{id, kind, lat, lon, name, source?}]}`; absent =
  automatic (#343's area lookup, unchanged), `picked: []` = none. Only that route changes it: a
  re-ingest or any other save keeps it (as with chart overrides). The playbook freeze and the
  station promises use the picks when present (still live-probed), so the boat needs no network to
  know them. Picked stations show as small purple dots on the Course & Marks map and the Gameplan
  route map. A new source (e.g. a UK buoy network) is one `StationSource` passed to
  `obsarea.register()`: it then shows in the finder, add-by-id and the automatic list with no UI
  change. The boat reads `metar`, `ndbc` and every ERDDAP network in `shared/erddap.py` live
  (`obsarea.READABLE_KINDS`); only those kinds are frozen. Any other new kind needs a reader aboard
  (`vps/agent/app/buoys.py`) before the freeze keeps it.
  Outside US water: **Irish buoys** (Marine Institute, kind `ie_buoy`) cover Irish waters. A buoy
  network on an ERDDAP server is a `shared.erddap.Network` (server, dataset, variables: what the
  boat reads, one call per network) wrapped in an `ErddapBuoySource(...)` in `app/obserddap.py`
  (label and coverage box: what the Lab finds). They feed the finder, venue skill, venue studies,
  and the frozen station list (live-probed with the boat's own query).
- **Course loader (homework→onboard)**: `shared.race_def.course_to_marks()` flattens a course
  (gates/finish → midpoints; un-geocoded marks skipped + reported) and `POST /course/load` (cloud
  agent AND onboard engine) writes + activates it.
- **Reference instance**: `races/bayview_mackinac_2026.json` (real 2026 NOR: Cove Island virtual
  gate, virtual GPS finish, both courses, ORC ToT, §2.1(d) carve-out, Appendix WP).
  **Still pending**: the **2026 SI is not posted (~July 2026)** — re-ingest when it lands
  (`bycmack.com/sis/`) for the exact start line, zones and procedural items; the full SER
  equipment list should be ingested completely before the prep checklist is relied on.

### Multi-model GRIB optimizer core (Lab-1)

`app/wind/` builds a real `WindField` from public weather models — `grib.py` downloads 10 m
UGRD/VGRD GRIB2 bbox subsets and parses them with cfgrib/eccodes (the eccodes pip wheel bundles
the binary; `python -m eccodes selfcheck` runs at build); `models.py` defines key-free sources
(**GFS / HRRR** via NOMADS GRIB-filter, **RRFS** via the Open-Meteo regrid (NAM's replacement,
#360), **GEFS** + **ECMWF-ENS** ensembles and **ECMWF / ICON / GEM** opt-in; default blend
gfs + hrrr + rrfs), each with its cadence / forecast-hour grid / lag-aware freshest-cycle
picker + cycle fallback; `windfield.py`'s `wind_at(lat,lon,epoch)` blends the models (weighted by
venue model skill, below) and reports the **model/ensemble SPREAD as a confidence** (models
disagree → sail conservatively). `optimizer.py` routes the course leg-by-leg (isochrone on
`polars.py`, the canonical ORC polars) → one optimal route + per-leg ETA/tacks/sail/wind + a
route confidence + a briefing that flags low-confidence legs. `POST /api/optimize` (a
background job — returns at once, poll `GET /api/optimize/status`; a slow weather source
used to 504 the old synchronous request at the gateway) + `GET /api/models` drive the
**Gameplan → Optimizer** tab; the `lab_gribcache` volume makes re-runs / ensemble members
cheap.
- **Study batch (#378):** the Gameplan's Study card (`web/study.js`, `app/study.py`,
  `POST /api/study`, polled on `/api/optimize/status` — same job slot as Optimize) routes the
  course many times, one thing changed per run: each model or ensemble run alone (with its cycle
  and blend weight), start offsets, boat speed %, wind speed %, wind shift °. 1 + the values on
  each axis, capped (default 24, hard 40). Weather, current, sea state and chart load once; each
  run is `routerun.run_course` on a view of that field. Table: finish, time vs baseline, side;
  rows within the tie threshold are a tie: the router check's spread on our own races applied to
  the baseline's time, capped at 3% and never under `study.TIE_MIN` (`valsuite.tie_for`, #418);
  5 min until 3 of our races are checked. The runs
  draw as a fan on the Gameplan map.
- **Degraded-field honesty:** a coverage gate + route-sanity guard flag `degraded` + warnings when
  the field is thin. There is no made-up wind (#203, #220): where no forecast reaches, the router
  borrows the nearest covered point's wind within `C4_FORECAST_FILL_NM` (10 nm) and says so ("Forecast
  gaps filled from nearby."; `wind_filled` per leg counts the path nodes and the closing board that
  borrowed); past that it doesn't sail there, and a leg that needs it comes back incomplete.
  Tunables `GRIB_MIN_FRAME_FRAC` / `GRIB_COVERAGE_MIN` / `GRIB_CYCLE_FALLBACK`.
- **Incomplete routes stop, never teleport (#31):** a leg that doesn't reach its mark (time budget
  out, or every heading blocked) ends the course there — `complete: false`, `incomplete` names the
  leg and how far short, `degraded: true`. `optimizer.incomplete_reason()` (that flag, or a path
  ending > 3 nm from the finish) is the one check the playbook (consensus retried then refused,
  per-model candidates dropped into `dropped_scenarios`, fan plays retried/skipped) and the
  debrief oracle (tactics half refused by name) use. The onboard re-router refuses the same way.
- **Route acceptance (#242):** every route carries `safety` = `{ok, problems, notes, overrides}`
  (`optimizer.route_safety`). It is `ok` only when land was checked over the whole route
  (shoreline loaded, the route inside the chart box), the ENC depth chart loaded (every cell that
  covers the box downloaded), every mark was reached, and every port/starboard mark and island was
  left on its side (a string test on the path). Depths are checked wherever an ENC depth area
  (DEPARE or DRGARE, deep or shallow) covers the water. NOAA ENC is US-only, so Canadian water has
  none: a leg through water no depth area covers is NOT refused (Cole's decision) but listed in
  `notes` (`no_depth`, with the legs), and the Lab shows "No depth data: check the paper chart."
  Depth grids fill water no chart covers (`app/geo/depthsrc.py`, #292): the Great Lakes grids by
  default; `DEPTH_GRIDS=default,etopo` adds NOAA's coarse ETOPO 2022 world grid (opt-in, one
  5-30 MB tile per 15 degrees, downloaded only for tiles a race touches). Its legs say "Depths from
  ETOPO world grid (coarse), not a chart: check the paper chart."
  Routing on Natural Earth / GSHHG alone (no ENC asked for) is still refused. A
  playbook bundle carries one verdict over its main route, options and route plays
  (`routesafety.bundle_verdict`); **freeze, lock-in, Deploy push and GPX refuse** unless it is ok, and
  so do bundles built before this check. Land is never opened for a route: a mark the chart puts on
  land or in shallow water stops the route at once. For a chart artefact the crew can record a
  **chart override** on that mark with one click, Override in the safety panel (#325:
  `POST /api/races/{id}/chart-override` {course_id, mark, remove?, by?, why?}; `by` defaults to
  "Lab", `why` is optional, `remove: true` removes it; a body with no `remove` and an empty `by`
  and `why` also removes, for a page from before #325). The panel offers Override only on a
  `blocked` problem with `override: true`: not on `unreached` (the router didn't get there; the mark
  is open water) nor on a mark in a race zone, an island disk, off the chart or already overridden.
  Every problem carries `fix` (what to click) and every refusal ends with what to do. It is saved in the course (`chart_overrides`), opens a pocket of
  water (`GEO_MARK_CARVE_NM`, land/shoal only, never zones or islands) at that mark, is listed in the
  bundle's `safety.overrides` (who, when, why) and signed with it. It never waives a problem.
- **Mark roundings (#52):** a port/starboard mark is rounded on a small circle
  (`ROUTE_ROUND_OFFSET_NM`): in at the inbound standoff, round the legal way, out at the exit standoff
  90° off the outbound leg. Before, the next leg started from the inbound standoff, and any turn over
  90° left the mark on the wrong side. The layline/overstand gate applies only within
  `ROUTE_OVERSTAND_RADIUS_NM` (1 nm) of the mark (#256): farther off it shut the channel up to the
  Mackinac finish in a NNE wind. The run layline commit compares the run layline (180° − run VMG TWA) with the angle off dead
  downwind (#65), and the beat commit keeps only headings the boat can sail (#257).
- **Parse crash isolation (`GRIB_ISOLATE_PARSE`, default ON):** cfgrib/eccodes can intermittently
  SEGFAULT (uncatchable), so the parse runs in a persistent child process (`_grib_parser.py`);
  a crash/hang respawns + retries, then skips the frame — a skipped frame, not a dead optimize.
  `pandas` stays pinned (an unpinned 3.0.x segfaulted under numpy in cfgrib's datetime decode).

### Obstacle avoidance (routing fidelity 2a)

`app/geo/` keeps the route off land — race-agnostic; three layers rasterize into one boolean mask
the isochrone prune queries: (1) a **global coastline** (`coastline.py`, fetched once to the
`lab_coastline` volume, clipped to the course bbox; **GSHHG full-res default**, Natural Earth
fallback — see the backstop section), (2) the race's `zones[]` (exclusion/hazard/TSS), (3) the
race's geocoded `island` marks buffered to disks (islands are obstacles to route around, not
waypoints). `optimize_course(avoid=True)` builds the field (cached by `cache_key` so same-course
scenarios share a mask); `POST /api/optimize` takes `avoid_land` (default true) and returns an
`obstacles` summary; the Gameplan map overlays coast/islands/zones. Rounding **side** is enforced
for islands that are marks of the race (2f below); plain hazards stay avoided either side.
Tunables `GEO_RES_DEG` / `GEO_ISLAND_NM` / `GEO_MARK_CARVE_NM`.
Outside the mask's box nothing was checked, so a step that leaves it counts as blocked (#258).
Each route step is checked against the mask exactly (`shared/gridwalk.py`: every cell the segment
touches, corners included; #145), the same walk the Pi's GPS export uses.
**A shoreline that doesn't load is never open water (#51):** the field is marked
`land = "failed"` (not cached, retried next run), the route comes back `degraded` with "Shoreline
didn't load…" as its first warning and `obstacles.land = "failed"`; the playbook and the Deploy
chart refuse to build. `obstacles.land` is `ok` / `failed` / `off` (avoid_land unchecked).

### Higher-res coastline backstop — GSHHG full-res

Natural Earth 1:10m is coarse: it omits sub-nm islands (it had **zero** islands across the whole
North Channel / Georgian Bay) and is imprecise at the shoreline. The global coastline (`coastline.py`)
now defaults to **GSHHG** (Global Self-consistent Hierarchical High-resolution Geography), full
resolution. Its hierarchy maps exactly onto our three roles — **L1 = land**, **L2 = lakes**,
**L3 = islands-in-lakes** (and L3 is precisely where the small Great-Lakes islands like Cove Island,
in Ontario, live) — so the existing fill logic (fill land → carve lakes → re-add islands) is
source-agnostic. GSHHG ships as shapefiles, so a prep-time `ogr2ogr -clipsrc <bbox>` (GDAL is already
in the lab image for ENC) clips each level to the course bbox into cached GeoJSON; the hot path stays
pure-python, exactly like `enc.py`. The 149 MB bundle is fetched + the chosen-res L1–L3 extracted once
to `lab_coastline`. Config: `COASTLINE_GLOBAL` (`gshhg` | `natural_earth`, default `gshhg`) and
`GSHHG_RES` (`f`|`h`|`i`|`l`|`c`, default `f`); GSHHG falls back to NE automatically if it can't be
fetched (no download / no ogr2ogr). It is the global backstop under **both** modes — it runs first in
ENC mode too, so US-only ENC's Canadian coverage gap (Cove Island, Manitoulin) is filled by GSHHG
rather than coarse NE. **Mask A/B-verified** on the Bayview Mackinac cove_island bbox: GSHHG blocks
**778 cells across 251 island clusters** NE leaves open + refines 663 cells where NE over-blocked
water; ENC mode still blocks Canadian Manitoulin with US draft-aware shoals intact; a live optimize
ran 42.4 h, coverage 1.0, reaching the finish.

### Map accuracy upgrade — NOAA ENC charts + BoatProfile + a real slippy map

The driving complaint was "the map is not accurate" (Natural Earth 1:10m misses the straits islands
and is imprecise at the shoreline). Three pieces fix it (all on `dev`, live at the test instance):

- **[A] NOAA ENC charts** (`app/geo/enc.py`). The authoritative US S-57 vector charts as a pluggable
  obstacle source, selected by `COASTLINE_SOURCE=enc` (default `natural_earth`; auto-falls-back if
  ENC isn't prepped / no egress). At PREP time `ogr2ogr` (GDAL S-57 driver) turns the covering ENC
  cells into cached GeoJSON on the `lab_enc` volume; the routing hot loop stays pure-python. Role
  layers: **LNDARE** (real land/island polygons), **DEPARE** filtered by the boat **safety depth**
  (= draft + under-keel margin) = real **shoal no-go**, **OBSTRN/UWTROC** = rocks/obstructions.
  the optimizer warms the cache automatically on first use. Verified on the real
  Bayview Mackinac course (65 land + 108 shoal + 157 rock polys in the straits — Natural Earth had
  zero straits islands). NOAA GIS export = non-navigational → planning data; verify vs the official
  chart. GDAL is a prep-time dep only.
- **[B] BoatProfile** (`shared/boat_profile.py`, `app/boats.py`). Race × boat are two dimensions; a
  boat's **draft** sets the ENC depth no-go. Canonical SI metres, UI enters/shows **feet**. SR33 =
  profile #1 (`boats/sr33.json`, draft 7 ft = 2.1336 m, margin 0.5 → no-go < 2.63 m). `GET/POST
  /api/boats` (list/get/save, `draft_ft` accepted) + `GET/POST /api/boats/active` (active boat +
  chart source, persisted in `app/labstate.py`). The Gameplan tab gains a boat selector + editable
  draft + a Charts toggle; the optimizer reads the **active boat's** draft. *Also fixes a real
  routing bug ENC surfaced:* a finish/mark set near shore is correctly flagged shoal/land, but you
  can't route AROUND your own destination → `build_for_course` carved a small navigable pocket
  (`GEO_MARK_CARVE_NM=0.5`) at each waypoint (since #242 only at a mark with a reviewed chart
  override, see route acceptance above). Without it the Mackinac finish was blocked and the
  router thrashed to 1406 nm / 148 tacks; with it the same ENC route is 278 nm / 6 tacks.
- **[C] GRIB-on-ENC slippy map** (`web/mapview.js`, Leaflet vendored in `web/vendor/`). The Gameplan
  route canvas is now a real **Leaflet** map — a layer stack [OSM basemap (+ OpenSeaMap seamarks) +
  ENC obstacle overlay (our shoal/rock/land polygons on a canvas) + GRIB **wind** overlay (arrows by
  TWS/TWD, **faded by confidence**) + route/marks]. A **forecast time slider** scrubs an embedded
  multi-time `wind_grid` (from `WindField.sample_grid`) and moves a boat marker along the route
  (time-synced wind). NOAA's ENC Online dynamic tiles are SCAMIN-gated / near-blank and the RNC
  raster service was sunset, so the authoritative chart layer is **our own extracted ENC polygons**
  (the same data the router uses) over OSM — robust, self-contained, no CDN/build step.

### Lab-2 branching playbook bundle (built)

The optimizer's one route → a small set of strategic **variants** + a crew decision-tree,
synthesized + **signed**, dropped onboard as the copilot's frozen homework. Two stages:

- **Lab-2a fan-out → variants** (`app/playbook.py`). The blended field gives one answer but the
  models disagree, so split the multi-model `WindField` into per-model sub-fields (each a "what if
  the wind follows THIS model" scenario — free, reuses the GRIB already downloaded), route the course
  through each + the blended consensus, and **cluster by which side of the first beat** each favors
  (left/middle/right of the rhumb). Variants carry `supported_by` models, `share` (agreement),
  total-hours + range, a representative route, and the **decision spread** (the time stakes between
  the side options). (Runs inside `POST /api/playbook/synthesize` — the fan has no separate
  endpoint since the v2 play library made synthesis the only consumer.)
- **Lab-2b synthesis → signed bundle** (`app/synthesis.py`). The synthesis model (the
  **Fable-primary → Opus-fallback chain**, `ANTHROPIC_MODEL_CHAIN`) writes, per variant, a
  crew-facing `summary` / `rationale` / `tradeoffs` and — most important — `what_flips_it`: the
  concrete **observable** trigger (a wind shift past a bearing relative to the first-beat rhumb,
  persistent vs oscillating) that flips the decision to another variant. Plus a `headline`, a
  `recommended` start default, and an ordered `decision_tree`. A **deterministic fallback** builds a
  valid bundle with no API key. The **`c4.playbook/v1`** schema is a *superset* of what the onboard
  copilot's `playbook.Playbook` reads (`race_id` + `variants[].id/summary/what_flips_it`) — so
  freezing one and posting it to the Pi engine's `/playbook/load` is the whole onboard wiring (the
  Pi passes it to the copilot and approves it; the copilot uses only an approved playbook).
  **Signing:** `sign_bundle()` hashes the canonical content (sha256 over the bundle minus its
  `signature`, sorted-key/no-space JSON) → tamper-evident "frozen at the gun"; the copilot recomputes
  the identical bytes (`playbook.verify_signature`), so a byte-for-byte bundle verifies. `pbstore.py`
  persists frozen bundles on the `lab_playbooks` volume (`/srv/playbooks`). Endpoints: `POST
  /api/playbook/synthesize` (draft) · `POST /api/playbook/freeze` (sign + persist) · `GET
  /api/playbooks[/{id}]` · `GET /api/playbooks/{id}/download` (the exact signed bytes — POST
  them to the Pi engine's `/playbook/load`, never copy them to the Orin). The **Gameplan tab** gains a "Synthesize branching playbook" panel: headline + recommended +
  stakes, per-variant cards (summary/why/tradeoffs/what-flips-it), the decision tree, and **Freeze &
  sign** → signature + download.
- **Verified end-to-end on the real Bayview Mackinac cove_island course** (live GFS+NAM+HRRR + Opus,
  ~2.5 min): a 3-way split (HRRR-left / NAM-middle / GFS-right), agreement 0.33, 252-min decision
  spread; Opus wrote specific rhumb-relative triggers; freeze → signed (sha256) → download → the
  onboard copilot loaded it, **verified the signature**, and emitted the LLM digest with each
  variant's flip trigger. UI Playwright-verified.

**Playbook v2 — the scenario-rich PLAY LIBRARY (Phases B–D shipped 2026-07-07/08; design
`docs/PLAYBOOK_V2.md`).** The v1 per-model side variants remain (compat), but the bundle
(`c4.playbook/v2`) now carries **plays** — named scenarios with machine-checkable detection
predicates + a pre-computed response + frontier-authored narrative. **External** plays route the
course through transformed views of the same field (±10/20° rotations, ×0.75/1.25 pressure,
front early/late, heavier sea state — priority ordered by the nominal's point-of-sail profile);
a scenario whose route sticks to the nominal is recorded as **robustness evidence**, not a play.
**Internal** plays answer the boat/crew departing the plan: **pace re-routes** from each
intermediate mark at ±2 h/+4 h (predicates percentile-framed off the venue's fleet-normal stats —
frozen into the bundle from the retro archive), **gear-loss re-runs** (a kite removed from the
inventory, envelope rebuilt over the remaining sails, crew-armed predicate), **sail-guidance
calls** (crossover scan per nominal leg from the frozen boat model — guidance, no new track), a
**low-maneuver variant** (maneuver prune-costs ×3–5, honest ETA delta — conserve a tired crew),
and a **rejoin-vs-continue tabulation** (per-leg off-track positions at the venue commit-band XTE:
is sailing back to the line faster than pressing on? — a guidance play carrying the table). The
bundle also states the **corridor verdict** (geometry vs execution — is the lateral decision worth
real time?) from the scenario fan's spread. Synthesis model chain: Fable primary, Opus fallback,
deterministic seeds below both. The onboard **matcher** (Phase D, shipped) arms plays against live
signals on the engine (`GET /plays`; crew sail-state, polar_pct, leg gating, buoy
corroborators) and the copilot ranks Tier-2 `play_matches` — see CLAUDE.md.

### Routing fidelity 2b — per-leg sail plan + reviewable boat sail model (built)

The optimizer routes on the Best-Performance polar envelope (= the max-over-sails speed, so the
route's speed is already sail-optimal) but didn't say WHICH sail. 2b attaches that and makes the boat
sail model reviewable + part of the frozen homework:

- **`vps/db/seed/sr33_crossovers.json`** — the per-TWS sail crossover bands (optimal sail by TWA: J1
  upwind → A3 reaching → S1 running), precomputed from the ORC cert by
  `vps/agent/knowledge/build_speed_guide.py::write_crossovers` (reuses the existing `optimal_sail()`).
  Regenerate with the guide/seed after a cert update.
- **`app/sailplan.py`** loads it: `optimal_sail(tws,twa)` (clamped so an upwind beat's sub-close-hauled
  *direct* TWA still maps to the up sail), `crossovers(tws)`, `model()`.
- **`app/optimizer.py`** adds `sail` to each leg (TWS/TWA already in scope at the leg midpoint) + a
  route-level `sail_plan` (the peel sequence). These flow into the playbook variants for free.
- **`app/synthesis.py`** adds a **`boat_model`** block to the bundle (the crossover table + polar
  source + active-boat draft) so the reviewed boat model is **frozen into the signed homework and
  loaded onto the copilot** (`pi/orin/copilot/playbook.py` surfaces it + the per-variant sail plan in
  its LLM digest; `/health` reports `sail_inventory`).
- **Jib change-downs by TWS (J1/J2/J3).** The ORC cert rates only ONE headsail (the speed-optimal
  J1), so J2/J3 — the same upwind slot, smaller jibs for a building breeze — aren't in the polar. The
  `BoatProfile` carries an editable **`jib_crossovers`** (TWS bands; SR33 = J1<14 / J2 14–20 / J3>20
  kn, crew/sailmaker thresholds, **not** from the cert). `sailplan.optimal_sail(tws,twa,jib_crossovers)`
  specialises the upwind jib by TWS; the active boat's bands thread through `optimize_course` →
  `build_playbook` → `synthesize` → the bundle's `boat_model`. The copilot digest surfaces them
  ("Upwind jib by wind: J1 <14; J2 14–20; J3 20+"). `crossovers_specialized()` relabels the upwind
  band of **each TWS row** to the real jib for that wind (each row is one TWS, so it's exact) — so the
  crossover chart itself shows J1 (light) → J2 (mid) → J3 (heavy), not just the cert's single J1.
- **Retired by #544 (the sail chart is the only sail chart):** the jib change-downs and the Code 0
  band are now read off the sail chart (`boats.chart_sail_settings`: each jib shape's TWS range, the
  Code 0 shape's ranges), never edited on their own. The playbook freezes them from the chart it
  routed on, in the same `boat_model` keys; Deploy fills the carried profile's from the chart that
  goes aboard. `GET /api/crossovers` and `POST /api/boats/jib-crossovers` answer 410;
  `POST /api/boats/sail-config` edits the reef points only (a `code0` body is 410). The Boat page's
  card reads `GET /api/boat-model` (the chart, read only). The text below is the history.
- **Review UI:** the Gameplan tab's "Review boat model — polars & sail crossovers" panel shows the
  upwind jib change-downs (editable TWS thresholds → `POST /api/boats/jib-crossovers`), the per-TWA×TWS
  crossover bands (color-coded sails over a 0–180° axis), and the polar grid (TWS × TWA → target
  boatspeed) — exactly what gets loaded onto the copilot, reviewable before lock-in. Endpoints
  `GET /api/crossovers` + `/api/polars`; the optimizer leg table gains a Sail column + a sail-plan strip.

**Code 0 + mainsail reef points (2026-07-07):** two more crew-config overlays in the same
J2/J3 discipline (the cert rates neither; labels only — routing speed stays the rated envelope).
`BoatProfile.code0` = the light-air reacher band {enabled, tws_max, twa_min, twa_max}: inside it
the C0 OWNS the sail call whatever cert sail it overlaps (leaving the band to a kite is a real
modeled peel; C0↔jib relabels are free — they share the J1 curve). `BoatProfile.main_reefs` =
{r1_tws_kn (depower once the breeze is up), r1_a3_slot_tws_kn (a LOWER threshold with the A3 up —
reef 1 opens the slot between the kite and the main)}; reefs DECORATE the call (leg `reef`/
`reef_why`, ▽R1 badge in the leg table + CSV). Both editable in the shared boat-model card
(Learnings + Gameplan) → `POST /api/boats/sail-config`; the crossover chart carves C0 zones out of
the light rows (`sailplan.crossovers_specialized`); frozen into the bundle `boat_model` → the
copilot digest states the band + reef reminders; the sail-guidance play scan is config-aware (an
kite→C0 "breeze dies" play) + `_reef_guidance_plays` pre-authors the depower + A3-slot calls
(predicates via INTERNAL_DETECT sail_guidance; the slot play requires hoisted A3). Also fixed in
passing: the play scan's `_POS_TWA` used upwind/reaching/downwind but legs say beat/reach/run —
every scan silently used TWA 100 (now mapped correctly). Tests `test_sail_config.py`.

### Routing fidelity 2e — finish/mark over-tack ("scramble") fixes

A real `cove_island` run whose finish leg was a light-air beat came back as a degenerate zig-zag
(dozens of tiny tacks, ~3x oversail, ~2x slow). Structural in the isochrone `route_leg`: the 2c tack
penalty was a per-step haircut (not cumulative), the prune buckets by bearing-from-leg-start so the
two tacks never eliminate each other, and nothing committed the boat to a layline near the mark. Three
env-flagged fixes (all default ON):
- **`ROUTE_LAYLINE_COMMIT`** — within `ROUTE_LAYLINE_COMMIT_NM` (10 nm) of the mark, once a node can lay
  it (bears > the VMG half-angle `_vmg_twa()` off the LOCAL wind axis) drop the opposite-tack headings so
  it fetches the layline; re-checked each generation (a shift re-opens it), final-approach-only so the
  strategic side choice is kept farther out.
- **`ROUTE_TACK_CUMULATIVE`** — the tack cost accrues into a per-path penalty `pen` (+ node ETA); the
  prune ranks by `rng_eff = rng − pen`, so repeated alternation truly loses ground (not a ~5% nudge).
- **`ROUTE_MARK_POS_PRUNE`** — within `ROUTE_MARK_PRUNE_NM` (6 nm) of the mark, bucket the prune by
  POSITION (`ROUTE_MARK_PRUNE_CELL_NM` ≈0.25 nm cell) not bearing-from-start, so near-colocated
  opposite-tack nodes compete and the least-tacked wins.

A/B against ONE frozen GFS+NAM+HRRR field (the reported Jun-29 19:00Z case): baseline finish 27 tacks /
2.7x / 83 h → #2 alone **0 tacks / 1.1x / 40 h**, #3 alone **0 tacks / 1.1x / 40 h** (each kills it
independently; #1 is the clean-layline finisher for genuine-beat finishes). Anti-under-tack guarded:
a steady dead-upwind leg still tacks the minimum and reaches (`test_routing_2e.py`; 2c/2d still green).
Also fixed the per-leg tack **counter**: it classified tack-side off a frozen leg-start wind, so on a
clocking leg it mis-counts in either direction (on the frozen baseline it UNDER-counted, 135 vs 173 real
maneuvers, and would have shown the clean route as a false "0 tacks" vs the real 3). Now each segment is
classified against the wind LOCAL to where/when it's sailed → the true tacks-up/gybes-down tally
(metric-only; route geometry unchanged).

### Mark-approach loops fix — adaptive endgame step + monotone progress gate

The 2e fixes killed the tiny-tack staircase; a second, larger-scale failure survived them: in
**light ROTATING air** (~4 kn) the finish approach could draw big **self-crossing loops** around the
mark (user report 2026-07-07). Profiled root cause: `route_leg`'s time step is sized to the **leg**
(`direct/40`, so a 120 nm leg steps ~1 h ≈ 4 nm in light air) — once the boat is a couple of nm from
a dead-upwind mark **every step overshoots**, and the search can only orbit the mark in quantized
hops until one happens to land close (repro: reached 2.2 nm out, then 2.8 h of orbiting). Two fixes,
both env-flagged default ON:
- **Adaptive ENDGAME step (`ROUTE_ENDGAME_DT`)** — each generation's dt shrinks as the frontier
  nears the mark (`gen_dt = min(dt_h, max(ROUTE_ENDGAME_DT_MIN=0.15 h, d_best/ROUTE_ENDGAME_DIV=16))`),
  so the final approach is solved at fine resolution and the closing board fetches the mark via the
  direct-lay shortcut (which keeps the FULL dt window — it is exact). On the repro the route also
  arrived **1.8 h sooner**: the orbiting cost real time, not just aesthetics.
- **MONOTONE progress gate (`ROUTE_MONOTONE`)** — a candidate is rejected once it gives back more
  than `ROUTE_BACKTRACK_NM` (5 nm) of its own path's best distance-to-mark (each node carries
  `dmin`). A node whose whole fan is monotone-blocked is re-expanded with the gate OFF — a per-node
  **fail-open** mirroring the cone-gate reopen — so obstacle detours and being swept backward by a
  foul current never strand the search. This is the scale backstop: a benign single crossing (a
  shift-tack "bowtie" that never gives back ground) is legal sailing; multi-mile orbits are not.

Surfacing: `_leg_self_crossings()` counts self-intersections **per leg** (crossing an *earlier* leg
at a rounding is normal W/L course geometry) and appends a route `warnings` entry if a leg still
crosses itself — a looping route can never again reach the crew silently. Locked by
`test_routing_monotone.py` (rotating-air no-crossing across 4 field shapes, VMG behavior unchanged,
obstacle detour intact, foul-current fail-open, the sanity tell) + the full 2c/2d/2e/2f/2g/realized/
windwater/currents/scramble regression suite + real-field sweeps (3 start epochs × auto/fast × the
UI's ENC+draft obstacle mask — all clean, ETAs same-or-better).

### Routing fidelity 2f — island rounding-side enforcement

Obstacle avoidance (2a) keeps the route off islands but on EITHER side; a race often designates an
island as a mark ("leave Bois Blanc to port / Duck Islands to starboard") and that side was discarded
(`course_to_marks`/`course_sides` drop all `type:"island"` marks). **We enforce a side only when
the island is a MARK OF THE RACE** — its `rounding` is `port`/`starboard`; a plain hazard
(`rounding:"none"`) stays avoided either side. Mechanism = a **wrong-side barrier** in the mask
(`geo/obstacles.py`): `_island_rounding_marks()` finds the island's leg (transit bearing prev-nav →
next-nav, islands skipped, gate/finish→midpoints); `_fill_wrong_side_barrier()` blocks the illegal side
(perpendicular wall within |along| ≤ radius + `ROUTE_ROUNDSIDE_BAND_NM`) so only the legal hand is open.
Source-independent (ENC or GSHHG/NE), applied after any override pocket; provenance →
`obstacles.geometry.rounding_barriers`, drawn as a P/S marker on the Gameplan map. Verified
(`test_routing_2f.py`): scoping (hazard island gets no side), a controlled open-water flip (natural
route takes the wrong side → barrier flips it, both port and starboard, still reaching the mark), and
the real cove_island Duck/BoisBlanc barriers (legal open, illegal blocked). Tunables
`ROUTE_ROUNDSIDE_ISLANDS` (default ON) / `ROUTE_ROUNDSIDE_BAND_NM`.
- **One mask per leg (#141):** each leg routes on its own mask (`geo.build_leg_fields`): land, zones
  and island disks on every leg, an island's barrier only on the leg that rounds it. One course-wide
  mask with every barrier walled off a course that passes the same island twice, once each way. The
  base (no barriers) is cached once per course; a leg that rounds an island adds one cached copy
  (LRU, `GEO_FIELD_CACHE_MAX`, default 24 masks). The optimizer, the playbook's scenario fan, pace
  plays (`from_mark`), the rejoin table and the play-route downsample all use it. See
  `test_leg_obstacles.py`.
- **Crew-facing roundings summary:** the route enforces island sides but didn't *tell* the crew, so
  `race_def.marks_with_side()` lists the ordered required sides for all marks (nav + islands + gates),
  the optimize result carries `roundings`, and the briefing states them ("leave Duck Islands to
  starboard, Bois Blanc to port"). See `test_roundings.py`.

### Routing fidelity 2g — sail-aware routing (per-sail polars + a peel cost)

2b attached a per-leg sail LABEL but the optimizer still routed on the Best-Performance *envelope*
(the max-over-sails speed) and peeled for free — so a route could thrash sails across a crossover at
zero cost, and the sail plan was a post-hoc per-leg guess. 2g makes the sail a first-class part of the
isochrone search:
- **Per-sail polars.** `build_speed_guide.py` now also emits `vps/db/seed/sr33_sail_polars.json` — the
  speed of EACH carried sail (J1/A3/S1 — the cert-rated A2 is not aboard) across its rated TWA domain, not just the envelope.
  The boat profile names it (`polar_files.sail_polars`, found in `BOAT_DATA_DIR`; see
  `shared/boat_polar.py`, #303) and `polars.sail_polars(boat_polar)` reads it from the boat's polar
  block; none (a cert-only boat) → the optimizer routes on the envelope exactly as before.
- **Sail in the node state + hold-vs-peel.** `route_leg` carries the current sail; per step `sail_step`
  HOLDS it (at its OWN, slower-off-optimal per-sail speed) until it's `ROUTE_PEEL_HOLD_TOL` (6%) off the
  envelope-optimal sail, then PEELS to the optimal sail at full speed. A peel costs `ROUTE_PEEL_COST_S`
  (90 s, honest ETA) + a one-off `ROUTE_PEEL_PRUNE_S` prune penalty (mirrors the cumulative tack cost),
  so the isochrone disfavors a course that needs an extra peel — the route peels only when it pays. A
  kite is `0` outside its rated TWA domain (you can't fly it hard upwind → a forced peel); a jib
  change-down (J1→J2/J3) shares the J1 curve, so it's a free relabel, not a routing peel.
- **Continuity + a real sail plan.** The carried sail threads across marks (`start_sail`), so a peel at
  a rounding counts once; the route's `sail_plan` is rebuilt from the isochrone's own sail track (where
  it actually peeled), and the result carries per-leg `peels` + `total_peels`. The Gameplan cockpit
  shows a *sail peels* stat + a per-leg peel badge + a peels column in the CSV; the briefing states the
  real sail plan + peel count.

Env-flagged `ROUTE_SAIL_AWARE` (default ON) for A/B; off ⇒ envelope routing, geometry byte-identical.
Verified `test_routing_2g.py`: per-sail load + domain gate (kite infeasible upwind), carrying the wrong
sail into a leg peels to the right one (jib→kite on a run, kite→jib on a beat), a within-tolerance
sub-optimal sail is HELD (no thrash), SAIL_AWARE off reproduces the envelope baseline exactly, and
starting on the optimal sail adds no peel. End-to-end on the real cove_island course: `S1 → J1`, one
peel (the post-hoc labeler's spurious A3 transient correctly not flown).

### Realized (achievable) speed — helm-skill factor + sea state (routing fidelity 2d-d, phase 1)

The ORC polar is a FLAT-WATER, perfectly-sailed target; the boat never quite makes it. The optimizer
now routes on **realized** speed = `polar × helm_factor × wave_factor(hs, twa)`, so ETAs are achievable
(not theoretical) and the gap to the polar is a coaching number — the fuzzy-adherence baseline the whole
design hinges on.
- **Helm-skill factor** — a `BoatProfile.helm_factor` (0–1, default 1.0 = sails the book), editable in
  the Gameplan boat panel (`Helm %`); the Lab-4 learning loop can refine it from real tracks.
- **Sea state** — a `WaveField` seam (`vps/lab/app/wave.py`) parallel to the wind/current fields:
  `wave_at(lat,lon,epoch) → hs_m`. Phase 1 ships the seam (`ZeroWave` default — no behaviour change —
  + `ConstantWave` for tests / a `WAVES_CONST_HS` what-if). The degradation MODEL (`optimizer._wave_factor`)
  is source-agnostic and **deliberately CONSERVATIVE** (under-correcting beats distorting the route on an
  uncalibrated guess): a low-Hs **deadband** (`ROUTE_WAVE_HS_DEADBAND`=0.5 m — small chop costs nothing,
  so ripples never perturb the route), then a gentle slope on the *excess* Hs scaled by point of sail — a
  head sea slows most (`ROUTE_WAVE_K_UP`=0.04/m → ~6% at 2 m), a following sea least
  (`ROUTE_WAVE_K_DOWN`=0.01/m), capped by `ROUTE_WAVE_FLOOR`=0.6. Coefficients are PRIORS to be calibrated
  from the boat's realized-polar archive (Lab-4), not trusted as-is. **Phase 2 wires the real provider
  — `GLWUWave`:** NOAA GLWU (Great Lakes WAVEWATCH III) `HTSGW` (cfgrib `swh`) from the gridded 2.5 km
  `grlc_2p5km` product via the NOMADS GRIB-filter (the wind-model machinery, not THREDDS/unstructured) —
  one bbox download = every forecast hour (anl + hourly to ~149 h, 01/07/13/19Z cycles); curvilinear
  nearest-in-space + linear-in-time; the cfgrib parse runs in an isolated subprocess; outside the
  Great-Lakes domain / any miss → `ZeroWave`. `realized.wave_source` = `glwu`.
- **Threaded everywhere** like currents: the main optimize, the per-model fan, and the playbook
  consensus + every variant. The result carries a `realized` roll-up (`realized_pct`, `helm_factor`,
  `sea_state_hs_mean`) + per-leg `realized_factor`; the cockpit shows a *realized %* stat, and the
  briefing states "routing at ~N% of the flat-water polar (helm X%, sea state ~Y m)".
- **Per-run opt-out:** the optimize/playbook endpoints take `use_waves` (the Gameplan **"Sea-state
  (waves)"** checkbox, default on) → uncheck for pure flat-water (polar) routing; the helm factor still
  applies (crew efficiency, not waves).
- **Map overlay:** the Hs field is drawn on the slippy map as a shaded **heatmap** (`mapview.js`
  `drawWaves`, calm-teal→rough-red ramp, low opacity, UNDER the wind/current arrows so they stay
  legible), scrubbed by the same forecast slider. Fed by `result.wave_grid` (Hs on the same bbox/times
  as the wind/current grids via `WaveField.sample_grid`, emitted by `routerun.wave_grid` only when peak Hs ≥
  `WAVE_GRID_MIN_HS`=0.25 m). A **"Sea state"** layer toggle (default OFF) + an Hs legend join the
  Control Center.

Env-flagged + default no-op (helm 1.0 + flat water ⇒ geometry/ETA byte-identical to baseline). Verified
`test_routing_realized.py` (wave factor shape + deadband + point-of-sail scaling + floor, helm slows the
ETA and is reported, sea state degrades a beat more than a run, default == baseline) + `test_routing_waves.py`
(GLWUWave nearest + time-blend + NaN-land/out-of-grid → flat + peak + cycle-picker/URL + non-GL reject)
+ LIVE on the real Bayview Mackinac cove_island (GLWU 19Z, ~25 frames, ~0.4–0.8 m Hs, `realized` carries
`wave_source:glwu`). Tunables `ROUTE_WAVE_HS_DEADBAND` / `ROUTE_WAVE_K_UP` /
`ROUTE_WAVE_K_REACH` / `ROUTE_WAVE_K_DOWN` / `ROUTE_WAVE_FLOOR` / `WAVES_ENABLED` / `WAVES_CONST_HS` +
per-run `use_waves` + the GLWU `WAVES_STEP_H` / `WAVES_MAX_SLICES` / `WAVES_FETCH_TIMEOUT` /
`WAVES_PARSE_TIMEOUT` / `WAVES_CYCLE_LAG_H` / `WAVES_CYCLE_FALLBACKS` / `WAVES_GLWU_PRODUCT` knobs.

## Debrief — actual-track ingestion (helm vs optimal, Lab-4 enrichment)

The judge loop (`app/judge.py`) re-routes the course on the wind that actually blew (the ORACLE) and
measures plan-vs-foresight regret. `app/track.py` adds the boat's **real sailed track**, scored against
that oracle line — the perflab §5 fuzzy-adherence metrics (time behind optimal, oversail %, XTE off the
optimal route, the first-beat side the boat actually WORKED, and % of the flat-water polar the helm
achieved from the realized wind). The boat never sails the optimal line exactly, so these are coaching
deltas, never pass/fail; the Opus critique separates tactical vs helm-execution vs conditions/luck, and
self-flags non-physical readings (>100% polar ≈ current/soft rating; boat "faster than oracle" ≈
oracle-window mismatch). Two inputs:
- **GPX upload** (`POST /api/debrief/track/upload?race_id=`, multipart) — the certain, offline path:
  export the track from Expedition / a Vakaros / the instruments / a phone. Namespace-agnostic trkpt
  parse; sog/cog derived between fixes.
- **YB our-boat** (`POST /api/debrief/track/fetch {race_id, boat}`) — auto-fetch our boat's full sailed
  track from the permitted public YB tracker. The JSON GetPositions feed carries only the LATEST fix;
  the full track is the delta-encoded **AllPositions3** binary, decoded by `_decode_allpositions3`
  (format reverse-engineered + verified — see the YB-format reference). Our boat is identified by
  matching a decoded block's latest fix to its GetPositions fix (self-validating), falling back to the
  RaceSetup team index. Shore-side debrief use of a public tracker is always fine (the in-race
  onboard-use gate `rules_profile.tracker_permitted` is separate).
One stored track per race (`_track_<race_id>.json` on the ingested volume, `_`-prefixed so the race
library skips it); `GET /api/debrief/track` returns a lightweight polyline + status, `POST
/api/debrief/track/clear` removes it. The Debrief tab gains a **Boat track** card (upload / fetch /
remove) and a **Helm vs optimal** scorecard; `judge.run_judge` fills the report's `actual_track` slot
and feeds it to the critique. Verified `test_routing_track.py` (synthetic AllPositions3 round-trip +
two-team resync + GPX + scoring math + caveats) + a LIVE decode of the real bayviewmack2025 feed
(Illuminati Port Huron→Mackinac) + end-to-end (GPX upload → judge → scorecard, Playwright UI).
Tunables `TRACK_YB_TIMEOUT_S`.

### Replay + strip chart (#373, #374)

A **Replay** button on any recording row with a stored track opens one card (`web/replay.js`,
`app/replay.py`): a map with our track, the fleet, the course and the day's wind, a strip chart of the
logged channels underneath, and one time cursor for both (slider, ▶ at 1–300×, tap the chart, or tap our
track on the map). Up to 4 markers: 1–2 are window A, 3–4 window B; each shows mean ± SD per channel and
B − A. Window A saves as a named 2–5 min **test** (stats worked out on the server).
- Our track: the stored debrief track. The fleet: the retro archive (Fleet retro: YB or a fleet file),
  clipped to the recording ±1 h. Wind: **Load wind** builds the judge's oracle wind over the track's area
  and hours and keeps it (`POST /api/debrief/replay/wind`, a background job).
- Channels: a boat-log recording reads the agent's `GET /racelog/channels` (BSP, TWS, TWA, TWD, heel,
  HDG, SOG/COG, AWS/AWA; averaged per second in the database, best source per second, then per step);
  VMG and % of polar are added in the Lab
  against the session's boat. A GPX/YB track, or an unreachable boat log, falls back to the track's own
  fixes and says so.
- Faulty stretches (the trust sweep's danger intervals) are grey on the chart and left out of every
  mean/SD, the scorer's rule; a step that only partly overlaps one counts as faulty.
- Stored per recording in `_replay_<race>[__<recording>].json` next to the track: `{wind_grid, tests}`.
  Routes: `GET /api/debrief/replay`, `GET /api/debrief/replay/channels`, `POST /api/debrief/replay/tests`
  (+ `/delete`), `POST /api/debrief/replay/wind` (+ `GET .../wind/status`).

## Fleet roster auto-import — public entry list (YB) + ORC handicaps

The fleet roster (competitor names + ORC handicaps — the corrected-time tactics homework) used to be
hand-entered. Both halves are public, so `app/fleetimport.py` automates them:
- **Entry list (who's racing) — two sources:**
  - **the YB tracker `RaceSetup`** (the same feed we decode for the boat track): per-team name, sail
    number, owner/skipper, model → the roster identities, in one fetch (reuses the race's `tracker` block).
  - **the regatta website** — for the many races with no YB tracker:
    - **YachtScoring** (the dominant platform — JS-rendered, so a plain fetch gets only an "enable
      JavaScript" shell): pulled DIRECTLY from its public data API
      (`api.yachtscoring.com/v1/public/event/<id>/boats`, paginated JSON — `roster_from_yachtscoring`),
      the event id parsed from a `yachtscoring.com/emenu/<id>` or `?eID=<id>` URL. name + sailPrefix/
      sailNumber + design + owner{firstName,lastName} + split{splitClassName}.
    - **other sites**: fetch the URL (static HTML/PDF) or **paste the entry-list text** / **upload the
      PDF**, and Opus extracts {boat, sail, owner, class, division} (reuses the Lab-0 `extract`
      machinery — `text_from_url`/`pdf_text`, same dual-input pattern as NOR/SI). A JS-rendered page a
      fetch can't read returns nothing → the note tells the user to paste the text or upload the PDF.
- **Handicaps = the ORC public certificate DB** (`data.orc.org/public/WPub.dll?action=DownRMS&
  CountryId=<cc>&ext=json`, decoded utf-8-sig, cached `ORC_CACHE_TTL_S`): every active national cert
  with GPH + ToT/ToD coefficients, incl. race-specific columns. **Which column the race scores on is
  in the race definition** (`rules_profile.scoring.rating_system` / `rating_column` /
  `course_columns`, extracted from the NOR/SI, confirmed in Rules). No column named → `rating` stays
  empty and the roster says "Rating column unknown: pick one" (#311). Countries searched: the Fleet
  tab box, else `scoring.rating_countries`, else the venue country + entrants' sail prefixes. Rating
  feeds sit behind `app/ratings.py` (ORC registered; PHRF/IRC get a plain "no feed yet").
  Every imported number carries the column it was read off (`rating_col` / `tod_col`; typed ones
  are tagged `manual`). Every save, the migration CLI and `fleet_blob` clear imported numbers that
  are not off their boat's course column now; untagged ORC imports from before tags are cleared
  unless the migration tags them. Set the fields on a saved race:
  `python -m app.ratings set <race.json> --system ORC --course ID=TOT[/TOD] [--legacy-col C] [--dry-run]`.
  Matched to the entry list by **sail number → yacht name**; each entry gets a match badge, unmatched
  boats keep their identity for hand-entry.
`POST /api/fleet/import {race_id, source: yb|both|website|orc, country?, course_id?, url?, text?}` (+
`POST /api/fleet/import/upload` multipart for an entry-list PDF) returns a DRAFT roster (with match
stats + an unmatched list) — the human reviews/edits it in the Fleet tab and Saves via `POST /api/races`
(nothing auto-committed, same as all Lab ingestion). `FleetEntry` gained `sail` + `source`. The Fleet tab
gains an **Auto-import** card — YB entry list (+ORC), regatta-website URL / paste / PDF (+ORC),
ORC-enrich, country. The roster shows a read-only **"fleet at a glance"** view (boat · sail · class ·
division · rating/GPH, with a coverage summary + a flag on any boat missing a handicap) with the
editable grid in a collapsible "Edit roster"; a prominent banner reports each import's result/failure
(e.g. a JS-rendered page → "paste the text or upload the PDF"), and a **saved / unsaved-draft** indicator
makes clear an import is only a draft until **Save roster** (the common confusion — an import populates
the browser, Save persists it). Verified `test_fleet_import.py` (YB + website entry parse,
sail/name ORC match, race-specific column, unmatched + JS-rendered-empty fallback) + LIVE (real
bayviewmack2025: 108 YB entries, 58 ORC-matched against 653 USA certs; the rest flagged — 2025 certs have
lapsed, the live 2026 race will match better). A dormant race (2026 not yet published) degrades
gracefully to a "paste the entry list" note.

## Lab-4 learning loop — ongoing performance archive + HUMAN-APPROVED boat-model refinement

`app/learning.py` closes the loop: turn the accumulating debrief record into a better boat model,
with a person signing off on every change. Two parts:
- **Ongoing archive (SQLite, `lab_learning` volume, `LEARNING_DB`).** Every debrief run is persisted
  (`judge.run_judge` → `archive_debrief`): the regret + helm-vs-optimal metrics, the observed-vs-polar
  **performance bins** (snapped to the ORC cert's own (TWS,TWA) grid so they line up 1:1 with the cells
  the optimizer samples), and a slim report JSON. Race performance is kept across the season for review.
  Tables: `debriefs`, `perf_bins`, `proposals`. Pure-stdlib `sqlite3`, no new deps.
- **Refinement proposals (PROPOSE → human REVIEW → APPROVE/REJECT).** `propose(boat_id)` aggregates the
  LATEST debrief per race (so re-runs don't double-count) → a refined **`helm_factor`** (overall
  achievable fraction, sample-weighted) + per-cell **polar overlay multipliers** (the boat's speed
  SHAPE *relative to* the overall level, so the helm factor and the overlay don't double-count). It
  writes a `proposed` row and **touches nothing else** — the boat profile is unchanged until a human
  approves. `apply_proposal` (the ONLY mutating path) writes the possibly-edited `helm_factor` +
  `polar_adjustments` onto the boat profile; `reject_proposal` discards. Guardrails clamp helm to
  [0.5,1.0] and cell multipliers to [0.85,1.15], with a ±4% deadband so noise isn't proposed.

**Helm factor can exceed 1.0** (the ORC polar is a conservative rating, not a ceiling — a soft-rated /
well-sailed boat sails above the cert). Proposals clamp to [0.5, 1.15] and the optimizer routes on it.
The enabler is **current correction**: the track only gives SOG, so a fair tide would fake a >100%; the
debrief builds the actual `CurrentField` and subtracts the modelled set/drift from each fix
(`track._water_velocity`) to get speed-through-water — the polar's real basis — before comparing to the
cert. A >100% after that is real (rated soft); `score_track` reports `current_corrected`/`current_mean_kn`
and the UI flags an uncorrected >100% as "likely current."

The ORC cert stays the canonical polar; approved tweaks are an explicit overlay
(`BoatProfile.polar_adjustments`) the optimizer applies via `polars.apply_adjustments` — threaded as
`polar_adjustments=` through `optimize_course` / `build_playbook` / `synthesize` (resolved from the
active boat in `main.py`, exactly like `helm_factor`/`jib_crossovers`). Endpoints: `GET
/api/learning/debriefs[/{id}]`, `GET /api/learning/proposals`, `POST /api/learning/propose`, `POST
/api/learning/proposals/{id}/apply` (the human-approved write), `/reject`, `POST
/api/learning/calibrate-waves` (fit the boat's wave coefficients — slope per point of sail + the
low-Hs deadband knee — from the archived raw polar%/Hs record; a `wave_coeffs` proposal, same
human-approved discipline), and `GET /api/learning/trend` (latest debrief per race oldest→newest +
applied-refinement milestones — the boat model improving over a season). The **Learnings tab** gains a
"Refine the boat model" review card (Propose → editable helm + a per-cell adjustment table with
keep/drop checkboxes → Approve/Reject) and a "Performance archive" table. Verified
`test_routing_learning.py` (overlay clamp/no-op + archive → propose-doesn't-mutate-the-boat →
approve-writes → reject-leaves-untouched) + `test_routing_track.py` cert-snap + HTTP e2e (archive →
propose helm 1.0→0.93 + cell adjustments → approve → boat updated → overlay bites a real cert cell
7.72→8.08) + Playwright UI (review panel + archive, 0 console errors).

- **Still owed:** verify the YB our-boat track fetch against the live bayviewmack2026 feed
  (~July 2026) — everything else in this file is built.

## Fleet retro study (built — findings in `docs/RETRO_STUDY.md`)

For a past race, optimize EVERY boat on its own ORC polar with the forecast knowable at ITS gun,
score its real YB track against its own optimal, and correlate adherence with corrected rank.
`app/retro.py` (ingest + background batch + report), `app/retrostore.py` (SQLite on the
`lab_retro` volume — races/entries/tracks/results/certs/polars/runs/scores + a GRIB registry that
pins every archive file), `app/orcpolar.py` (the public ORC cert `Allowances` block IS a full
polar), `app/wind/archive.py` (`ArchiveGFS`/`ArchiveHRRR` — `.idx` byte-range from AWS, `asof`
frozen to "posted by the gun"). Endpoints `POST/GET /api/retro/*`; Debrief-tab "Fleet retro"
card. 2025 headline: **execution beat geometry** — the Playbook-v2 threshold source.

## Router check (#418)

Past races routed blind on the forecast known at the gun, against the elapsed times sailed
(`app/valsuite.py`, `web/valsuite.js`, Debrief-phase tab **Router check**). Fleet cases are the
retro batch's own `gun_forecast` runs vs the tracker's elapsed times; a run re-routes up to
`VALSUITE_FLEET_LIMIT` (6) finished boats per archived race through `retro.run_fleet` first (only
races scored once in Retro, which ties them to a library course). Only routes on the course of
the race's newest run are compared; a boat routed on another course is left out. Own cases are our recordings
of a library race, routed with `routerun.run_course` on the active boat; the sailed time is gun
to the first fix within 0.5 nm of the finish (the recording must have a fix by the gun, 2 min
slack), once the track has passed every mark in order
(each within 0.5 nm) and covered 80% of the course's length. One case per race: of several
recordings of one race, the most complete counts. Only our boat's recordings count (a boat-log
session sailed on the routed boat, or a tracker track named for it); a race with a mark that has
no position is left out. Reports each
case's error and the spread (stdev of the % error), over all cases and over our own recordings.
The Study tie uses OUR spread only (the fleet's holds crew speed) from 3 of our races up, capped
at 3% of the baseline time and never under 5 min; the note says which. The retro fleet batch
and the check share one file lock on the retro volume (`retrostore.batch_lock`), across the Lab
jobs and the nightly CLI, so their routes never mix. Results: `last.json` + `history.json` under the retro volume's `valsuite/`.
`GET /api/valsuite`, `POST /api/valsuite/run` (background job). Nightly: the systemd timer in
`tools/valsuite/systemd/` runs `python -m app.valsuite run` in the Lab container (not enabled by
default; install steps in the unit file).

## Venue weather-model skill weighting (built + deployed 2026-07-03)

Weight each model in the wind blend by how accurately it has **actually forecast the wind at this
venue in the past** — forecast-vs-observed verification, not model agreement. Scored over the race's
seasonal window across many years, **recency-weighted** (t½ 8 y) so recent model versions lead while
deep history still counts; the better a model has done here, the more it counts (and its persistent
bias is removed before blending). Automatic + always shown in the GamePlan **Model skill** panel.
The playbook's field is weighted the same way (`routerun.venue_skill`, #51).
A model counts only within one frame step of its own frames (HRRR's last frame no longer blends
into hour 40). Past every model's end the last frame stands in, flagged `held`; the route is kept
but marked degraded: "Forecast ends before the finish: last hours use the final forecast." (#51)
- **Data:** observed = METAR (Iowa State ASOS) + NDBC buoys; forecast = Open-Meteo Historical Forecast
  (2021+) plus a deep GRIB pipeline — HRRR archive (2015+) + GEFS Reforecast v12 (2005+) via `.idx`
  byte-range subsetting (`app/deepfc.py`), run offline via the "Deepen history" backfill.
- **Code:** `app/modelskill.py` (scoring + store + weights + backfill), `app/venue.py` (venue key +
  station registry), `app/deepfc.py` (deep archives), the `model_weights`/`model_bias` seam in
  `app/wind/windfield.py`, `POST /api/model-skill/backfill` (a background job — a deep venue span
  is ~an hour; poll `GET /api/model-skill/backfill/status`; weights otherwise ride inside the
  optimize result), and the `optModelSkill` web panel.
- **Full design + math + as-built ops + env vars:** **`docs/MODEL_SKILL_WEIGHTING.md`**.

## Manual model corrections (#384)

Under the Gameplan **Weather models** checkboxes, **Correct models** opens one row per chosen model:
turn (°, + = wind shifted right), speed (% of the forecast), later (h, + = the weather comes after
the forecast: at time t the model is read at t − shift), and an optional fade back to the plain
forecast over N minutes from a chosen time (blank = the route start). Kept per race in the browser
and sent with every route run (`corrections` in `POST /api/optimize`). Applied in
`app/wind/windfield.py` to each model's own wind before the blend, after its venue-skill de-bias
(`app/wind/corrections.py`, shared with the Orin re-route). A route that used one says so: the
route rail ("Corrected forecast: GFS: 10° right"), the PDF route summary, and the run log; the
Deploy plume says its lines are the raw forecasts. The playbook routes the raw blend for now.

A "later" shift reads the model before the route starts. When its forecast run starts after that
time, the model has no wind for that stretch and the route notes say so ("GFS: its forecast run
doesn't cover the 24 h shift, so it starts at …") (#401). Times in the route notes (frame cap,
shift) are route times, allowing for the fade.

## Race documents (found 2026-06-17)

**2026 Bayview Mackinac** (static — auto-fetch works):
- NOR: `https://bycmack.com/Assets/pdf/2026NOR%20V6%20111925%20Approved_Post.pdf` · page `bycmack.com/nor/`
- SER + Cruising Division Rules: on the Official Board · Tracking: `bycmack.com/tracking`
- SI: 2026 not yet posted (~July 2026); 2025 SI is on `bycmack.com/sis/`

**Mills Trophy 2026** (generalization test — Jun 5–7, Toledo YC + Storm Trysail):
- Hub: `yachtscoring.com/emenu/50579` (NOR/SI here, but **JS-rendered → use the paste-link path**)
- Course: `mi6657.wixsite.com/mills-trophy-race/course` (Mills 67.8 / Governor's Cup 52.6 /
  President's 37.6 / Alternate 22.6 nm) · ORC: `orc.org/mills-trophy-race-2026`

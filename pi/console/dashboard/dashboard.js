/* C4 Crew Dashboard — higher-order tiles (live onboard engine + deterministic status).
   Design: docs/COPILOT_DASHBOARD.md + the crew's example slide. The grid surfaces the
   higher-order reads the sensors alone don't show:
     TWS Trend · Playbook · Forecast · Sail · Time to Mark · AIS / Fleet · C4 Energy · Data
   (VMG + Tactics retired 2026-07-03 — VMG repeats the boat's instruments; the on-water tactical
   read now lives in the top Strategy strip. See the TILES const below.)
   TWS Trend and Forecast use VECTOR ARROWS for true wind direction (the arrow points the way
   the wind blows TO — a north wind points down, an east wind points left), with the speed in
   kts beside it, at fixed time points (now / −10 / −30 / −60 for the trend; now / +30 / +60
   for the forecast, plus a "forecast vs. actual" verification at −30 / −60). Both are computed
   client-side from the live poll stream. Engine owns the truth (deterministic, LLM-off).
   LLM refinement + commentary arrive in phase 3. */
(function () {
  "use strict";

  const STATUS = {
    ok:    { icon: "●", word: "OK"    },
    watch: { icon: "▲", word: "WATCH" },
    act:   { icon: "■", word: "ACT"   },
    na:    { icon: "◌", word: "—"     },
  };
  const SEV = { ok: 0, watch: 1, act: 2, na: 2 };

  /* localStorage under "c4.dash.*" (#314). The keys used to start with the project's old name. A
     key not yet under the new name is read from the old one and copied over, so a deploy keeps
     the iPad's theme, alert sound, device name and race history. The old key stays (a rollback
     still finds it); writes go to the new key only. Best effort: private mode / quota read as
     "nothing stored" and drop the write. */
  const store = (function () {
    const NEW = "c4.dash.", OLD = "sr33.dash.";   // OLD: read once to carry a value over, never written
    return {
      get(name) {
        try {
          const v = localStorage.getItem(NEW + name);
          if (v !== null && v !== undefined) return v;
          const old = localStorage.getItem(OLD + name);
          if (old === null || old === undefined) return null;
          try { localStorage.setItem(NEW + name, old); } catch (e) { /* quota: still return it */ }
          return old;
        } catch (e) { return null; }
      },
      set(name, value) {
        try { localStorage.setItem(NEW + name, value); } catch (e) { /* private mode / quota */ }
      },
    };
  })();

  // VMG + Tactics retired 2026-07-03: VMG (% of polar) is repeated on the boat's own instruments, and
  // Tactics (favoured side / persistent-vs-oscillating) is now folded into the top Strategy strip —
  // the strip's synthesis consumes get_tactics and shows the favoured-side read even with no playbook
  // aboard. 8 tiles → a clean 4×2 grid. See docs/COPILOT_DASHBOARD.md.
  const TILES = ["wind", "playbook", "forecast", "sail", "eta", "ais", "charge", "data", "bank"];
  // "charge" stayed the internal id when the tile grew into CREW (energy + the watch system) —
  // demo scenarios, CSS and the copilot brief all key on it. Note that "charge" is the CREW's
  // tank, not the boat's: the house bank is "bank", added 2026-09-08.
  //
  // BANK is the 9th tile on an 8-cell grid. Rather than reflow the 4x2 the crew has learned,
  // the two SYSTEMS reads — "are the instruments telling the truth" (data) and "will the boat
  // still be powered in six hours" (bank) — share the last cell, stacked. Both are a single
  // number plus a line, neither carries a chart, and they are the two tiles you want next to
  // each other: on Jul 18 the flat bank is what killed the instruments.
  const PAIR = ["data", "bank"];
  const NAME = {
    wind: "Wind", playbook: "Plan", forecast: "Forecast",
    sail: "Sail", eta: "Time to Mark", ais: "Fleet", charge: "Crew", data: "Instruments",
    bank: "Battery", coach: "Boat Agent", checklist: "Race Checklist", route: "Route",
  };
  /* The grid's cells. ROUTE (#125, the Re-route now button) shares the TIME TO MARK cell, the same
     way the two SYSTEMS reads share the last one: the 4x2 the crew has learned stays put, and the
     two course reads sit together. ROUTE isn't in TILES: it isn't built from the 3 s poll and never
     raises a status (a suggestion is quiet text, not an alarm). */
  const CELLS = ["wind", "playbook", "forecast", "sail", ["eta", "route"], "ais", "charge", PAIR];
  const RT = window.C4Reroute;
  const CE = window.C4CourseEdit;   // course changes aboard (#406), coursedit.js
  const LONAXIS = window.C4LonAxis; // one longitude axis for the course map across 180° (#444)
  const LAYLINES = window.C4Laylines; // laylines, their wind-range fan and current lines on the course map (#390)
  const SHED = window.C4Shed;     // the Orin's load shed (#295): one plain line while it sheds
  const RC = window.C4RaceChart;  // the race chart beside the tiles and in the Time to Mark detail (#391)
  const DA = window.C4DataAge;    // the data age on every tile (#391)
  // the re-route status poll: ~every 10 s, every 3 s while one runs (RT.pollEvery)
  const fullBoatName = (r) => r.boat || r.name || ("MMSI " + (r.mmsi || "?"));
  const boatName = (r) => { const n = fullBoatName(r); return n.length > 14 ? n.slice(0, 13) + "…" : n; };
  const aisName = (t) => { const n = t.name || ("MMSI " + t.mmsi); return n.length > 12 ? n.slice(0, 11) + "…" : n; };
  /* corrected-time delta as a signed m:ss; cd<0 = the competitor is projected AHEAD of us. */
  const corrTxt = (b) => {
    const cd = b.corrected_delta_s;
    if (cd == null) return "—";
    const m = Math.floor(Math.abs(cd) / 60), s = Math.round(Math.abs(cd) % 60);
    const mag = m + ":" + (s < 10 ? "0" : "") + s;
    return (cd < 0 ? "▲ " : "▽ ") + mag + (cd < 0 ? " ahead" : " back");   // ▲ = they beat us
  };
  const fleetLine = (b) => {
    const cd = b.corrected_delta_s;
    if (cd == null) return (b.boat || "a boat") + " (no corrected-time yet)";
    const mins = (Math.abs(cd) / 60).toFixed(0);
    return (b.boat || "a rival") + " " + (cd < 0 ? mins + " min ahead" : cd > 0 ? mins + " min back" : "even") + " on corrected";
  };
  /* a delayed public-tracker fix carries source="tracker" + age_s — flag it (⌛ + age) so an
     over-the-horizon position is never read as a live call. Live own-receiver AIS has no mark. */
  const srcMark = (b) => b.source === "tracker"
    ? " ⌛" + (b.age_s != null ? Math.round(b.age_s / 60) + "m" : "") + (b.dr_nm ? ", est." : "")
    : b.source === "ais" ? "" : b.source === "own" ? "" : b.source == null ? "" : "";   // no position: the "—" in TO FIN says it
  const ordinal = (n) => { const v = n % 100; return n + (v >= 11 && v <= 13 ? "th" : ["th", "st", "nd", "rd"][n % 10] || "th"); };

  const D2R = Math.PI / 180, R2D = 180 / Math.PI;
  const WIND_WIN_S = 12 * 3600;   // keep the whole race (~12 h) — feeds both the lookback rows and the race chart
  const FCST_WIN_S = 140 * 60;    // keep ~140 min of forecast snapshots (for the −120 min verification)
  const SERIES_MIN = 720;         // ask the engine for ~12 h of archived wind for the chart
  const COPILOT = "/copilot";     // proxied to the Orin copilot (:8300); writes the commentary
  const BRIEF_EVERY = 90000;      // ask the LLM for a fresh brief ~every 90 s (it's slow, ~45 s)
  // how long an LLM brief and its status raises stay up: briefguard.js (BRIEF_TTL_S, ADJUST_TTL_S)
  const DEV_EVERY = 5000;         // poll the ENGINE's deterministic route-deviation ~every 5 s (Tier-1, no LLM)
  const DRIFT_EVERY = 20000;      // poll forecast-drift ~every 20 s (slow-moving; Open-Meteo is cached ~30 min)
  const COACH_EVERY = 15000;      // poll the proactive auto-coach held state ~every 15 s (no recompute — the Orin timer drives it)
  const SYN_EVERY = 15000;        // poll the in-race strategy synthesis ~every 15 s (a synthesis of the slower reads; LLM-phrased when the Orin is up)
  const CHK_EVERY = 15000;        // poll the race checklist ~every 15 s (engine-deterministic triggers; the bar only shows when something is due)
  /* The bank moves over hours (a 45-min trend window, 0.7 Hz source) and the health checks read
     three 20-min series — neither belongs in the 3 s loop on a Pi 4. 10 s is still ~2,000 reads
     per race and nothing either one measures can change meaningfully in between. */
  const POWER_EVERY = 10000;
  const HEALTH_EVERY = 10000;
  /* Readout HOLD — see hold() below. Bayview Mackinac 2026: readouts flapped between a value
     and "no data" all race. The archive shows that was never the sensors or the link (every
     strip path recorded 12,990 samples, one per second, zero gaps over 1 s) — it was this poll
     turning a slow ENGINE response into a blank tile. */
  const HOLD_MS = 30000;          // keep showing the last good reading this long after a poll fails
  const STALE_AFTER_MS = 7000;    // ...and show its age once it is older than ~2 missed polls
  /* LINK state. An iPad that locks or backgrounds Safari freezes the poll; on wake the Wi-Fi takes
     a few seconds to rejoin, so the first polls fail and every held value is already past HOLD_MS.
     That read as "Engine unreachable" with blank tiles even though nothing was wrong. So after a
     wake, or a fresh poll that got nothing back, say "Reconnecting" and keep the last values (with
     their age) for a grace window; only call the link lost after LOST_AFTER_MS of silence. */
  const RECONNECT_GRACE_MS = 20000;
  const LOST_AFTER_MS = 20000;

  /* ---- tiny helpers needed early (used in the demo scenarios) ---- */
  const r0 = (x) => (x == null ? "?" : Math.round(x));
  const r1 = (x) => (x == null ? "?" : Math.round(x * 10) / 10);
  const angDiff = (a, b) => ((a - b + 540) % 360) - 180;   // a−b in [−180,180]; + = a right of b
  /* a wind-direction vector arrow. Points where the wind blows TO = (TWD+180): N wind→down,
     E wind→left. SVG arrow drawn pointing up, rotated about its centre. */
  function windArrow(twd) {
    const rot = Math.round(((twd || 0) + 180) % 360);
    return '<svg class="warr" width="16" height="16" viewBox="0 0 24 24">' +
      '<g transform="rotate(' + rot + ' 12 12)"><path d="M12 20 L12 5 M12 4 L7.5 10 M12 4 L16.5 10"/></g></svg>';
  }
  const arrowKts = (twd, kts) => windArrow(twd) + r0(kts) + " kts";
  /* #556: the wind direction in degrees true for the WIND face, a step smaller than the speed */
  const windDir = (twd) => '<span class="t-dir">' + Math.round(((twd % 360) + 360) % 360) % 360 + "°T</span>";

  /* ---- watch-system formatting (CREW tile) ---- */
  // the watch read (status, countdown, CONSIDER) is pure and tested: crewwatch.js (#80)
  const CW = window.C4CrewWatch;
  const COL = window.C4CollisionWatch;
  const BG = window.C4BriefGuard;              // the LLM brief may only raise a tile, never lower it
  const colState = COL.newState(Date.now());   // when /coach last answered / last moved (tablet clock)
  const fmtHM = CW.fmtHM, fmtMins = CW.fmtMins;
  const teamTxt = (w, id) => { const t = ((w || {}).teams || {})[id]; return t ? t.name + ((t.members || []).length ? " (" + t.members.join(", ") + ")" : "") : id; };
  /* a canned watch read for the demo scenarios: 4-on/4-off, mid-block on calm, 4 min from the
     change on escalated (exercises the T-5 act state + the wake-the-next-team consider) */
  function genDemoWatch(esc) {
    const now = Math.floor(Date.now() / 1000);
    const chgS = (esc ? 4 : 110) * 60;
    let t = now + chgS - 4 * 3600, on = "B";
    const blocks = [];
    for (let i = 0; i < 6; i++) { blocks.push({ start: t, end: t + 4 * 3600, on: on, note: null }); t += 4 * 3600; on = on === "A" ? "B" : "A"; }
    return { plan_set: true, active: true, on: "B", on_label: "Stbd", all_hands: false,
      next_change: now + chgS, next_on: "A", next_on_label: "Port", mins_to_change: Math.round(chgS / 60),
      teams: { A: { name: "Port", members: ["Grant", "Elise"] }, B: { name: "Stbd", members: ["CJ", "Mo"] } },
      blocks: blocks, upcoming: blocks.filter((b) => b.start > now).slice(0, 3) };
  }
  /* who the tile trusts for the watch read: canned in demo, the engine /watch poll live */
  function watchNow() { return App.src === "demo" ? (SCENARIOS[App.demoScn] || {}).watch || null : App.watch; }
  /* escalation: T-15 = watch (wake the next team), T-5 = act (hand over) — act only while a
     block is on; before the first block the start of watches caps at watch (crewwatch.js) */
  const watchTileStatus = CW.status, watchSubTxt = CW.subTxt;

  /* Tile-sized TWS trend: the last 3.5 h with 30-min gridlines (−210 … now, crew request
     2026-07-08), the TWS line + min/max, and a direction-arrow strip sampled at each 30-min
     point. Fits the tile face; the tap-detail keeps the full-race chart. */
  function twsTrendTile(hist) {
    if (!hist || hist.length < 5) return "";
    const now = hist[hist.length - 1].t;
    const WIN = 210 * 60;
    const h = hist.filter((p) => p.t >= now - WIN);
    if (h.length < 5) return "";
    // #561: the axis labels are HTML at a fixed 14 px. As SVG text they scaled with the chart and
    // came out ~11 px in a landscape tile. The SVG keeps only the lines; padL is the y labels' room.
    const w = 232, ht = 52, padL = 28, padR = 8, padT = 4, padB = 4;
    const t0 = now - WIN, span = WIN;
    const tws = h.map((p) => p.tws);
    let lo = Math.min.apply(null, tws), hi = Math.max.apply(null, tws);
    if (hi - lo < 3) { const m = (hi + lo) / 2; lo = m - 1.5; hi = m + 1.5; }
    lo = Math.max(0, Math.floor(lo)); hi = Math.ceil(hi);
    const X = (t) => padL + ((t - t0) / span) * (w - padL - padR);
    const Y = (v) => padT + (1 - (v - lo) / ((hi - lo) || 1)) * (ht - padT - padB);
    const pct = (x) => (x / w * 100).toFixed(1) + "%";
    let gridv = "", ticks = "";
    const arrows = [];
    for (let m = 210; m >= 0; m -= 30) {
      const t = now - m * 60, x = X(t).toFixed(1);
      gridv += '<line class="ax-grid" x1="' + x + '" y1="' + padT + '" x2="' + x + '" y2="' + (ht - padB) + '"/>';
      if (m % 60 === 0)          // hourly labels only — the 30-min gridlines + arrows mark the rest
        // "now" sits on the right edge: anchored at its end so it isn't cut off (#95 G53)
        ticks += '<span class="tt-lab' + (m === 0 ? " tt-end" : "") + '" style="left:' + pct(X(t)) + '">' +
                 (m === 0 ? "now" : "−" + (m / 60) + "h") + "</span>";
      let best = null;
      for (const p of h) if (best === null || Math.abs(p.t - t) < Math.abs(best.t - t)) best = p;
      arrows.push(best && Math.abs(best.t - t) <= 900
        ? '<span class="tt-a" title="−' + m + ' min · ' + r0(best.tws) + ' kts">' + windArrow(best.twd) + '</span>'
        : '<span class="tt-a tt-gap">·</span>');
    }
    const ylab = '<span class="tt-lab tt-y tt-hi" style="width:' + pct(padL - 4) + '">' + hi + "</span>" +
                 '<span class="tt-lab tt-y tt-lo" style="width:' + pct(padL - 4) + '">' + lo + "</span>";
    const pts = dsample(h, 90).map((p) => X(p.t).toFixed(1) + "," + Y(p.tws).toFixed(1)).join(" ");
    const last = h[h.length - 1];
    return '<div class="tt-wrap"><div class="tt-plot"><svg class="rchart" viewBox="0 0 ' + w + " " + ht + '" width="100%" preserveAspectRatio="xMidYMid meet">' +
      gridv + '<polyline class="rc-line" points="' + pts + '"/>' +
      '<circle class="rc-dot" cx="' + X(last.t).toFixed(1) + '" cy="' + Y(last.tws).toFixed(1) + '" r="2.5"/>' +
      "</svg>" + ylab + '</div><div class="tt-xlabs">' + ticks + '</div><div class="tt-arrows">' + arrows.join("") + "</div></div>";
  }

  /* ============================ DEMO scenarios (canned) ============================ */
  const SCENARIOS = {
    calm: {
      mode: "llm-live", focus: "In the groove. Left is paying.", confidence: "high",
      watch: genDemoWatch(false),
      notes: [
        { tile: "playbook", status: "ok", text: "Left paid the last two shifts. Stay left, tack on the next header.", conf: "high" },
        { tile: "sail",     status: "ok", text: "J1 is right. Hold the groove.", conf: "high" },
      ],
      tiles: {
        wind:    { status: "ok", value: arrowKts(250, 12) + " " + windDir(250), sub: "16→12 kts · 8° right", chart: twsTrendTile(genDemoRace(false)),
                   rows: [{ label: "Now", emph: true, cols: [arrowKts(250, 12)] }, { label: "−60 min", cols: [arrowKts(246, 14)] }, { label: "−120 min", cols: [arrowKts(242, 16)] }],
                   why: "Arrows point downwind (a north wind points down). Wind eased from 16 to 12 kts.", consider: "Wind is oscillating. Play the shifts.", clears: "—", based: ["boat wind log"], conf: "high" },
        playbook:{ status: "ok", value: "On plan: Left", sub: "oscillating ±6°",
                   rows: [{ hdr: true, cols: ["agree", ""] }, { label: "★ Left", emph: true, cols: ["52%", "start · now"] }, { label: "Middle", cols: ["28%", ""] }, { label: "Right", cols: ["20%", ""] }],
                   why: "Start left (52% of forecasts). Wind is oscillating.", consider: "Stay with left, play the shifts.", clears: "—", based: ["plan: left", "52% of forecasts"], conf: "high" },
        forecast:{ status: "ok", value: null,
                   rows: [{ label: "Now", emph: true, cols: [arrowKts(250, 10)] }, { label: "+60 min", cols: [arrowKts(256, 13)] }, { label: "+120 min", cols: [arrowKts(262, 15)] }, { sep: true, label: "FORECAST VS. ACTUAL" }, { hdr: true, cols: ["forecast", "actual"] }, { label: "−60 min", cols: [arrowKts(244, 13), arrowKts(243, 14)] }, { label: "−120 min", cols: [arrowKts(240, 16), arrowKts(238, 17)] }],
                   why: "Building to ~15 kts, wind shifting right. Matching within 1 kt.", consider: "Plan sails for more wind.", clears: "—", based: ["forecast + boat wind"], conf: "high" },
        sail:    { status: "ok", value: "J1", sub: "in range · no change ahead", why: "You set J1. Right for 12 kts upwind.", consider: "No change.", clears: "TWS > 16 kts", based: ["you set J1", "best sail J1"], conf: "high" },
        eta:     { status: "ok", value: "16 min", sub: "Cove Island · 1.9 nm · 252°T", why: "~16 min to Cove Island at current speed. 1.9 nm away, bearing 252°T.", consider: "On schedule for the mark.", clears: "—", based: ["ETA 16 min"], conf: "high" },
        ais:     { status: "ok", value: "2nd of 4 (div)", sub: "▲ Defiance 0:40 · ▽ Windquest 1:50", rows: [{ hdr: true, cols: ["to fin", "± corrected"] }, { label: "1. Il Mostro ⌛17m", cols: ["1.9 nm", "▲ 3:10 ahead"] }, { label: "2. ◆ Defiance", cols: ["3.4 nm", "▲ 0:40 ahead"] }, { label: "3. ◆ C4 (us)", emph: true, cols: ["3.2 nm", "—"] }, { label: "4. ◆ Windquest", cols: ["3.1 nm", "▽ 1:50 back"] }, { label: "5. Vayu ⌛22m, est.", cols: ["4.8 nm", "▽ 4:05 back"] }], why: "Estimated corrected standings, 5 boats. 2 on AIS, 2 from the tracker (delayed, 1 estimated forward). ◆ = our division (B).", consider: "Chase Defiance. Stay ahead of Windquest.", clears: "—", based: ["5 of 5 boats ranked", "AIS 2 · tracker 2 · estimated 1"], conf: "high" },
        charge:  { status: "ok", value: '72<div class="t-val2">Stbd on deck</div>', energy: 72, level: "fresh", sub: "Port in 1h 48m · fresh", why: "Crew energy 72% (fresh). Stbd on deck. Port takes over in 1h 48m.", consider: "Driver fresh — no rotation needed. Next watch change 1h 48m out.", clears: "—", based: ["helm steering: energy 72%", "watch plan: Stbd on · Port next"], conf: "high" },
        data:    { status: "ok", value: "5", sub: "5 sources live · 2 on backup", why: "5 sensor groups reporting. All sensor checks pass.", consider: "Instruments agree. Safe to use.", clears: "—", based: ["5 sources", "checks: all pass"], conf: "high" },
        bank:    { status: "ok", value: "12.68 V", sub: "-0.04 V/h", why: "Battery 12.68 V, -0.04 V/h. Reaches 11.0 V in about 42 h.", consider: "Battery healthy.", clears: "—", based: ["12.68 V, -0.04 V/h"], conf: "high" },
      },
      // the two SYSTEMS endpoints behind the DATA chip and the BANK tile, in their healthy shape
      power: { available: true, status: "ok", volts: 12.68, volts_decided: 12.69, volts_last: 12.66,
        volts_min: 12.61, sustain_min: 10,
        trend_v_per_h: -0.04, hours_to_floor: 42.0, charging: false, samples: 1890, window_min: 45,
        path: "electrical.batteries.0.voltage", reason: "battery 12.68 V, -0.04 V/h",
        thresholds: { warn_v: 12.0, danger_v: 11.6, floor_v: 11.0, drain_warn_v_per_h: 0.15 } },
      // Note the standing `policy_unmet` note: the Orca Core is ranked first for heel and
      // heading and published neither during the Jul 18 race, so the calm scenario shows the
      // real thing — an ok chip that is still explicit about running on the 24xd.
      health: { available: true, status: "ok", reason: "instruments cross-check clean", flags: [],
        notes: ["2 readings never come from the main sensor: heading (orca), heel (orca)"], window_min: 10,
        attitude: { ok: true, status: "ok", reason: "attitude within limits", roll_deg: 14.8, pitch_deg: 1.7 },
        heading: { available: true, status: "ok", bias_deg: -2.1, spread_deg: 4.3, samples: 1180,
          reference: { heading: "GPS24xd-NMEA2000", course: "Orca Core", independent: true },
          note: null, reason: "heading within -2° of GPS course (vs Orca Core)" },
        provenance: { available: true, status: "ok", flags: [],
          notes: ["2 readings never come from the main sensor: heading (orca), heel (orca)"],
          checks: {
            policy_binds: { status: "ok", unresolvable: [], reason: "all 9 priority matchers bind" },
            lead_source: { status: "ok", unranked: [], went_silent: [],
              policy_unmet: [{ channel: "heading_true", expected: "orca", using: "GPS24xd-NMEA2000", age_s: 1.0 },
                              { channel: "heel", expected: "orca", using: "GPS24xd-NMEA2000", age_s: 1.0 }],
              reason: "every ranked channel is on its rank-1 device",
              note: "2 readings never come from the main sensor: heading (orca), heel (orca)" },
            own_ship: { status: "ok", ais_excluded: ["n2k-socketcan.43"], ais_leading: [],
              synthetic: [], reason: "AIS filter excluding n2k-socketcan.43 from own-ship reads" },
          },
          channels: {
            tws: { source: "n2k-socketcan.15", device: "Orca Core", value: 12.1, unit: "kn", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            twd: { source: "n2k-socketcan.15", device: "Orca Core", value: 250, unit: "°", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            aws: { source: "n2k-socketcan.0", device: "GND10", value: 14.2, unit: "kn", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            awa: { source: "n2k-socketcan.0", device: "GND10", value: -38.4, unit: "°", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            stw: { source: "n2k-socketcan.4", device: "GST10", value: 7.2, unit: "kn", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 1, lead_publishes: true },
            sog: { source: "n2k-socketcan.3", device: "GPS24xd-NMEA2000", value: 7.4, unit: "kn", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            cog: { source: "n2k-socketcan.3", device: "GPS24xd-NMEA2000", value: 12.5, unit: "°", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            heading_true: { source: "n2k-socketcan.3", device: "GPS24xd-NMEA2000", value: 14.3, unit: "°", age_s: 1.0, rank: 2, fell_back: true, measured: true, sources: 1, lead_publishes: false },
            heel: { source: "n2k-socketcan.3", device: "GPS24xd-NMEA2000", value: 14.8, unit: "°", age_s: 1.0, rank: 2, fell_back: true, measured: true, sources: 2, lead_publishes: false },
            depth: { source: "n2k-socketcan.2", device: "Intelliducer Thru-hull", value: 26.2, unit: "m", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 1, lead_publishes: true },
            bank_voltage: { source: "n2k-socketcan.15", device: "Orca Core", value: 12.68, unit: "V", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 1, lead_publishes: true },
          } } },
      strategy: { available: true, status: "ok", variant: "left", variant_label: "Left start",
        value: "On the optimal track", xte_nm: 0.15, xte_side: "left", xte_trend: "steady",
        along_pct: 38, along_nm: 54.1, route_nm: 142.0, time_behind_s: -45,
        vmc_kn: 5.4, vmc_optimal_kn: 5.6, vmc_deficit_kn: 0.2,
        what_flips_it: "wind holds right of 020° for 2+ shifts",
        why: "On the Left start track. 0.15 nm left, 0:45 ahead of plan.",
        consider: "Stay on the plan." },
      drift: { available: true, status: "ok", value: "Forecast holding", drift_twd_deg: 6, drift_dir: "right", drift_tws_kn: 1.2, n_points: 8 },
      selector: { available: true, action: "hold", status: "ok", tier: 1, value: "Hold: Left start",
        target_label: "Left start", confidence: 0.75, confidence_label: "high",
        why: "No steady shift, forecast holding. Stay with Left start, play the shifts." },
      synthesis: { available: true, mode: "llm", confidence: "high",
        assessment: "On plan. Nothing says leave the Left start.",
        concordance: { strength: "weak", lean: "left",
          note: "Wind oscillating, fleet leaning left. Nothing to act on." },
        recommendation: { action: "Hold: Left start", vs_playbook: "on-plan", target_variant: "left",
          urgency: "monitor", confidence: "high" } },
    },
    escalated: {
      mode: "llm-live", focus: "Switch to the right. Bear-away soon. Crew getting tired.", confidence: "med",
      watch: genDemoWatch(true),
      notes: [
        { tile: "playbook", status: "act",   text: "Wind shifted right and is holding. Switch to the right side.", conf: "high" },
        { tile: "sail",     status: "act",   text: "Peel J1 → A3 before the bear-away at the gate (~4 min). Get it ready.", conf: "high" },
        { tile: "bank",     status: "act",   text: "Battery 11.58 V, falling 0.22 V/h. 2.6 h to 11.0 V. Turn things off or charge.", conf: "high" },
        { tile: "charge",   status: "act",   text: "Crew energy 28%. Change drivers in the next few minutes.", conf: "med" },
        { tile: "forecast", status: "watch", text: "Forecast is 2-3 kts light. Expect more wind.", conf: "med" },
      ],
      tiles: {
        wind:    { status: "watch", value: arrowKts(262, 16) + " " + windDir(262), sub: "9→16 kts · 16° right", chart: twsTrendTile(genDemoRace(true)),
                   rows: [{ label: "Now", emph: true, cols: [arrowKts(262, 16)] }, { label: "−60 min", cols: [arrowKts(252, 12)] }, { label: "−120 min", cols: [arrowKts(246, 9)] }],
                   why: "Arrows point downwind (a north wind points down). Wind built 7 kts and shifted right 16° in 2 h.", consider: "Wind shifted right and holding. Favour the right side.", clears: "the trend settles", based: ["boat wind log"], conf: "med" },
        playbook:{ status: "act", value: "Switch → Right", sub: "wind shifted right · go right",
                   rows: [{ hdr: true, cols: ["agree", ""] }, { label: "★ Left", cols: ["52%", "start"] }, { label: "Right", emph: true, cols: ["20%", "now"] }, { label: "Middle", cols: ["28%", ""] }],
                   why: "Wind shifted right and is holding. The plan says go right.", consider: "Switch to the Right plan.", clears: "the wind shifts back left", based: ["plan: right", "52% of forecasts"], conf: "high" },
        forecast:{ status: "watch", value: null,
                   rows: [{ label: "Now", emph: true, cols: [arrowKts(262, 16)] }, { label: "+60 min", cols: [arrowKts(268, 18)] }, { label: "+120 min", cols: [arrowKts(274, 19)] }, { sep: true, label: "FORECAST VS. ACTUAL" }, { hdr: true, cols: ["forecast", "actual"] }, { label: "−60 min", cols: [arrowKts(252, 12), arrowKts(256, 14)] }, { label: "−120 min", cols: [arrowKts(248, 10), arrowKts(252, 12)] }],
                   why: "Building to ~19 kts, shifting right. Forecast ~2 kts light.", consider: "Plan for more wind than forecast.", clears: "forecast matches again", based: ["forecast + boat wind"], conf: "med" },
        sail:    { status: "act",   value: "J1 → A3", sub: "in range · at Cove Island (bear away, ~4 min)", why: "You set J1. Next leg is 135° TWA, an A3 leg.", consider: "Get the A3 ready. Peel in ~4 min.", clears: "A3 hoisted", based: ["you set J1", "best sail A3 at TWA 135°"], conf: "high" },
        eta:     { status: "watch", value: "4 min", sub: "Cove Island · 0.5 nm · 248°T", why: "~4 min to Cove Island at current speed. 0.5 nm away, bearing 248°T.", consider: "Mark in ~4 min. Prep the rounding.", clears: "after the rounding", based: ["ETA 4 min"], conf: "high" },
        ais:     { status: "watch", value: "2nd of 4 (div)", sub: "▲ Defiance 1:20 · ▽ Windquest 2:10", rows: [{ hdr: true, cols: ["to fin", "± corrected"] }, { label: "1. ◆ Defiance", cols: ["2.9 nm", "▲ 1:20 ahead"] }, { label: "2. ◆ C4 (us)", emph: true, cols: ["3.0 nm", "—"] }, { label: "3. ◆ Windquest", cols: ["4.0 nm", "▽ 2:10 back"] }, { label: "4. Il Mostro ⌛31m, est.", cols: ["1.2 nm", "▽ 0:55 back"] }], why: "Estimated corrected standings, 4 boats. 2 on AIS, 1 from the tracker (delayed, estimated forward). ◆ = our division (B).", consider: "Close with Defiance on corrected. Cover at the crossings.", clears: "—", based: ["4 of 4 boats ranked", "AIS 2 · tracker 1 · estimated 1"], conf: "high" },
        charge:  { status: "act",   value: '28<div class="t-val2">Stbd on deck</div>', energy: 28, level: "rotate soon", sub: "Port in 4m · rotate soon", why: "Crew energy 28% (rotate soon). Steering getting ragged, speed dropping. Port up in 4 min.", consider: "Watch change in 4m — wake Port (Grant, Elise); rotate the helm at the change.", clears: "energy back above 65%", based: ["helm steering: energy 28%", "watch plan: change in 4m → Port"], conf: "med", components: { heading: 0.7, reversals: 0.8, heel: 0.4, "spd-def": 0.5 } },
        data:    { status: "watch", value: "4", sub: "⚑ aws", why: "4 sensor groups reporting, one stale. Check failed: masthead wind silent 78 s, using Orca Core.", consider: "Don't trust the flagged reading. Check another instrument first.", clears: "the check passes again", based: ["4 sources", "checks: masthead wind silent 78 s"], conf: "med" },
        /* The Jul 18 bank, rehearsed: 11.58 V and falling 0.22 V/h with ~2.6 h to the 11.0 V
           floor. This is the state nobody could see during the real race, three hours before the
           archiver and the AIS transceiver died together at the bottom of the curve. */
        bank:    { status: "act", value: "11.58 V", sub: "-0.22 V/h · ~2.6 h to 11.0 V", why: "Battery 11.58 V, at or under 11.6 V. At this rate, 11.0 V in about 2.6 h. Below 11.0 V the recorder and AIS can fail.", consider: "Turn things off and start charging. Recorder and AIS fail first.", clears: "battery above 11.6 V for over half of the last 10 min", based: ["11.58 V, -0.22 V/h", "⚠ voltage limits not checked on this boat. Trust the trend."], conf: "high" },
      },
      power: { available: true, status: "danger", volts: 11.58, volts_decided: 11.57, volts_last: 11.52,
        volts_min: 11.31, sustain_min: 10,
        trend_v_per_h: -0.22, hours_to_floor: 2.64, charging: false, samples: 1890, window_min: 45,
        path: "electrical.batteries.0.voltage",
        reason: "battery 11.58 V, at or under 11.60 V",
        thresholds: { warn_v: 12.0, danger_v: 11.6, floor_v: 11.0, drain_warn_v_per_h: 0.15 } },
      health: { available: true, status: "warn", window_min: 10,
        reason: "AWS on Orca Core, gnd went silent (78 s ago)",
        flags: ["AWS on Orca Core, gnd went silent (78 s ago)"],
        notes: ["2 readings never come from the main sensor: heading (orca), heel (orca)"],
        attitude: { ok: true, status: "ok", reason: "attitude within limits", roll_deg: 27.4, pitch_deg: -2.1 },
        heading: { available: true, status: "ok", bias_deg: -4.4, spread_deg: 5.1, samples: 1150,
          reference: { heading: "GPS24xd-NMEA2000", course: "Orca Core", independent: true },
          note: null, reason: "heading within -4° of GPS course (vs Orca Core)" },
        provenance: { available: true, status: "warn",
          flags: ["AWS on Orca Core, gnd went silent (78 s ago)"],
          notes: ["2 readings never come from the main sensor: heading (orca), heel (orca)"],
          checks: {
            policy_binds: { status: "ok", unresolvable: [], reason: "all 9 priority matchers bind" },
            lead_source: { status: "warn", unranked: [],
              went_silent: [{ channel: "aws", expected: "gnd", using: "Orca Core", age_s: 1.0, lead_age_s: 78.0 }],
              policy_unmet: [{ channel: "heading_true", expected: "orca", using: "GPS24xd-NMEA2000", age_s: 1.0 },
                             { channel: "heel", expected: "orca", using: "GPS24xd-NMEA2000", age_s: 1.0 }],
              reason: "AWS on Orca Core, gnd went silent (78 s ago)",
              note: "2 readings never come from the main sensor: heading (orca), heel (orca)" },
            own_ship: { status: "ok", ais_excluded: ["n2k-socketcan.43"], ais_leading: [],
              synthetic: ["twd"], reason: "AIS filter excluding n2k-socketcan.43 from own-ship reads",
              note: "twd computed, not measured" },
          },
          channels: {
            tws: { source: "n2k-socketcan.15", device: "Orca Core", value: 16.4, unit: "kn", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            twd: { source: "derived-data", device: null, value: 262, unit: "°", age_s: 2.0, rank: 2, fell_back: true, measured: false, sources: 2, lead_publishes: false },
            aws: { source: "n2k-socketcan.15", device: "Orca Core", value: 19.8, unit: "kn", age_s: 1.0, rank: 2, fell_back: true, measured: true, sources: 2, spread: 5.9, disagreement: true, lead_publishes: true },
            awa: { source: "n2k-socketcan.15", device: "Orca Core", value: -44.1, unit: "°", age_s: 1.0, rank: 2, fell_back: true, measured: true, sources: 2, lead_publishes: true },
            stw: { source: "n2k-socketcan.4", device: "GST10", value: 6.9, unit: "kn", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 1, lead_publishes: true },
            sog: { source: "n2k-socketcan.3", device: "GPS24xd-NMEA2000", value: 6.6, unit: "kn", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            cog: { source: "n2k-socketcan.3", device: "GPS24xd-NMEA2000", value: 53.6, unit: "°", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 2, lead_publishes: true },
            heading_true: { source: "n2k-socketcan.3", device: "GPS24xd-NMEA2000", value: 47.2, unit: "°", age_s: 1.0, rank: 2, fell_back: true, measured: true, sources: 1, lead_publishes: false },
            heel: { source: "n2k-socketcan.3", device: "GPS24xd-NMEA2000", value: 27.4, unit: "°", age_s: 1.0, rank: 2, fell_back: true, measured: true, sources: 2, lead_publishes: false },
            depth: { source: "n2k-socketcan.2", device: "Intelliducer Thru-hull", value: 44.3, unit: "m", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 1, lead_publishes: true },
            bank_voltage: { source: "n2k-socketcan.15", device: "Orca Core", value: 11.58, unit: "V", age_s: 1.0, rank: 1, fell_back: false, measured: true, sources: 1, lead_publishes: true },
          } } },
      strategy: { available: true, status: "act", variant: "left", variant_label: "Left start",
        value: "Off track · 1.3 nm right", xte_nm: 1.3, xte_side: "right", xte_trend: "diverging",
        along_pct: 61, along_nm: 86.6, route_nm: 142.0, time_behind_s: 180,
        vmc_kn: 5.0, vmc_optimal_kn: 5.9, vmc_deficit_kn: 0.9,
        what_flips_it: "wind holds right of 020° for 2+ shifts",
        why: "1.3 nm right of the Left start track and moving away.",
        consider: "Rejoin the Left start line, or switch right if the wind has changed." },
      drift: { available: true, status: "act", value: "Forecast moved · 28° right", drift_twd_deg: 28, drift_twd_max_deg: 41, drift_dir: "right", drift_tws_kn: 3.5, n_points: 7 },
      selector: { available: true, action: "switch", status: "act", tier: 1, value: "Switch → Right start",
        target_variant: "right", target_label: "Right start", confidence: 0.9, confidence_label: "high",
        driven_by: ["get_tactics", "get_drift", "get_deviation"],
        why: "Wind shifted right and holding. Forecast also shifted 28° right. Go right." },
      reroute: { orin: { reachable: true }, state: "done", latest: "orin", pi: { state: "idle" },
        result: { available: true, source: "orin", label: "Off plan", off_playbook: true,
          asked_by: "Nav iPad", asked_at: Math.floor(Date.now() / 1000) - 1500,
          finished_at: Math.floor(Date.now() / 1000) - 1440, sailed_nm: 46.2, tacks: 9,
          sail_plan: ["J1", "A3", "S1"], vs_plan: { available: true, gain_min: 12 },
          weather: { newest_age_h: 2.4, models: [{ model: "gfs" }, { model: "hrrr" }, { model: "rrfs" }] },
          warnings: ["No chart aboard. Route doesn't check the shore."] } },
      synthesis: { available: true, mode: "llm", confidence: "med",
        assessment: "Right has taken over, past what the plan covers. Commit right.",
        concordance: { strength: "strong", lean: "right",
          note: "Wind, forecast and position all point right. You're 1.3 nm right already." },
        recommendation: { action: "Off plan: go right, lay the mark", vs_playbook: "departs", target_variant: null,
          urgency: "now", confidence: "med",
          rationale: "Everything points right." },
        play_matches: [
          { play_id: "shift_right_20", name: "Breeze 20°+ right of forecast", match: "strong", status: "armed",
            why: "Wind shifted right, forecast shifted 28° right. This is the what-if." },
          { play_id: "pressure_up", name: "More pressure than forecast", match: "partial", status: "quiet",
            why: "Wind 2-3 kts over forecast, not steady yet." },
        ],
        reroute_suggest: { reason: "Off plan. The right is paying.", why: "off_playbook" } },
    },
  };

  /* ============================ helpers ============================ */
  const API = "/api";
  const NA = (note) => ({ status: "na", value: "—", sub: note || "no data", why: note || "No data.",
    consider: "—", clears: "—", based: [], conf: "engine" });
  const stripTags = (s) => String(s).replace(/<[^>]+>/g, "");

  function fetchJSON(path, ms) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), ms || 5000);
    return fetch(API + path, { signal: ctl.signal, headers: { Accept: "application/json" } })
      .then((r) => (r.ok ? r.json() : null)).catch(() => null).finally(() => clearTimeout(t));
  }
  function postJSON(path, body, ms) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), ms || 8000);
    return fetch(API + path, { method: "POST", signal: ctl.signal,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body || {}) })
      .then((r) => (r.ok ? r.json() : null)).catch(() => null).finally(() => clearTimeout(t));
  }
  function circMeanDeg(degs) {
    const s = degs.reduce((a, d) => a + Math.sin(d * D2R), 0) / degs.length;
    const c = degs.reduce((a, d) => a + Math.cos(d * D2R), 0) / degs.length;
    return (Math.atan2(s, c) * R2D + 360) % 360;
  }

  /* ---- rolling buffers fed by the poll loop ---- */
  function pushWind(c, at) {
    if (!c || !c.available || c.tws == null || c.twd == null) return;
    const now = at != null ? at : Date.now() / 1000;
    App.windHist.push({ t: now, tws: c.tws, twd: c.twd });
    const cut = now - WIND_WIN_S;
    while (App.windHist.length && App.windHist[0].t < cut) App.windHist.shift();
    if (now - App.lastPersist > 30) { App.lastPersist = now; persistRace(); }   // survive a reload
  }
  /* persist a downsampled copy of the race wind + forecast history so a reload doesn't lose it */
  function persistRace() {
    try {
      const ds = dsample(App.windHist, 1800);
      store.set("windhist", JSON.stringify(ds.map((p) => [Math.round(p.t), Math.round(p.tws * 10) / 10, Math.round(p.twd)])));
      store.set("fcsthist", JSON.stringify(App.fcstHist));
    } catch (e) { /* quota / disabled — best effort */ }
  }
  function loadRace() {
    try {
      const now = Date.now() / 1000;
      const w = store.get("windhist");
      if (w) App.windHist = JSON.parse(w).map((a) => ({ t: a[0], tws: a[1], twd: a[2] })).filter((p) => p.t > now - WIND_WIN_S);
      const f = store.get("fcsthist");
      if (f) App.fcstHist = JSON.parse(f).filter((e) => e.t > now - FCST_WIN_S);
    } catch (e) { /* ignore */ }
  }
  /* pull the whole-race wind series from the onboard engine archive (authoritative + reload-proof) */
  async function fetchSeries() {
    const r = await fetchJSON("/series?minutes=" + SERIES_MIN, 8000);
    App.seriesHist = (r && r.available && Array.isArray(r.points)) ? r.points.filter((p) => p.tws != null) : [];
  }
  /* UP-COURSE OBSERVATIONS (engine /buoys): live NDBC/METAR stations + actual-vs-forecast — the
     wind detail's ladder. Fetched when the wind detail opens (slow-moving; engine caches ~10 min). */
  async function fetchBuoys() {
    const r = await fetchJSON("/buoys", 9000);
    if (r) App.buoys = r;
  }
  function buoysLadderHtml() {
    const b = App.buoys;
    if (!b || !b.available) return "";
    const dd = (v, unit, digits) => v == null ? "—"
      : (v > 0 ? "+" : "") + (digits ? v.toFixed(1) : Math.round(v)) + unit;
    const rows = (b.stations || []).map((s) => {
      const obs = s.tws_kn != null
        ? r0(s.tws_kn) + " kts @ " + s.twd_deg + "°" + (s.stale ? " ⚠" : "")
        : "<span class='muted'>dark</span>";
      const vsOwn = s.delta ? dd(s.delta.tws_kn, "k", 1) + " / " + dd(s.delta.twd_deg, "°") : "—";
      const f = s.forecast, big = f && (Math.abs(f.vs.tws_kn) >= 4 || Math.abs(f.vs.twd_deg) >= 20);
      const vsFc = f ? dd(f.vs.tws_kn, "k", 1) + " / " + dd(f.vs.twd_deg, "°") : "—";
      return "<tr" + (s.up_course ? " class='bl-up'" : "") + "><td>" + esc2(s.name) +
        (s.shore ? " <span class='bl-shore'>shore</span>" : "") +
        (s.up_course ? " ▲" : "") + "</td>" +
        "<td>" + s.range_nm + "nm @" + s.bearing + "°</td>" +
        "<td>" + obs + (s.age_min != null ? " <span class='muted'>" + s.age_min + "m</span>" : "") + "</td>" +
        "<td>" + vsOwn + "</td>" +
        "<td" + (big ? " style='color:var(--act);font-weight:700'" : "") + ">" + vsFc + "</td></tr>";
    }).join("");
    if (!rows) return "";
    const up = b.upcourse;
    const head = up
      ? "<div class='dc-foot'>▲ " + esc2(up.name) + " up-course " + up.range_nm + " nm: " +
        dd(up.tws_delta_kn, " kts", 1) + " vs here, " + dd(up.twd_shift_deg, "°") + " shift" +
        (up.vs_forecast ? " · vs plan " + dd(up.vs_forecast.tws_kn, "k", 1) + " / " + dd(up.vs_forecast.twd_deg, "°") : "") +
        (up.shore ? " (shore)" : "") + "</div>" : "";
    return "<div class='rc-title' style='margin-top:10px'>Stations up the course</div>" +
      head +
      "<div class='bl-wrap'><table class='bl-tbl'><thead><tr><th>station</th><th>where</th><th>obs</th>" +
      "<th title='station minus our wind'>vs us</th>" +
      "<th title='station minus the plan forecast'>vs plan</th></tr></thead>" +
      "<tbody>" + rows + "</tbody></table></div>" +
      "<div class='dc-foot'>Shore stations read light. Trust their direction more.</div>";
  }
  /* a med / low confidence → a plain word; "" when sure (the default) and for the engine's own reads */
  const CONF_WORD = { high: "", med: "fairly sure", medium: "fairly sure", low: "unsure" };
  function confWord(c) { return CONF_WORD[String(c == null ? "" : c).toLowerCase()] || ""; }
  /* a BASED ON reference → plain words: the copilot grounds on `playbook:<variant>` and
     `play:<id>` refs; the crew reads "plan <variant>" and "what-if <id>" */
  function basedTxt(b) {
    const s = String(b == null ? "" : b);
    if (s === "playbook:forecast_fingerprint") return "plan forecast";
    if (s.indexOf("playbook:") === 0) return "plan " + s.slice(9).trim();
    if (s.indexOf("play:") === 0) return "what-if " + s.slice(5).trim();
    return s;
  }
  function esc2(s) { return String(s == null ? "" : s).replace(/[<>&"]/g, (c) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;" }[c])); }
  /* ============ COURSE MAP (Time-to-Mark detail): the plan course to scale + the boat ============
     Equirectangular nm projection (x = lon·cos(midlat)·60, y = −lat·60) — plenty accurate at
     course scale, zero tiles/network. Marks + legs come from the loaded course (/course, read
     again each time the detail opens: a homework push mid-day replaces it, #184-5), the boat is
     the live /navigator position; the leg being sailed is highlighted and the dashed line is
     boat → next mark. Redraws with the 3-s poll. */
  /* The course a plan was read against (Codex round 8): the route id and every mark's name and
     position (5 decimals, ~1 m). The cached plan is drawn only while it equals the course's now. */
  function courseSig(c) {
    if (!c || !Array.isArray(c.marks)) return null;
    const f = (v) => (typeof v === "number" ? v.toFixed(5) : "?");
    return String(c.route || "") + "|" + c.marks.map((m) => (m && m.name) + "@" + f(m && m.lat) + "," + f(m && m.lon)).join(";");
  }
  async function fetchCourse() {
    const r = await fetchJSON("/course", 8000);
    if (!r) return;                       // no answer: keep the map we have
    App.courseMap = r.available && (r.marks || []).length >= 2 ? r : null;
    App.courseFirst = (r.available && (r.marks || []).find((m) => validPos(m))) || null;
    // the course changed under a cached plan (a mark moved, added, renamed): the plan goes now
    // and is read again at once, not on its 2 min timer
    if (App.pbTrack && !planOnCourse()) {
      App.pbTrack = null;
      fetchTrack().then(() => drawChart());
    }
  }
  async function fetchTrack() {   // NOT memoized — a mid-day re-push replaces the playbook
    const r = await fetchJSON("/playbook/track", 8000);
    // a plan the engine says is for another course (course_hash null) is never kept (#595)
    const other = r && "course_hash" in r && !r.course_hash;
    App.pbTrack = r && r.available && !other && (r.points || []).length >= 2 ? r : null;
    App.pbTrackSig = courseSig(App.courseMap);   // stamped with the course it landed against
    // the plan is for a course other than the one we hold: our course read is the old one (the
    // course changed while it was in flight). Read it again now (at most every 5 s), not in 30 s.
    const t = App.pbTrack, c = App.courseMap;
    if (t && c && typeof t.course_hash === "string" && typeof c.course_hash === "string" &&
        t.course_hash !== c.course_hash && Date.now() - (App.courseAskAt || 0) >= COURSE_RECHECK_MS) {
      App.courseAskAt = Date.now();
      fetchCourse().then(() => drawChart());
    }
  }
  /* Is the cached plan for the course loaded now? The engine names the course a plan is for
     (`course_hash` on /playbook/track) the way /course names the course aboard (#595): equal =
     the same course, whatever changed while either read was in flight, and an old playbook left
     aboard after a course change is never drawn. An engine from before that field: the plan is
     stamped with the course current when its read landed (#552). */
  function planOnCourse() {
    const t = App.pbTrack, c = App.courseMap;
    if (!t || !c) return false;
    if ("course_hash" in t) return !!t.course_hash && t.course_hash === c.course_hash;
    return App.pbTrackSig === courseSig(c);
  }
  /* the Time to Mark detail's map: the race chart (racechart.js, the one beside the tiles too)
     drawn bigger, over the whole course, with the leg-line offset and the full laylines legend */
  function courseMapHtml() {
    const c = App.courseMap, nav = App.nav;
    if (!c || !nav || !nav.position || nav.position.lat == null) return "";
    const W = 512, H = 400;
    const b = RC.build(chartInputs("course", W, H));
    if (b.empty != null) return "";
    let foot = b.foot;
    const same = courseMatches(c, nav);
    const ni = same && nav.next_mark && nav.next_mark.index;
    if (!same) foot = "Course changed. Reading it…";
    if (same && !b.foot && nav.next_mark && nav.next_mark.distance_nm != null) foot = esc2(nav.next_mark.name || "next mark");
    if (typeof ni === "number" && ni >= 1 && ni < c.marks.length) {
      // our planar offset from the active leg line (+ve = right of it, screen y down)
      const ref = LONAXIS.centre(c.marks.map((m) => m.lon));
      const mk = LONAXIS.onAxis(c.marks, ref), q0 = LONAXIS.onAxis([nav.position], ref)[0];
      const KX = Math.cos(q0.lat * D2R) * 60, nm = (p) => [p.lon * KX, -p.lat * 60];
      const a = nm(mk[ni - 1]), z = nm(mk[ni]), q = nm(q0);
      const dx = z[0] - a[0], dy = z[1] - a[1], len = Math.hypot(dx, dy) || 1;
      const cross = (dx * (q[1] - a[1]) - dy * (q[0] - a[0])) / len;
      foot += " · " + r1(Math.abs(cross)) + " nm " + (cross > 0 ? "right" : "left") + " of the leg line";
    }
    if (planOnCourse()) foot += (foot ? " · " : "") + "plan = " + esc2(App.pbTrack.variant_label || App.pbTrack.variant);
    const lay = same && nav.leg && nav.leg.laylines;
    return '<div class="rc-title" style="margin-top:10px">Course and plan</div>' +
      RC.wrap(b, W, H, "rc-svg rc-big") +
      (b.key.length ? '<div class="rc-key">' + RC.keyHtml(b.key) + "</div>" : "") +
      (foot ? '<div class="dc-foot">' + foot + "</div>" : "") +
      (lay && LAYLINES.legend(lay) ? '<div class="dc-foot ll-legend">' + esc2(LAYLINES.legend(lay)) + "</div>" : "") +
      '<div class="dc-foot">' + NO_LAND + "</div>";
  }
  /* ============ THE RACE CHART beside the tiles (#391, UX U4) ============
     The same drawing as the Time to Mark map (racechart.js), sized to its panel: the course and
     marks, the plan route, the new route from the last Re-route now, our track, the laylines
     (plain and with current) and our boat, with the position's age in its head. Tap it for the
     Time to Mark detail. Smooth on the iPad: it is rebuilt at most once a second, the page is only
     touched when the drawing changed, and nothing is drawn while the page is hidden. */
  const NO_LAND = "Shoreline not shown.";
  const CHART_MIN_MS = 1000;
  const COURSE_EVERY = 30000;     // the course and the plan route: re-read so a mid-day push shows
  const TRACK_EVERY = 120000;
  const WAKE_EVERY_MS = 15000;    // our track: one point every 15 s, the last 2 h
  const WAKE_KEEP_MS = 2 * 3600 * 1000;
  function pushWake(pos, at) {
    if (!validPos(pos)) return;
    const w = App.wake, last = w[w.length - 1];
    if (last && at - last.t < WAKE_EVERY_MS) return;
    w.push({ lat: pos.lat, lon: pos.lon, t: at });
    while (w.length && at - w[0].t > WAKE_KEEP_MS) w.shift();
  }
  /* how old one poll source is NOW (ms); Infinity = dropped; undefined = never asked */
  function liveAge(src, now) {
    // #593: a slow source asked for but never answered is gone past its bar, not skipped
    if (SRC_EVERY[src]) return DA.pollAge(App.at[src], App.asked[src], now, staleBar(src));
    if (App.ages[src] === Infinity) return Infinity;
    return App.fresh[src] ? now - App.fresh[src].t : undefined;
  }
  /* a tile's data age (dataage.js): its oldest poll input, and for the instrument tiles the
     engine's own channel ages. null in demo (the scenarios have no clock). */
  function tileDataAge(key, staleMs, positionOnly) {
    if (App.src !== "live") return null;
    const now = Date.now();
    let worst;
    for (const src of (key === "route" ? [] : TILE_SRC[key] || [])) {
      const a = liveAge(src, now);
      if (a === undefined) continue;
      if (a === Infinity) { worst = Infinity; break; }
      worst = worst === undefined ? a : Math.max(worst, a);
    }
    if (key === "route") worst = App.rrAt ? now - App.rrAt : undefined;
    if (worst === undefined) return null;
    const condMs = liveAge("conditions", now);
    // a tile built on instrument channels is only as fresh as the /conditions answer it reads them
    // from: held past its bar = old; dropped or never answered = old, "no sensor data" (Codex round 4)
    const condLink = DA.TILE_CHANNELS[key]
      ? { ms: condMs, gone: condMs === undefined || condMs === Infinity || !App.cond,
          old: condMs !== undefined && condMs >= staleBar("conditions") }
      : null;
    // Time to Mark on a made-good ETA also stands on SOG and COG; the chart's position age doesn't
    const extra = key === "eta" && !positionOnly ? DA.etaExtra(App.nav) : [];
    // #594: the battery reading's own age from /power, not just how old the /power answer is
    const sensors = key === "bank" ? DA.powerSensors(App.power, worst)
      : DA.sensorsFor(key, App.cond, condMs === Infinity ? undefined : condMs, extra);
    return DA.of(worst, !!staleMs, sensors, condLink);
  }
  /* the age chip on a tile face: quiet while current, "40 s old" once not. `data-why` says which
     clock made it old (the link, or the engine calling a sensor late or dead). */
  function ageChipHtml(a) {
    if (!a) return "";
    // current (or nothing yet): quiet, in the tile's foot corner, so it never squeezes the name
    if (a.state === "ok" || a.state === "none")
      return '<span class="t-dage ' + a.state + '" title="' + esc2(a.say) + '">' + esc2(a.text) + "</span>";
    return '<span class="t-age ' + a.state + '" data-why="' + a.why + '" title="' + esc2(a.say) + '">⏱ ' +
      esc2(a.text) + "</span>";
  }
  /* The boat's direction on the north-up chart, in degrees TRUE. /conditions sends `heading` with
     `heading_ref` ("true", or "magnetic" when only a magnetic compass reads, #183-8). The engine
     sends no magnetic variation to the console, so a magnetic heading is never drawn: COG (true,
     from the GPS) stands in, and so it does when the ref is missing (an older engine). Neither:
     null, and the boat is a dot. */
  function chartHeading() {
    const c = App.cond;
    if (!c || c.available === false) return null;
    const num = (v) => typeof v === "number" && isFinite(v);
    if (c.heading_ref === "true" && num(c.heading)) return c.heading;
    return num(c.cog) ? c.cog : null;
  }
  /* the newest route from Re-route now (the GPU's, or the sensor computer's own), from the status
     poll: {src, r, id}, or null */
  function rrLatest() {
    const rr = App.rr;
    if (!rr || (rr.latest !== "orin" && rr.latest !== "pi")) return null;
    const r = rr.latest === "pi" ? (rr.pi || {}).result : rr.result;
    if (!r || typeof r !== "object") return null;
    return { src: rr.latest, r: r, id: rr.latest + ":" + (r.job_id || r.computed_at || r.finished_at || r.depart_epoch || "") };
  }
  /* The status poll drops the route's track (compact=1). Its line is read in full ONCE per new
     route (GET /reroute for the GPU's, GET /reoptimize for the sensor computer's), never per poll;
     a failed read is tried again after 30 s. */
  async function syncRouteLine() {
    if (App.src !== "live") return;
    const lt = rrLatest();
    if (!lt) { if (App.rrLine) { App.rrLine = null; drawChart(); } return; }
    const L = App.rrLine;
    if (L && L.id === lt.id) { L.old = !!lt.r.old_course; L.ageS = lt.r.age_s; L.at = App.rrAt; return; }
    // a newer route than the one drawn: the old line goes NOW, so it is never shown under the new
    // route's name while (or if) its own line can't be read
    if (L) { App.rrLine = null; drawChart(true); }
    if (App.rrLineTry && App.rrLineTry.id === lt.id && Date.now() - App.rrLineTry.at < 30000) return;
    App.rrLineTry = { id: lt.id, at: Date.now() };
    const full = await fetchJSON(lt.src === "pi" ? "/reoptimize" : "/reroute", 12000);
    // generation guard: by the time the read lands the poll may report a newer route (or none);
    // an older read must never overwrite it
    const now = rrLatest();
    if (!now || now.id !== lt.id) return;
    const r = full && (lt.src === "pi" ? full : full.result);
    const pts = r && (lt.src === "pi" ? r.path : r.points);
    if (!Array.isArray(pts) || pts.length < 2) return;
    // the full read must be the route the poll saw: a newer one may have landed in between
    if (lt.src + ":" + (r.job_id || r.computed_at || r.finished_at || r.depart_epoch || "") !== lt.id) return;
    App.rrLine = { id: lt.id, points: pts, by: lt.src === "pi" ? "sensor computer" : "GPU",
      old: !!lt.r.old_course, ageS: lt.r.age_s, at: App.rrAt };
    drawChart(true);
  }
  /* the route line to draw, or null: a route made for an old course is not drawn (its tile says so) */
  function chartRoute() {
    const L = App.rrLine;
    if (!L || L.old || App.src !== "live") return null;
    const age = typeof L.ageS === "number" ? L.ageS + (Date.now() - L.at) / 1000 : null;
    return { points: L.points, by: L.by, age: age == null ? "" : RT.agoTxt(age) };
  }
  function positionAge() {
    return tileDataAge("eta", (liveAge("navigator", Date.now()) || 0) >= STALE_AFTER_MS, true);
  }
  /* Do /navigator and /course describe the same course? Neither sends a course hash, so it is
     judged on what both do send (Codex on #552): the route id (`route` on both), the mark count
     (navigator `marks_total` vs the course's marks) and the next mark's name at its index. Any
     one that disagrees = not the same course. Something neither side sends is not judged. */
  function courseMatches(c, nav) {
    if (!c || !nav) return false;
    if (nav.route != null && c.route != null && nav.route !== c.route) return false;
    const marks = c.marks || [];
    if (typeof nav.marks_total === "number" && nav.marks_total !== marks.length) return false;
    const nm = nav.next_mark;
    if (nm && typeof nm.index === "number") {
      const m = marks[nm.index];
      if (!m) return false;
      if (nm.name != null && m.name != null && nm.name !== m.name) return false;
      if (!sameMarkSpot(nav.position, nm, m)) return false;   // a mark moved, same name (Codex round 4)
    }
    return true;
  }
  /* Is the course's mark where the navigator says the next mark is? /navigator sends no mark
     position, but it sends our position and the range and bearing to the mark, both measured from
     the same fix (vps/agent/app/navigator.py: haversine on R = 3440.065 nm, initial great-circle
     bearing). The point they lead to is compared with the course's mark. The tolerance is what the
     rounding allows: 10 m, + 0.005 nm (range to 0.01 nm), + range × sin 0.05° (bearing to 0.1°),
     + 2 m (position to 5 decimals): 21 m at 1 nm, about 170 m at 100 nm. Anything missing: not judged. */
  const R_NM = 3440.065;
  function sameMarkSpot(pos, nm, m) {
    const n = (v) => typeof v === "number" && isFinite(v);
    if (!pos || !n(pos.lat) || !n(pos.lon) || !n(nm.distance_nm) || !n(nm.bearing_deg) || !n(m.lat) || !n(m.lon)) return true;
    const d = nm.distance_nm / R_NM, b = nm.bearing_deg * D2R, p1 = pos.lat * D2R, l1 = pos.lon * D2R;
    const p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(b));
    const l2 = l1 + Math.atan2(Math.sin(b) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
    const dp = p2 - m.lat * D2R, dl = l2 - m.lon * D2R;
    const h = Math.sin(dp / 2) ** 2 + Math.cos(p2) * Math.cos(m.lat * D2R) * Math.sin(dl / 2) ** 2;
    const gap = 2 * R_NM * Math.asin(Math.min(1, Math.sqrt(h)));
    const tol = 10 / 1852 + 0.005 + nm.distance_nm * Math.sin(0.05 * D2R) + 2 / 1852;
    return gap <= tol;
  }
  /* A course switch: the navigator moves at once, /course only on its 30 s read. Until they agree
     the chart draws no next-mark line, no laylines, no route and no plan (they would point at the
     wrong mark), and /course and the plan are read again at once (at most every 5 s). */
  const COURSE_RECHECK_MS = 5000;
  function checkCourse() {
    if (App.src !== "live" || !App.nav || !App.nav.route) return;
    if (App.courseMap && courseMatches(App.courseMap, App.nav)) return;
    if (Date.now() - (App.courseAskAt || 0) < COURSE_RECHECK_MS) return;
    App.courseAskAt = Date.now();
    fetchChartData(true);              // the course and the plan both: a new course has its own plan
  }
  function chartInputs(view, W, H, padTop) {
    const pa = positionAge();
    const same = courseMatches(App.courseMap, App.nav);
    const nav = same || !App.nav ? App.nav
      : Object.assign({}, App.nav, { next_mark: null, leg: null });   // no line, no laylines
    // a plan or route made for another course is not drawn over this one (Codex round 7)
    const planOk = same && planOnCourse();
    return { course: App.courseMap, nav: nav, plan: planOk ? App.pbTrack : null, route: same ? chartRoute() : null, wake: App.wake,
      heading: chartHeading(), posOld: !!pa && pa.state !== "ok", view: view, W: W, H: H, padTop: padTop || 0,
      padTopW: padTop ? 170 : 0,   // the Leg / Course buttons' width (2 x 64+ px, gaps, padding)
      courseChanged: !same };
  }
  function setHtml(el, html, cacheKey) {
    if (!el || App.chartCache[cacheKey] === html) return;
    App.chartCache[cacheKey] = html;
    el.innerHTML = html;
  }
  function drawChart(force) {
    const box = document.getElementById("rchMap");
    if (!box || document.hidden) return;
    const now = Date.now();
    if (!force && now - App.chartAt < CHART_MIN_MS) {
      if (!App.chartTimer) App.chartTimer = setTimeout(() => { App.chartTimer = null; drawChart(true); }, CHART_MIN_MS);
      return;
    }
    App.chartAt = now;
    const W = Math.round(Number(box.clientWidth) || 0), H = Math.round(Number(box.clientHeight) || 0);
    if (!(W > 40 && H > 40)) return;           // hidden (a narrow screen) or not laid out yet
    let map, key = "", foot = "", age = "";
    if (App.src !== "live") map = '<p class="rch-empty">No chart in demo.</p>';
    else {
      const b = RC.build(chartInputs(App.chartView, W, H, 56));   // 56: clear of the Leg / Course buttons
      if (b.empty != null) map = '<p class="rch-empty">' + esc2(b.empty) + "</p>";
      else {
        map = RC.wrap(b, W, H);
        key = RC.keyHtml(b.key);
        foot = b.foot;   // "Shoreline not shown." has its own line (#rchNoLand), never cut
        if (!courseMatches(App.courseMap, App.nav)) foot = "Course changed. Reading it…";
      }
      const pa = positionAge();
      if (pa) age = '<span class="rch-age ' + (pa.state === "ok" ? "ok" : "old") + '" title="' + esc2(pa.say) + '">Position ' +
        esc2(pa.text) + "</span>";
    }
    setHtml(box, map, "map");
    setHtml(document.getElementById("rchKey"), key, "key");
    setHtml(document.getElementById("rchFoot"), foot, "foot");
    setHtml(document.getElementById("rchAge"), age, "age");
  }
  function setChartView(v) {
    App.chartView = v === "course" ? "course" : "leg";
    store.set("chartView", App.chartView);
    document.querySelectorAll(".rch-view").forEach((b) => {
      const on = b.dataset.view === App.chartView;
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    drawChart(true);
  }
  async function fetchChartData(withTrack) {
    if (App.src !== "live") return;
    await fetchCourse();                 // the course first: the plan is stamped with the course it lands on
    if (withTrack) await fetchTrack();
    drawChart();
  }

  /* ============ NAVIGATOR CONTROLS (Time-to-Mark detail, #246) ============
     Start = a new run from the first mark (tap twice: a stray tap mid-race costs nothing, and
     Undo puts it back anyway). Undo last mark = back one mark change. The picker sets the next
     mark by its place in the course, so lap 2's Windward is not lap 1's. Shown only where the
     engine says marks can be changed (`progress`). */
  let navStartUntil = 0;
  function navControlsHtml() {
    const nav = App.nav;
    if (App.src !== "live" || !nav || !nav.available || !nav.progress) return "";
    const pr = nav.progress, armed = Date.now() < navStartUntil;
    const c = App.courseMap;
    const ni = nav.next_mark ? nav.next_mark.index : null;
    let pick = "";
    if (c && c.route === nav.route && (c.marks || []).length) {
      pick = '<select class="nav-pick" aria-label="Next mark">' + c.marks.map((m, i) =>
        '<option value="' + i + '"' + (i === ni ? " selected" : "") + ">" + (i + 1) + ". " +
        esc2(m.name) + "</option>").join("") + "</select>";
    }
    return '<div class="cw-btns nav-ctl">' +
      '<button class="cw-btn nav-btn' + (armed ? " armed" : "") + '" data-nav="start">' +
      (armed ? "Tap again to start" : "Start") + "</button>" +
      '<button class="cw-btn nav-btn" data-nav="undo"' + (pr.can_undo ? "" : " disabled") +
      ">Undo last mark</button>" + pick + "</div>" +
      (App.navNote ? '<div class="dc-foot">' + esc2(App.navNote) + "</div>" : "");
  }
  async function navAction(kind, index) {
    if (kind === "start" && Date.now() >= navStartUntil) {
      navStartUntil = Date.now() + 5000;
      if (App.openTile === "eta") populateDetail("eta", false);
      setTimeout(() => { if (App.openTile === "eta") populateDetail("eta", false); }, 5200);
      return null;
    }
    navStartUntil = 0;
    const path = kind === "start" ? "/navigator/start" : kind === "undo" ? "/navigator/undo" : "/navigator/mark";
    const r = await postJSON(path, kind === "mark" ? { index: index } : {}, 8000);
    App.navNote = !r ? "No answer from the boat. Try again." : r.ok ? "Next mark: " + r.next_mark + "." : r.note || "Not changed.";
    const nav = await fetchJSON("/navigator", 8000);
    if (nav) App.nav = nav;
    if (App.openTile === "eta") populateDetail("eta", false);
    return r;
  }
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest(".nav-btn[data-nav]");
    if (b && !b.disabled) navAction(b.dataset.nav);
  });
  document.addEventListener("change", (e) => {
    const sel = e.target.closest && e.target.closest(".nav-pick");
    if (sel) navAction("mark", parseInt(sel.value, 10));
  });
  if (CE) CE.attach({ post: postJSON, get: fetchJSON, device: () => deviceLabel(),
    redraw: () => { if (App.openTile === "eta") populateDetail("eta", false); },
    after: async () => {             // a changed course: the map and the next mark read again
      await fetchCourse();
      const nav = await fetchJSON("/navigator", 8000);
      if (nav) App.nav = nav;
    } });
  /* best available race history: the engine archive (authoritative) + the live tail not yet archived;
     falls back to the client buffer when the archive is empty (e.g. on the bench). */
  function raceData() {
    if (App.seriesHist && App.seriesHist.length) {
      const lastT = App.seriesHist[App.seriesHist.length - 1].t;
      const tail = App.windHist.filter((p) => p.t > lastT + 1);
      return App.seriesHist.concat(tail);
    }
    return App.windHist;
  }
  function pushForecast(fc) {
    if (!fc || !fc.available || !fc.hours || !fc.hours.length) return;
    const now = Date.now() / 1000;
    const last = App.fcstHist[App.fcstHist.length - 1];
    if (last && now - last.t < 55) return;
    App.fcstHist.push({ t: now, hours: fc.hours.map((h) => ({ in_h: h.in_h, tws: h.tws, twd: h.twd })) });
    const cut = now - FCST_WIN_S;
    while (App.fcstHist.length && App.fcstHist[0].t < cut) App.fcstHist.shift();
  }
  /* observed wind nearest a point `agoSec` in the past (0 = latest); null when no sample lies
     within OBS_TOL_S of it. "Now" gets the same bound as the lookbacks (#45.5a): the newest sample
     of a history that stopped two hours ago is not "now", and nor is a lookback point that falls
     in a gap. */
  const OBS_TOL_S = 60;
  function observedAt(agoSec) {
    const h = raceData(); if (!h.length) return null;
    const now = Date.now() / 1000, target = now - agoSec;
    let best = null, bd = 1e9;
    for (const p of h) { const d = Math.abs(p.t - target); if (d < bd) { bd = d; best = p; } }
    return best && bd <= OBS_TOL_S ? { tws: best.tws, twd: best.twd } : null;
  }
  /* interpolate a forecast series (ascending in_h) to a given hours-ahead value */
  function fcstAt(hours, h) {
    if (!hours || !hours.length) return null;
    if (h <= hours[0].in_h) return { tws: hours[0].tws, twd: hours[0].twd };
    for (let i = 0; i < hours.length - 1; i++) {
      const a = hours[i], b = hours[i + 1];
      if (h >= a.in_h && h <= b.in_h) {
        const f = (h - a.in_h) / ((b.in_h - a.in_h) || 1);
        return { tws: a.tws + (b.tws - a.tws) * f, twd: (a.twd + angDiff(b.twd, a.twd) * f + 360) % 360 };
      }
    }
    const last = hours[hours.length - 1];
    return { tws: last.tws, twd: last.twd };
  }
  /* what an earlier forecast predicted for time T (=agoSec back) vs what was actually observed then */
  function fcstVsActual(agoSec) {
    const actual = observedAt(agoSec);
    const now = Date.now() / 1000, target = now - agoSec;
    let best = null, bd = 1e9;
    for (const e of App.fcstHist) { if (e.t <= target) { const d = target - e.t; if (d < bd) { bd = d; best = e; } } }
    if (!best || !actual) return null;
    const fcst = fcstAt(best.hours, (target - best.t) / 3600);
    return fcst ? { fcst: fcst, actual: actual } : null;
  }
  /* SVG polyline of TWD deviation from the window mean (right = up, left = down) — detail only */
  function makeTwdSpark(hist, w, h) {
    if (!hist || hist.length < 3) return "";
    const mean = circMeanDeg(hist.map((p) => p.twd));
    const devs = hist.map((p) => angDiff(p.twd, mean));
    const maxAbs = Math.max(6, Math.max.apply(null, devs.map(Math.abs)));
    const t0 = hist[0].t, span = (hist[hist.length - 1].t - t0) || 1, pad = 3;
    const pts = hist.map((p, i) => {
      const x = pad + ((p.t - t0) / span) * (w - 2 * pad);
      const y = h / 2 - (devs[i] / maxAbs) * (h / 2 - pad);
      return x.toFixed(1) + "," + y.toFixed(1);
    }).join(" ");
    return '<svg class="spark" viewBox="0 0 ' + w + ' ' + h + '" width="100%" height="' + h + '" preserveAspectRatio="none">' +
      '<line class="spark-mid" x1="0" y1="' + (h / 2) + '" x2="' + w + '" y2="' + (h / 2) + '"/>' +
      '<polyline class="spark-line" points="' + pts + '"/></svg>';
  }
  /* ---- race-length TWS chart (dynamic; re-rendered each poll while the detail is open) ---- */
  function fmtDur(s) { s = Math.round(s); if (s < 90) return s + "s"; const m = Math.round(s / 60); if (m < 90) return m + "m"; return Math.floor(m / 60) + "h " + (m % 60) + "m"; }
  function dsample(hist, max) {
    if (!hist || hist.length <= max) return hist || [];
    const stride = Math.ceil(hist.length / max), out = [];
    for (let i = 0; i < hist.length; i += stride) out.push(hist[i]);
    if (out[out.length - 1] !== hist[hist.length - 1]) out.push(hist[hist.length - 1]);
    return out;
  }
  function raceChart(hist, w, h) {
    if (!hist || hist.length < 2) return '<span class="dc-empty">collecting race data…</span>';
    // #561: labels 16 units (.ax-lab.lg): >= 14 px down to the 820-wide detail (512 units in ~480 px)
    const padL = 36, padR = 6, padT = 8, padB = 20;
    const t0 = hist[0].t, t1 = hist[hist.length - 1].t, span = (t1 - t0) || 1;
    const tws = hist.map((p) => p.tws);
    let lo = Math.min.apply(null, tws), hi = Math.max.apply(null, tws);
    if (hi - lo < 3) { const m = (hi + lo) / 2; lo = m - 1.5; hi = m + 1.5; }
    lo = Math.max(0, Math.floor(lo - 1)); hi = Math.ceil(hi + 1);
    const X = (t) => padL + ((t - t0) / span) * (w - padL - padR);
    const Y = (v) => padT + (1 - (v - lo) / ((hi - lo) || 1)) * (h - padT - padB);
    const step = Math.max(2, Math.round((hi - lo) / 4));
    let grid = "", ylab = "";
    for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) {
      const y = Y(v).toFixed(1);
      grid += '<line class="ax-grid" x1="' + padL + '" y1="' + y + '" x2="' + (w - padR) + '" y2="' + y + '"/>';
      ylab += '<text class="ax-lab lg" x="' + (padL - 4) + '" y="' + (Y(v) + 5).toFixed(1) + '" text-anchor="end">' + v + '</text>';
    }
    let xlab = "";
    [[t0, "−" + fmtDur(span)], [t0 + span / 2, "−" + fmtDur(span / 2)], [t1, "now"]].forEach(([t, lab]) => {
      // the ends anchored inward so "now" and the first label are never cut at the chart's edge
      const anchor = t === t0 ? "start" : t === t1 ? "end" : "middle";
      xlab += '<text class="ax-lab lg" x="' + X(t).toFixed(1) + '" y="' + (h - 4) + '" text-anchor="' + anchor + '">' + lab + '</text>';
    });
    const pts = hist.map((p) => X(p.t).toFixed(1) + "," + Y(p.tws).toFixed(1)).join(" ");
    return '<svg class="rchart" viewBox="0 0 ' + w + ' ' + h + '" width="100%" preserveAspectRatio="xMidYMid meet">' +
      grid + '<polyline class="rc-line" points="' + pts + '"/>' +
      '<circle class="rc-dot" cx="' + X(t1).toFixed(1) + '" cy="' + Y(hist[hist.length - 1].tws).toFixed(1) + '" r="3"/>' + ylab + xlab + '</svg>';
  }
  /* deterministic demo race series so the chart shows in DEMO mode */
  function genDemoRace(esc) {
    const n = 90, now = Date.now() / 1000, span = 2 * 3600, arr = [];
    for (let i = 0; i < n; i++) {
      const f = i / (n - 1), t = now - span * (1 - f);
      const base = esc ? 10 + 6 * f : 12 + Math.sin(f * 6) * 1.5;
      const tws = Math.max(2, base + Math.sin(i * 0.7) * 1.2 + (esc ? Math.sin(i * 0.3) : 0));
      const twd = (esc ? 248 + 14 * f : 245 + Math.sin(f * 5) * 5) + Math.sin(i * 0.9) * 3;
      arr.push({ t: t, tws: tws, twd: twd });
    }
    return arr;
  }

  /* `wrap`: a long label (a boat name, a plan option) takes a second line instead of being cut (#559) */
  function rowsHtml(rows, wrap) {
    if (!rows) return "";
    return '<div class="t-rows' + (wrap ? " wrap" : "") + '">' + rows.map((r) => {
      if (r.sep) return '<div class="t-row rsub"><span class="rl">' + r.label + '</span></div>';
      const cls = r.hdr ? "t-row hdr" : r.emph ? "t-row emph" : "t-row";
      const lbl = '<span class="rl">' + (r.label != null ? r.label : "") + '</span>';
      return '<div class="' + cls + '">' + lbl + (r.cols || []).map((c) => '<span class="rc">' + c + '</span>').join("") + '</div>';
    }).join("") + "</div>";
  }

  /* ============================ tile builders (live) ============================ */
  const BUILD = {
    wind(p) {
      // #247: wind past its dead limit (15 s) is not "now". Its last number stays with a red
      // age; no trend call is made from it.
      const wDead = rawDead(p.conditions, ["tws", "twd"]);
      if (wDead != null) {
        const raw = p.conditions.raw, tws = (raw.tws || {}).value, twd = (raw.twd || {}).value;
        return { status: "watch",
          value: (tws != null && twd != null ? arrowKts(twd, tws) : "—") + " " + deadAge(wDead),
          sub: "no fresh wind", why: "No wind reading for " + fmtAge(wDead * 1000) + ". Showing the last one.",
          consider: "Wind sensor not sending. Check the masthead unit.", clears: "wind readings come back",
          based: ["boat wind, " + fmtAge(wDead * 1000) + " old"], conf: "engine" };
      }
      const pts = [["Now", 0], ["−60 min", 3600], ["−120 min", 7200]];
      const samples = pts.map(([lbl, ago]) => [lbl, observedAt(ago)]);
      // only a REAL current reading: past 30 min the engine drops dead wind from `raw` too, and a
      // null tws/twd is "no wind", not a steady breeze (#247)
      const live = p.conditions && p.conditions.available && p.conditions.tws != null && p.conditions.twd != null
        ? { tws: p.conditions.tws, twd: p.conditions.twd } : null;
      const nowS = samples[0][1] || live;
      if (!nowS) return NA(p.conditions && p.conditions.available ? "no live wind" : "collecting wind history…");
      if (!samples[0][1]) samples[0][1] = nowS;
      const rows = samples.map(([lbl, s], i) => ({ label: lbl, emph: i === 0, cols: [s ? arrowKts(s.twd, s.tws) : "—"] }));
      let oldest = null;
      for (let i = samples.length - 1; i >= 1; i--) { if (samples[i][1]) { oldest = samples[i][1]; break; } }
      let st = "ok", sub = "";
      if (oldest) {
        const dT = nowS.tws - oldest.tws, dD = angDiff(nowS.twd, oldest.twd);
        if (Math.abs(dT) >= 6 || Math.abs(dD) >= 12) st = "watch";
        sub = r0(oldest.tws) + "→" + r0(nowS.tws) + " kts" +
          (Math.abs(dD) >= 5 ? " · " + r0(Math.abs(dD)) + "° " + (dD > 0 ? "right" : "left") : " · steady dir");
      }
      const chart = twsTrendTile(App.src === "live" ? raceData() : null) || null;
      // #556: the direction in degrees on the face, not only the arrow (TWD is true)
      return { status: st, value: arrowKts(nowS.twd, nowS.tws) + " " + windDir(nowS.twd), sub: sub, chart: chart, rows: rows,
        // the one place the arrow legend is explained (the forecast tile uses the same arrows)
        why: "Arrows point downwind (a north wind points down)." +
          (oldest ? " Wind " + (nowS.tws >= oldest.tws ? "built" : "eased") + " from " + r0(oldest.tws) + " to " + r0(nowS.tws) + " kts." : ""),
        consider: st === "ok" ? "Steady. Play the shifts." : "Wind is building or shifting. Favour the new side, check sails.",
        clears: st === "ok" ? "—" : "the trend settles",
        based: [App.seriesHist && App.seriesHist.length ? "boat wind log (" + App.seriesHist.length + " points)" : "boat wind (" + App.windHist.length + " readings)"], conf: "engine" };
    },
    /* FORECAST: the multi-model PLUME from the Lab (engine /plume, cached aboard) on the face —
       the latest run of every router model along the planned route, the boat's own wind pinned
       at now — and the Open-Meteo rows (+60/+120, forecast vs actual) under it in the detail.
       Either alone is enough; with neither the tile is honestly empty. */
    forecast(p) {
      const fc = p.forecast && p.forecast.available && p.forecast.hours && p.forecast.hours.length ? p.forecast : null;
      const pl = plumeNow();
      const wait = App.src === "live" && !pl ? App.plumeWait || "" : "";
      if (!fc && !pl) return NA(wait || "no forecast");
      // the boat's measured wind — only a REAL reading (a null tws is "no wind", not 0 kts)
      const live = p.conditions && p.conditions.available && p.conditions.tws != null && p.conditions.twd != null
        ? { tws: p.conditions.tws, twd: p.conditions.twd } : null;
      // "Now" is the live /conditions wind only (#291): the strip nulls wind past its dead limit,
      // while the wind log's newest point counts as "now" for up to 60 s after the wind stops.
      // observedAt() stays for the history points (−60 / −120 min).
      const obs = live;
      App.fcObs = obs;                    // the plume detail pins the same reading at now
      const nowS = Date.now() / 1000;
      const fromPlume = (h) => {          // the models' mean at +h when there's no Open-Meteo series
        const sp = pl ? PL.spreadAt(pl, nowS + h * 3600) : null;
        return sp ? { tws: sp.mean_tws, twd: sp.mean_twd } : null;
      };
      let f60, f120;
      if (fc) {
        const aug = obs ? [{ in_h: 0, tws: obs.tws, twd: obs.twd }].concat(fc.hours) : fc.hours.slice();
        f60 = fcstAt(aug, 1.0); f120 = fcstAt(aug, 2.0);
      } else { f60 = fromPlume(1); f120 = fromPlume(2); }
      const v60 = fc ? fcstVsActual(3600) : null, v120 = fc ? fcstVsActual(7200) : null;
      const fwd = (x) => (x && x.tws != null ? arrowKts(x.twd, x.tws) : "—");
      const rows = [
        { label: "Now", emph: true, cols: [obs ? arrowKts(obs.twd, obs.tws) : "no wind reading"] },
        { label: "+60 min", cols: [fwd(f60)] },
        { label: "+120 min", cols: [fwd(f120)] },
      ];
      if (fc) rows.push(
        { sep: true, label: "FORECAST VS. ACTUAL" },
        { hdr: true, cols: ["forecast", "actual"] },
        { label: "−60 min", cols: v60 ? [fwd(v60.fcst), fwd(v60.actual)] : ["—", "collecting"] },
        { label: "−120 min", cols: v120 ? [fwd(v120.fcst), fwd(v120.actual)] : ["—", "collecting"] });
      // WATCH needs real numbers on both sides — a missing reading never raises it
      const big = (a, b, kt, deg) => !!(a && b && a.tws != null && b.tws != null &&
        (Math.abs(a.tws - b.tws) >= kt || Math.abs(angDiff(a.twd, b.twd)) >= deg));
      const bigChange = big(f120, obs, 6, 20);
      const badSkill = (v60 && big(v60.actual, v60.fcst, 4, 15)) || (v120 && big(v120.actual, v120.fcst, 5, 20));
      const st = bigChange || badSkill ? "watch" : "ok";
      const frozen = pl && PL.isFrozen(pl, nowS);
      const old = pl && !frozen && PL.isOld(pl);
      const chart = pl ? '<div class="pl-tile">' + PL.chartSvg(pl, { w: 270, h: 104, now: nowS, back_h: 3, ahead_h: 24,
        compact: true, field: "tws", obs: App.src === "live" ? raceData() : null, nowObs: obs }) + PL.legendHtml(pl) + "</div>" : null;
      const sub = !pl ? PL.esc(wait) : frozen ? '<b class="pl-old-tag">' + PL.esc(PL.frozenText(pl)) + "</b>"
        : pl.source === "onboard" ? PL.summary(pl, nowS, 6) + " · " + (old ? '<b class="pl-old-tag">' + PL.esc(PL.sourceText(pl)) + "</b>" : PL.esc(PL.sourceText(pl)))
        : PL.summary(pl, nowS, 6) + (old ? ' · <b class="pl-old-tag">data ' + PL.ageText(pl.age_s) + " old</b>" : "");
      const head = f60 && f60.tws != null ? "+60 min " + r0(f60.tws) + " kts" + (f120 && f120.tws != null ? ", +120 min " + r0(f120.tws) + " kts." : ".") : "";
      return { status: st, value: null, rows: rows, chart: chart, sub: sub,
        why: pl ? "Each forecast along your route. Bold = newest." + (frozen ? " Locked at the start." : "")
          : head ? "Forecast: " + head : "Forecast wind speed and direction.",
        consider: badSkill ? "Forecast has been off. Trust the live wind." : bigChange ? "Big change coming. Plan your sails." :
          frozen ? PL.frozenText(pl) + ". No updates while racing." :
          old ? "Forecast is " + PL.ageText(pl.age_s) + " old. Updates when back online." :
          obs ? "Forecast steady and matching." : "No wind reading. Check the wind sensor.",
        clears: st === "ok" ? "—" : "forecast matches again",
        based: (pl ? [(pl.source === "onboard" ? "Onboard, " : "") + PL.models(pl).length + " forecasts, " + (pl.age_s != null ? PL.ageText(pl.age_s) + " old" : "age ?")] : [])
          .concat(fc ? ["forecast + boat wind"] : []), conf: "engine" };
    },
    /* SAIL: reads the CREW-SET sail (the sails bar) and says how it fits the conditions —
       in range / overpowered / underpowered / wrong angle — with an arrow to the next change
       and WHEN: change now · at the next mark (leg-after geometry) · at an approaching
       crossover. Falls back to the optimal read when the crew hasn't set a sail. */
    sail(p) {
      const s = p.sail;
      if (!s || !s.available) return NA(s && s.note ? s.note : "no sail data");
      const crew = s.crew_sail;
      const fit = s.fit;
      const xo = s.next_crossover;
      const FIT = { in_range: "in range", overpowered: "OVERPOWERED", underpowered: "underpowered",
                    wrong_angle: "wrong sail for this angle", no_model: "logged" };
      let to = null, when = null, st = "ok";
      if (crew && fit && fit !== "in_range" && fit !== "no_model") {
        to = s.change_to || s.optimal_sail;
        when = "change now";
        st = "act";
      } else {
        // with a sail chart aboard (#544) the zones are the chart's, in the boat's sail names, and
        // a sail the chart also allows there (`ok`) is no change
        const cur = (s.source === "chart" && crew) ? crew : (s.hoisted_sail || s.optimal_sail);
        const fine = (x) => !!(x && cur && (x.ok || []).indexOf(cur) >= 0);
        // next-mark look-ahead: what does the leg AFTER the rounding want?
        const nr = (p.navigator || {}).next_rounding;
        if (nr && nr.exit_twa_deg != null) {
          const z = (s.zones || []).find((z) => z.twa_min <= nr.exit_twa_deg && nr.exit_twa_deg <= z.twa_max);
          if (z && z.sail !== cur && !fine(z)) {
            to = z.sail;
            const eta = ((p.navigator || {}).next_mark || {}).eta_min;
            when = "at " + (nr.exit_mark || "the next mark") + " (" + nr.maneuver + (eta != null ? ", ~" + r0(eta) + " min" : "") + ")";
            st = eta != null && eta <= 15 ? "watch" : "ok";
          }
        }
        if (!to && xo && xo.deg_away <= 8 && xo.to_sail !== cur && !fine(xo)) {
          to = xo.to_sail;
          when = "as you " + xo.direction + " (" + r0(xo.deg_away) + "° from here)";
          st = "watch";
        }
      }
      const base = crew || s.optimal_sail || "—";
      const value = to ? base + " → " + to : base;
      // #557: mid-peel the engine judges the new sail and names the one still up (peel_from)
      const peel = s.peel_from ? " · " + s.peel_from + " still up" : "";
      const sub = (crew ? (FIT[fit] || "crew-set") : "not set · best sail shown") + peel
        + (when ? " · " + when : (crew && fit === "in_range" && !peel ? " · no change ahead" : ""));
      // advisory watch coupling: a pending change with the watch boundary close by = extra
      // hands soon — say so (the crew decides; nothing is re-timed)
      const w = p.watch;
      const wNote = to && w && w.plan_set && w.active && w.mins_to_change != null && w.mins_to_change <= 30
        ? " Watch change in " + fmtMins(w.mins_to_change) + ": extra hands then."
        : "";
      return { status: st, value: value,
        sub: sub,
        why: (crew ? "You set " + crew + ". " : "Tap what's flying on the sails bar. ")
          + (s.recommendation || "") + wNote,
        consider: (to ? (when === "change now" ? "Change to " + to + " now." : "Get the " + to + " ready: " + when + ".") : "No change.") + wNote,
        clears: st === "ok" ? "—" : (to ? to + " hoisted" : "—"),
        based: ["you set " + (crew || "—"),
                "best sail " + s.optimal_sail + " at TWA " + r0(s.twa) + "°, " + r0(s.tws_used) + " kts" + (xo ? "; " + xo.to_sail + " in " + r0(xo.deg_away) + "°" : "")], conf: "engine" };
    },
    eta(p) {
      const n = p.navigator;
      if (!n || !n.available || !n.next_mark) return NA(n && n.note ? n.note : "no active course");
      const m = n.next_mark, e = m.eta_min;
      // #555: how far and which way, as well as when: "Windward · 2.4 nm · 215°T"
      const dist = m.distance_nm == null ? null : (m.distance_nm < 10 ? r1(m.distance_nm) : r0(m.distance_nm)) + " nm";
      const brg = m.bearing_deg == null ? null : Math.round(((m.bearing_deg % 360) + 360) % 360) % 360 + "°T";
      const where = [m.name, dist, brg].filter(Boolean).join(" · ");
      const away = dist ? " " + dist + (brg ? " away, bearing " + brg : " away") + "." : "";
      // not closing: no ETA, but where the mark is still holds (#608)
      if (e == null) return Object.assign(NA("no ETA: not closing on the mark"),
        { sub: where + " · not closing", why: "No ETA: not closing on " + m.name + "." + away });
      const st = e < 2 ? "act" : e < 5 ? "watch" : "ok";
      // no-break space keeps "30 min" together when the value wraps in a narrow tile (#73)
      const txt = e >= 60 ? Math.floor(e / 60) + "h " + r0(e % 60) + "\u00a0min" : r0(e) + "\u00a0min";
      return { status: st, value: txt, sub: where,
        why: "~" + r0(e) + " min to " + m.name + " at current speed." + away,
        consider: e < 5 ? "Mark in ~" + r0(e) + " min. Prep the rounding." : "On schedule for the mark.",
        clears: st !== "ok" ? "after the rounding" : "—", based: ["ETA " + r0(e) + " min to " + m.name], conf: "engine" };
    },
    /* FLEET: whole-fleet corrected-time STANDINGS estimate (crew decision 2026-07-08). Collision
       avoidance lives on the boat's dedicated gear — NOT here; the copilot's compact safety
       callout is the tablet's only collision surface. Face = our division standing; detail =
       the whole fleet ranked (◆ = a boat in OUR division), each row with its position source
       (live AIS · ⌛aged tracker fix, →DR = dead-reckoned forward · no fix) and the corrected
       delta vs us. Ranks are the REMAINING race on corrected time — start-time-free. */
    ais(p) {
      const fl = p.fleet;
      if (!fl) return NA("no fleet feed");
      if (fl.available === false) return NA(fl.note || "no fleet list. Load it in the Lab.");
      const st = fl.standings || [];
      if (!st.length) return NA("no boat positions yet");
      const orank = fl.own_rank || {};
      const ranked = st.filter((r) => r.rank != null);
      const meIdx = ranked.findIndex((r) => r.source === "own");
      const me = ranked[meIdx] || {};
      const fmtD = (cd) => { const m = Math.floor(Math.abs(cd) / 60), ss = Math.round(Math.abs(cd) % 60);
        return m + ":" + (ss < 10 ? "0" : "") + ss; };
      // face: our division standing (fall back to overall), rivals around us as the subtitle
      const value = orank.division != null && orank.division_of > 1
        ? ordinal(orank.division) + " of " + orank.division_of + " (div)"
        : orank.overall != null && orank.of > 1 ? ordinal(orank.overall) + " of " + orank.of : "—";
      const ahead = meIdx > 0 ? ranked[meIdx - 1] : null;
      const behind = meIdx >= 0 && meIdx < ranked.length - 1 ? ranked[meIdx + 1] : null;
      const subBits = [];
      if (ahead) subBits.push("▲ " + boatName(ahead) + " " + fmtD(ahead.corrected_delta_s));
      if (behind) subBits.push("▽ " + boatName(behind) + " " + fmtD(behind.corrected_delta_s));
      const basisTag = fl.corrected_basis === "full" ? "" : " · rest of race";
      const sub = noRankSub(fl, ranked, meIdx, orank) || ((subBits.join(" · ") || "standings (est.)") + basisTag);
      // tight racing on either side = watch (informational — there is no safety state here)
      const near = [ahead, behind].some((b) => b && Math.abs(b.corrected_delta_s) <= 120);
      // #559: a place number needs two ranked boats; alone, "1." would read as leading
      const numbered = ranked.length >= 2;
      const rows = [{ hdr: true, cols: ["to fin", "± corrected"] }].concat(
        st.slice(0, 10).map((r) => ({
          // #559: an unranked boat gets no "—" in front of its name: the name needs the room
          label: (numbered && r.rank != null ? r.rank + ". " : "") + (r.our_division ? "◆ " : "") +
                 esc2(fullBoatName(r)) + srcMark(r) + (r.source === "own" ? " (us)" : ""),   // whole name: the row wraps (#559)
          emph: r.source === "own" || r.our_division,
          cols: [r.dtf_nm != null ? r1(r.dtf_nm) + " nm" : "—",
                 r.source === "own" ? "—" : corrTxt(r)] })));
      const nAis = fl.count_ais || 0, nTrk = fl.count_tracker || 0;
      const nDr = st.filter((r) => r.dr_nm).length;
      const unranked = orank.unranked || 0;
      const basisTxt = fl.corrected_basis === "full"
        ? (fl.gun_source === "session" ? "Start time from the race log, so rough. " : "")
        : "Rest of race only. Load start times for full standings. ";
      const why = "Estimated corrected standings, " + (fl.roster_size || st.length) + " boats. " + basisTxt +
        nAis + " on AIS, " + nTrk + " from the tracker (delayed" + (nDr ? ", " + nDr + " estimated forward" : "") + ")" +
        (unranked ? ", " + unranked + " with no position" : "") + ". ◆ = our division" +
        (fl.own_division ? " (" + fl.own_division + ")" : "") + ".";
      // A lead needs a ranking: us ranked AND at least one other boat ranked. With no own rating
      // or an unsupported scoring the engine leaves us unranked (#271); with no SOG or no rival
      // positions only we are ranked. Either way "1st" is not a lead: say why instead.
      const gapNote = (fl.gaps || []).find((g) => /no corrected gaps/.test(g)) || null;
      const noRank = meIdx < 0 || orank.overall == null;
      const alone = !noRank && ranked.length < 2;
      // #559: no ranking (us unranked, or no other boat ranked) is unknown: grey, never OK (#46)
      const status = noRank || alone ? "na" : near ? "watch" : "ok";
      const consider = noRank
        ? "Not ranked: " + (gapNote || "no corrected time for us") + "."
        : alone ? "No other boat ranked yet. No lead to call."
        : near
        ? "Close with " + boatName(Math.abs((ahead || {}).corrected_delta_s || 9e9) <= Math.abs((behind || {}).corrected_delta_s || 9e9) ? ahead : behind) + " on corrected. Cover at the crossings."
        : ahead ? "Chase " + boatName(ahead) + ". Stay ahead of " + (behind ? boatName(behind) : "the boats behind") + "."
        : "Leading on corrected. Cover, no flyers.";
      return { status: status, value: value, sub: sub, rows: rows, rowsWrap: true, why: why, consider: consider,
        clears: "—",
        based: [ranked.length + " of " + st.length + " boats ranked",
                "AIS " + nAis + " · tracker " + nTrk + (nDr ? " · estimated " + nDr : "")].concat(fl.gaps || []), conf: "engine" };
    },
    /* CREW: helm energy (fatigue) + the WATCH SYSTEM on one tile — who's on, countdown to the
       change, T-15/T-5 escalation. Rotation advice and the watch boundary compose ("rotate at
       the change"). Fatigue-less but plan-aboard still shows the watch read (bench archives are
       stale; the schedule is a clock, not a sensor). */
    charge(p) {
      const f = p.fatigue, w = p.watch;
      const wSet = w && w.plan_set, wSub = watchSubTxt(w), wSt = watchTileStatus(w);
      const hasF = f && f.available && f.index != null;
      if (!hasF && !wSet) return NA(f && f.note ? f.note : "no helm data · no watch plan");
      const chg = hasF ? Math.round(100 - f.index) : null;
      const lvl = hasF ? (f.level || "").replace(/_/g, " ") : null;
      const stF = !hasF ? "ok" : f.level === "fresh" ? "ok" : f.level === "watch" ? "watch" : "act";
      const st = SEV[wSt] > SEV[stF] ? wSt : stF;
      const rotate = hasF && f.level !== "fresh";
      const wake = w && w.next_on ? teamTxt(w, w.next_on) : "the next team";
      const consider = CW.consider(w, wake, rotate);
      // face: the C4 energy score leads (as the old C4 Energy tile), the on-watch team rides
      // just under it at value weight; countdown + level go to the sub line
      // #583: "Port on deck" and "Stbd in 2h 36m", not "Port on" and "change 2.6h → Stbd"
      const teamLine = wSet && w.active ? (w.all_hands ? "ALL HANDS" : (w.on_label || w.on) + " on deck") : null;
      const countdown = wSet
        ? (w.active && w.mins_to_change != null ? CW.nextTxt(w) : watchSubTxt(w))
        : null;
      const o = { status: st,
        energy: chg, level: lvl,      // the detail's CREW ENERGY section reads these explicitly
        value: (hasF ? chg + "%" : "—") + (teamLine ? '<div class="t-val2">' + teamLine + "</div>" : ""),
        sub: [countdown, lvl].filter(Boolean).join(" · "),
        why: (hasF ? "Crew energy " + chg + "% (" + lvl + "). " : "No helm data yet. ") +
             (wSet ? (w.active ? (w.all_hands ? "ALL HANDS" : teamTxt(w, w.on) + " on deck") +
                 (w.next_change ? ". Change at " + fmtHM(w.next_change) + (w.next_on_label ? " to " + w.next_on_label : "") + "." : ".")
               : (w.next_change ? "Watches start " + fmtHM(w.next_change) + "." : "No watch on now.")) : "No watch plan."),
        consider: consider,
        clears: CW.clears(w, rotate),
        based: (hasF ? ["helm steering: energy " + chg + "%"] : [])
          .concat(wSet ? ["watch plan: " + (wSub || "loaded")] : []), conf: "engine" };
      if (hasF && f.components) o.components = f.components;
      return o;
    },
    /* DATA is now the INSTRUMENT-HEALTH tile: a source count was never the question. The
       question is "is what I'm reading true", and the engine answers it in five ways at
       /health/sensors — unbindable priority matchers, a rank-1 source that went silent, an
       attitude outside what a monohull can do, heading-vs-GPS-course bias, and AIS or computed
       sources leading an own-ship channel. All five collapse into this one chip; tap for the
       per-channel provenance table. Every one of those checks existed on 2026-09-07 and none of
       them was on a screen, which is the same failure as the bank. */
    data(p) {
      const c = p.conditions, src = p.sources, h = currentHealth();
      const count = src && src.count != null ? src.count : 0;
      // #291: a source is stale past its own limit from the engine (the failover limit of the
      // fastest channel it sends: 5 s fast / 10 s slow aboard); 45 s only for an engine too old
      // to send one.
      const anyStale = src && src.sources && src.sources.some((s) =>
        s.last_seen_s > (s.stale_after_s != null ? s.stale_after_s : 45));
      // #247: the stale alert per sensor group. A dead depth or GPS alone turns the tile, even
      // while every other sensor is fresh (the engine's `dead_groups`: watch at the dead limit,
      // act past 60 s).
      const deadG = (c && c.available && c.dead_groups) || [];
      const deadSt = deadG.some((g) => g.severity === "danger") ? "act" : deadG.length ? "watch" : "ok";
      const linkSt0 = !c || !c.available ? "act" : (c.stale || anyStale) ? "watch" : "ok";
      const linkSt = SEV[deadSt] > SEV[linkSt0] ? deadSt : linkSt0;
      const deadTxt = deadG.map((g) => g.label + ": no reading for " + fmtAge(g.age_s * 1000)).join(". ");
      const noHealth = !h || !h.available || h.status === "unknown";
      const hSt = noHealth ? "na" : h.status === "danger" ? "act"
        : h.status === "warn" ? "watch" : "ok";
      // The link's own state still wins when the engine has gone quiet — a health verdict
      // computed from data we can no longer see is not a reassurance. Checks that did not run
      // (no read, offline, or "unknown") mean NOT CHECKED: grey, never green (#46.1, settled in
      // #240). They never hide a known warning, so a stale or dead link still shows its colour.
      const st = noHealth ? (linkSt === "ok" ? "na" : linkSt) : (SEV[linkSt] >= SEV[hSt] ? linkSt : hSt);
      const flags = (h && h.flags) || [];
      const notes = (h && h.notes) || [];
      const chans = ((h || {}).provenance || {}).channels || {};
      const backups = Object.keys(chans).filter((k) => chans[k].fell_back);
      // The face stays the live-source count — that is what the tile has always meant, and a
      // bare "1" for one flag reads like one sensor. The chips say what is wrong; the status
      // colour and word say how much it matters.
      const chips = deadG.map((g) => g.label.toLowerCase() + " " + fmtAge(g.age_s * 1000) + " old").concat(healthChips(h));
      // A failed check puts the problem on the face ("Compass off"), the live count in the sub;
      // otherwise the face reads "11 live". A bare count under ACT read as "11 failed".
      const live = count + " sensor" + (count === 1 ? "" : "s") + " live";
      const face = chips.length ? chipFace(chips[0]) : count + " live";
      const sub = chips.length
        ? live + (chips.length > 1 ? " · ⚑ " + chips.slice(1, 3).join(", ") + (chips.length > 3 ? " +" + (chips.length - 3) : "") : "")
        : (live
           + (noHealth ? " · not checked"
              : backups.length ? " · " + backups.length + " on backup" : ""));
      // No provenance rows on the FACE: at half height the device names truncate to "GPS24…"
      // and the label column collapses, which is noise, not information. The full table is one
      // tap away — and the backlog's loudest v2 note is that the console showed too much.
      return { status: st, value: face, sub: sub,
        flags: flags, notes: notes, health: h || null,
        why: (!c || !c.available ? "No live data from the boat. " :
              count + " sensor group" + (count === 1 ? "" : "s") + " reporting"
              + (anyStale ? ", one stale. " : ". "))
          + (deadTxt ? deadTxt + ". " : "")
          + (!h || !h.available ? "Sensor checks offline. Not checked."
             : flags.length ? "Check failed: " + flags.join("; ") + "."
             : noHealth ? "Sensors not checked yet."
             : "All sensor checks pass.")
          + (notes.length ? " Note: " + notes.join("; ") + "." : ""),
        consider: deadG.length ? "Don't trust " + deadG.map((g) => g.label.toLowerCase()).join(", ") + ". Sensor not sending."
          : flags.length ? "Don't trust the flagged reading. Check another instrument first."
          : st === "ok" ? "Instruments agree. Safe to use."
          : "Check a second instrument before trusting one reading.",
        clears: deadG.length ? "the sensor sends again" : flags.length ? "the check passes again" : st === "ok" ? "—"
          : noHealth && linkSt === "ok" ? "the sensor checks run" : "all sources fresh",
        based: [count + " sources",
                !h || !h.available || noHealth ? "not checked" : "checks: " + h.reason]
          .concat(provLine("data") ? [provLine("data")] : []), conf: "engine" };
    },
    /* HOUSE BANK — the tile that did not exist on 2026-07-18. `/power` decides on a smoothed
       level with a robust trend, so the face is a voltage the crew can act on and the sub is the
       part that actually predicts the failure: the drain rate and how long until 11.0 V, where
       the Pi's SD writes and the AIS transceiver start browning out. */
    bank(p) {
      const b = currentPower();
      if (!b || b.available === false) return NA(b && b.note ? b.note : "no battery voltage");
      if (b.stale) {
        // #247: past 60 s with no reading the engine withdraws the verdict; the last volts stay
        // with a red age, grey (not checked), never green
        return { status: "na", value: (b.volts_last != null ? Number(b.volts_last).toFixed(2) : "—") + " V " + deadAge(b.age_s || 0),
          sub: "no fresh reading", why: "No battery reading for " + fmtAge((b.age_s || 0) * 1000) + ". Showing the last one.",
          consider: "Check the battery monitor (Orca Core) is sending.", clears: "battery readings come back",
          based: ["battery voltage, " + fmtAge((b.age_s || 0) * 1000) + " old"], conf: "engine" };
      }
      const st = b.status === "danger" ? "act" : b.status === "warn" ? "watch" : "ok";
      const trend = b.trend_v_per_h;
      // two bits at most on the face — the projection is what you act on, the window minimum is
      // in the detail. A wrapping third line pushed the number off a half-height tile.
      const bits = [];
      if (trend != null) bits.push((trend >= 0 ? "+" : "") + trend.toFixed(2) + " V/h");
      if (b.charging) bits.push("charging");
      // hours to the floor only on watch/act: while the bank is OK a countdown reads as an alarm
      // nobody needs to act on (it stays in the detail). A decimal only under 10 h — "~42.0 h"
      // wrapped the half-height tile's sub-line onto a second row.
      else if (st !== "ok" && b.hours_to_floor != null) bits.push("~" + (b.hours_to_floor >= 10 ? r0(b.hours_to_floor) : r1(b.hours_to_floor))
        + " h to " + r1(b.thresholds.floor_v) + " V");
      else if (b.volts_min != null && b.volts_min < b.volts) bits.push("min " + b.volts_min + " V");
      return { status: st, value: (b.volts != null ? b.volts.toFixed(2) : "—") + " V", sub: bits.join(" · "),
        // Status uses a sustain_min-minute median (a winch load can't trip it, a short bounce
        // can't clear it); the trend is over window_min. Below ~11.0 V the Pi's SD writes and the
        // AIS transceiver brown out — how the Jul 18 archive and AIS feed died together.
        why: b.reason + "."
          + (b.hours_to_floor != null ? " At this rate, " + r1(b.thresholds.floor_v) + " V in about "
             + r1(b.hours_to_floor) + " h." : "")
          + " Below " + r1(b.thresholds.floor_v) + " V the recorder and AIS can fail.",
        consider: st === "act" ? "Turn things off and start charging. Recorder and AIS fail first."
          : st === "watch" ? (b.charging ? "Charging but still low. Keep charging."
              : "Battery draining. Plan a charge before " + r1(b.thresholds.floor_v) + " V.")
          : "Battery healthy.",
        // the release condition IS the decision condition now — the dwell median coming back
        // above the line it crossed. No separate band to explain (see power.py `_tripped`).
        clears: st === "ok" ? "—"
          : "battery above "
            + r1(b.status === "danger" ? b.thresholds.danger_v : b.thresholds.warn_v) + " V for over half of the last " + r0(b.sustain_min) + " min",
        based: [b.volts + " V, " + (trend == null ? "no trend yet" : trend.toFixed(2) + " V/h"),
                "⚠ voltage limits not checked on this boat. Trust the trend."]
          .concat(provLine("bank") ? [provLine("bank")] : []), conf: "engine" };
    },
    /* PLAYBOOK: are we on the frozen homework, and has a branch fired? Driven by the engine's
       unified SELECTOR (Tier-1, always reachable — no Orin needed), so the tile and the Strategy-card
       recommendation banner always agree. (The old copilot /adherence fallback is retired — the
       selector has been the single source of truth since the tile was unified onto it.) */
    playbook() {
      const s = App.selector;
      if (!s) return NA("loading plan…");
      if (s.available === false || s.action === "na") return NA(s.why || s.value || "no plan aboard");
      const act = s.action, conf = confWord(s.confidence_label);
      // the tile face carries the WHOLE strategy stack's headline now (the old top strip is
      // retired — tap the tile for synthesis/triggers/plays/re-route detail)
      const armed = ((App.plays || {}).armed || []).length;
      const synRec = ((App.synthesis || {}).recommendation) || {};
      const synOff = synRec.vs_playbook === "departs" || synRec.vs_playbook === "off-book";
      let status = s.status || "ok";
      if (synOff) status = "act";
      else if (armed && status === "ok") status = "watch";
      const bits = [(act === "switch" ? "switch now" : act === "off_script" ? "off plan" : "on plan")];
      if (s.settling) bits.unshift("may " + (SEL_WORD[s.settling.to_action] || "change"));
      if (armed) bits.push(armed + " what-if" + (armed === 1 ? "" : "s") + " ready");
      if (synOff && act !== "off_script") bits.push("off plan");
      if (conf) bits.push(conf);
      return { status: status, value: s.value || "—", sub: bits.join(" · "), rows: s.rows || [], rowsWrap: true,
        why: (s.why || "") + (s.settling ? (s.why ? " " : "") + settleTxt(s) : ""),
        consider: s.consider || "—", clears: s.clears || "—",
        based: s.based || [], conf: "engine" };
    },
  };

  function buildLive(p) {
    const tiles = {};
    for (const k of TILES) {
      const raw = (BUILD[k] || (() => NA("—")))(p);
      raw.status = commitStatus(k, raw.status);
      // PROVENANCE on every number, in one place rather than eight: the BASED ON slot names the
      // device behind each of the tile's inputs. (`data` and `bank` add their own richer lines.)
      const prov = PAIR.indexOf(k) < 0 ? provLine(k) : null;
      if (prov) raw.based = (raw.based || []).concat([prov]);
      // Held-but-stale is a THIRD state, distinct from fresh and from absent: the number is
      // real, just not current, and the crew is entitled to know which it is looking at.
      const age = tileAge(k);
      if (age !== Infinity && age >= STALE_AFTER_MS) raw.staleMs = age;
      tiles[k] = raw;
    }
    const flagged = TILES.filter((k) => tiles[k].status === "watch" || tiles[k].status === "act")
      .sort((a, b) => SEV[tiles[b].status] - SEV[tiles[a].status]);
    const reachable = p.conditions || p.navigator || p.sources;
    const notes = flagged.slice(0, 3).map((k) => ({ tile: k, status: tiles[k].status, text: tiles[k].consider || tiles[k].why, conf: "engine" }));
    const held = TILES.filter((k) => tiles[k].staleMs);
    const link = linkMessage(held.length ? Math.max.apply(null, held.map((k) => tiles[k].staleMs)) : 0);
    const focus = link ? link.text : !reachable ? "No live data from the boat." :
      held.length ? "Showing last values (" + fmtAge(Math.max.apply(null, held.map((k) => tiles[k].staleMs))) + " old). Boat slow to answer." :
      flagged.length === 0 ? "Nothing flagged." :
      flagged.length === 1 ? "1 item needs attention." :
      flagged.length + " items need attention.";
    const d = applyBrief({ tiles, focus, notes, confidence: "engine", mode: "engine" });
    if (link) { d.focus = link.text; d.link = link.state; }    // a link problem outranks the LLM's line
    return d;
  }
  /* null while polls are answering; otherwise what to tell the crew about the link to the Pi */
  function linkMessage(oldestHeldMs) {
    if (App.lastPollOk) return null;
    const now = Date.now();
    if (!App.lastOkAt && now - App.startedAt < LOST_AFTER_MS) return { state: "reconnecting", text: "Connecting to the boat…" };
    const silent = now - (App.lastOkAt || App.startedAt);
    if (now < App.graceUntil || silent < LOST_AFTER_MS)
      return { state: "reconnecting", text: "Reconnecting… showing last values" +
        (oldestHeldMs ? " (" + fmtAge(oldestHeldMs) + " old)" : "") + "." };
    return { state: "lost", text: "No link for " + fmtAge(silent) +
      ". Check the iPad is on boat Wi-Fi. Still trying." };
  }
  /* the iPad woke (screen on, Safari back in front, or Wi-Fi back): say so at once and poll now
     instead of showing the frozen pre-sleep screen until the next 3 s tick */
  function onWake() {
    if (App.src !== "live") return;
    App.graceUntil = Date.now() + RECONNECT_GRACE_MS;
    if (App.data && App.lastOkAt && Date.now() - App.lastOkAt > STALE_AFTER_MS) {
      const now = Date.now();
      // re-age everything held from before the sleep so old numbers don't look current, both now
      // and in rebuilds that land before the slower endpoints (power, health) refresh
      for (const k in App.fresh) App.ages[k] = now - App.fresh[k].t;
      for (const k of TILES) {
        const t = App.data.tiles[k], age = tileAge(k);
        if (t && age !== Infinity && age >= STALE_AFTER_MS) t.staleMs = age;
      }
      App.data.focus = "Reconnecting…"; App.data.link = "reconnecting"; render();
      drawChart(true);   // the chart's position age too, before a slow poll lands
    }
    App.polling = false;   // a poll frozen mid-await by the sleep must not swallow this one
    poll();
    fetchReroute();
  }
  /* overlay the LLM brief (commentary + status raises) when it's fresh; otherwise the deterministic
     engine-read commentary stands. The engine values are never touched, and the LLM can only raise
     a tile while it is still at the status the model saw (briefguard.js). */
  function applyBrief(d) {
    return BG.overlay(d, App.brief, Date.now() / 1000, App.track);
  }
  /* a compact text value for each tile to send to the copilot (rows flattened, arrows stripped) */
  function tileText(t) {
    if (t.value != null && t.value !== "") return stripTags(t.value);
    if (t.rows) return t.rows.filter((r) => !r.sep && !r.hdr).map((r) => r.label + " " + (r.cols || []).map(stripTags).join(" / ")).join("; ");
    return "";
  }
  /* ask the Orin copilot to write the commentary for the current tiles (POST the snapshot) */
  async function fetchBrief() {
    if (App.src !== "live" || !App.data || !App.data.tiles || App.briefing) return;
    App.briefing = true;
    // the ENGINE's statuses, never one this brief layer raised earlier (no feeding the model its own
    // call back as fact), and stamped now: the brief's clock starts at the snapshot, not the reply
    const snap = TILES.map((k) => { const t = App.data.tiles[k] || {}; return { key: k, name: NAME[k], value: tileText(t), sub: t.sub || "", status: BG.engineStatus(t) }; });
    const snapAt = Date.now() / 1000;
    const moves = Object.assign({}, App.track.moves);   // tile changes during the reply void its raises
    let r = null;
    try {   // the deadline covers the body too (a stalled body must not pin App.briefing forever)
      r = await COL.fetchJsonWithin(COPILOT + "/dashboard", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ tiles: snap }) }, 130000);
    } finally { App.briefing = false; }
    if (r && r.mode === "llm") {
      App.brief = { focus: r.focus, notes: r.notes || [], adjust: r.adjust || [], mode: "llm", t: snapAt, moves };
      if (App.src === "live") render();
    }
    // deterministic / unreachable → leave the last brief to expire; the dashboard stays engine-read
  }
  /* poll the proactive auto-coach: the Orin runs the narration engine on a timer and HOLDS the
     latest coach line; we just read it (no recompute) and show what the copilot last volunteered.
     A failure keeps the last good read for the briefs, but the collision watch is judged after
     every poll AND by an independent watchdog (coachWatchdog, its own timer): no good parse for a
     minute, or a held result that stopped moving, is "Collision watch OFF" on the strip, never a
     quiet one (collisionwatch.js). The 12 s deadline covers the body: a stalled body is a failure. */
  async function fetchCoach() {
    if (App.src !== "live") return;
    const r = await COL.fetchJsonWithin(COPILOT + "/coach", { headers: { Accept: "application/json" } }, 12000);
    if (COL.track(colState, r, Date.now())) App.coach = r;   // a malformed reply is a failed poll
    judgeCoach(true);
  }
  /* judge the collision watch on the tablet clock; re-render when the verdict changes (or always,
     after a poll) */
  function judgeCoach(always) {
    if (App.src !== "live") return;
    const was = App.coachOff;
    App.coachOff = COL.watchdogStep(App.coach, colState, Date.now());
    maybeAlert(App.coach, App.coachOff);   // tone for a new (or returning, or worse) callout, or the watch going off
    if (always || was !== App.coachOff) render();
  }
  const coachWatchdog = () => judgeCoach(false);
  function agoText(epochSec) {
    if (!epochSec) return "";
    const s = Math.max(0, Math.round(Date.now() / 1000 - epochSec));
    return s < 60 ? s + "s ago" : Math.round(s / 60) + "m ago";
  }

  /* poll the ENGINE's deterministic route-deviation read (Lab-3 Strategy card). Tier-1, no LLM —
     the boat's own GPS vs the frozen playbook variant's optimal track, so it's cheap + always
     available in-race. A failure leaves the last good read (or a clear na on the first failure). */
  async function fetchDeviation() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    const r = await fetchJSON("/deviation", 8000);
    App.asked.deviation = App.asked.deviation || askedAt;   // #593: first asked
    if (r) { App.deviation = r; App.at.deviation = answeredAt(askedAt, 8000); }
    else if (!App.deviation) App.deviation = { available: false, status: "na", value: "—",
      why: "Can't reach the boat. No track check." };
    if (App.src === "live") render();
  }
  const behindTxt = (s) => {
    if (s == null) return null;
    const a = Math.abs(s), m = Math.floor(a / 60), ss = Math.round(a % 60);
    const mag = m + ":" + (ss < 10 ? "0" : "") + ss;
    return (s >= 0 ? "+" + mag + " behind" : "−" + mag + " ahead");
  };
  function currentDeviation() {
    if (App.src === "demo") return (SCENARIOS[App.demoScn] || {}).strategy || null;
    return App.deviation;
  }
  /* FORECAST PLUME (engine /plume — the Lab's multi-model run history, cached on the Pi's disk).
     Slow-moving (new model runs arrive hourly at most), so a minute's poll is plenty. A failed
     poll keeps the last plume; its age keeps counting so an offline boat shows how old it is. */
  const PL = window.C4Plume;
  const PLUME_EVERY = 60000;
  function fetchPlume() {
    if (App.src !== "live") return Promise.resolve(null);
    return fetchJSON("/plume", 8000).then((r) => {
      if (r && r.available && PL.available(r)) { App.plume = r; App.plumeAt = Date.now(); App.plumeWait = ""; }
      else if (r && r.available === false) { App.plume = null; App.plumeWait = PL.waitingText(r); }
      if (App.openTile === "forecast") populateDetail("forecast", false);
      return r;
    });
  }
  /* the plume with its age brought up to now (the engine stamped age_s when it answered) */
  function plumeNow() {
    if (App.src !== "live" || !App.plume) return null;
    const extra = App.plumeAt ? (Date.now() - App.plumeAt) / 1000 : 0;
    return Object.assign({}, App.plume, { age_s: App.plume.age_s != null ? App.plume.age_s + extra : null });
  }
  /* the detail's Speed/Direction + model buttons: data- attributes, one delegated listener */
  function plumeView(k, v) {
    if (k !== "field" && k !== "only") return;
    if (k === "field" && v !== "tws" && v !== "twd") return;
    App.plumeView[k] = k === "only" && (!v || App.plumeView.only === v) ? null : v;
    if (App.openTile === "forecast") populateDetail("forecast", false);
  }
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest(".pl-btn[data-pl-k]");
    if (b) plumeView(b.dataset.plK, b.dataset.plV);
  });
  function plumeDetailHtml(nowObs) {
    const pl = plumeNow();
    if (!pl) return "";
    const v = App.plumeView, now = Date.now() / 1000;
    const btn = (k, val, lab, on) => '<button class="pl-btn' + (on ? " on" : "") + '" data-pl-k="' + PL.esc(k) +
      '" data-pl-v="' + PL.esc(val) + '">' + lab + "</button>";
    const fields = btn("field", "tws", "Speed", v.field === "tws") + btn("field", "twd", "Direction", v.field === "twd");
    const picks = btn("only", "", "All", !v.only) + PL.models(pl).map((m) =>
      btn("only", m.model, '<span class="pl-key pl-' + m.model + '"><i></i>' + PL.label(m.model) + "</span>", v.only === m.model)).join("");
    const only = v.only && PL.models(pl).some((m) => m.model === v.only) ? v.only : null;
    const frozen = PL.isFrozen(pl, now);
    const old = !frozen && PL.isOld(pl);
    return '<div class="rc-title">All forecasts · ' + PL.esc(pl.label || "planned route") + "</div>" +
      (pl.source === "onboard" ? '<div class="dc-foot">' + PL.esc(PL.sourceText(pl)) + "</div>" : "") +
      (frozen ? '<div class="pl-age-warn pl-frozen">' + PL.esc(PL.frozenText(pl)) + ". No updates while racing.</div>" : "") +
      (old ? '<div class="pl-age-warn">Forecast is <b>' + PL.ageText(pl.age_s) + " old</b>. Updates when the boat is online.</div>" : "") +
      '<div class="pl-ctl">' + fields + '</div><div class="pl-ctl">' + picks + "</div>" +
      PL.chartSvg(pl, { w: 512, h: 230, now: now, back_h: 6, ahead_h: 24, field: v.field, only: only, allRuns: true,
        obs: App.src === "live" ? raceData() : null, nowObs: nowObs }) +
      PL.legendHtml(pl, { only: only, cycles: true, now: now, boat: true }) +
      '<div class="dc-foot">Faded = older runs. Dot = your wind.</div>' +
      PL.runTimesHtml(pl, now);
  }

  /* forecast-drift (Lab-3 branch trigger b): live common forecast vs the plan's frozen reference.
     Engine-computed, deterministic; polled slowly (it moves slowly + Open-Meteo is cached). */
  async function fetchDrift() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    const r = await fetchJSON("/drift", 9000);
    App.asked.drift = App.asked.drift || askedAt;   // #593: first asked
    if (r) { App.forecastDrift = r; App.at.drift = answeredAt(askedAt, 9000); }
    if (App.src === "live") render();
  }
  function currentDrift() {
    if (App.src === "demo") return (SCENARIOS[App.demoScn] || {}).drift || null;
    return App.forecastDrift;
  }
  /* PLAN GAP — own observed wind vs the frozen promise (the read drift can't make); engine /plangap */
  async function fetchPlangap() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    const r = await fetchJSON("/plangap", 9000);
    App.asked.plangap = App.asked.plangap || askedAt;   // #593: first asked
    if (r) { App.plangap = r; App.at.plangap = answeredAt(askedAt, 9000); }
    if (App.src === "live") render();
  }
  function currentPlangap() {
    if (App.src === "demo") return (SCENARIOS[App.demoScn] || {}).plangap || null;
    return App.plangap;
  }
  /* TREND — 1h/3h build/walk rates of own observed wind; engine /trend (sail-detail read) */
  async function fetchTrend() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    const r = await fetchJSON("/trend", 9000);
    App.asked.trend = App.asked.trend || askedAt;   // #593: first asked
    if (r) { App.trend = r; App.at.trend = answeredAt(askedAt, 9000); }
  }
  /* ---- HOUSE BANK + INSTRUMENT HEALTH (engine /power, /health/sensors) ----
     Both endpoints existed before this surface did, and that was the whole problem: on Jul 18
     the bank fell 12.91 -> 11.08 V over six hours, took the archiver and the AIS transceiver
     with it, and no screen aboard carried the number. `hold()` them like the main poll so a slow
     engine shows a held value with its age rather than a blank tile. */
  async function fetchPower() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    const r = await fetchJSON("/power", 8000);
    App.power = hold("power", r, Date.now(), answeredAt(askedAt, 8000));
    if (App.src === "live") render();
  }
  async function fetchHealth() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    const r = await fetchJSON("/health/sensors", 8000);
    App.health = hold("health", r, Date.now(), answeredAt(askedAt, 8000));
    if (App.src === "live") render();
  }
  function currentPower() {
    if (App.src === "demo") return (SCENARIOS[App.demoScn] || {}).power || null;
    return App.power;
  }
  function currentHealth() {
    if (App.src === "demo") return (SCENARIOS[App.demoScn] || {}).health || null;
    return App.health;
  }
  /* Which channels each tile's numbers actually come from — the map behind "provenance on every
     number". Keyed to `/health/sensors` -> provenance.channels, which names the DEVICE (not the
     N2K address) plus its rank and age. */
  const TILE_CHANNELS = {
    wind: ["tws", "twd"], forecast: ["tws", "twd"], sail: ["aws", "awa", "tws", "twa"],
    eta: ["sog", "cog", "lat", "lon"], ais: ["lat", "lon", "sog", "cog"],
    playbook: ["tws", "twd", "lat", "lon"], charge: ["heading_true", "heel", "stw"],
    bank: ["bank_voltage"],
  };
  const CH_LABEL = { tws: "TWS", twd: "TWD", twa: "TWA", aws: "AWS", awa: "AWA", stw: "STW",
    sog: "SOG", cog: "COG", lat: "position", lon: "position", heel: "heel", pitch: "pitch",
    heading_true: "heading", heading_mag: "heading (mag)", rate_of_turn: "rate of turn",
    depth: "depth", water_temp: "water temp", rudder_angle: "rudder", bank_voltage: "battery" };
  /* one "TWS Orca Core (rank 1) · TWD Orca Core" line for a tile's BASED ON slot */
  function provLine(key) {
    const chans = ((currentHealth() || {}).provenance || {}).channels;
    const want = TILE_CHANNELS[key];
    if (!chans || !want) return null;
    const seen = new Set(), bits = [];
    for (const ch of want) {
      const e = chans[ch];
      if (!e || seen.has(CH_LABEL[ch] || ch)) continue;
      seen.add(CH_LABEL[ch] || ch);
      bits.push((CH_LABEL[ch] || ch) + " " + (e.device || e.source || "?") +
        (e.fell_back ? " ⚑backup" : e.rank ? "" : " (unranked)") +
        (e.measured === false ? " (computed)" : ""));
    }
    return bits.length ? "from: " + bits.join(" · ") : null;
  }
  /* FLEET sub when there is no ranking to show: the engine's gap note (#271), else why. */
  function noRankSub(fl, ranked, meIdx, orank) {
    if (meIdx >= 0 && orank.overall != null && ranked.length > 1) return null;
    const gap = (fl.gaps || []).find((g) => /no corrected gaps/.test(g));
    return gap || (meIdx < 0 || orank.overall == null ? "not ranked" : "no other boat ranked");
  }
  /* Short labels for whatever the health checks are flagging — the DATA tile face has room for
     "⚑ aws, compass vs GPS", not for the engine's full sentence (which is in the detail). */
  /* a chip → the INSTRUMENTS tile face: the problem, short */
  const CHIP_FACE = { "compass vs GPS": "Compass off", "heel / pitch": "Heel off",
    "sensor setup mismatch": "Setup mismatch", "sensor missing": "Sensor missing" };
  function chipFace(c) { return CHIP_FACE[c] || (c.charAt(0).toUpperCase() + c.slice(1)); }
  function healthChips(h) {
    if (!h || !h.available) return [];
    const out = [];
    if (["warn", "danger"].indexOf((h.attitude || {}).status) >= 0) out.push("heel / pitch");
    if (["warn", "danger"].indexOf((h.heading || {}).status) >= 0) out.push("compass vs GPS");
    const c = (h.provenance || {}).checks || {};
    for (const f of (c.lead_source || {}).went_silent || []) out.push((CH_LABEL[f.channel] || f.channel) + " silent");
    for (const f of (c.own_ship || {}).ais_leading || []) out.push("AIS in " + (CH_LABEL[f.channel] || f.channel));
    if (((c.policy_binds || {}).unresolvable || []).length) out.push("sensor setup mismatch");
    // #185-4: a mapped sensor is off the bus and another device now holds its N2K address
    if ((c.n2k_addresses || {}).status === "warn") out.push("sensor missing");
    return out;
  }
  /* does any number on this tile come from a backup sensor? the tile head shows ⚑ if so */
  function provFlagged(key) {
    const chans = ((currentHealth() || {}).provenance || {}).channels;
    const want = TILE_CHANNELS[key];
    if (!chans || !want) return null;
    const fb = want.filter((ch) => (chans[ch] || {}).fell_back);
    if (!fb.length) return null;
    return fb.map((ch) => (CH_LABEL[ch] || ch) + " on " +
      ((chans[ch].device || chans[ch].source || "a backup"))).join(", ");
  }
  /* Playbook v2 Phase D — the Tier-1 PLAY MATCHER: armed/arming plays from the frozen v2 bundle
     (engine-deterministic Schmitt sustain). Plus the crew GEAR toggle: a tapped kite = declared
     out of service (the gear-loss plays' arming signal — no instrument for a blown sail). */
  async function fetchPlays() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    const r = await fetchJSON("/plays", 9000);
    App.asked.plays = App.asked.plays || askedAt;   // #593: first asked
    if (r) { App.plays = r; App.at.plays = answeredAt(askedAt, 9000); }
    if (App.src === "live") render();
  }
  function currentPlays() {
    if (App.src === "demo") return (SCENARIOS[App.demoScn] || {}).plays || null;
    return App.plays;
  }
  /* the boat's sail inventory for the SAILS bar — the boat's OWN sails (#305), as the engine's
     /sail answer lists them (cert sails + the crew-config overlays like a Code 0 or a staysail; the
     boat flies COMBINATIONS, so chips multi-select). Sails already set stay listed too. */
  function sailsInv() {
    const st = App.sailState || {};
    const out = (App.sailList || []).slice();
    (st.flying || []).concat(st.out_of_service || []).forEach((s) => { if (!out.includes(s)) out.push(s); });
    // any name the boat uses ("BIG RED", long ones): the buttons are built as DOM, never HTML
    return out.filter((s) => typeof s === "string" && s.trim() !== "");
  }
  /* One sail button, built as DOM (textContent + a click listener), so a sail's name is never
     read as HTML or script whatever it contains (Codex on #334). */
  function sailButton(cls, label, title, onTap) {
    const b = document.createElement("button");
    b.className = cls; b.textContent = label; b.title = title;
    b.addEventListener("click", onTap);
    return b;
  }
  async function fetchSailState() {
    if (App.src !== "live" || App.sailQ) return;   // a tap is in flight: its answer is the state
    const seq = App.sailSeq;
    const r = await fetchJSON("/sails/state", 8000);
    // a sail tap posted while this read was in flight wins: this answer predates it (#56)
    if (r && seq === App.sailSeq && !App.sailQ) { App.sailState = r; App.sailLost = false; renderSailsBar(); }
  }
  /* The race-locked SAIL CHART (#501): view only, from the Deploy push (engine GET /sail/chart,
     which also averages the live wind and words the advice). Drawn by sailchart.js. No chart
     aboard (or an engine without the endpoint): nothing new shows and the chips are as before.
     An answer older than SC_OLD_MS reads as no live wind (grey dot), never as the wind now. */
  const SC_EVERY = 5000, SC_OLD_MS = 20000;
  async function fetchSailChart() {
    if (App.src !== "live") return;
    const r = await fetchJSON("/sail/chart", 5000);
    if (r) { App.sc = r; App.scAt = Date.now(); }
    renderSailsBar();
  }
  function sailChartView() {
    const v = App.sc;
    if (!v || !v.available) return null;
    const old = Date.now() - App.scAt > SC_OLD_MS;
    const w = v.wind || {};
    if (w.live && !old) App.scLast = { tws: w.tws, twa: w.twa };
    return old ? Object.assign({}, v, { wind: Object.assign({}, w, { live: false }) }) : v;
  }
  function renderSailChart(v) {
    const SC = window.C4SailChart;
    const p = document.getElementById("scPanel");
    if (!SC || !p || p.hidden) return;
    if (!SC.has(v)) { closeSailChart(); return; }
    const wt = SC.windText(v), adv = SC.advice(v);
    document.getElementById("scTws").textContent = wt.tws;
    document.getElementById("scTwa").textContent = wt.twa;
    const a = document.getElementById("scAdvice");
    a.textContent = adv.text; a.className = "sc-advice " + adv.cls;
    document.getElementById("scChart").innerHTML = SC.svg(v, App.scLast);
    document.getElementById("scFoot").textContent = SC.footer(v);
    const fly = new Set(((App.sailState || {}).flying) || []);
    document.getElementById("scChips").replaceChildren(...sailsInv().map((s) => {
      const st = SC.chipState(v, s);
      return sailButton("sb-chip sc-chip" + (fly.has(s) ? " on" : "") + (st ? " " + st : ""), s,
        "Tap = " + (fly.has(s) ? "douse" : "hoist") + " the " + s, () => window.toggleFlying(s));
    }));
  }
  function openSailChart() {
    if (!window.C4SailChart || !window.C4SailChart.has(sailChartView())) return;
    document.getElementById("scPanel").hidden = false;
    document.getElementById("overlay").hidden = false;
    renderSailChart(sailChartView());
  }
  function closeSailChart() {
    const p = document.getElementById("scPanel");
    if (!p || p.hidden) return;
    p.hidden = true;
    if (document.getElementById("detail").hidden) document.getElementById("overlay").hidden = true;
  }
  /* Sail taps go to the engine ONE AT A TIME (#56). Each POST sends the whole set, so two quick
     taps that both built it from the same App.sailState lost one sail: the second POST overwrote
     the first. Queued, each tap builds its body from the state the previous POST returned.
     Each POST (body included) has a deadline, so a stalled one can't hold the queue; when one
     fails, the state is read back before the next queued tap builds on it. If that read fails
     too, the state is unknown (a lost answer may hide a POST that did land), and it stays
     unknown until a read succeeds: every later tap first reads the state, and is dropped
     rather than sent built on a guess if it can't. */
  const SAIL_POST_MS = 8000;
  function sailPost(build) {
    App.sailSeq++;
    const run = async () => {
      try {
        if (App.sailLost) {
          const known = await fetchJSON("/sails/state", 5000);
          if (!known) return;
          App.sailState = known; App.sailLost = false; renderSailsBar();
        }
        const r = await COL.fetchJsonWithin(API + "/sails/state", { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(build(App.sailState || {})) }, SAIL_POST_MS);
        const st = r || await fetchJSON("/sails/state", 5000);   // failed: re-sync before the next tap
        if (st) { App.sailState = st; renderSailsBar(); } else App.sailLost = true;
        fetchPlays();
      } catch (e) { /* engine unreachable — the next poll re-syncs */ }
    };
    const q = (App.sailQ || Promise.resolve()).then(run);
    App.sailQ = q;
    return q.then(() => { if (App.sailQ === q) App.sailQ = null; });
  }
  window.toggleFlying = function (sail) {
    return sailPost((st) => {
      const fly = new Set(st.flying || []);
      if (fly.has(sail)) fly.delete(sail); else fly.add(sail);
      return { flying: [...fly] };
    });
  };
  window.toggleReef = function () {
    return sailPost((st) => ({ reef: st.reef ? "" : "R1" }));
  };
  /* RACE LOG (sessions). Start: tap LOG, then Race or Practice (one extra tap; Race is
     pre-selected when Deploy homework is aboard). A RACE start also starts racing: the boat refuses
     shore homework (frozen at the gun), so the kind is always sent. The engine still defaults the
     name to the date and picks up the playbook's race_id. Pure parts: reclog.js. */
  async function fetchSession() {
    if (App.src !== "live") return;
    const r = await fetchJSON("/session", 8000);
    if (r) { App.session = r; renderRec(); renderRaceOver(); }
  }
  let recConfirmUntil = 0;   // two-step end: first tap arms this window, second tap ends
  let recPickUntil = 0;      // start: the Race / Practice choice is open until this time
  let recBoat = null;        // the boat picked for the next LOG (#320); null = the last one used
  let recBoatsOpen = false;  // the boat list is showing
  function renderRec() {
    const b = document.getElementById("recBtn"), l = document.getElementById("recLbl");
    if (!b || !l) return;
    const RL = window.C4RecLog;
    const a = (App.session || {}).active;
    // The archiver writing nothing (disk full, damaged file, stopped) beats "Logging": a
    // session only marks what to KEEP. Absent field (older engine, cloud) = no claim either way.
    const arch = (App.session || {}).archiver;
    const down = !!arch && arch.recording === false;
    // Red banner + button label only while a LOG session runs (that is when it costs a race).
    // With no session, instruments off at the dock is normal: tooltip only.
    const loud = down && !!a;
    const warn = document.getElementById("archWarn");
    if (warn) { warn.hidden = !loud; warn.textContent = loud ? arch.text : ""; }
    const confirming = !!a && Date.now() < recConfirmUntil;
    const picking = !a && Date.now() < recPickUntil;
    b.classList.toggle("on", !!a && !down);
    b.classList.toggle("confirm", confirming);
    l.textContent = loud && !confirming ? arch.text
      : RL.label(a, { confirming: confirming, picking: picking, nowS: Date.now() / 1000 });
    b.title = confirming ? "Tap again to end \"" + a.name + "\". Or wait to keep logging."
      : loud ? arch.text + ". Tap twice to end \"" + a.name + "\"."
      : a ? "Logging \"" + a.name + "\". Tap twice to end."
      : "Tap to start logging. Unlogged data is deleted after 7 days.";
    const boat = recBoat || RL.defaultBoat(App.session);
    const bn = document.getElementById("recBoat");
    if (bn) bn.textContent = confirming ? "" : RL.boatName(a, boat);
    const pick = document.getElementById("recPick");
    if (pick) {
      pick.hidden = !picking;
      const pre = RL.preselect(App.session);
      document.getElementById("recRace").classList.toggle("pre", pre === "race");
      document.getElementById("recPractice").classList.toggle("pre", pre === "practice");
      const bb = document.getElementById("recBoatBtn");
      if (bb) bb.textContent = (RL.boatName(null, boat) || "Boat") + " ▾";
      const note = document.getElementById("recNote");
      if (note) {
        const t = RL.playbookNote(boat, App.session) || RL.polarNote(boat, App.session);
        note.hidden = !t || !picking;
        note.textContent = t || "";
      }
    }
    const list = document.getElementById("recBoats");
    if (list && (!picking || !recBoatsOpen)) { list.hidden = true; recBoatsOpen = false; }
    // quiet: not recording with no session, and housekeeping notes ("Archive check overdue")
    if (down && !a) b.title += " " + arch.text + ".";
    if (arch && arch.note && !down) b.title += " " + arch.note + ".";
  }
  /* RACE OVER (#241): racing (no shore loading) is its own state, ended only here, with two taps
     (like Start in the navigator card). The boat may ask "Race over?" after a long stop. */
  let raceOverUntil = 0;
  let raceOverArmedSince = null;   // the race the first tap was for; a different race disarms
  function raceOverArmed(race) {
    return Date.now() < raceOverUntil && !!race && race.since === raceOverArmedSince;
  }
  function renderRaceOver() {
    const b = document.getElementById("raceOverBtn"), l = document.getElementById("raceOverLbl");
    if (!b || !l) return;
    // live only: in DEMO the button would end the REAL race on simulated data
    const race = App.src === "live" ? (App.session || {}).race : null;
    const armed = raceOverArmed(race);
    const text = window.C4RecLog.raceOverLabel(race, { armed: armed });
    b.hidden = text === null;
    if (text === null) return;
    l.textContent = text;
    b.classList.toggle("ask", !!race.suggest_over && !armed);
    b.classList.toggle("confirm", armed);
    b.title = armed ? "Tap again to end the race. Shore loading opens again."
      : race.suggest_over ? "Stopped a while. Race over? Tap twice."
      : "Racing: no shore loading. Tap twice when the race is over.";
  }
  async function tapRaceOver() {
    const race = (App.session || {}).race;
    if (App.src !== "live" || !race || !race.racing || race.since == null) return;
    if (!raceOverArmed(race)) {
      // first tap: arm for THIS race only (a newer race showing up meanwhile disarms it)
      raceOverUntil = Date.now() + window.C4RecLog.OVER_ARM_MS;
      raceOverArmedSince = race.since;
      renderRaceOver();
      setTimeout(renderRaceOver, window.C4RecLog.OVER_ARM_MS + 200);
      return;
    }
    raceOverUntil = 0;
    raceOverArmedSince = null;
    try {
      // the race start this button shows: a newer race is never ended by this tap
      await fetch(API + "/race/over", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(window.C4RecLog.raceOverBody(race)) });
    } catch (e) { /* engine unreachable: re-sync restores the true state */ }
    fetchSession();
  }
  async function startRec(kind) {
    const boat = recBoat || window.C4RecLog.defaultBoat(App.session);
    recPickUntil = 0;
    recBoat = null;
    renderRec();
    const l = document.getElementById("recLbl");
    if (l) l.textContent = "STARTING…";   // instant feedback — the poll confirms
    try {
      await fetch(API + "/session/start", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(window.C4RecLog.startBody(kind, boat)) });
    } catch (e) { /* engine unreachable — re-sync restores the true state */ }
    fetchSession();
  }
  /* the boat list (#320): one button per library boat, then "Other boat" (type a name). Built
     only when opened, so the 8 s session poll never wipes a name being typed. */
  function keepPickOpen(ms) {
    recPickUntil = Math.max(recPickUntil, Date.now() + ms);
    setTimeout(renderRec, ms + 200);
  }
  function toggleBoats() {
    const list = document.getElementById("recBoats");
    if (!list) return;
    recBoatsOpen = !recBoatsOpen;
    if (recBoatsOpen) {
      const RL = window.C4RecLog;
      list.innerHTML = RL.boatChoices(App.session).map((b, i) =>
        `<button class="ctl rp" data-i="${i}">${escapeHtml(String(b.name || ""))}</button>`).join("")
        + '<button class="ctl rp" data-other="1">Other boat</button>';
      list.querySelectorAll("button[data-i]").forEach((el) => el.addEventListener("click", () => {
        recBoat = RL.boatChoices(App.session)[+el.dataset.i] || null;
        recBoatsOpen = false;
        keepPickOpen(RL.PICK_MS);
        renderRec();
      }));
      list.querySelector("button[data-other]").addEventListener("click", () => {
        list.innerHTML = '<input id="recOther" maxlength="40" placeholder="Boat name" autocomplete="off">'
          + '<button class="ctl rp" id="recOtherOk">OK</button>';
        const inp = document.getElementById("recOther");
        keepPickOpen(RL.OTHER_MS);
        const done = () => {
          const name = (inp.value || "").trim();
          if (name) recBoat = { boat_id: null, name: name.slice(0, 40) };
          recBoatsOpen = false;
          keepPickOpen(RL.PICK_MS);
          renderRec();
        };
        document.getElementById("recOtherOk").addEventListener("click", done);
        inp.addEventListener("keydown", (e) => { if (e.key === "Enter") done(); });
        inp.focus();
      });
      keepPickOpen(window.C4RecLog.PICK_MS);
    }
    list.hidden = !recBoatsOpen;
    renderRec();
  }
  async function toggleRec() {
    const a = (App.session || {}).active;
    try {
      if (a) {
        // in-button confirmation — window.confirm is unreliable in iOS standalone
        // mode and its dialog buttons are a worse target than the button itself
        if (Date.now() >= recConfirmUntil) {
          recConfirmUntil = Date.now() + 5000;
          renderRec();
          setTimeout(renderRec, 5200);   // revert the label when the window lapses
          return;
        }
        recConfirmUntil = 0;
        // the id this button shows: a session started meanwhile is never ended by this tap
        await fetch(API + "/session/end", { method: "POST",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: a.id }) });
      } else {
        // open (or close) the Race / Practice choice; a tap there starts the log
        recPickUntil = Date.now() < recPickUntil ? 0 : Date.now() + window.C4RecLog.PICK_MS;
        renderRec();
        setTimeout(renderRec, window.C4RecLog.PICK_MS + 200);   // closes by itself if untouched
        return;
      }
      fetchSession();
    } catch (e) { fetchSession(); /* engine unreachable — re-sync restores the true state */ }
  }
  function renderSailsBar() {
    const el = document.getElementById("sailsBar");
    if (!el) return;
    if (App.src !== "live") { el.hidden = true; closeSailChart(); return; }
    el.hidden = false;
    const st = App.sailState || {};
    const fly = new Set(st.flying || []);
    const out = new Set(st.out_of_service || []);
    const inv = sailsInv();
    const SC = window.C4SailChart, scv = sailChartView();
    const chart = !!(SC && SC.has(scv));
    document.getElementById("sbChips").replaceChildren(...inv.map((s) => sailButton(
      "sb-chip" + (fly.has(s) ? " on" : "") + (chart && SC.chipState(scv, s) ? " " + SC.chipState(scv, s) : ""),
      s + (out.has(s) ? "✕" : ""),
      "Tap = " + (fly.has(s) ? "douse" : "hoist") + " the " + s + (out.has(s) ? " (marked broken)" : ""),
      () => window.toggleFlying(s))));
    document.getElementById("sbReef").innerHTML =
      `<button class="sb-chip reef${st.reef ? " on" : ""}" onclick="toggleReef()" ` +
      `title="${st.reef ? "Shake out reef 1" : "Tuck in reef 1"}">R1${st.reef ? " ▽" : ""}</button>`;
    // gear OUT✕ toggles live HERE (always visible in live mode), not in the plays block —
    // a sail blows regardless of which playbook generation is aboard. #585: they look nothing
    // like the hoist chips (dashed amber outline) and take two taps: the first asks "J1 broken?", the second
    // within GEAR_CONFIRM_MS does it. A stray tap reaching for the hoist chips changes nothing.
    const ga = gearArmed(), armed = ga ? ga.sail : null;
    document.getElementById("sbGear").replaceChildren(...inv.map((s) => sailButton(
      "st-gear" + (out.has(s) ? " oos" : "") + (armed === s ? " ask" : ""),
      armed === s ? s + (ga.broken ? " broken?" : " OK?") : s,
      armed === s ? "Tap again to confirm"
        : "Tap twice = mark the " + s + " " + (out.has(s) ? "back in use" : "broken (blown or damaged)"),
      () => gearTap(s))));
    const note = document.getElementById("sbNote");   // may be cut short on a narrow bar
    const adv = chart ? SC.advice(scv) : null;
    note.textContent = note.title = adv && adv.text ? adv.text : fly.size
      ? "flying " + [...fly].join(" + ") + (st.reef ? " · reef 1 in" : "")
      : "Tap what's flying. Changes are logged.";
    note.className = "sb-note" + (adv && adv.text ? " sc-note " + adv.cls : "");
    const cb = document.getElementById("sbChart");
    if (cb) cb.hidden = !chart;
    renderSailChart(scv);
  }
  /* #585: marking a sail broken (or back in use) takes two taps on the same chip. The first tap
     records what it asks for (broken, or back in use); the second sets exactly that. If another
     iPad already set it in between, nothing is sent (Codex on #596: a toggle would undo theirs). */
  const GEAR_CONFIRM_MS = 5000;
  let gearArm = { sail: null, broken: false, until: 0 };
  function gearArmed() { return Date.now() < gearArm.until ? gearArm : null; }
  function gearOut() {
    const st = App.sailState || ((currentPlays() || {}).sail_state) || {};
    return new Set(st.out_of_service || []);
  }
  function gearTap(sail) {
    const a = gearArmed();
    if (a && a.sail === sail) {
      gearArm = { sail: null, broken: false, until: 0 };
      renderSailsBar();
      if (gearOut().has(sail) === a.broken) return null;   // already so: nothing to send
      return setGear(sail, a.broken);
    }
    gearArm = { sail: sail, broken: !gearOut().has(sail), until: Date.now() + GEAR_CONFIRM_MS };
    renderSailsBar();
    setTimeout(renderSailsBar, GEAR_CONFIRM_MS + 200);   // goes back by itself if untouched
    return null;
  }
  /* set one sail broken or back in use, whatever the state is when the post goes */
  function setGear(sail, broken) {
    return sailPost((st) => {
      const out = new Set((st || {}).out_of_service || []);
      if (broken) out.add(sail); else out.delete(sail);
      return { out_of_service: [...out] };
    });
  }
  window.toggleGear = function (sail) {
    return sailPost(() => {
      const st = App.sailState || ((currentPlays() || {}).sail_state) || {};
      const out = new Set(st.out_of_service || []);
      if (out.has(sail)) out.delete(sail); else out.add(sail);
      return { out_of_service: [...out] };
    });
  };
  /* the branch SELECTOR: the executor's unified call — hold / switch to a pre-authored variant /
     off-script. Engine-computed (unifies wind-shift + deviation + drift over the frozen bundle). */
  async function fetchSelector() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    const r = await fetchJSON("/selector", 9000);
    App.asked.selector = App.asked.selector || askedAt;   // #593: first asked
    if (r) { App.selector = r; App.at.selector = answeredAt(askedAt, 9000); }
    if (App.src === "live") render();
  }
  function currentSelector() {
    if (App.src === "demo") return (SCENARIOS[App.demoScn] || {}).selector || null;
    return App.selector;
  }
  /* ============ ROUTE — the Re-route now button (#125) ============
     BUTTON ONLY: a new route is made only when a crew member presses it. The engine may suggest
     one (/strategy `reroute_suggest`); nothing here runs on its own. The read and its words are
     pure and tested: reroute.js. One press posts /reroute/run (the Orin's full optimizer); when the
     Orin can't be reached the same button offers the Pi's own route (/reoptimize/run). */
  function deviceLabel() {
    let d = null;
    try {
      const q = new URLSearchParams(location.search).get("device");
      if (q) store.set("device", q.slice(0, 40));
      d = store.get("device");
      if (!d) {
        d = "iPad " + Math.random().toString(16).slice(2, 6);
        store.set("device", d);
      }
    } catch (e) { d = d || "iPad"; }
    return d;
  }
  async function fetchReroute() {
    clearTimeout(App.rrTimer);
    if (App.src === "live") {
      // stamped when ASKED (Codex on #607): a read asked before a failed press must not clear
      // "No link" by landing after it
      const askedAt = Date.now();
      const r = await fetchJSON("/reroute?compact=1", 12000);
      if (r && askedAt >= (App.rrAt || 0)) { App.rr = r; App.rrAt = askedAt; }
      render();
      syncRouteLine();
    }
    App.rrTimer = setTimeout(fetchReroute, RT.pollEvery(rerouteView(), App.rtPress, Date.now()));
  }
  function rerouteView() {
    const demo = App.src !== "live";
    const syn = currentSynthesis() || {};
    return RT.view({
      rr: demo ? (SCENARIOS[App.demoScn] || {}).reroute || { orin: { reachable: true }, pi: {} } : App.rr,
      rrAgeMs: demo ? 0 : Date.now() - App.rrAt, rrAt: App.rrAt,
      suggest: syn.reroute_suggest || null, sugAgeMs: demo ? 0 : Date.now() - App.synAt,
      press: App.rtPress, nowMs: Date.now(),
      shedLevel: demo || !App.cpHealth ? null : SHED.level(App.cpHealth), shedAt: App.cpHealthAt,
    });
  }
  /* the Orin's load shed (#248/#295): GET /copilot/health. No answer (no Orin aboard, the Orin
     off or the link down) → null and no line: that case is shown elsewhere, never twice. */
  async function fetchCopilotHealth() {
    if (App.src !== "live") return;
    // stamped when ASKED: a level-0 read asked before a refused press must not end its Pi offer.
    // 20 s: /health checks the engine, then Ollama (its own 8 s timeout), in turn.
    const askedAt = Date.now();
    const r = await COL.fetchJsonWithin(COPILOT + "/health", { headers: { Accept: "application/json" } }, 20000);
    if (askedAt < App.cpHealthAt) return;   // polls can overlap: a newer read already landed
    App.cpHealth = r && typeof r === "object" ? r : null;
    App.cpHealthAt = askedAt;
    renderShed();
    render();
  }
  function renderShed() {
    const el = document.getElementById("shedWarn");
    if (!el) return;
    const txt = App.src === "live" ? SHED.line(App.cpHealth) : null;
    el.hidden = !txt; el.textContent = txt || "";
  }
  /* POST that keeps the status code: {code, body}, or null with no answer at all */
  function postStatus(path, body, ms) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), ms || 15000);
    return fetch(API + path, { method: "POST", signal: ctl.signal,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body || {}) })
      .then((r) => r.json().catch(() => ({})).then((b) => ({ code: r.status, body: b })))
      .catch(() => null).finally(() => clearTimeout(t));
  }
  window.rerouteNow = async function (ev, engine) {
    if (ev) { ev.stopPropagation(); ev.preventDefault(); }
    const v = rerouteView();
    if (v.button.disabled) return;
    const eng = engine || v.button.engine || "orin";
    if (App.src !== "live") {
      App.rtPress = { phase: "refused", engine: eng, at: Date.now(), detail: "Demo only. Nothing sent." };
      render(); return;
    }
    App.rtPress = { phase: "posting", engine: eng, at: Date.now() };
    render();
    const res = await postStatus(eng === "pi" ? "/reoptimize/run" : "/reroute/run",
      { device: deviceLabel() }, 15000);
    App.rtPress = RT.afterPress(eng, res ? res.code : null, res ? res.body : null, Date.now());
    render();
    fetchReroute();
    if (App.rtPress.phase === "unreachable" || App.rtPress.phase === "paused")
      setTimeout(render, RT.ARM_MS + 50);   // arm the Pi offer
  };
  /* the ROUTE tile: a mini tile whose face carries the button itself (one tap, wet fingers);
     a tap anywhere else opens the detail */
  function routeTileEl() {
    const v = rerouteView();
    const el = document.createElement("div");
    el.className = "tile mini rt-tile s-" + v.status + (v.running ? " rt-running" : "");
    el.dataset.tile = "route";
    el.setAttribute("role", "button"); el.setAttribute("tabindex", "0");
    el.setAttribute("aria-label", "Route. " + v.say);
    const da = tileDataAge("route", v.stale ? v.ageMs : 0);   // #391: the age of this read, on the face
    const age = ageChipHtml(da);
    if (da && da.state !== "ok") el.classList.add("aged");
    const bar = v.progress ? '<div class="rt-bar"><span style="width:' + v.progress.pct + '%"></span></div>' : "";
    el.innerHTML =
      '<div class="t-head"><span class="t-name">' + NAME.route + "</span>" + age +
      '<span class="t-chip"><span class="t-word">' + v.chip + "</span></span></div>" +
      '<div class="rt-say rt-' + v.sayKind + '">' + esc2(v.say) + "</div>" + bar +
      (v.landBanner ? '<div class="rt-land">' + esc2(v.landBanner) + "</div>" : "") +   // #405
      (v.sub ? '<div class="rt-last">' + esc2(v.sub) + "</div>" : "") +
      rerouteBtnHtml(v);
    el.addEventListener("click", () => openDetail("route"));
    el.addEventListener("keydown", (e) => {
      if (e.target !== el) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDetail("route"); }
    });
    return el;
  }
  function rerouteBtnHtml(v, engine) {
    const b = v.button;
    const lbl = engine === "orin" ? "Try again" : b.label;
    const eng = engine || b.engine || "orin";
    return '<button class="rt-btn' + (eng === "pi" ? " rt-pi" : "") + (b.dim ? " rt-dim" : "") + '"' +
      (b.disabled ? " disabled" : "") + ' onclick="rerouteNow(event,\'' + eng + '\')">' +
      esc2(lbl) + "</button>";
  }
  /* the ROUTE detail: the state, the button, the last route in full, and "show on GPS" */
  function routeDetailHtml() {
    const v = rerouteView();
    let h = '<div class="rt-detail">';
    if (v.landBanner) h += '<p class="rt-land">' + esc2(v.landBanner) + "</p>";   // #405: first
    if (v.progress) {
      h += '<p class="rt-line"><b>' + esc2(v.progress.text) + "</b>" +
        (v.progress.who ? " · asked by " + esc2(v.progress.who) : "") + "</p>" +
        '<div class="rt-bar"><span style="width:' + v.progress.pct + '%"></span></div>';
    } else if (v.note) {
      h += '<p class="rt-line rt-note">' + esc2(v.note) + "</p>" +
        (v.fallback ? '<p class="rt-line">' + esc2(v.sub) + "</p>" : "");
    }
    if (v.suggest && !v.progress) h += '<p class="rt-line rt-suggest">' + esc2(v.suggest) + "</p>";
    h += '<div class="rt-btns">' + rerouteBtnHtml(v) +
      (v.fallback ? rerouteBtnHtml({ button: { disabled: false, engine: "orin" } }, "orin") : "") + "</div>";
    const L = v.last;
    if (L) {
      h += '<div class="rc-title" style="margin-top:10px">' + (L.old ? "Old route · " : "Last route · ") + L.engine +
        (L.age ? " · " + esc2(L.age) : "") + "</div>" +
        '<p class="rt-head">' + esc2(L.head) + "</p>" +
        (L.labels.length ? '<p class="rt-labels">' + L.labels.map((x) =>
          '<span class="rt-label">' + esc2(x) + "</span>").join("") + "</p>" : "") +
        (L.shape ? '<p class="rt-line">' + esc2(L.shape) + "</p>" : "") +
        '<p class="rt-line">' + esc2(L.wx) + "</p>" +
        '<p class="rt-line">' + esc2(L.who) + "</p>" +
        (L.rev ? '<p class="rt-line">' + esc2(L.rev) + "</p>" : "") +
        L.warnings.map((w) => '<p class="rt-line rt-warn">' + esc2(w) + "</p>").join("") +
        // #405: which safety checks this route passed, each on its own line
        '<ul class="rt-checks">' + L.checks.map((c) => '<li class="rt-ck rt-ck-' + c.state + '">' +
          esc2(c.label) + ": " + esc2(c.word) + (c.state !== "checked" && c.text ? " · " + esc2(c.text) : "") +
          "</li>").join("") + "</ul>";
    } else {
      h += '<p class="rt-line" style="margin-top:10px">No new route yet.</p>';
    }
    if (App.src === "live") {
      const g = App.gps, on = g && g.broadcasting;
      h += '<div class="st-gps"><div class="st-plays-head"><span>PLOTTER</span>' +
        (!g || g.available === false ? '<span class="gps-note">plotter link off</span>'
          : on ? '<span class="gps-on">● showing “' + esc2(g.route || "route") + "”</span>"
            : '<span class="gps-note">not showing</span>') + "</div>" +
        '<div class="rt-btns"><button class="rt-btn rt-gps"' + (App.gpsBusy || !v.canShowOnGps ? " disabled" : "") +
        ' onclick="gpsShow(\'reroute\')">Show on GPS</button></div>' +
        (App.gpsNote ? '<span class="gps-note">' + esc2(App.gpsNote) + "</span>" : "") +
        gpsLinkLines(g) + "</div>";
    }
    return h + "</div>";
  }
  /* the in-race SYNTHESIS: the higher-order cross-signal read. Try the copilot's LLM-phrased brief
     (POST /copilot/strategy) when the Orin is up; fall back to the ENGINE's deterministic digest
     (GET /strategy, always there on the Pi). Mirrors the playbook tile's selector wiring.
     Own ~15 s cadence — it's a synthesis of the slower reads, no need to poll it fast. */
  async function fetchSynthesis() {
    if (App.src !== "live") return;
    const askedAt = Date.now();
    let r = null;
    // 1) the copilot (LLM phrasing) — absent on the bench; the deadline covers the body too
    r = await COL.fetchJsonWithin(COPILOT + "/strategy", { method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({}) }, 15000);
    if (!r) r = await fetchJSON("/strategy", 12000);  // 2) engine deterministic digest (Tier-1 fallback)
    App.asked.synthesis = App.asked.synthesis || askedAt;   // #593: first asked
    if (r) { App.synthesis = r; App.synAt = Date.now(); App.at.synthesis = answeredAt(askedAt, 27000); }
    if (App.src === "live") render();
  }
  function currentSynthesis() {
    if (App.src === "demo") return (SCENARIOS[App.demoScn] || {}).synthesis || null;
    return App.synthesis;
  }
  /* map the synthesis to a card status colour: an off-book departure or a 'now' rec = act; a split
     read or a 'soon' rec = watch; else ok (na when there's nothing to synthesise). */
  function synthStatus(s) {
    if (!s || s.available === false) return "na";
    const rec = s.recommendation || {}, conc = s.concordance || {};
    const off = rec.vs_playbook === "departs" || rec.vs_playbook === "off-book";
    if (off || rec.urgency === "now") return "act";
    if (conc.strength === "split" || rec.urgency === "soon") return "watch";
    return "ok";
  }
  /* ============ the STRATEGY STACK — now lives INSIDE the PLAYBOOK tile's tap-detail ============
     (the old top-of-screen Strategy strip was information overflow — crew request 2026-07-08).
     Same content, composed as HTML for the detail overlay: synthesis apex → selector banner →
     deviation progress/metrics → drift line → armed plays (+ gear toggles) → off-book re-route. */
  function synthHtml() {
    const s = currentSynthesis();
    if (!s || s.available === false) return "";
    const rec = s.recommendation || {}, conc = s.concordance || {};
    const off = rec.vs_playbook === "departs" || rec.vs_playbook === "off-book";
    const conf = s.confidence || rec.confidence || "";
    const note = conc.note && conc.strength !== "none" ? conc.note : "";
    const pm = Array.isArray(s.play_matches) ? s.play_matches.slice(0, 3) : [];
    const lib = {};
    ((currentPlays() || {}).plays || []).forEach((p) => { lib[p.id] = p.name; });
    const pmHtml = pm.length ? '<div class="st-syn-plays">' + pm.map((m) => {
      const name = stripTags(m.name || lib[m.play_id] || m.play_id);
      const live = m.status === "armed" ? "ready" : m.status === "arming" ? "getting close…" : "";
      return '<div class="st-pm' + (m.match === "strong" ? " strong" : "") + '">' +
        '<span class="st-pm-tag">' + (m.match === "strong" ? "◆" : "◇") + ' what-if</span> ' +
        "<b>" + name + "</b>" +
        '<i>' + (m.match === "strong" ? "fits" : "partly fits") + (live ? " · " + live : "") + "</i>" +
        (m.why ? '<span class="st-pm-why">' + stripTags(m.why) + "</span>" : "") + "</div>";
    }).join("") + "</div>" : "";
    return '<div class="st-syn y-' + synthStatus(s) + '"><div class="st-syn-head">' +
      '<span class="st-syn-tag">OVERALL</span>' +
      (off ? '<span class="st-syn-badge">OFF PLAN</span>' : "") +
      '<span class="st-spacer"></span>' +
      (confWord(conf) ? '<span class="st-syn-conf">' + confWord(conf) + '</span>' : "") + oldTag("synthesis") + "</div>" +
      '<p class="st-syn-assess">' + stripTags(s.assessment || rec.action || "") + "</p>" +
      (note ? '<p class="st-syn-conc">' + stripTags(note) + "</p>" : "") + pmHtml + "</div>";
  }
  const SEL_PILL = { hold: "HOLD", switch: "SWITCH", off_script: "OFF PLAN" };
  const SEL_WORD = { hold: "go back to hold", switch: "switch", off_script: "go off plan" };
  const secTxt = (s) => { const t = Math.max(0, Math.round(s)), ss = t % 60; return Math.floor(t / 60) + ":" + (ss < 10 ? "0" : "") + ss; };
  /* The selector holds a changed verdict for its settle window before showing it (#40); while it
     waits, the card still shows the old call and `settling` says what is coming. One short line:
     "May switch. Confirming: 0:45 of 2:00." */
  function settleTxt(s) {
    const st = s && s.settling;
    if (!st) return "";
    const word = SEL_WORD[st.to_action] || "change";
    return "May " + word + ". Confirming: " + secTxt(st.held_s || 0) + " of " + secTxt(st.need_s || 0) + ".";
  }
  function selectorHtml() {
    const s = currentSelector();
    if (!s || s.available === false || s.action === "na") return "";
    const pill = SEL_PILL[s.action] || "—";
    const st = s.settling;
    return '<div class="st-rec sr-' + (s.status || "ok") + '">' +
      '<span class="sr-pill">' + pill + '</span>' +
      '<span class="sr-val">' + stripTags(s.value || s.target_label || "") + '</span>' +
      (confWord(s.confidence_label) ? '<span class="sr-conf">' + confWord(s.confidence_label) + '</span>' : "") +
      oldTag("selector") +
      (s.why ? '<span class="sr-why">' + stripTags(s.why) + '</span>' : "") +
      (st ? '<span class="sr-settle sr-' + (["watch", "act"].indexOf(st.to_status) >= 0 ? st.to_status : "ok") + '">' + settleTxt(s) +
        (st.to_value ? " " + stripTags(st.to_value) : "") + "</span>" : "") + "</div>";
  }
  function deviationHtml() {
    const d = currentDeviation();
    if (!d || d.available === false) return "";
    const status = d.status || "na";
    const pct = d.along_pct != null ? Math.max(0, Math.min(100, d.along_pct)) : null;
    const metric = (lbl, val, bad, tip) => '<span class="st-m' + (bad ? " bad" : "") + '"' +
      (tip ? ' title="' + tip + '"' : "") + '>' + lbl + ' <b>' + val + '</b></span>';
    const off = status !== "ok";
    const m = [];
    if (pct != null) {
      const dist = (d.along_nm != null && d.route_nm != null) ? " · " + r1(d.along_nm) + "/" + r1(d.route_nm) + " nm" : "";
      m.push(metric("Done", pct + "%" + dist, false));
    }
    if (d.xte_nm != null) {
      const arrow = d.xte_trend === "diverging" ? " ↗" : d.xte_trend === "converging" ? " ↘" : "";
      m.push(metric("Off the route", r1(d.xte_nm) + " nm " + (d.xte_side || "") + arrow, off && (d.xte_trend !== "converging")));
    }
    const bt = behindTxt(d.time_behind_s);
    if (bt) m.push(metric("Pace", bt, d.time_behind_s > 0 && off, "Ahead or behind the plan's time here"));
    if (d.vmc_kn != null && d.vmc_optimal_kn != null)
      m.push(metric("VMC", r1(d.vmc_kn) + "/" + r1(d.vmc_optimal_kn) + " kts", d.vmc_deficit_kn != null && d.vmc_deficit_kn > 0.3, "Speed made toward the mark: now / the plan's"));
    const prog = pct != null
      ? '<div class="st-progress"><div class="st-fill" style="width:' + pct + '%"></div><div class="st-boat" style="left:' + pct + '%"></div></div>' : "";
    return '<div class="st-dev" style="--c:var(--' + (status === "na" ? "na" : status) + ')">' +
      '<div class="st-dev-head">TRACK · ' + stripTags(d.variant_label || d.variant || "—") + oldTag("deviation") + "</div>" +
      prog + (m.length ? '<div class="st-metrics">' + m.join("") + "</div>" : "") +
      (d.why || d.sub ? '<p class="st-why">' + stripTags(d.why || d.sub) + "</p>" : "") +
      (d.what_flips_it ? '<p class="st-flip">Switch if: <b>' + stripTags(d.what_flips_it) + "</b></p>" : "") + "</div>";
  }
  function driftHtml() {
    const fd = currentDrift();
    if (!fd || fd.available === false) return "";
    const status = fd.status || "na";
    const deg = fd.drift_twd_deg != null ? Math.round(fd.drift_twd_deg) : null;
    const tag = { ok: "holding", watch: "watch", act: "moved" }[status] || "";
    // always say right/left on deck — an older engine may still send veered/backed
    const side = { right: "right", left: "left", veered: "right", backed: "left" }[fd.drift_dir] || "";
    let body;
    if (status === "ok") {
      body = 'Forecast <b>holding</b>' + (deg != null ? " (" + deg + "° off plan)" : "");
    } else {
      const tws = (fd.drift_tws_kn != null && Math.abs(fd.drift_tws_kn) >= 1)
        ? " · " + (fd.drift_tws_kn >= 0 ? "+" : "−") + Math.abs(Math.round(fd.drift_tws_kn)) + " kts" : "";
      body = 'Forecast <b>' + (side ? "shifted " + deg + "° " + side : "moved " + deg + "°") + '</b>' + tws +
        ' <span class="sd-tag">' + tag + '</span>';
    }
    return '<p class="st-drift sd-' + status + '"><span class="sd-dot"></span><span>' + body + oldTag("drift") + '</span></p>';
  }
  /* PLAN GAP — promised vs actual breeze, one stack line, only when straying (in its band) */
  function plangapHtml() {
    const pg = currentPlangap();
    if (!pg || pg.available === false || pg.status === "ok" || pg.status === "na") return "";
    const tag = pg.status === "act" ? "different wind" : "drifting";
    const body = 'Plan <b>' + pg.plan_twd + "°/" + pg.plan_tws_kn + ' kts</b> · now <b>' +
      pg.obs_twd + "°/" + pg.obs_tws_kn + ' kts</b> <span class="sd-tag">' + tag + '</span>';
    return '<p class="st-drift sd-' + pg.status + '" title="Our wind vs the plan forecast here">' +
      '<span class="sd-dot"></span><span>' + body + oldTag("plangap") + '</span></p>';
  }
  function playsHtml() {
    const pl = currentPlays();
    // another boat is being sailed (#335): the engine turns the playbook's plays off, said plainly
    if (pl && pl.available === false && pl.plays_off)
      return `<div class="st-plays"><div class="st-plays-head"><span>WHAT-IFS</span></div>` +
        `<div class="st-play-none">${esc2(pl.note || "What-ifs off.")}</div></div>`;
    if (!pl || pl.available === false) return "";
    const rows = (pl.plays || []).filter((x) => x.status !== "quiet").slice(0, 4);
    // (the gear OUT✕ toggles moved to the always-visible CURRENT SAILS bar — a sail blows
    // regardless of which playbook generation is aboard)
    const out = new Set(((pl.sail_state || {}).out_of_service) || []);
    const gear = [...out].map((s) =>
      `<span class="st-gear oos" title="${s} marked broken (change it on the sails bar)">${s}</span>`).join("");
    const items = rows.map((x) => {
      const call = x.guidance || x.summary || "";
      const badge = x.status === "armed" ? "READY" : "close";
      return `<div class="st-play y-${x.status === "armed" ? "act" : "watch"}">` +
        `<b>${x.name}</b> <span class="st-play-badge">${badge}</span>` +
        (x.stakes_min ? ` <span class="st-play-stakes">~${x.stakes_min}m at stake</span>` : "") +
        (x.corroborated ? ` <span class="st-play-stakes" title="Another signal agrees">✓ ${x.corroborated_by || "confirmed"}</span>` : "") +
        (call ? `<span class="st-play-call">${call}</span>` : "") + `</div>`;
    }).join("");
    // the WATCHLIST — quiet plays measurably close to arming ("what flips the plan"), with the
    // live number against the threshold (the matcher's distance-to-trigger)
    const wl = (pl.watchlist || []).map((w) => {
      const g = w.nearest_gap || {};
      const num = (g.actual != null && g.value != null)
        ? ` — ${g.signal} ${g.actual} vs ${g.op} ${g.value}` : "";
      const pct = Math.round((w.closeness || 0) * 100);
      return `<div class="st-watch"><span class="st-watch-pct">${pct}%</span>` +
        `<b>${w.name}</b>${num}</div>`;
    }).join("");
    return `<div class="st-plays"><div class="st-plays-head"><span>WHAT-IFS</span>` +
      (gear ? `<span class="st-gearbox" title="Broken sail can trigger gear-loss what-ifs.">` +
        `broken: ${gear}</span>` : "") + `</div>` +
      // #575: with a watchlist below, "none close" would sit right above the close ones
      (items || `<div class="st-play-none">${wl ? "None ready." : "No what-ifs close."} ` +
       `Watching ${pl.n_plays ?? 0}.</div>`) +
      (wl ? `<div class="st-watch-head" title="How close each what-if is">CLOSE TO KICKING IN</div>` + wl : "") + `</div>`;
  }
  function reoptHtml() {
    const v = rerouteView();
    if (!v.suggest) return "";
    return '<p class="st-reopt"><span class="ro-ico">⟳</span><span>' + esc2(v.suggest) +
      ' <span class="ro-tag">Route tile: Re-route now</span></span></p>';
  }
  /* ============ GARMIN 943 — push the gameplan onto the chartplotter (engine /gps/*) ============
     The one WRITE surface on the stack: crew-initiated, crew-cleared. The engine assembles the
     frozen variant path (or the onboard re-route) and the Pi's n2kout service broadcasts it on
     the boat's own N2K bus — pixels on the crew's own display, RRS-41 clean. */
  async function fetchGps() {
    if (App.src !== "live") return;
    App.gps = await fetchJSON("/gps/status", 6000);
    if (App.openTile === "playbook" || App.openTile === "route") populateDetail(App.openTile, false);
  }
  window.gpsShow = async function (source, variant) {
    App.gpsBusy = true;
    if (App.openTile === "playbook") populateDetail("playbook", false);
    if (App.openTile === "route") populateDetail("route", false);
    const r = await postJSON("/gps/show", { source: source, variant: variant || null }, 12000);
    App.gpsBusy = false;
    // shown without a land chart → say so ("GPS route doesn't check the shore.")
    App.gpsNote = r ? (r.shown ? (r.warning || "") : (r.note || "could not show")) : "no link to the boat";
    await fetchGps();
  };
  window.gpsClear = async function () {
    App.gpsBusy = true;
    await postJSON("/gps/clear", {}, 8000);
    App.gpsBusy = false;
    App.gpsNote = "";
    await fetchGps();
  };
  /* one plain line on the bus link (n2kout's own read of can0 + its sends), plus why the
     steer-to isn't live or why the route ended. Nothing when the plotter link is off. */
  function gpsLinkLines(g) {
    if (!g || g.available === false || !g.bus) return "";
    const lines = ["GPS link: " + (g.bus.link || "no bus")];
    if (g.broadcasting && g.steer_paused === "chart unreadable") lines.push("Chart unreadable. GPS route paused.");
    else if (g.broadcasting && g.steer_paused === "blocked") lines.push("GPS route paused. Press Re-route now.");
    else if (g.broadcasting && g.steer_paused === "no position") lines.push("No position. GPS route paused.");
    else if (g.broadcasting && g.steer_paused === "not sent") lines.push("GPS route not reaching the plotter.");
    if (!g.broadcasting && g.ended === "expired") lines.push("Route expired. Send again.");
    if (!g.broadcasting && g.ended === "course changed") lines.push("Course changed. Route cleared.");
    return lines.map((l) => '<p class="gps-note">' + esc2(l) + "</p>").join("");
  }
  function gpsHtml() {
    if (App.src !== "live") return "";
    const g = App.gps;
    const on = g && g.broadcasting;
    const busy = App.gpsBusy ? " disabled" : "";
    const status = !g || g.available === false
      ? '<span class="gps-note">plotter link off</span>'
      : on ? `<span class="gps-on">● showing “${g.route || "route"}” (${g.n_waypoints} pts)</span>`
           : '<span class="gps-note">not showing</span>';
    const note = App.gpsNote ? ` <span class="gps-note">${App.gpsNote}</span>` : "";
    return '<div class="st-gps"><div class="st-plays-head"><span>PLOTTER</span>' + status +
      '</div><div class="cw-btns">' +
      `<button class="cw-btn"${busy} onclick="gpsShow('playbook')">▶ Gameplan route</button>` +
      `<button class="cw-btn"${busy} onclick="gpsShow('reroute')">⟳ New route</button>` +
      `<button class="cw-btn"${busy} onclick="gpsClear()">✕ Clear</button>` +
      '</div>' + note + gpsLinkLines(g) + '</div>';
  }
  function strategyStackHtml() {
    const parts = [synthHtml(), selectorHtml(), deviationHtml(), driftHtml(), plangapHtml(),
      playsHtml(), reoptHtml(), gpsHtml()].filter(Boolean);
    if (!parts.length) return "";
    return '<div class="st-stack">' + parts.join("") + "</div>";
  }
  /* the coach line in the commentary panel. An active collision callout owns it until it clears:
     every contact, soonest first, live numbers (a routine callout voiced later can't push it off).
     A watch that can't see says "Collision watch OFF: <reason>". Otherwise the last thing the
     copilot volunteered (the timer's history), or the top of the current callout banner.
     Hidden when there's nothing to coach or off the live source. */
  function renderCoach() {
    const el = document.getElementById("coachLine");
    if (!el) return;
    if (App.src !== "live") { el.hidden = true; return; }
    // never fail silently: a strip that can't be built shows "Collision watch OFF: display error"
    let v = COL.safeStrip(App.coach, App.coachOff);
    try {
      if (!v.lines.length) { el.hidden = true; return; }
      el.dataset.kind = v.kind;
      document.getElementById("coachSay").textContent = v.lines.join("\n");
      document.getElementById("coachWhen").textContent = v.fromHistory ? agoText(v.at) : "";
    } catch (e) {
      v = COL.safeStrip(null, COL.DISPLAY_ERROR);
      el.dataset.kind = v.kind;
      document.getElementById("coachSay").textContent = v.lines.join("\n");
      document.getElementById("coachWhen").textContent = "";
    }
    el.hidden = false;
  }
  /* HOLD a failed poll's endpoint at its last good value for a bounded window.
   *
   * fetchJSON maps any failure — including its own 5 s abort — to null, and the tile builders
   * turn null into NA("—"). One slow engine response was therefore indistinguishable from a
   * dead sensor, and blanked the readout until the next cycle happened to succeed. commitStatus
   * did not save us: it dwells the STATUS enum, while the tile's value/sub/why come straight
   * off the NA object, so a missed poll showed a dash under a still-committed "OK" dot.
   *
   * The secondary pollers (deviation/drift/trend/selector/checklist) already do `if (r) App.x = r`,
   * i.e. hold indefinitely. This brings the main poll into line — but BOUNDED, and with the age
   * surfaced, because silently showing minutes-old wind is its own way to lose a race. Past
   * HOLD_MS the endpoint really is absent and NA is the honest answer.
   */
  /* When an answer can be trusted to be from (#184-4). Normally that is now: the request's own
     timeout bounds how long it can have taken. Longer than that means Safari froze the page with
     the request in flight (an iPad that slept), and the answer may be from before the sleep: the
     only safe stamp is when it was asked for. Unstamped, an hour's sleep woke to pre-sleep
     numbers shown as current. */
  const frozenSince = (askedAt, timeoutMs) => Date.now() - askedAt > timeoutMs + 1000;
  function answeredAt(askedAt, timeoutMs) {
    return frozenSince(askedAt, timeoutMs) ? askedAt : Date.now();
  }
  function hold(key, val, now, at) {
    const f = App.fresh[key];
    if (val != null) {
      const t = at != null ? Math.min(at, now) : now;
      App.fresh[key] = { v: val, t: t }; App.ages[key] = now - t; return val;
    }
    if (f && (now - f.t <= HOLD_MS || now < App.graceUntil)) { App.ages[key] = now - f.t; return f.v; }
    App.ages[key] = Infinity;
    return null;
  }
  /* which poll endpoints each tile is built from — a tile is only as fresh as its slowest one.
     PLAYBOOK is built from the selector, the synthesis and the plays, not /tactics (#45.5c). */
  const TILE_SRC = {
    wind: ["conditions"], playbook: ["selector", "synthesis", "plays"], forecast: ["forecast"],
    sail: ["sail", "conditions"], eta: ["navigator"], ais: ["fleet"],
    charge: ["fatigue", "watch"], data: ["sources", "health"], bank: ["power"],
  };
  /* The slower pollers keep their last good read after a failed poll (they always have; when that
     read should be withdrawn is #247, not decided here). What they must not do is pass it off as
     current (#45.5b, #45.7): each one's age counts from when it was asked for, and it is "old"
     past two missed polls of its own cadence, the bar the 3 s main poll uses (STALE_AFTER_MS). */
  const SRC_EVERY = { selector: DEV_EVERY, deviation: DEV_EVERY, synthesis: SYN_EVERY, plays: SYN_EVERY,
    drift: DRIFT_EVERY, plangap: DRIFT_EVERY, trend: 60000 };
  const staleBar = (src) => (SRC_EVERY[src] ? 2 * SRC_EVERY[src] + 1000 : STALE_AFTER_MS);
  function srcAge(src, now) {
    if (!SRC_EVERY[src]) return App.ages[src];
    return App.at[src] ? (now || Date.now()) - App.at[src] : 0;   // never answered: nothing shown yet
  }
  /* " · 3m old" tag for a slow read's line in a detail; "" while it is current */
  function oldTag(src) {
    if (App.src !== "live") return "";
    const a = srcAge(src);
    return a >= staleBar(src) ? ' <span class="st-old">⏱ ' + fmtAge(a) + " old</span>" : "";
  }
  /* the oldest of a tile's inputs that is past its own bar (0 if none is); Infinity = one is gone */
  function tileAge(key) {
    let worst = 0;
    const now = Date.now();
    for (const src of TILE_SRC[key] || []) {
      const a = srcAge(src, now);
      if (a === Infinity) return Infinity;
      if (a >= staleBar(src) && a > worst) worst = a;
    }
    return worst;
  }
  const fmtAge = (ms) => (ms < 60000 ? Math.round(ms / 1000) + "s" : Math.round(ms / 60000) + "m");
  /* #247: a reading past its channel's dead limit keeps its number with a RED age; the engine
     says which (`raw[ch].state` on /conditions). Past 30 min the engine drops it: "—". */
  const deadAge = (sec) => '<span class="age-dead">' + fmtAge(Math.max(0, sec) * 1000) + " old</span>";
  function rawDead(cond, chans) {
    const raw = (cond && cond.available && cond.raw) || {};
    const d = chans.map((k) => raw[k]).filter((r) => r && r.state === "dead");
    return d.length ? Math.max.apply(null, d.map((r) => r.age_s || 0)) : null;
  }

  function commitStatus(key, raw) {
    const d = App.dwell[key] || (App.dwell[key] = { committed: raw, cand: raw, n: 0 });
    if (raw === d.committed) { d.cand = raw; d.n = 0; return d.committed; }
    if (raw === d.cand) d.n++; else { d.cand = raw; d.n = 1; }
    const improving = SEV[raw] < SEV[d.committed] && raw !== "na";
    if (d.n >= (improving ? 1 : 2)) { d.committed = raw; d.cand = raw; d.n = 0; }
    return d.committed;
  }

  /* ============================ state ============================ */
  const App = {
    src: "live", demoScn: "calm",
    theme: store.get("theme") || "auto",
    courseFirst: null,   // the loaded course's first mark: the day/night fallback with no fix (#312)
    openTile: null, streamTimer: null, pollTimer: null, seriesTimer: null, briefTimer: null,
    adhereTimer: null, coachTimer: null, devTimer: null, driftTimer: null, selTimer: null, polling: false,
    powerTimer: null, healthTimer: null, power: null, health: null,
    dwell: {}, fresh: {}, ages: {}, data: null, windHist: [], fcstHist: [], seriesHist: [], lastPersist: 0, brief: null, track: BG.newTrack(),
    coach: null, deviation: null, forecastDrift: null, selector: null, synAt: 0,
    rr: null, rrAt: 0, rrTimer: null, rtPress: {},
    rrLine: null, rrLineTry: null, wake: [], chartView: store.get("chartView") === "course" ? "course" : "leg",
    chartAt: 0, chartTimer: null, chartCache: {},
    cpHealth: null, cpHealthAt: 0, cpHealthTimer: null,
    plangap: null, trend: null, briefBusy: {}, gps: null, gpsBusy: false, gpsNote: "",
    checklist: null, chkTimer: null,
    plume: null, plumeAt: 0, plumeWait: "", plumeTimer: null, plumeView: { field: "tws", only: null },
    detailStreamKey: null, detailAbort: null, pollGen: 0, at: {}, asked: {}, sailQ: null, sailSeq: 0, sailLost: false,
    sc: null, scAt: 0, scLast: null,
    lastOkAt: 0, lastPollOk: false, graceUntil: 0, startedAt: Date.now(),
  };
  function currentData() {
    if (App.src === "demo") {
      const sc = SCENARIOS[App.demoScn];
      return { tiles: sc.tiles, focus: sc.focus, notes: sc.notes, confidence: sc.confidence, mode: sc.mode };
    }
    return App.data || { tiles: {}, focus: "Connecting to the boat…", notes: [], confidence: "engine", mode: "engine" };
  }

  /* ============================ theme ============================ */
  /* Auto day/night follows the sun where the boat is (#312): the live fix, else the course's first
     mark. No position at all: the iPad's own clock (06–19 day). Never a fixed venue. */
  function validPos(p) {
    return !!p && typeof p.lat === "number" && typeof p.lon === "number" && isFinite(p.lat) && isFinite(p.lon)
      && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180 && !(p.lat === 0 && p.lon === 0);
  }
  function themePos() {
    const live = App.nav && App.nav.position;
    if (validPos(live)) return live;
    return validPos(App.courseFirst) ? App.courseFirst : null;
  }
  /* sun elevation (deg) at lat/lon/date — NOAA low-precision formulas, well under a degree off */
  function sunElevation(lat, lon, date) {
    const rad = Math.PI / 180, d = date.getTime() / 86400000 - 10957.5;   // days since J2000.0
    const g = (357.529 + 0.98560028 * d) * rad, q = 280.459 + 0.98564736 * d;
    const L = (q + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * rad, e = (23.439 - 0.00000036 * d) * rad;
    const ra = Math.atan2(Math.cos(e) * Math.sin(L), Math.cos(L)), dec = Math.asin(Math.sin(e) * Math.sin(L));
    const gmst = (18.697374558 + 24.06570982441908 * d) % 24;
    const ha = (gmst * 15 + lon) * rad - ra;
    return Math.asin(Math.sin(lat * rad) * Math.sin(dec) + Math.cos(lat * rad) * Math.cos(dec) * Math.cos(ha)) / rad;
  }
  function isDay(date) {
    const p = themePos();
    if (!p) { const h = date.getHours(); return h >= 6 && h < 19; }
    return sunElevation(p.lat, p.lon, date) > -0.833;   // sunrise/sunset: upper limb + refraction
  }
  function resolveTheme() {
    if (App.theme !== "auto") return App.theme;
    return isDay(new Date(Date.now())) ? "day" : "night";
  }
  function applyTheme() {
    const r = resolveTheme();
    document.documentElement.setAttribute("data-theme", r);
    document.getElementById("themeBtn").firstChild.textContent = r === "day" ? "☀ " : "☾ ";
    document.getElementById("themeLbl").textContent = App.theme === "auto" ? "AUTO·" + (r === "day" ? "☀" : "☾") : App.theme.toUpperCase();
  }
  function cycleTheme() {
    App.theme = { auto: "day", day: "night", night: "auto" }[App.theme];
    store.set("theme", App.theme); applyTheme();
  }

  /* ============================ render ============================ */
  function STATUS_PLACEHOLDER() { return { status: "na", value: "—", sub: "", why: "", consider: "—", clears: "—", based: [] }; }
  /* one tile element; `mini` is the half-height form used by the stacked SYSTEMS pair */
  function tileEl(key, t, mini) {
    const st = STATUS[t.status] || STATUS.na;
    const el = document.createElement("div");
    el.className = "tile s-" + (t.status || "na") + (mini ? " mini" : "");
    el.dataset.tile = key;
    el.setAttribute("role", "button"); el.setAttribute("tabindex", "0");
    // #391: every tile says how old its numbers are; greyed once they are old (dataage.js)
    const age = tileDataAge(key, t.staleMs);
    el.setAttribute("aria-label", NAME[key] + " " + st.word + " " + stripTags(t.value || "") + (age ? " " + age.say : ""));
    const valHtml = (t.value != null && t.value !== "") ? '<div class="t-val">' + t.value + '</div>' : "";
    const ageHtml = ageChipHtml(age);
    if (age && (age.state === "old" || age.state === "dead")) el.classList.add("aged");
    // PROVENANCE, on the tile face: a number coming off a backup sensor is still a number, and
    // the crew is entitled to know which sensor it came from before they steer on it.
    const flagged = provFlagged(key);         // demo-aware: currentHealth() serves the scenario
    const flagHtml = flagged
      ? '<span class="t-flag" title="On a backup sensor: ' + esc2(flagged) + '">⚑</span>'
      : "";
    const quiet = /^<span class="t-dage/.test(ageHtml);   // the quiet age sits in the foot corner
    el.innerHTML =
      '<div class="t-head"><span class="t-name">' + NAME[key] + '</span>' + flagHtml + (quiet ? "" : ageHtml) +
      '<span class="t-chip"><span class="t-icon">' + st.icon + '</span><span class="t-word">' + st.word + '</span></span></div>' +
      valHtml + (t.chart ? t.chart : "") + (t.sub ? '<div class="t-sub">' + t.sub + '</div>' : "") + (t.chart ? "" : rowsHtml(t.rows, t.rowsWrap)) +
      (quiet ? ageHtml : "");
    el.addEventListener("click", () => openDetail(key));
    el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDetail(key); } });
    return el;
  }
  function render() {
    const d = currentData();
    const grid = document.getElementById("grid");
    grid.innerHTML = "";
    const one = (k, mini) => (k === "route" ? routeTileEl()
      : tileEl(k, d.tiles[k] || STATUS_PLACEHOLDER(), mini));
    for (const cell of CELLS) {
      if (!Array.isArray(cell)) { grid.appendChild(one(cell, false)); continue; }
      const pair = document.createElement("div");
      pair.className = "tile-pair";
      for (const k of cell) pair.appendChild(one(k, true));
      grid.appendChild(pair);
    }
    renderCommentary(d);
    if (App.openTile && !document.getElementById("detail").hidden) populateDetail(App.openTile, false);
  }
  function renderCommentary(d) {
    renderCoach();
    const focusEl = document.getElementById("commFocus");
    focusEl.textContent = d.focus || "—";
    if (d.link) focusEl.dataset.link = d.link; else delete focusEl.dataset.link;
    document.getElementById("commConf").textContent = confWord(d.confidence);
    const pill = document.getElementById("modePill");
    pill.dataset.mode = d.mode === "llm-live" ? "llm" : "engine";
    document.getElementById("modeLbl").textContent = d.mode === "llm-live" ? "Live" : "Basic";
    const ul = document.getElementById("commNotes");
    ul.innerHTML = "";
    if (!d.notes || !d.notes.length) {
      const li = document.createElement("li"); li.className = "tg-ok";
      li.innerHTML = '<span class="note-txt">Nothing flagged. Tap a tile for detail.</span>';
      ul.appendChild(li); return;
    }
    for (const n of d.notes) {
      const li = document.createElement("li");
      li.className = "tg-" + n.status;
      li.innerHTML = '<span class="note-txt">' + n.text + '</span>' +
        '<span class="note-meta"><span class="note-tag">' + NAME[n.tile] + '</span><span class="note-conf">' + confWord(n.conf) + '</span></span>';
      li.addEventListener("click", () => flashTile(n.tile));
      ul.appendChild(li);
    }
  }
  function flashTile(key) {
    const el = document.querySelector('.tile[data-tile="' + key + '"]');
    if (!el) return;
    el.classList.remove("ring"); void el.offsetWidth; el.classList.add("ring");
    setTimeout(() => el.classList.remove("ring"), 1600);
  }

  /* ============================ detail slide-over ============================ */
  /* ---- WATCH SYSTEM panel (CREW tile detail): schedule + the live quick edits ----
     Editing surfaces: the Lab authors the plan; aboard, the quick actions cover what crews
     actually do mid-race (hold a watch, swap teams, all hands), and tapping a block's team
     cycles A → B → ALL for anything else. Every edit POSTs the engine /watch (kv-persisted,
     logged) — demo mode shows the panel read-only. */
  function watchPanelHtml() {
    const w = watchNow(), live = App.src === "live";
    const btn = (label, act, mins) =>
      '<button class="wq-btn" onclick="watchAct(\'' + act + "'" + (mins != null ? ", " + mins : "") + ')">' + label + "</button>";
    if (!w || !w.plan_set) {
      return '<div class="rc-title" style="margin-top:8px">Watch system</div>' +
        '<div class="dc-foot">No watch plan. Make one in the Lab (Races → Watch plan).</div>' +
        (live ? '<div class="wq-actions">' + btn("Start ALL HANDS 4h", "all_hands", 240) + "</div>" : "");
    }
    const now = Math.floor(Date.now() / 1000);
    const head = w.active
      ? "<b>" + (w.all_hands ? "ALL HANDS" : teamTxt(w, w.on) + " on deck") + "</b>" +
        (w.next_change ? " · change " + fmtHM(w.next_change) + " (" + fmtMins(w.mins_to_change) + ")" +
          (w.next_on_label ? " → " + w.next_on_label : "") : " · last watch")
      : "No watch on" + (w.next_change ? " — watches start " + fmtHM(w.next_change) : " — plan ended");
    let rows = "";
    (w.blocks || []).forEach(function (b, i) {
      if (b.end <= now || rows.split("t-row").length > 7) return;   // past blocks out; ~6 rows max
      const cur = b.start <= now && now < b.end;
      const lbl = b.on === "ALL" ? "ALL HANDS" : ((w.teams || {})[b.on] || {}).name || b.on;
      rows += '<div class="t-row' + (cur ? " emph" : "") + '"><span class="rl">' +
        (cur ? "▶ " : "") + fmtHM(b.start) + "–" + fmtHM(b.end) + '</span><span class="rc">' +
        (live ? '<button class="wq-team" onclick="watchCycleBlock(' + i + ')">' + lbl + "</button>" : lbl) +
        "</span>" + (b.note ? '<span class="rc">' + b.note + "</span>" : "") + "</div>";
    });
    return '<div class="rc-title" style="margin-top:8px">Watch system</div>' +
      '<div class="dc-foot">' + head + "</div>" +
      '<div class="t-rows">' + rows + "</div>" +
      '<div class="dc-foot">A = ' + teamTxt(w, "A") + " · B = " + teamTxt(w, "B") + "</div>" +
      (live ? '<div class="wq-actions">' + btn("Hold +30m", "hold", 30) + btn("Hold +1h", "hold", 60) +
        btn("Swap teams", "swap") + btn("All hands 30m", "all_hands", 30) + "</div>" : "");
  }
  window.watchAct = async function (action, minutes) {
    try {
      const resp = await fetch(API + "/watch", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(minutes != null ? { action: action, minutes: minutes } : { action: action }) });
      if (resp.ok) {
        App.watch = await resp.json();
        if (App.openTile === "charge") populateDetail("charge", false);
      }
    } catch (e) { /* engine unreachable — the next poll re-syncs */ }
  };
  window.watchCycleBlock = async function (i) {
    const w = App.watch;
    if (!w || !w.blocks || !w.blocks[i]) return;
    const order = { A: "B", B: "ALL", ALL: "A" };
    const b = w.blocks[i];
    try {
      /* one block's team only: a whole new plan is refused while racing (frozen at the gun) */
      const resp = await fetch(API + "/watch", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "set_on", start: b.start, on: order[b.on] || "A" }) });
      if (resp.ok) {
        App.watch = await resp.json();
        if (App.openTile === "charge") populateDetail("charge", false);
      }
    } catch (e) { /* re-sync on next poll */ }
  };

  function openDetail(key) {
    App.openTile = key;
    document.getElementById("overlay").hidden = false;
    document.getElementById("detail").hidden = false;
    if (key === "wind" && App.src === "live") {
      fetchSeries().then(() => { if (App.openTile === "wind") populateDetail("wind", false); });
      fetchBuoys().then(() => { if (App.openTile === "wind") populateDetail("wind", false); });
    }
    if ((key === "playbook" || key === "route") && App.src === "live") fetchGps();   // the GARMIN 943 row's live state
    if (key === "eta" && App.src === "live") {
      App.navNote = null;
      fetchCourse().then(() => { if (App.openTile === "eta") populateDetail("eta", false); });
      fetchTrack().then(() => { if (App.openTile === "eta") populateDetail("eta", false); });
      if (CE && CE.refresh) CE.refresh();                                  // course changes aboard (#406)
    }
    // the gauge scrolls with the text now (#77): a fresh tile opens at its top
    document.querySelector("#detail .det-body").scrollTop = 0;
    populateDetail(key, true);
  }
  /* ============ the COACH WINDOW — the commentary panel's tap-detail ============
     Everything the copilot volunteers, in one place: the latest coach line + active callouts,
     the held CREW BRIEFS (handover / recap / mark / watchlist — timer-scheduled on the Orin),
     a "Brief me" button per kind, and the recent-brief rail. */
  const BRIEF_KINDS = [["handover", "Watch handover"], ["recap", "Last hour"],
                       ["mark", "Mark approach"], ["watchlist", "What flips the plan"]];
  const BRIEF_LABEL = Object.fromEntries(BRIEF_KINDS);
  window.openCoachBrief = function (kind) {   // a tile hook: jump to the coach window + fetch
    openDetail("coach");
    window.crewBrief(kind);
  };
  window.crewBrief = async function (kind) {
    App.briefBusy[kind] = true;
    const btn = document.getElementById("cwb-" + kind);
    if (btn) { btn.classList.add("busy"); btn.textContent = "thinking…"; }
    try {
      // LLM phrasing can take ~a minute; the deadline covers the body too
      const r = await COL.fetchJsonWithin(COPILOT + "/briefs/" + kind, { headers: { Accept: "application/json" } }, 90000);
      if (r && r.available) {
        App.coach = App.coach || {};
        App.coach.briefs = App.coach.briefs || {};
        App.coach.briefs[kind] = r;
      }
    } catch (e) { /* the held copy (if any) stands */ }
    App.briefBusy[kind] = false;
    if (App.openTile === "coach") populateDetail("coach", false);
  };
  function briefCardHtml(kind, label, b) {
    if (!b) return "";
    const mode = b.mode === "llm" ? "" : "Basic";
    const when = b.generated_at ? agoText(b.generated_at) : "";
    return '<div class="cw-card"><div class="cw-card-head"><b>' + label + '</b>' +
      (mode ? '<span class="cw-tag">' + mode + '</span>' : "") + '<span class="cw-when">' + when + '</span></div>' +
      '<div class="cw-head2">' + escapeHtml(b.headline || "") + '</div>' +
      '<div class="cw-body">' + escapeHtml(b.body || "") + '</div></div>';
  }
  function coachWindowHtml() {
    const c = App.coach;
    let out = '<div class="cw-btns">' + BRIEF_KINDS.map(([k, lbl]) =>
      '<button class="cw-btn' + (App.briefBusy[k] ? " busy" : "") + '" id="cwb-' + k +
      '" onclick="crewBrief(\'' + k + '\')">' +
      (App.briefBusy[k] ? "thinking…" : lbl + " ↻") + '</button>').join("") + '</div>';
    if (!c) {
      return out + '<div class="dc-foot">Boat Agent offline. No briefs yet.</div>';
    }
    const briefs = c.briefs || {};
    out += BRIEF_KINDS.map(([k, lbl]) => briefCardHtml(k, lbl, briefs[k])).join("");
    if (c.active && c.active.length) {
      out += '<div class="rc-title" style="margin-top:8px">Active callouts</div>' +
        c.active.slice(0, 5).map((a) => '<div class="cw-callout y-' +
          (a.urgency === "now" ? "act" : "watch") + '">' + escapeHtml(a.headline || "") +
          (a.detail ? " — " + escapeHtml(a.detail) : "") + '</div>').join("");
    }
    const hist = (c.brief_history || []).slice(0, 6);
    if (hist.length) {
      out += '<div class="rc-title" style="margin-top:8px">Recent briefs</div>' +
        hist.map((h) => '<div class="cw-hist">' + agoText(h.at) + ' · ' + esc2(BRIEF_LABEL[h.kind] || "Brief") + ' — ' +
          escapeHtml(h.headline || "") + '</div>').join("");
    }
    return out;
  }
  /* ============ INSTRUMENT HEALTH + PROVENANCE (the DATA tile's detail) ============
     Five checks, each shown with its own verdict rather than rolled into one word, because they
     fail for different reasons and the crew's response differs: a misaligned compass is a
     navigation problem, an unbindable priority matcher is a configuration problem, and AIS
     leading own-ship position is a "stop trusting this screen" problem.
     What each check means (kept here, not on the iPad):
       attitude     — a monohull cannot sit at 133° of roll; one sample is enough (the kicked
                      sensor at 22:58Z on Jul 18).
       heading      — under sail heading and GPS course agree within leeway + current; a steady
                      bias for hours means the compass is misaligned.
       policy_binds — every ranked device name in the policy must match a device on this bus; an
                      unmatched rule looks exactly like a satisfied one.
       lead_source  — channels running on a backup because the ranked sensor went quiet.
       own_ship     — the AIS transceiver publishes other vessels on the same bus; if one leads an
                      own-ship channel, the number is another boat's. */
  const HEALTH_ROWS = [
    ["attitude", "Heel and pitch possible", (h) => h.attitude],
    ["heading", "Compass vs GPS", (h) => h.heading],
    ["policy_binds", "Sensor list matches boat", (h) => (h.provenance || {}).checks?.policy_binds],
    ["lead_source", "Main sensors in use", (h) => (h.provenance || {}).checks?.lead_source],
    ["own_ship", "No other boats' data", (h) => (h.provenance || {}).checks?.own_ship],
  ];
  const HEALTH_WORD = { ok: "OK", warn: "WATCH", danger: "ACT", unknown: "—" };
  function healthPanelHtml() {
    const h = currentHealth();
    if (!h || !h.available) {
      return '<div class="dc-foot">Sensor checks offline' + (h && h.note ? " (" + esc2(h.note) + ")" : "") + '.</div>';
    }
    let out = '<div class="rc-title">Sensor checks</div>';
    for (const [, label, pick] of HEALTH_ROWS) {
      let c = null;
      try { c = pick(h); } catch (e) { c = null; }
      const s = (c && c.status) || "unknown";
      out += '<div class="hc-row st-' + s + '">' +
        '<span class="hc-word">' + (HEALTH_WORD[s] || s) + '</span>' +
        '<span class="hc-txt"><b>' + label + '</b>' +
        '<span class="hc-sub">' + esc2((c && c.reason) || "no reading") +
        ((c && c.note) ? " — " + esc2(c.note) : "") + '</span></span></div>';
    }
    return out;
  }
  /* PROVENANCE: every channel the iPad reads, and the device it came from. This is the table
     that would have answered "which wind are we looking at?" — the GND10 masthead and the Orca's
     computed apparent wind disagreed by up to 5.9 kn on Jul 18 and the dashboard showed whichever
     had written last, unlabelled. */
  /* one provenance value as the crew reads it (#95 G14, G52): rounded for its unit, kts not kn */
  const PROV_LABEL = { lat: "lat", lon: "lon" };   // the face's "position" line merges them; the table can't
  /* #583: true or magnetic on every direction in the table (TWD, COG and heading are true) */
  const DIR_REF = { twd: "T", cog: "T", heading_true: "T", heading_mag: "M" };
  /* #583: a position as a chart reads it, degrees and decimal minutes: 43° 43.380′ N */
  function fmtLatLon(k, v) {
    const hemi = k === "lat" ? (v < 0 ? "S" : "N") : (v < 0 ? "W" : "E");
    const a = Math.abs(v);
    let d = Math.floor(a), m = Math.round((a - d) * 60 * 1000) / 1000;
    if (m >= 60) { d += 1; m = 0; }
    return d + "° " + m.toFixed(3) + "′ " + hemi;
  }
  function provValue(k, v, unit) {
    if (v == null || typeof v !== "number" || !isFinite(v)) return v == null ? "—" : esc2(v);
    if (k === "lat" || k === "lon") return fmtLatLon(k, v);
    // #556: a wind angle reads as the side it is on, "36° port", never "-36°" (+ = starboard)
    if (k === "twa" || k === "awa") {
      const a = Math.round(((v % 360) + 540) % 360 - 180);
      return Math.abs(a) + "°" + (a === 0 || Math.abs(a) === 180 ? "" : a < 0 ? " port" : " stbd");
    }
    const u = unit === "kn" ? "kts" : (unit || "");
    const dp = u === "V" ? 2 : u === "°" ? 0 : 1;
    return v.toFixed(dp) + (u ? (u.charAt(0) === "°" ? "" : " ") + esc2(u) : "") + (u === "°" && DIR_REF[k] ? DIR_REF[k] : "");
  }
  /* #583: the AGE column in words: "15 s", and "15 s · 2 sensors" when more than one is sending */
  function provAge(e) {
    const a = e.age_s == null ? "—" : Math.max(0, Math.round(e.age_s)) + " s";
    return a + (e.sources > 1 ? '<span class="prov-n">' + e.sources + " sensors</span>" : "");
  }
  /* display unit per channel, for rows the health read no longer has (#247) */
  const RAW_UNIT = { tws: "kn", aws: "kn", stw: "kn", sog: "kn", twd: "°", twa: "°", awa: "°",
    cog: "°", heading_true: "°", heading_mag: "°", heel: "°", pitch: "°", rudder_angle: "°",
    rate_of_turn: "°/s", depth: "m", water_temp: "°C", bank_voltage: "V" };
  function provenanceTableHtml() {
    const p = (currentHealth() || {}).provenance || {};
    const chans = Object.assign({}, p.channels || {});
    // The health read looks back 5 min; a reading stays on screen for 30 (#247). Channels it has
    // dropped come from /conditions `raw`, with their red age, until the engine drops them too.
    const raw = (App.cond && App.cond.available && App.cond.raw) || {};
    for (const k of Object.keys(raw)) {
      if (!chans[k] && raw[k] && raw[k].value != null)
        chans[k] = { value: raw[k].value, unit: RAW_UNIT[k] || "", age_s: raw[k].age_s, device: "last reading" };
    }
    const keys = Object.keys(chans);
    if (!keys.length) return "";
    const order = ["tws", "twd", "twa", "aws", "awa", "stw", "sog", "cog", "heading_true",
                   "heading_mag", "heel", "pitch", "rate_of_turn", "lat", "lon", "depth",
                   "water_temp", "rudder_angle", "bank_voltage"];
    keys.sort((a, b) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99));
    let out = '<div class="rc-title" style="margin-top:10px">Where each number comes from</div>' +
      '<div class="t-rows prov-tab"><div class="t-row hdr"><span class="rl"></span>' +
      '<span class="rc">value</span><span class="rc">sensor</span><span class="rc">age</span></div>';
    for (const k of keys) {
      const e = chans[k];
      const marks = (e.fell_back ? " ⚑" : "") + (e.measured === false ? " ƒ" : "") +
        (e.disagreement ? " ≠" : "");
      out += '<div class="t-row' + (e.fell_back ? " emph" : "") + '">' +
        '<span class="rl">' + (PROV_LABEL[k] || CH_LABEL[k] || k) + '</span>' +
        '<span class="rc">' + provValue(k, e.value, e.unit) + '</span>' +
        // #561: the sensor name wraps rather than being cut, and its marks (⚑ backup) stay on screen
        '<span class="rc prov-sen">' + esc2(e.device || e.source || "?") +
        (e.rank ? " #" + e.rank : "") + (marks ? '<span class="prov-mk">' + marks + "</span>" : "") + '</span>' +
        '<span class="rc' + (rawDead(App.cond, [k]) != null ? " age-dead" : "") + '">' +
        provAge(e) + '</span></div>';
    }
    out += '</div><div class="dc-legend">⚑ backup sensor · ƒ worked out · ≠ sensors disagree · ' +
      '#1 main, #2 backup · T true, M magnetic</div>';
    return out;
  }
  /* the BANK detail: the number, the trend, and the projection, plus the unconfirmed-threshold
     warning — the absolute levels are 12 V lead-acid guesses until somebody checks the bank */
  function bankPanelHtml() {
    const b = currentPower();
    if (!b || b.available === false) {
      return '<div class="dc-foot">No battery voltage' + (b && b.note ? " (" + esc2(b.note) + ")" : "") +
        '. Check the battery monitor (Orca Core) is sending.</div>';
    }
    const st = b.stale ? "na" : b.status === "danger" ? "act" : b.status === "warn" ? "watch" : "ok";
    const rows = [
      b.stale ? ["last reading", (b.volts_last != null ? Number(b.volts_last).toFixed(2) + " V " : "— ") + deadAge(b.age_s || 0), "no fresh reading"]
        : ["now", b.volts != null ? b.volts.toFixed(2) + " V" : "—", "5-min smoothed"],
      ["status uses", b.volts_decided != null ? b.volts_decided.toFixed(2) + " V" : "—",
       r0(b.sustain_min) + "-min smoothed"],
      ["last sample", b.volts_last != null ? b.volts_last + " V" : "—", "raw"],
      ["lowest", b.volts_min != null ? b.volts_min + " V" : "—",
       "in the last " + r0(b.window_min) + " min"],
      ["trend", b.trend_v_per_h == null ? "—"
        : (b.trend_v_per_h >= 0 ? "+" : "") + b.trend_v_per_h.toFixed(2) + " V/h",
       b.charging ? "charging" : "over " + r0(b.window_min) + " min"],
      ["to " + r1(b.thresholds.floor_v) + " V", b.hours_to_floor == null ? "—"
        : "~" + r1(b.hours_to_floor) + " h",
       b.dark_at_epoch ? "about " + fmtHM(b.dark_at_epoch) : "at the current rate"],
    ];
    let out = '<div class="rc-title">Battery</div>' +
      '<div class="en-row"><span class="en-score" style="color:var(--' + st + ')">' +
      (b.volts != null ? b.volts.toFixed(2) : "—") + '</span><span class="en-side">V · ' +
      esc2(b.status) + '</span></div><div class="t-rows">';
    for (const [l, v, note] of rows) {
      out += '<div class="t-row"><span class="rl">' + l + '</span><span class="rc">' + v +
        '</span><span class="rc">' + esc2(note) + '</span></div>';
    }
    // the absolute levels are 12 V lead-acid defaults; nothing records this bank's chemistry
    // or capacity — someone at the boat needs to check it and set POWER_*
    out += '</div><div class="dc-foot">Low ' + r1(b.thresholds.warn_v) +
      ' V · Very low ' + r1(b.thresholds.danger_v) + ' V · Dead ' + r1(b.thresholds.floor_v) + ' V</div>' +
      '<div class="dc-foot" style="color:var(--watch)">⚠ Generic 12 V limits, not checked on this boat. ' +
      'Trust the trend.</div>';
    return out;
  }

  /* ============ RACE CHECKLIST — the SI/NOR requirement reminders ============
     The engine /checklist evaluates the homework's `deliver_to_ipad` items against the live
     picture (sunset window, mark proximity, finish approach). ACTIVE items ride the bar under
     the sails bar until acked; the tap-detail lists the whole race checklist. Live source only
     (the bar is an action surface, not a demo prop). */
  async function fetchChecklist() {
    if (App.src !== "live") return;
    const r = await fetchJSON("/checklist", 6000);
    if (r) { App.checklist = r; renderChkBar(); }
  }
  window.chkAck = async function (id, undo) {
    try {
      const resp = await fetch(API + "/checklist/ack", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(undo ? { id: id, undo: true } : { id: id }) });
      if (resp.ok) { App.checklist = await resp.json(); renderChkBar(); }
    } catch (e) { /* re-sync on the next poll */ }
    if (App.openTile === "checklist") populateDetail("checklist", false);
  };
  window.openChecklist = function () { openDetail("checklist"); };   // inline-onclick hook (IIFE scope)
  const chkShort = (t) => { t = t || ""; const cut = t.indexOf(". "); if (cut > 10 && cut < 70) return t.slice(0, cut); return t.length > 70 ? t.slice(0, 67) + "…" : t; };
  function renderChkBar() {
    const bar = document.getElementById("chkBar"), c = App.checklist;
    const act = (c && App.src === "live" && c.active) || [];
    bar.hidden = !act.length;
    if (!act.length) return;
    document.getElementById("chkItems").innerHTML = act.map((it) =>
      '<span class="chk-item' + (it.critical ? " crit" : "") + '" onclick="openChecklist()">' +
      escapeHtml(chkShort(it.text)) +
      (it.measure ? ' <span class="chk-meas">' + escapeHtml(it.measure) + '</span>' : "") +
      '<button class="chk-ack" title="Mark done (logged)" onclick="event.stopPropagation();chkAck(\'' + it.id + '\')">✓ DONE</button></span>').join("");
  }
  function checklistHtml() {
    const c = App.checklist;
    if (!c || !c.plan_set) {
      return '<div class="dc-foot">No race checklist. Load it from the Lab.</div>';
    }
    const order = { active: 0, pending: 1, manual: 2, done: 3 };
    const items = (c.items || []).slice().sort((a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9));
    const word = { active: "DUE NOW", pending: "later", manual: "manual", done: "done ✓" };
    return items.map((it) =>
      '<div class="chk-row st-' + it.status + '"><span class="chk-txt">' + escapeHtml(it.text) +
      '<span class="chk-sub">' + [word[it.status] || it.status, it.measure, it.source]
        .filter(Boolean).map(escapeHtml).join(" · ") + '</span></span>' +
      (it.status === "done"
        ? '<button class="wq-btn" onclick="chkAck(\'' + it.id + '\', true)">undo</button>'
        : '<button class="chk-ack" onclick="chkAck(\'' + it.id + '\')">✓ DONE</button>') +
      '</div>').join("");
  }
  function populateDetail(key, stream) {
    // a re-render while the crew has the mark picker open would close it under their finger
    const ae = document.activeElement;
    if (key === "eta" && !stream && ae && ae.classList && ae.classList.contains("nav-pick")) return;
    // the checklist and coach windows ARE their list — it leads; every tile leads with the text
    document.getElementById("detail").classList.toggle("gauge-first", key === "checklist" || key === "coach" || key === "route");
    if (key === "checklist") {
      document.getElementById("detName").textContent = NAME.checklist;
      const c = App.checklist || {};
      const n = (c.counts && c.counts.active) || 0;
      const ds = document.getElementById("detStatus");
      ds.innerHTML = c.plan_set ? (n ? n + " due now" : "nothing due") : "not loaded";
      ds.style.color = n ? "var(--act)" : "var(--na)";
      document.getElementById("detGauge").innerHTML = checklistHtml();
      // items arm at their trigger (sunset, mark approach, finish approach) and stay until
      // acked; acks are logged onboard and a sunset item re-arms the next evening
      document.getElementById("detWhy").textContent = "Reminders from the race rules (SIs/NOR).";
      document.getElementById("detConsider").textContent = "Tap ✓ DONE when it's done.";
      document.getElementById("detClears").textContent = "—";
      document.getElementById("detBased").textContent = "race rules (SIs/NOR)";
      return;
    }
    if (key === "route") {
      const v = rerouteView();
      document.getElementById("detName").textContent = NAME.route;
      const ds = document.getElementById("detStatus");
      ds.textContent = v.chip.toLowerCase();
      ds.style.color = "var(--na)";
      document.getElementById("detGauge").innerHTML = routeDetailHtml();
      document.getElementById("detWhy").textContent = v.suggest || "No re-route suggested now.";
      document.getElementById("detConsider").textContent =
        "Re-route now runs once. About a minute. Nothing runs by itself.";
      document.getElementById("detClears").textContent = "—";
      document.getElementById("detBased").textContent = v.last && v.last.source === "pi"
        ? "Simple route: our speeds, one web forecast"
        : "Full route: our speeds, all forecasts";
      return;
    }
    if (key === "coach") {
      document.getElementById("detName").textContent = NAME.coach;
      const c = App.coach || {};
      const ds = document.getElementById("detStatus");
      ds.innerHTML = c.running ? "auto · every " + Math.round(c.interval_s || 30) + " s"
                               : "auto off";
      ds.style.color = "var(--na)";
      document.getElementById("detGauge").innerHTML = coachWindowHtml();
      // scheduled briefs: watch handover at T-15, hourly recap while racing, mark pre-brief
      // at ~T-20, plus the live callouts; engine numbers first, LLM phrasing when the Orin is up
      document.getElementById("detWhy").textContent = "Briefs and callouts from the Boat Agent.";
      document.getElementById("detConsider").textContent = "Tap a button for a fresh brief.";
      document.getElementById("detClears").textContent = "—";
      document.getElementById("detBased").textContent = "Boat Agent";
      return;
    }
    const t = currentData().tiles[key] || STATUS_PLACEHOLDER();
    const st = STATUS[t.status] || STATUS.na;
    document.getElementById("detName").textContent = NAME[key];
    const ds = document.getElementById("detStatus");
    ds.innerHTML = '<span class="t-icon">' + st.icon + '</span> ' + st.word + (confWord(t.conf) ? " · " + confWord(t.conf) : "");
    ds.style.color = "var(--" + (t.status === "na" ? "na" : t.status) + ")";
    const g = document.getElementById("detGauge");
    const stColor = "var(--" + (t.status === "na" ? "na" : t.status) + ")";
    if (key === "wind" && t.status !== "na") {
      const hist = dsample(App.src === "live" ? raceData() : genDemoRace(App.demoScn === "escalated"), 600);
      const tws = hist.map((p) => p.tws);
      const dur = hist.length ? hist[hist.length - 1].t - hist[0].t : 0;
      const stats = tws.length
        ? '<div class="rc-stats">now <b>' + r0(tws[tws.length - 1]) + ' kts</b> · min <b>' + r0(Math.min.apply(null, tws)) + '</b> · max <b>' + r0(Math.max.apply(null, tws)) + '</b> · avg <b>' + r0(tws.reduce((a, b) => a + b, 0) / tws.length) + '</b></div>'
        : "";
      g.innerHTML =
        '<div class="rc-title">Wind speed over the race · ' + fmtDur(dur) + '</div>' + stats +
        '<div style="--c:' + stColor + '">' + raceChart(hist, 512, 150) + '</div>' +
        '<div class="rc-title" style="margin-top:8px">Direction change over the race</div>' +
        '<div class="detchart" style="--c:' + stColor + '"><div class="dc-lab dc-top">↑ shifted right</div>' +
        (makeTwdSpark(hist, 512, 60) || '<span class="dc-empty">…</span>') +
        '<div class="dc-lab dc-bot">↓ shifted left</div></div>' +
        (App.src === "live" ? buoysLadderHtml() : "") + rowsHtml(t.rows);
    } else if (key === "forecast" && plumeNow()) {
      // the full plume (every model, older runs fading, picker + speed/direction toggle), then
      // the Open-Meteo rows (+60/+120, forecast vs actual) underneath
      g.innerHTML = plumeDetailHtml(App.fcObs) + rowsHtml(t.rows);
    } else if (key === "playbook") {
      // the full strategy stack lives here now (synthesis → selector → track → drift → plays →
      // re-route), followed by the variant-agreement rows
      g.innerHTML = strategyStackHtml() + (t.rows ? rowsHtml(t.rows, t.rowsWrap) : "");
    } else if (key === "charge") {
      // CREW: the ENERGY section (score + level + gauge, always shown), then the watch panel
      // (schedule + live quick edits), then the fatigue component bars
      let energy = '<div class="rc-title">Crew energy</div>';
      if (t.energy != null) {
        const eLvl = t.level || "";
        const eSt = /rotate/.test(eLvl) ? "act" : eLvl === "watch" ? "watch" : "ok";
        energy += '<div class="en-row"><span class="en-score" style="color:var(--' + eSt + ')">' + t.energy + '</span>' +
          '<span class="en-side">/ 100 · ' + eLvl +
          '<span class="bartrk en-trk"><span class="barfil" style="width:' + Math.max(0, Math.min(100, t.energy)) + '%;background:var(--' + eSt + ')"></span></span></span></div>' +
          '<div class="dc-foot">Lower = more tired. ' +
          (eSt === "ok" ? "Driver fresh." : eSt === "watch" ? "Keep an eye on it." : "Rotate the helm.") + '</div>';
      } else {
        energy += '<div class="dc-foot">No helm data yet.</div>';
      }
      let bars = "";
      if (t.components) {
        bars = '<div class="rc-title" style="margin-top:10px">What is tiring the helm</div><div class="bars">';
        for (const lbl of Object.keys(t.components)) {
          bars += '<div class="bar"><span class="barlbl">' + lbl + '</span><span class="bartrk"><span class="barfil" style="width:' + Math.round(t.components[lbl] * 100) + '%"></span></span></div>';
        }
        bars += "</div>";
      }
      // the handover brief on demand — the watch-change synthesis lives in the coach window
      const hbtn = '<button class="cw-btn cw-inline" onclick="openCoachBrief(\'handover\')">' +
        'Watch handover brief ↻</button>';
      g.innerHTML = energy + hbtn + watchPanelHtml() + bars;
    } else if (key === "data") {
      // the instrument-health detail: the five cross-checks, then the full provenance table
      g.innerHTML = healthPanelHtml() + provenanceTableHtml();
    } else if (key === "bank") {
      g.innerHTML = bankPanelHtml();
    } else if (key === "eta" && App.src === "live" && courseMapHtml()) {
      g.innerHTML = '<div class="dc-foot">' + stripTags(t.value || "—") +
        (t.sub ? " · " + t.sub : "") + '</div>' + courseMapHtml();
    } else if (t.rows) {
      g.innerHTML = (t.value ? '<div class="dc-foot">' + t.value + (t.sub ? " · " + t.sub : "") + '</div>' : "") + rowsHtml(t.rows, t.rowsWrap);   // long names wrap here too (#559)
    } else if (t.components) {
      let bars = '<div class="bars">';
      for (const lbl of Object.keys(t.components)) {
        bars += '<div class="bar"><span class="barlbl">' + lbl + '</span><span class="bartrk"><span class="barfil" style="width:' + Math.round(t.components[lbl] * 100) + '%"></span></span></div>';
      }
      g.innerHTML = (t.value || "—") + " · " + (t.sub || "") + bars + "</div>";
    } else {
      g.textContent = stripTags(t.value || "—") + "  ·  " + (t.sub || "");
    }
    // per-tile coach hooks — appended whatever branch built the gauge above
    if (key === "sail" && App.trend && App.trend.available && App.trend.read) {
      // the observed wind trend (the full threshold clock lives in the handover brief)
      g.insertAdjacentHTML("beforeend", '<div class="dc-foot">Trend: ' +
        escapeHtml(App.trend.read) + oldTag("trend") + '</div>');
    }
    if (key === "forecast") {
      const pg = currentPlangap();
      if (pg && pg.available) {   // did the promised breeze show up on deck?
        g.insertAdjacentHTML("beforeend", '<div class="dc-foot" title="Our wind vs the plan forecast here">' + escapeHtml(pg.value || "") +
          (pg.sub ? " · " + escapeHtml(pg.sub) : "") + oldTag("plangap") + '</div>');
      }
    }
    if (key === "eta") {
      g.insertAdjacentHTML("beforeend", navControlsHtml());
      if (CE && App.src === "live") g.insertAdjacentHTML("beforeend", CE.html(Date.now()));   // #406
      g.insertAdjacentHTML("beforeend", '<button class="cw-btn cw-inline" ' +
        'onclick="openCoachBrief(\'mark\')">Mark pre-brief ↻</button>');
    }
    document.getElementById("detConsider").textContent = (t.llmNote ? "Boat Agent: " + t.llmNote + "  ·  " : "") + (t.consider || "—");
    document.getElementById("detClears").textContent = t.clears || "—";
    document.getElementById("detBased").textContent = (t.based || []).map(basedTxt).join("   ·   ") || "—";
    const why = t.why || "—";
    const whyEl = document.getElementById("detWhy");
    if (App.src === "demo") {
      if (stream) streamWhy(why); else { stopStream(); whyEl.textContent = why; }
    } else if (stream) {
      // tile just opened: show the deterministic read instantly, then let the LLM stream over it
      stopStream(); whyEl.textContent = why;
      if (t.status !== "na") streamDetail(key, "");
    } else if (App.detailStreamKey !== key) {
      // periodic re-render of a tile the LLM isn't streaming → keep the deterministic read fresh
      whyEl.textContent = why;
    }
    // else: re-render while the LLM stream owns this tile → leave WHY as-is
  }
  function closeDetail() {
    stopStream();
    App.detailStreamKey = null;
    document.getElementById("detail").hidden = true;
    document.getElementById("overlay").hidden = true;
    App.openTile = null;
  }
  function streamWhy(text) {
    const el = document.getElementById("detWhy");
    if (App.streamTimer) clearInterval(App.streamTimer);
    const words = text.split(" "); let i = 0;
    el.innerHTML = '<span class="caret"></span>';
    App.streamTimer = setInterval(() => {
      i++;
      el.innerHTML = words.slice(0, i).join(" ") + (i < words.length ? ' <span class="caret"></span>' : "");
      if (i >= words.length) { clearInterval(App.streamTimer); App.streamTimer = null; }
    }, 45);
  }
  const escapeHtml = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  function stopStream() {
    if (App.streamTimer) { clearInterval(App.streamTimer); App.streamTimer = null; }
    if (App.detailAbort) { try { App.detailAbort.abort(); } catch (e) {} App.detailAbort = null; }
  }
  /* stream the copilot's scoped deep-dive for one tile into the WHY slot, token-by-token. The
     deterministic WHY shows first and is only replaced once real tokens arrive (so a slow/absent
     LLM leaves the engine read in place). */
  function streamDetail(key, question) {
    App.detailStreamKey = key;
    if (App.detailAbort) { try { App.detailAbort.abort(); } catch (e) {} }
    const ctl = new AbortController(); App.detailAbort = ctl;
    const el = document.getElementById("detWhy");
    const snap = TILES.map((k) => { const t = (App.data && App.data.tiles[k]) || {}; return { key: k, name: NAME[k], value: tileText(t), sub: t.sub || "", status: t.status || "na" }; });
    fetch(COPILOT + "/detail", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ domain: key, question: question || "", tiles: snap }), signal: ctl.signal })
      .then((resp) => {
        if (!resp.ok || !resp.body) return;
        const reader = resp.body.getReader(), dec = new TextDecoder();
        let acc = "", started = false;
        const pump = () => reader.read().then(({ done, value }) => {
          if (App.openTile !== key) { try { reader.cancel(); } catch (e) {} return; }
          if (done) { if (started) el.textContent = acc.trim(); return; }
          acc += dec.decode(value, { stream: true });
          if (acc.trim()) { started = true; el.innerHTML = escapeHtml(acc.trim()) + ' <span class="caret"></span>'; }
          return pump();
        });
        return pump();
      })
      .catch(() => { /* keep the deterministic WHY already shown */ });
  }

  /* ============================ live polling ============================ */
  async function poll() {
    if (App.polling) return;
    App.polling = true;
    // A wake (onWake) starts a new generation: a poll still awaiting from before the sleep can
    // no longer block the wake poll, and its answers are dropped when they land (#184-4).
    const gen = ++App.pollGen;
    const askedAt = Date.now();
    try {
      const eps = ["/conditions", "/sail", "/navigator", "/tactics", "/fatigue", "/forecast?hours=6", "/sources", "/fleet", "/watch"];
      const keys = ["conditions", "sail", "navigator", "tactics", "fatigue", "forecast", "sources", "fleet", "watch"];
      const ms   = [5000, 5000, 5000, 5000, 5000, 9000, 5000, 6000, 5000];
      // Each answer is judged as it lands, so one slow endpoint can't make the others look old.
      // Normally waiting for the slowest is bounded by its timeout, and the batch counts as current
      // when it completes, as it always has. Past that bound the page froze, either with the
      // request in flight (dated to when it was asked) or after the answer landed (dated to then).
      const landed = [], frozenIn = [];
      const res = await Promise.all(eps.map((e, i) => fetchJSON(e, ms[i]).then((r) => {
        landed[i] = Date.now(); frozenIn[i] = frozenSince(askedAt, ms[i]); return r; })));
      if (gen !== App.pollGen) return;   // superseded by a wake poll
      const now = Date.now();
      const waitMax = Math.max.apply(null, ms) + 1000;
      const at = keys.map((k, i) => (frozenIn[i] ? askedAt : now - landed[i] > waitMax ? landed[i] : now));
      App.lastPollOk = res.some((r) => r != null);
      if (App.lastPollOk) App.lastOkAt = Math.max.apply(null, at.filter((t, i) => res[i] != null));
      const p = {}; keys.forEach((k, i) => (p[k] = hold(k, res[i], now, at[i])));
      App.watch = p.watch;               // the CREW detail panel + quick actions read it
      App.cond = p.conditions;           // the provenance table colours dead ages from it (#247)
      App.nav = p.navigator;             // the eta-detail course map reads position live
      if (res[keys.indexOf("navigator")] != null && p.navigator) pushWake(p.navigator.position, at[keys.indexOf("navigator")]);
      checkCourse();                     // a course switch: read /course now, not in up to 30 s
      // the wind history takes only a reading THIS poll got, at the time it is from: a held value
      // is the old reading again, not a new one (#184-4)
      if (res[0] != null) pushWind(res[0], at[0] / 1000);
      pushForecast(p.forecast);
      // the boat's sails: an explicit [] means this boat lists none (clear the chips, never keep
      // another boat's); a missing field (an older engine, a gated answer) keeps what we have
      const sl = res[keys.indexOf("sail")];
      if (sl && Array.isArray(sl.sails)) {
        const names = sl.sails.map((x) => x && x.name).filter(Boolean);
        if (names.join() !== (App.sailList || []).join()) { App.sailList = names; renderSailsBar(); }
      }
      App.data = buildLive(p);
      if (App.src === "live") { render(); drawChart(); }
    } finally { if (gen === App.pollGen) App.polling = false; }
  }
  function startPolling() { poll(); if (!App.pollTimer) App.pollTimer = setInterval(poll, 3000); }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) onWake(); });
  window.addEventListener("pageshow", (e) => { if (e.persisted) onWake(); });
  window.addEventListener("online", onWake);

  /* ============================ audio ALERT signal ============================
     Narration is VISUAL — but a screen can't grab the eye when the crew is looking at the water. So a
     new SAFETY/urgent callout also fires a short synthesized attention TONE (no speech — a signal that
     says "look at the screen", which cuts through wind noise better than words). Client-only; it hooks
     the /coach `new` stream (already deduped + priority-sorted on the Orin) and de-dups by callout id
     (status is baked into the id, so a watch→act escalation re-alerts). iOS Safari blocks audio until a
     user gesture, so it's armed by the 🔔 toggle (which also plays a test chime). Live source only. */
  const Sound = { on: store.get("sound") === "on", ctx: null, alerted: new Set() };
  function audioCtx() {
    if (!Sound.ctx) { const AC = window.AudioContext || window.webkitAudioContext; if (AC) Sound.ctx = new AC(); }
    if (Sound.ctx && Sound.ctx.state === "suspended") Sound.ctx.resume();
    return Sound.ctx;
  }
  function tone(freq, startMs, durMs, peak) {
    const ctx = Sound.ctx; if (!ctx) return;
    const t0 = ctx.currentTime + startMs / 1000, t1 = t0 + durMs / 1000;
    const osc = ctx.createOscillator(), g = ctx.createGain();
    osc.type = "sine"; osc.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(peak, t0 + 0.012);   // fast attack
    g.gain.exponentialRampToValueAtTime(0.0001, t1);         // decay to silence
    osc.connect(g).connect(ctx.destination);
    osc.start(t0); osc.stop(t1 + 0.02);
  }
  function playAlert(level) {
    if (!audioCtx()) return;
    if (level === "act") { tone(784, 0, 110, 0.5); tone(988, 150, 110, 0.5); tone(1319, 300, 150, 0.55); }  // 3 rising beeps
    else { tone(659, 0, 120, 0.32); tone(880, 140, 160, 0.32); }                                            // soft two-note chime
  }
  function alertLevel(c) {   // which callouts are worth a sound (avoid alert fatigue: only the top tiers)
    if (!c) return null;
    if (c.urgency === "now") return "act";       // act-level: collision/rounding/branch firing NOW
    if (c.category === "safety") return "watch"; // a closing contact not yet in the guard
    if (c.category === "watch") return "watch";  // T-15 watch change — the wake-the-next-team tone
    if (c.category === "checklist") return "watch"; // a race requirement came due (DSQ-risk action item)
    return null;                                 // routine coaching stays silent (visual only)
  }
  function maybeAlert(coach, off) {
    if (!Sound.on || App.src !== "live") return;
    // ids that left `active` are forgotten, so a contact that clears and comes back sounds again;
    // a worse level is a new id; the watch going OFF sounds once per episode
    const level = COL.safeAlerts(coach, off, Sound.alerted, alertLevel);
    if (level) playAlert(level);
  }
  function toggleSound() {
    Sound.on = !Sound.on;
    store.set("sound", Sound.on ? "on" : "off");
    document.getElementById("alertLbl").textContent = Sound.on ? "ON" : "OFF";
    document.getElementById("alertBtn").classList.toggle("armed", Sound.on);
    if (Sound.on) { audioCtx(); playAlert("watch"); }   // the tap unlocks iOS audio + confirms it works
  }

  /* ============================ controls ============================ */
  function cycleSource() {
    if (App.src === "live") { App.src = "demo"; App.demoScn = "calm"; }
    else if (App.demoScn === "calm") { App.demoScn = "escalated"; }
    else { App.src = "live"; }
    document.getElementById("srcLbl").textContent = App.src === "live" ? "Live" : "Demo · " + App.demoScn;
    renderSailsBar();
    renderShed();
    raceOverUntil = 0;
    renderRaceOver();
    if (App.src === "live") fetchSession();
    if (!document.getElementById("detail").hidden) closeDetail();
    render();
    drawChart(true);
  }
  function briefMe() {
    const b = document.getElementById("briefBtn");
    b.classList.add("busy"); b.textContent = "thinking…";
    if (App.src === "live") { poll(); fetchBrief(); fetchCoach(); fetchDeviation(); fetchDrift(); fetchSelector(); fetchSynthesis(); fetchPlays(); fetchSailState(); }
    // the LLM is slow (~45 s warm); clear the busy state on a timer — render() updates when it lands
    setTimeout(() => { b.classList.remove("busy"); b.textContent = "Brief me ↻"; if (App.src !== "live") render(); }, 1500);
  }

  /* ============================ boot ============================ */
  function init() {
    applyTheme();
    loadRace();        // restore the race wind history across a reload
    document.getElementById("srcLbl").textContent = "Live";
    render();
    startPolling();
    fetchSeries();     // pull the archived race series from the engine, then refresh periodically
    App.seriesTimer = setInterval(fetchSeries, 30000);
    setTimeout(fetchBrief, 4000);   // first LLM commentary once tiles exist, then on a cadence
    App.briefTimer = setInterval(fetchBrief, BRIEF_EVERY);
    fetchCoach();                   // proactive auto-coach held state (no recompute), then on its own cadence
    App.coachTimer = setInterval(fetchCoach, COACH_EVERY);
    App.coachWatchTimer = setInterval(coachWatchdog, 5000);   // judges OFF even if no poll ever finishes
    fetchDeviation();               // route-deviation (engine, deterministic), then on its own cadence
    App.devTimer = setInterval(fetchDeviation, DEV_EVERY);
    fetchPlume();                   // the Lab's forecast plume, cached on the Pi — slow-moving
    App.plumeTimer = setInterval(fetchPlume, PLUME_EVERY);
    fetchDrift();                   // forecast-drift (engine, common-data), then on its own cadence
    App.driftTimer = setInterval(fetchDrift, DRIFT_EVERY);
    fetchPlangap();                 // plan-gap (own wind vs the frozen promise), drift's cadence
    App.plangapTimer = setInterval(fetchPlangap, DRIFT_EVERY);
    fetchTrend();                   // wind trend (sail-detail read), slow-moving
    App.trendTimer = setInterval(fetchTrend, 60000);
    fetchReroute();                 // the ROUTE tile: re-route status + last route; faster while one runs
    fetchSelector();                // branch selector (engine, unified recommendation), own cadence
    App.selTimer = setInterval(fetchSelector, DEV_EVERY);
    fetchSynthesis();               // in-race strategy synthesis (copilot LLM → engine fallback), own cadence
    App.synTimer = setInterval(fetchSynthesis, SYN_EVERY);
    fetchCopilotHealth();           // the Orin's load shed (copilot /health), the synthesis's cadence
    App.cpHealthTimer = setInterval(fetchCopilotHealth, SYN_EVERY);
    fetchPlays();                   // Phase-D play matcher (engine, deterministic), own cadence
    fetchSailState();               // the SAILS bar (crew sail configuration), own cadence
    App.sailTimer = setInterval(fetchSailState, 12000);
    fetchSailChart();               // the locked sail chart + its advice (#501), own cadence
    App.scTimer = setInterval(fetchSailChart, SC_EVERY);
    fetchSession();                 // the RACE LOG control, own cadence
    App.sessionTimer = setInterval(fetchSession, 15000);
    fetchChecklist();               // race-checklist reminders (engine triggers), own cadence
    App.chkTimer = setInterval(fetchChecklist, CHK_EVERY);
    fetchPower();                   // house bank (engine /power), slow-moving — see POWER_EVERY
    App.powerTimer = setInterval(fetchPower, POWER_EVERY);
    fetchHealth();                  // instrument cross-checks + provenance (engine /health/sensors)
    App.healthTimer = setInterval(fetchHealth, HEALTH_EVERY);
    document.getElementById("chkTag").addEventListener("click", () => openDetail("checklist"));
    App.playsTimer = setInterval(fetchPlays, SYN_EVERY);
    document.getElementById("themeBtn").addEventListener("click", cycleTheme);
    fetchCourse().then(() => { if (App.theme === "auto") applyTheme(); drawChart(true); });   // day/night fallback
    // the race chart beside the tiles (#391): its own slow reads, its view buttons, a tap opens
    // the Time to Mark detail, and a redraw when its panel changes size (rotation)
    fetchTrack().then(() => drawChart(true));
    App.courseTimer = setInterval(() => fetchChartData(false), COURSE_EVERY);
    App.trackTimer = setInterval(() => fetchChartData(true), TRACK_EVERY);
    document.querySelectorAll(".rch-view").forEach((b) => b.addEventListener("click", (e) => {
      e.stopPropagation(); setChartView(b.dataset.view);
    }));
    setChartView(App.chartView);
    const rchMap = document.getElementById("rchMap");
    rchMap.addEventListener("click", () => openDetail("eta"));
    rchMap.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDetail("eta"); } });
    if (typeof ResizeObserver === "function") new ResizeObserver(() => drawChart(true)).observe(rchMap);
    else window.addEventListener("resize", () => drawChart(true));
    // Demo scenarios are a bench/dev surface — on the boat the crew wants LIVE only (user call,
    // 2026-07-15). Opt back in with ?demo in the URL (the Playwright harness + bench walkthroughs).
    if (new URLSearchParams(location.search).has("demo")) {
      document.getElementById("srcBtn").addEventListener("click", cycleSource);
    } else {
      document.getElementById("srcBtn").hidden = true;
    }
    document.getElementById("recBtn").addEventListener("click", toggleRec);
    document.getElementById("recRace").addEventListener("click", () => startRec("race"));
    document.getElementById("recPractice").addEventListener("click", () => startRec("practice"));
    document.getElementById("recBoatBtn").addEventListener("click", toggleBoats);
    document.getElementById("raceOverBtn").addEventListener("click", tapRaceOver);
    document.getElementById("alertBtn").addEventListener("click", toggleSound);
    // reflect a persisted armed state, and re-unlock iOS audio on the first interaction after a reload
    document.getElementById("alertLbl").textContent = Sound.on ? "ON" : "OFF";
    document.getElementById("alertBtn").classList.toggle("armed", Sound.on);
    ["click", "touchend"].forEach((ev) =>
      document.addEventListener(ev, () => { if (Sound.on) audioCtx(); }, { once: true, passive: true }));
    document.getElementById("briefBtn").addEventListener("click", briefMe);
    // the commentary panel IS the coach window's face — tap anywhere on it (except the
    // Brief-me button) to open the full coach window
    document.getElementById("commentary").addEventListener("click", (e) => {
      if (e.target.closest("#briefBtn")) return;
      openDetail("coach");
    });
    document.getElementById("detBack").addEventListener("click", closeDetail);
    document.getElementById("overlay").addEventListener("click", () => { closeDetail(); closeSailChart(); });
    document.getElementById("sbChart").addEventListener("click", openSailChart);
    document.getElementById("scBack").addEventListener("click", closeSailChart);
    const ask = () => {
      const inp = document.getElementById("detAsk");
      const q = inp.value.trim();
      if (!q || !App.openTile) return;
      inp.value = "";
      if (App.src === "live") streamDetail(App.openTile, q);   // scoped, grounded, streamed answer
      else document.getElementById("detWhy").textContent = "Questions work in live mode only. You asked: " + q;
    };
    document.getElementById("detSend").addEventListener("click", ask);
    document.getElementById("detAsk").addEventListener("keydown", (e) => { if (e.key === "Enter") ask(); });
    setInterval(() => { if (App.theme === "auto") applyTheme(); }, 25000);
  }
  // Test seam: pi/console/test_dashboard.js defines this hook before loading the file, to reach
  // the parts it pins. Nothing on the iPad defines it.
  if (typeof window.__C4DashTest === "function")
    window.__C4DashTest({ App: App, store: store, BUILD: BUILD, observedAt: observedAt, hold: hold, tileAge: tileAge,
      oldTag: oldTag, poll: poll, onWake: onWake, courseMapHtml: courseMapHtml, selectorHtml: selectorHtml,
      drawChart: drawChart, syncRouteLine: syncRouteLine, chartInputs: chartInputs, tileDataAge: tileDataAge,
      tileEl: tileEl, routeTileEl: routeTileEl, chartHeading: chartHeading, courseMatches: courseMatches,
      checkCourse: checkCourse, fetchTrack: fetchTrack, planOnCourse: planOnCourse, fetchChartData: fetchChartData, courseSig: courseSig, setChartView: setChartView, fetchReroute: fetchReroute,
      provenanceTableHtml: provenanceTableHtml, populateDetail: populateDetail, SCENARIOS: SCENARIOS, provValue: provValue, twsTrendTile: twsTrendTile, fetchSailState: fetchSailState,
      fetchCourse: fetchCourse, fetchSelector: fetchSelector, fetchPower: fetchPower, navControlsHtml: navControlsHtml,
      navAction: navAction, fetchDeviation: fetchDeviation, fetchCopilotHealth: fetchCopilotHealth,
      rerouteView: rerouteView, resolveTheme: resolveTheme, sunElevation: sunElevation,
      deviationHtml: deviationHtml, currentData: currentData, rawDead: rawDead, sailsInv: sailsInv,
      sailButton: sailButton, gearTap: gearTap, playsHtml: playsHtml, fetchSailChart: fetchSailChart,
      renderSailsBar: renderSailsBar, sailChartView: sailChartView, openSailChart: openSailChart });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();

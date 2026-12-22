/* Data age on every tile (#391, UX U4). Each tile says how old its numbers are: a quiet "3 s"
   while they are current, and greyed with "40 s old" once they are not. Two clocks, both ones the
   console already has; nothing here invents a timestamp:
     - the POLL age: how long since the engine answered the endpoints the tile is built from
       (dashboard.js: hold() / srcAge(), each counted from when the answer landed or was asked for)
     - the SENSOR age: for the tiles built on instrument channels, the engine's own age of each
       channel's reading when it answered (/conditions `raw[ch].age_s` and `raw[ch].state`, #247),
       plus the time since that answer.
   States: "ok" (current), "old" (the link held the value past its bar, or the engine calls a
   channel late), "dead" (the engine calls a channel dead: don't trust it), "none" (nothing yet).
   `why` says which clock made it old: "link" or "sensor".
   Loaded by index.html ahead of dashboard.js (window.C4DataAge) and required by
   pi/console/test_dataage.js under node. Pure: no DOM, no fetch. */
(function (root) {
  "use strict";

  /* the instrument channels behind each tile (only these tiles carry a sensor clock). Every one
     listed is REQUIRED: the tile's number is built on all of them (wind: speed and direction;
     sail: wind speed and angle; Time to Mark and the chart's position: the GPS fix, lat and lon). */
  const TILE_CHANNELS = { wind: ["tws", "twd"], sail: ["tws", "twa"], eta: ["lat", "lon"] };

  function num(v) { return typeof v === "number" && isFinite(v); }

  /* "3 s", "40 s", "5 min", "2 h" */
  function short(ms) {
    const s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return s + " s";
    const m = Math.round(s / 60);
    if (m < 90) return m + " min";
    return Math.round(m / 60) + " h";
  }

  /* Time to Mark's ETA stands on more than the GPS fix, per the basis the navigator reports
     (Codex round 7): "made-good" = SOG and COG along the bearing; "polar" = the boat's polars at
     the smoothed true wind, TWS and TWD (navigator._smoothed_wind; the angle comes from the
     bearing and TWD, not TWA). Those channels are then required too. */
  function etaExtra(nav) {
    const b = nav && nav.next_mark && nav.next_mark.eta_basis;
    return b === "made-good" ? ["sog", "cog"] : b === "polar" ? ["tws", "twd"] : [];
  }

  /* The channels' ages NOW for `key` (plus `extra` channels), from a /conditions answer that is `condMs` old:
     [{ch, ms, state}]. The engine's age is from when it answered; the reading has aged by condMs
     since. A negative age (the Pi's clock a little ahead of the sensor's stamp) counts as 0.
     A required channel the answer leaves out is {ch, missing: true} (Codex round 5): the engine
     drops a channel from `raw` once it is over 30 min old (onboard_conditions RAW_CAP_S), and an
     answer with `available: false` has no channels at all. An answer with no `raw` at all (an
     engine from before #247) is not judged per channel. */
  function sensorsFor(key, cond, condMs, extra) {
    const chans = (TILE_CHANNELS[key] || []).concat(extra || []);
    if (!cond) return [];
    if (cond.available === false) return chans.map((ch) => ({ ch: ch, missing: true }));
    const raw = cond.raw;
    if (!raw || typeof raw !== "object") return [];
    const since = num(condMs) ? Math.max(0, condMs) : 0;
    return chans.map((ch) => raw[ch] && num(raw[ch].age_s)
      ? { ch: ch, ms: Math.max(0, raw[ch].age_s) * 1000 + since, state: raw[ch].state }
      : { ch: ch, missing: true });
  }

  /* How old one slow poll source is NOW (ms) (#593). `at` = when it last answered, `asked` = when it
     was first asked for, `bar` = how long it may take before it counts as late. A source that has
     never answered is not skipped: once it has been asked for longer than its bar it is gone
     (Infinity, "no data"), so a tile built on it never shows a current age. Never asked (that
     reader is off, e.g. no playbook aboard): undefined, the tile isn't judged on it. */
  function pollAge(at, asked, now, bar) {
    if (num(at)) return Math.max(0, now - at);
    if (!num(asked)) return undefined;
    return now - asked >= bar ? Infinity : undefined;
  }

  /* The battery tile's sensor clock (#594): /power's own age of the newest voltage reading
     (`age_s`, from when it answered) plus the time since that answer. `stale` = the engine has
     withdrawn the verdict (past 60 s, #247): the reading is dead. No age_s: not judged. */
  function powerSensors(power, pollMs) {
    if (!power || power.available === false || !num(power.age_s)) return [];
    const since = num(pollMs) ? Math.max(0, pollMs) : 0;
    return [{ ch: "bank_voltage", ms: Math.max(0, power.age_s) * 1000 + since, state: power.stale ? "dead" : "ok" }];
  }

  /* One tile's age.
       pollMs     ms since its oldest input was answered (Infinity: never / dropped; null: unknown)
       pollOld    true when the poll held the value past its bar (dashboard.js sets staleMs)
       sensors    sensorsFor(key, cond, condMs): the channels' ages now
       condLink   for a tile built on instrument channels: the /conditions answer's own freshness,
                  {ms, old, gone} (Codex round 4). Held past its bar = old; gone (dropped or never
                  answered) = old, "no sensor data". Never ok while its sensors can't be read.
     → {state, why, ms, text, say} — `text` for the tile face, `say` for a screen reader */
  function of(pollMs, pollOld, sensors, condLink) {
    if (pollMs === Infinity) return { state: "none", why: "link", ms: Infinity, text: "no data", say: "No data." };
    const p = num(pollMs) ? Math.max(0, pollMs) : 0;
    if (condLink && condLink.gone)
      return { state: "old", why: "link", ms: p, text: "no sensor data", say: "No sensor data. Sensors not answering." };
    // a required channel the engine no longer lists (silent 30+ min, or none at all): no data from
    // that sensor, whatever the others say
    if ((sensors || []).some((x) => x.missing))
      return { state: "old", why: "sensor", ms: p, text: "no sensor data",
        say: "No sensor data. " + sensors.filter((x) => x.missing).map((x) => x.ch).join(", ") + " not sending." };
    let ms = p, why = "link", state = pollOld ? "old" : "ok";
    if (condLink && condLink.old) { state = "old"; if (num(condLink.ms) && condLink.ms > ms) ms = condLink.ms; }
    // A late or dead channel makes the tile old (or dead) whatever the other ages are: a 3 s late
    // GPS under a 6 s poll is still late. The age shown is the oldest of the tile's inputs; `why`
    // stays "link" when the link already held the value, else "sensor".
    for (const x of sensors || []) {
      const a = x.ms;
      if (x.state === "dead") { state = "dead"; why = "sensor"; ms = Math.max(ms, a); continue; }
      if (a > ms) ms = a;
      if (x.state === "late" && state !== "dead") { if (state === "ok") why = "sensor"; state = "old"; }
    }
    const t = short(ms);
    if (state === "ok") return { state: state, why: why, ms: ms, text: t, say: "Updated " + t + " ago." };
    return { state: state, why: why, ms: ms, text: t + " old",
      say: (state === "dead" ? "Sensor not sending. " : why === "sensor" ? "Sensor late. " : "No update. ") + t + " old." };
  }

  const api = { of: of, sensorsFor: sensorsFor, pollAge: pollAge, powerSensors: powerSensors, etaExtra: etaExtra, short: short, TILE_CHANNELS: TILE_CHANNELS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.C4DataAge = api;
})(typeof window !== "undefined" ? window : this);

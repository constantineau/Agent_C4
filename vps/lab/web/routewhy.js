/* Why this route (U3a, #372): three short answers at the top of the Route pane.
   1. How sure: do the weather models agree, and where they don't ("Models split on the second
      beat"). From each leg's model agreement (legs[].wind.confidence, 0..1, the same number the
      leg table colours); no numbers on screen.
   2. Which model runs it used, and how old each run is (windfield.models).
   3. The checks it passed or failed: the route checks (safety.checks, #405), the wind and wave
      limits (limits, #474) and how much of the route the forecast covers (wind_coverage,
      forecast_end, complete).
   Everything is read from the optimizer result as it comes back; nothing new from the server.
   Plain functions, no DOM: node tests load this file (tools/lab-web/route_why.test.mjs).
   app.js's renderOptResult puts RouteWhy.paneHtml(r, now) in the Route rail. */
"use strict";

const RouteWhy = (function () {
  const AGREE = 0.6, SPLIT = 0.4;      // the leg table's colour bands (ok / warn / bad)
  const OLD_H = 12;                    // a run older than this is flagged (the top bar's "old")
  const ORD = ["first", "second", "third", "fourth", "fifth", "sixth"];

  function esc(t) {
    return String(t == null ? "" : t).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  // "the second beat (to M3)", "the run (to Finish)": legs counted by point of sail
  function legNames(legs) {
    const total = {}, seen = {};
    for (const l of legs) { const p = l.point_of_sail || "leg"; total[p] = (total[p] || 0) + 1; }
    return legs.map((l) => {
      const p = l.point_of_sail || "leg";
      const k = (seen[p] = (seen[p] || 0) + 1);
      const which = total[p] === 1 ? "the " + p
        : "the " + (ORD[k - 1] ? ORD[k - 1] + " " + p : p + " " + k);
      return which + (l.to ? " (to " + l.to + ")" : "");
    });
  }

  function joinAnd(xs) {
    if (xs.length <= 1) return xs.join("");
    if (xs.length > 3) return xs.slice(0, 2).join(", ") + " and " + (xs.length - 2) + " more legs";
    return xs.slice(0, -1).join(", ") + " and " + xs[xs.length - 1];
  }

  // the models that gave wind to this route (a "not here" row or one with no frames did not)
  function usedModels(r) {
    return (((r && r.windfield) || {}).models || []).filter((m) =>
      m && m.model && !m.note && !m.skipped && (m.frames == null || m.frames > 0));
  }

  // {level: ok|watch|na, text, more?}: the confidence in words
  function confidence(r) {
    const legs = (r && r.legs) || [];
    const n = usedModels(r).length;
    if (n === 1) {
      return { level: "watch", text: "One model only. Nothing to check it against." };
    }
    const scored = legs.map((l, i) => ({ i, c: l && l.wind ? l.wind.confidence : null }))
      .filter((x) => x.c != null && isFinite(x.c));
    if (!scored.length) return { level: "na", text: "No model agreement for this route." };
    const names = legNames(legs);
    const split = scored.filter((x) => x.c < SPLIT).map((x) => names[x.i]);
    const part = scored.filter((x) => x.c >= SPLIT && x.c < AGREE).map((x) => names[x.i]);
    if (!split.length && !part.length) return { level: "ok", text: "Models agree on every leg." };
    if (split.length) {
      return { level: "watch", text: "Models split on " + joinAnd(split) + ".",
        more: part.length ? "They partly agree on " + joinAnd(part) + "." : "" };
    }
    return { level: "watch", text: "Models partly agree on " + joinAnd(part) + "." };
  }

  // one word for the stats tile
  function confidenceWord(r) {
    const c = confidence(r);
    if (c.level === "ok") return "Agree";
    if (c.level === "na") return "—";
    if (/^One model/.test(c.text)) return "One model";
    return /split/.test(c.text) ? "Split" : "Partly";
  }

  // GRIB cycles read "2027-01-15 06Z"; an Open-Meteo run is words (no age)
  function cycleEpoch(c) {
    const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2})Z$/.exec(String(c || "").trim());
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4]) / 1000 : null;
  }
  function fmtAge(h) {
    if (h == null) return "";
    if (h < 1) return "under 1 h old";
    if (h < 48) return Math.round(h) + " h old";
    return Math.round(h / 24) + " days old";
  }

  // [{name, run, age, hours, old, notes[]}], newest run first
  function models(r, now) {
    return usedModels(r).map((m) => {
      const ep = cycleEpoch(m.cycle);
      const hours = ep != null && now != null ? Math.max(0, (now - ep) / 3600) : null;
      const notes = [];
      if (m.cycle_fallbacks) notes.push("an older run, the newest wasn't complete");
      if (m.expected_frames && m.frames != null && m.frames < m.expected_frames) notes.push("some hours missing");
      if (m.cap_note) notes.push(m.cap_note);
      return { name: String(m.model).toUpperCase(),
        run: ep != null ? String(new Date(ep * 1000).getUTCHours()).padStart(2, "0") + "Z run" : "latest run",
        age: fmtAge(hours), hours, old: hours != null && hours > OLD_H, notes };
    }).sort((a, b) => (a.hours ?? 1e9) - (b.hours ?? 1e9));
  }

  // [{id, label, state: ok|watch|act|na, text}]: every check, in one list
  function checks(r) {
    const out = [];
    const st = { checked: "ok", not_checked: "watch", failed: "act" };
    const word = { checked: "passed", not_checked: "not checked", failed: "failed" };
    const sc = ((r && r.safety) || {}).checks;
    if (Array.isArray(sc) && sc.length) {
      for (const c of sc) {
        const s = st[c.state] ? c.state : "not_checked";
        // "Land not checked." under Land says nothing new: the state word says it
        const more = (c.texts || []).filter(Boolean).join(" ").split(/(?<=\.)\s+/)
          .filter((t) => t && !/^\w+ not checked\.$/i.test(t.trim()));
        out.push({ id: c.id, label: c.label || c.id, state: st[s],
          text: word[s] + "." + (more.length ? " " + more.join(" ") : "") });
      }
    } else {
      out.push({ id: "route", label: "Route checks", state: "watch", text: "Not listed. Run it again." });
    }
    // wind and wave limits (#474)
    const lim = r && r.limits;
    if (!lim || !lim.set || !Object.keys(lim.set).length) {
      out.push({ id: "limits", label: "Wind and wave limits", state: "na", text: "None set." });
    } else {
      const broke = Object.keys(lim.broken || {}).length || (lim.no_route_inside || []).length;
      const notes = (lim.notes || []).join(" ");
      const unchecked = !broke && (lim.notes || []).some((t) => /not checked/i.test(t));
      out.push({ id: "limits", label: "Wind and wave limits", state: broke ? "act" : unchecked ? "watch" : "ok",
        text: notes || "Route stays inside them." });
    }
    // how much of the route the forecast covers
    const cov = r && r.wind_coverage;
    let cs = "na", ct = "Not known.";
    if (r && r.complete === false) { cs = "act"; ct = "Route doesn't reach the finish."; }
    else if (r && r.forecast_end && r.forecast_end.hours_short != null) {
      cs = "act"; ct = "Forecast ends " + r.forecast_end.hours_short + " h before the finish.";
    } else if (cov != null && isFinite(cov)) {
      const pct = Math.round(cov * 100);
      cs = cov >= 0.9 ? "ok" : cov >= 0.6 ? "watch" : "act";
      ct = pct >= 100 ? "Forecast covers the whole route." : "Forecast covers " + pct + "% of the route.";
    }
    out.push({ id: "coverage", label: "Forecast coverage", state: cs, text: ct });
    return out;
  }

  function checksSummary(list) {
    const n = (s) => list.filter((c) => c.state === s).length;
    const asked = list.filter((c) => c.state !== "na").length;
    const parts = [`${n("ok")} of ${asked} passed`];
    if (n("act")) parts.push(n("act") + " failed");
    if (n("watch")) parts.push(n("watch") + " not checked or partly");
    return parts.join(", ") + ".";
  }

  const MARK = { ok: "✓", watch: "–", act: "✗", na: "·" };

  function paneHtml(r, now) {
    if (!r || !r.available) return "";
    const c = confidence(r);
    const ms = models(r, now);
    const ck = checks(r);
    const mHtml = ms.length ? ms.map((m) => `<li class="rw-model${m.old ? " old" : ""}">
        <b>${esc(m.name)}</b> ${esc(m.run)}${m.age ? `, ${esc(m.age)}` : ""}${m.notes.length ? `<span class="rw-sub">${esc(m.notes.join(". "))}.</span>` : ""}</li>`).join("")
      : `<li class="rw-model">No model runs listed.</li>`;
    const cHtml = ck.map((x) => `<li class="rw-check rw-${x.state}" data-check="${esc(x.id)}">
        <span class="rw-mark" aria-hidden="true">${MARK[x.state]}</span>
        <span><b>${esc(x.label)}:</b> ${esc(x.text)}</span></li>`).join("");
    return `<details class="rail-sec rw" open><summary>Why this route</summary>
      <div class="rw-conf rw-${c.level}" data-level="${c.level}">${esc(c.text)}${c.more ? `<span class="rw-sub">${esc(c.more)}</span>` : ""}</div>
      <div class="rw-h">Forecasts used</div>
      <ul class="rw-list">${mHtml}</ul>
      <div class="rw-h">Checks: <span class="rw-sum">${esc(checksSummary(ck))}</span></div>
      <ul class="rw-list">${cHtml}</ul>
    </details>`;
  }

  return { AGREE, SPLIT, legNames, usedModels, confidence, confidenceWord, cycleEpoch, models,
    checks, checksSummary, paneHtml };
})();

if (typeof module !== "undefined" && module.exports) module.exports = RouteWhy;

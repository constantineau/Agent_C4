/* Why this route (U3a, #372): three short answers at the top of the Route pane.
   1. How sure: do the weather models agree, and where they don't ("Models split on the second
      beat"). From each leg's lowest model agreement along it (legs[].wind.conf_min, else the
      midpoint's confidence) and how many models cover it (wind.models); no numbers on screen.
   2. Which model runs it used, and how old each run is (windfield.models).
   3. The checks it passed or failed: the route checks (safety.checks, #405), the wind and wave
      limits (limits, #474) and how much of the route the forecast covers (wind_coverage,
      held, forecast_end, complete).
   Small optimizer fields feed it: legs[].wind.models (the fewest models giving wind on the leg),
   legs[].wind.runs (the fewest forecast runs, each ensemble member one run: #602),
   legs[].wind.conf_min (the lowest agreement on it), legs[].wind.no_wind (points with no
   forecast: that leg's agreement is unknown) and held ({start, end}: the share of the
   route's time sailed on a forecast's edge frame, held or within one frame step past it).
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

  // What fed the route (#602 review 3): runs = the forecasts that gave wind, each ensemble member
  // one run (windfield.models[].members; a deterministic model is 1). Agreement needs two runs: one
  // deterministic model has nothing to check it against, but one ensemble's members can split.
  // ens: one model name only (an ensemble), so its legs' agreement is between its runs.
  function routeCtx(r) {
    const ms = usedModels(r);
    // the runs that loaded (members_loaded); an older result says only how many were asked for
    const runs = ms.reduce((s, m) => s + (m.members_loaded != null ? Number(m.members_loaded) || 0
      : Math.max(1, Number(m.members) || 0)), 0);
    return { runs, oneRoute: runs < 2, ens: ms.length === 1 && runs >= 2, name: ms.length === 1 ? String(ms[0].model).toUpperCase() : "" };
  }

  // {level: ok|watch|na, word, text, more}: the confidence in words. A leg's agreement counts only
  // where two or more models gave wind all along it (wind.models, U3a): one model has nothing to
  // disagree with, so its 1.0 is never "agree". A leg with no figure is said, never skipped.
  function confidence(r) {
    const legs = (r && r.legs) || [];
    const names = legNames(legs);
    // part of a leg on fallback wind (#586: said with one model too, never hidden by it)
    const gaps = legs.map((l, i) => (l && l.wind && l.wind.no_wind > 0 ? names[i] : null)).filter(Boolean);
    const ctx = routeCtx(r);
    // who agrees: the models, or one ensemble's runs ("GEFS runs split on the second beat")
    const who = ctx.ens ? ctx.name + " runs" : "Models";
    const unit = ctx.ens ? "run" : "model";
    if (ctx.oneRoute) {
      return { level: "watch", word: "One model", text: "One model only. Nothing to check it against.",
        more: gaps.length ? "No forecast for part of " + joinAnd(gaps) + "." : "" };
    }
    const legacy = !legs.some((l) => l && l.wind && l.wind.models != null);   // a result from before U3a
    const one = [], unknown = [], scored = [];
    legs.forEach((l, i) => {
      // each caveat on its own (legState): a gap, one model on part, a split where both ran
      const st = legState(ctx, l);
      if (st.solo) one.push(i);
      if (st.shown) { if (!st.gap || st.c < AGREE) scored.push({ i, c: st.c }); }
      else if (!st.gap && !st.solo) unknown.push(names[i]);
    });
    if (!scored.length && !one.length && !gaps.length) {
      return { level: "na", word: "—", text: "No model agreement for this route.", more: "" };
    }
    const split = scored.filter((x) => x.c < SPLIT).map((x) => names[x.i]);
    const part = scored.filter((x) => x.c >= SPLIT && x.c < AGREE).map((x) => names[x.i]);
    const low = new Set(scored.filter((x) => x.c < AGREE).map((x) => x.i));
    const extra = [];
    if (gaps.length) extra.push("No forecast for part of " + joinAnd(gaps) + ". Agreement there is unknown.");
    if (one.length) {
      extra.push("Only one " + unit + " on " + joinAnd(one.map((i) => (low.has(i) ? "part of " : "") + names[i]))
        + ". Nothing to check it against.");
    }
    if (unknown.length) extra.push("No agreement figure for " + joinAnd(unknown) + ".");
    if (split.length) {
      if (part.length) extra.unshift("They partly agree on " + joinAnd(part) + ".");
      return { level: "watch", word: "Split", text: who + " split on " + joinAnd(split) + ".", more: extra.join(" ") };
    }
    if (part.length) {
      return { level: "watch", word: "Partly", text: who + " partly agree on " + joinAnd(part) + ".", more: extra.join(" ") };
    }
    // the legs that do agree: "the other legs" when the headline names all the rest
    const agreeOn = () => !scored.length ? ""
      : !extra.length ? who + " agree on the other legs."
      : who + " agree on " + joinAnd(scored.map((x) => names[x.i])) + ".";
    if (gaps.length) {
      const text = extra.shift();
      return { level: "watch", word: "Unknown", text,
        more: [agreeOn()].concat(extra).filter(Boolean).join(" ") };
    }
    if (one.length) {
      const text = extra.shift();
      return { level: "watch", word: ctx.ens ? "One run" : "One model", text,
        more: [agreeOn()].concat(extra).filter(Boolean).join(" ") };
    }
    if (unknown.length) {
      return { level: "watch", word: "Partly", text: who + " agree where there is a figure.", more: extra.join(" ") };
    }
    if (legacy) {
      return { level: "watch", word: "Agree", text: "Models agree.",
        more: "This route doesn't say how many models cover each leg. Run it again to check." };
    }
    return { level: "ok", word: "Agree", text: who + " agree on every leg.", more: "" };
  }

  // One leg's agreement and its caveats, each said on its own (#587, #602): the leg's lowest
  // agreement (conf_min, else the midpoint) as high / some / low, shown only when two or more
  // models fed the route and, on a leg partly on one model, only when the two split where both ran
  // (else a dash). Caveats: part of the leg had no forecast; part (or all) had one model.
  // Why this route, the legs table and the plain briefing (optimizer._leg_agreement, same cases in
  // tools/lab-web/fixtures/leg_agreement_cases.json) all read this rule.
  // ctx: routeCtx(r). A leg's own run count (wind.runs, the fewest runs giving wind anywhere on it)
  // says whether part of it had one run; an older result without it falls back to wind.models,
  // except on a one-ensemble route, where one model name is still many runs.
  function legState(ctx, l) {
    const w = (l && l.wind) || null;
    const c = w ? (w.conf_min != null ? w.conf_min : w.confidence) : null;
    const known = c != null && c !== "" && isFinite(c) && !(w.models != null && w.models < 1);
    const gap = !!(w && w.no_wind > 0);
    const solo = !!(w && (w.runs != null ? w.runs === 1 : w.models === 1 && !ctx.ens));
    const shown = known && !ctx.oneRoute && (!solo || c < AGREE);
    const unit = ctx.ens ? "run" : "model";
    const notes = [];
    if (gap) notes.push("no forecast on part");
    if (solo && !ctx.oneRoute) notes.push(shown ? `one ${unit} on part` : `only one ${unit}`);
    return { c: known ? +c : null, known, gap, solo, shown, notes,
      word: !shown ? "—" : c >= AGREE ? "high" : c >= SPLIT ? "some" : "low" };
  }

  // The legs table's cell: {word, cls, notes, title}. A caveat never leaves a green "high".
  function legAgreement(r, l) {
    const ctx = routeCtx(r);
    const st = legState(ctx, l);
    const cls = !st.shown ? "" : st.word === "low" ? "bad" : st.word === "some" || st.notes.length ? "warn" : "ok";
    const title = ctx.oneRoute ? "One model. No agreement check."
      : st.notes.length ? st.notes.map((n) => n[0].toUpperCase() + n.slice(1)).join(". ") + "." : "";
    return { word: st.word, cls, notes: st.notes, title };
  }

  // one word for the stats tile, and its colour class (the same verdict: never a green "Split")
  function confidenceWord(r) { return confidence(r).word; }
  function confidenceClass(r) {
    return { ok: "ok", watch: "warn", na: "" }[confidence(r).level] || "";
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
    // wind_coverage counts a held edge frame as covered: `held` (U3a) says how much was held
    const cov = r && r.wind_coverage;
    const held = (r && r.held) || {};
    // any held or edge point fails it: the counts, when there, beat a share rounded to 0
    const hs = Math.max(+held.start || 0, held.start_n > 0 ? 0.01 : 0);
    const he = Math.max(+held.end || 0, held.end_n > 0 ? 0.01 : 0);
    const lateWarn = ((r && r.warnings) || []).some((w) => /^Forecast starts after the gun/.test(w));
    const pctOf = (x) => Math.max(1, Math.round(x * 100));
    let cs = "na", ct = "Not known.";
    if (r && r.complete === false) { cs = "act"; ct = "Route doesn't reach the finish."; }
    else if (r && r.forecast_end && r.forecast_end.hours_short != null) {
      cs = "act"; ct = "Forecast ends " + r.forecast_end.hours_short + " h before the finish.";
    } else if (he > 0) {
      cs = "act"; ct = "Past the forecast's end for " + pctOf(he) + "% of the route: the last hour is held.";
    } else if (hs > 0 || lateWarn) {
      cs = "act"; ct = "Forecast starts after the gun: " + (hs > 0 ? "the first " + pctOf(hs) + "% of the route" : "the start")
        + " uses the first forecast hour, held.";
    } else if (cov != null && isFinite(cov)) {
      // the whole route only when no point lacks a forecast (wind_uncovered, U3a): the share is
      // rounded, so 99.6% arrives as 1.0. Otherwise the percent is floored, never rounded up to 100.
      const miss = r.wind_uncovered;
      const whole = cov >= 1 && (miss == null || miss === 0);
      const pct = Math.min(whole ? 100 : 99, Math.floor(cov * 100 + 1e-9));
      cs = cov >= 0.9 ? "ok" : cov >= 0.6 ? "watch" : "act";
      ct = whole ? "Forecast covers the whole route."
        : "Forecast covers " + pct + "% of the route" + (miss > 0 ? ` (${miss} point${miss === 1 ? "" : "s"} without a forecast)` : "") + ".";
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

  return { AGREE, SPLIT, legNames, usedModels, confidence, routeCtx, legState, legAgreement, confidenceWord, confidenceClass, cycleEpoch, models,
    checks, checksSummary, paneHtml };
})();

if (typeof module !== "undefined" && module.exports) module.exports = RouteWhy;

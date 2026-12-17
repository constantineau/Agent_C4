/* boatpage.js — Boat > Profile & limits (Lab menus, #372).

   The boat's own fields, the same for every race: which boat, draft, helm %, sail change cost,
   mast height and wind limits. They used to sit in Gameplan's
   "Boat & charts" group; Gameplan (Find route) now shows one read-only line with a link here.
   The controls and their saves are app.js's (optBoatControls, pickBoat, optSave*), unchanged;
   a save repaints whichever page shows them (renderBoatFields). */
"use strict";

// Repaint the page open now if it shows the boat's fields: this one, or Find route (its summary
// line). Any other page is left as it is (a boat made or picked from the top bar on Course, say).
function renderBoatFields() {
  if (activeSec === "boat") return renderBoatProfile();
  if (activeSec === "gameplan") return renderGameplan();
  return undefined;
}

// Find route's one line: the boat the route uses, and where to change it.
function optBoatSummary() {
  const ab = (Opt.boats || []).find((b) => b.boat_id === Opt.activeBoat) || {};
  const lim = typeof rlCount === "function" ? rlCount(ab.route_limits) + rlCount((Opt.def || {}).route_limits) : 0;
  const bits = [ab.draft_m != null ? "draft " + depthTxt(ab.draft_m) : "",
    (typeof pctOfPolar === "function" ? pctOfPolar(ab.helm_factor ?? 1) : Math.round((ab.helm_factor ?? 1) * 100) + "%") + " of Polar", lim ? lim + " wind limit" + (lim === 1 ? "" : "s") : ""];
  return `<div class="t-sm">Boat: <b>${esc(ab.name || Opt.activeBoat || "none")}</b>${bits.filter(Boolean).map((b) => " · " + esc(b)).join("")}.
    <a href="#boat">Change in Boat</a></div>`;
}

// The boat list as the server has it once the boat switches already sent are done. A switch that
// starts while this read is out (pickBoat counts picks in Lab.ownFillGen) wins: the read's answer,
// which may still name the old boat, is dropped, so field saves never go back to the old boat.
async function reloadBoatsSettled() {
  await boatWrite;                                         // an earlier switch's post lands first
  const gen = Lab.ownFillGen || 0;
  return reloadBoats(() => (Lab.ownFillGen || 0) === gen);
}

async function renderBoatProfile() {
  const view = document.getElementById("view");
  let races = [];
  try {
    await reloadBoatsSettled();
    // a fresh list, not Gameplan's cached one: a race added since must not lose the pick to an older one
    races = (await (await apiGet("/api/races")).json()).races || [];
  } catch (e) { view.innerHTML = '<div class="placeholder">Couldn\'t load the boat.</div>'; return; }
  // the wind limits' "This race" column is the race picked now, held where Gameplan holds it
  const want = pickRace(races, Opt.raceId);
  if (want && want !== Opt.raceId) await optPickRace(want, false);
  if (stale("boat")) return;
  view.innerHTML = `<div class="opt">
    <div class="card">
      <h3>Profile &amp; limits <span class="fw-400 muted">— the same for every race</span></h3>
      <div class="opt-controls">${optBoatControls()}</div>
      <div class="t-sm mt-8 muted">Sails: <a href="#sailchart">Sail chart</a> (which sail when) and <a href="#learnings">Sail settings</a> (reefs).</div>
    </div></div>`;
}

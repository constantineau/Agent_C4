// The boat and the race the reviewers are told about, read from the Lab at run time (GET only),
// so the prompts fit any boat and any regatta. Nothing here is hard-coded to one boat.
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

const M_TO_FT = 3.28084;

/** A GET against the Lab with the read token. */
async function get(labUrl, token, path) {
  const r = await fetch(`${labUrl}${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!r.ok) throw new Error(`GET ${path}: HTTP ${r.status}`);
  return r.json();
}

/** The race the navigator would prep for: the next one by start date (today or later), else the latest. */
export function pickRace(races, today = new Date().toISOString().slice(0, 10)) {
  const dated = (races ?? []).filter((r) => r && r.start_date).sort((a, b) => a.start_date.localeCompare(b.start_date));
  return dated.find((r) => r.start_date >= today) ?? dated.at(-1) ?? (races ?? [])[0] ?? null;
}

/** The race a replay timeline recorded: the race starting that day, if the Lab has it. */
export function raceForTimeline(races, timelineDir) {
  try {
    const f = join(timelineDir ?? "", "manifest.json");
    if (!timelineDir || !existsSync(f)) return null;
    const day = String(JSON.parse(readFileSync(f, "utf8")).start ?? "").slice(0, 10);
    return (races ?? []).find((r) => r.start_date === day) ?? (day ? { name: `a race recorded on ${day}`, start_date: day } : null);
  } catch {
    return null;
  }
}

/** Boat profile (+ summary) -> a short description for the prompt. */
export function describeBoat(boat) {
  if (!boat) return "a racing yacht";
  const bits = [];
  if (boat.loa_m) bits.push(`${Math.round(boat.loa_m * M_TO_FT)}-foot (${boat.loa_m.toFixed(1)} m)`);
  if (boat.boat_class) bits.push(boat.boat_class);
  const hull = { mono: "monohull", multi: "multihull", cat: "catamaran", tri: "trimaran" }[boat.hull_type] ?? "";
  bits.push(hull ? `${hull} racing yacht` : "racing yacht");
  const name = boat.name ? (boat.name.includes('"') ? boat.name : `"${boat.name}"`) : "";
  return `${name ? `${name}, ` : ""}a ${bits.join(" ")}`;
}

export function describeRace(race) {
  if (!race) return "";
  return `${race.name}${race.region ? `, ${race.region}` : ""}${race.start_date ? `, starts ${race.start_date}` : ""}`;
}

/**
 * Read the active boat and the races from the Lab. Never throws: a Lab that can't be read gives
 * a generic context (the review still runs).
 */
export async function loadContext({ labUrl, token, timeline, today } = {}) {
  const ctx = { boat: null, race: null, replayRace: null, races: [], source: "generic" };
  try {
    const active = await get(labUrl, token, "/api/boats/active");
    const id = active?.active ?? active?.summary?.boat_id;
    ctx.boat = id ? { ...(active.summary ?? {}), ...((await get(labUrl, token, `/api/boats/${encodeURIComponent(id)}`)).boat ?? {}) } : active?.summary ?? null;
    ctx.races = (await get(labUrl, token, "/api/races")).races ?? [];
    ctx.race = pickRace(ctx.races, today);
    ctx.source = "lab";
  } catch (e) {
    ctx.error = e.message;
  }
  ctx.replayRace = raceForTimeline(ctx.races, timeline);
  ctx.boatText = describeBoat(ctx.boat);
  ctx.raceText = describeRace(ctx.race);
  ctx.replayText = describeRace(ctx.replayRace);
  return ctx;
}

/** What gets stored in summary.json (no secrets, no full profile). */
export const contextSummary = (c) => ({ source: c.source, boat: c.boatText, race: c.raceText, replay_race: c.replayText, error: c.error });

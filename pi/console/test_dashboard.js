// iPad console (pi/console/dashboard/dashboard.js): the display fixes of 2026-11-06.
// Pins: #45.5a "Now" has a distance bound; #45.5b/c the PLAYBOOK tile ages with the selector,
// synthesis and plays; #45.7 held slow reads say how old they are; #46.1 "unknown" health is grey
// "not checked", never "All checks pass" / "Safe to use", and never hides a known warning; #56 two
// quick sail taps keep both sails; #184-4 a reading is stamped when asked for, a wake poll is never
// swallowed, a held wind is not logged again; #184-5 the course map follows a new course and
// survives a stale mark index; #40 the selector's `settling` is on screen; #95 G14/G52/G53/G55/G56;
// #185-4 a sensor missing from the N2K bus is on the DATA tile; FLEET claims no lead without a ranking;
// #246 the navigator card's Start / Undo last mark / next-mark picker.
//
// dashboard.js is a browser IIFE. It is loaded here in a vm with a do-nothing DOM and a scripted
// fetch; it hands its parts to `window.__C4DashTest` (a hook nothing on the iPad defines).
// Run: node pi/console/test_dashboard.js (no deps; tools/ci/run.sh runs it in node:22-alpine).
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const DIR = path.join(__dirname, "dashboard");

/* ---- a DOM that accepts anything ---- */
function stubEl() {
  const store = { dataset: {}, style: {}, hidden: false, textContent: "", innerHTML: "", value: "" };
  const fn = function () { return proxy; };
  const proxy = new Proxy(fn, {
    get(t, k) {
      if (k in store) return store[k];
      if (k === "classList") return { add() {}, remove() {}, toggle() {}, contains() { return false; } };
      if (k === Symbol.toPrimitive) return () => "";
      if (k === "then") return undefined;
      if (k === "closest" || k === "querySelector" || k === "getElementById") return () => null;
      if (k === "querySelectorAll" || k === "children") return [];
      return proxy;
    },
    set(t, k, v) { store[k] = v; return true; },
    apply() { return proxy; },
  });
  return proxy;
}

function load(local) {
  let nowMs = 1793000000000;
  const els = {};
  let timers = [], tid = 0;          // timers run only when a test calls fire(), on the fake clock
  const ctx = {
    console, JSON, Math, Promise, Set, Map, URLSearchParams, AbortController, TextDecoder,
    setTimeout: (fn, ms) => { timers.push({ id: ++tid, fn: fn, at: nowMs + (ms || 0) }); return tid; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    setInterval: () => 0, clearInterval: () => {},
    localStorage: local || { getItem: () => null, setItem() {}, removeItem() {} },
    location: { search: "" },
    navigator: { userAgent: "test" },
    addEventListener() {},
    document: {
      readyState: "loading", hidden: false, addEventListener() {},
      getElementById: (id) => els[id] || (els[id] = stubEl()),
      querySelector: () => stubEl(), querySelectorAll: () => [], createElement: () => stubEl(),
      documentElement: stubEl(), body: stubEl(),
    },
    fetchLog: [],
    fetchImpl: null,
  };
  ctx.window = ctx;
  ctx.fetch = (url, opts) => {
    ctx.fetchLog.push({ url: url, opts: opts || {} });
    return ctx.fetchImpl ? ctx.fetchImpl(url, opts || {}) : Promise.resolve(null).then(() => { throw new Error("offline"); });
  };
  vm.createContext(ctx);
  ctx.__clock = () => nowMs;
  vm.runInContext("Date.now = function () { return __clock(); };", ctx);
  for (const f of ["crewwatch.js", "collisionwatch.js", "briefguard.js", "plume.js", "shed.js", "lonaxis.js", "laylines.js", "racechart.js", "dataage.js", "reroute.js", "reclog.js", "sailchart.js"])
    vm.runInContext(fs.readFileSync(path.join(DIR, f), "utf8"), ctx, { filename: f });
  let D = null;
  ctx.__C4DashTest = (api) => { D = api; };
  vm.runInContext(fs.readFileSync(path.join(DIR, "dashboard.js"), "utf8"), ctx, { filename: "dashboard.js" });
  if (!D) throw new Error("dashboard.js did not hand over its test seam");
  const fire = () => { const due = timers.filter((t) => t.at <= nowMs); timers = timers.filter((t) => t.at > nowMs); due.forEach((t) => t.fn()); };
  return { D: D, ctx: ctx, now: () => nowMs, set: (t) => { nowMs = t; }, tick: (ms) => { nowMs += ms; }, fire: fire };
}

const json = (body) => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
const flush = () => new Promise((r) => setImmediate(r));

const cases = [];
const test = (name, fn) => cases.push([name, fn]);
function ok(cond, msg) { if (!cond) throw new Error(msg); }

/* ---------------- #45.5a ---------------- */
test("#45.5a observedAt(0): the newest sample 2 h ago is not 'now'", () => {
  const T = load();
  const s = T.now() / 1000;
  T.D.App.windHist = [{ t: s - 7300, tws: 10, twd: 200 }, { t: s - 7200, tws: 11, twd: 210 }];
  ok(T.D.observedAt(0) === null, "observedAt(0) returned a 2 h old sample as now");
  ok(T.D.observedAt(7200) && T.D.observedAt(7200).tws === 11, "the -120 min lookback still finds its sample");
  T.D.App.windHist.push({ t: s - 2, tws: 12, twd: 220 });
  ok(T.D.observedAt(0).tws === 12, "a sample 2 s old is now");
});
test("#45.5a a lookback point inside a gap is null, not the far side of the gap", () => {
  const T = load();
  const s = T.now() / 1000;
  T.D.App.windHist = [{ t: s - 7200, tws: 8, twd: 180 }, { t: s - 1, tws: 12, twd: 220 }];
  ok(T.D.observedAt(3600) === null, "-60 min fell in a 2 h gap but got a sample");
});

/* ---------------- #184-4 ---------------- */
const COND = { available: true, tws: 12, twd: 220 };
function pollAnswers(T, answers, freezeMs) {
  T.ctx.fetchImpl = (url) => {
    const k = Object.keys(answers).find((a) => url.indexOf("/api/" + a) === 0);
    const body = k ? answers[k] : null;
    return new Promise((res, rej) => {
      if (freezeMs) T.tick(freezeMs);     // the page froze between the ask and the answer
      freezeMs = 0;
      if (body == null) rej(new Error("down")); else res({ ok: true, status: 200, json: () => Promise.resolve(body) });
    });
  };
}
test("#184-4 an answer is stamped when it was asked for, not when the frozen page resumed", async () => {
  const T = load();
  const asked = T.now();
  pollAnswers(T, { conditions: COND }, 3600e3);
  await T.D.poll();
  ok(T.D.App.ages.conditions >= 3600e3, "age after a 1 h freeze = " + T.D.App.ages.conditions + " ms");
  const last = T.D.App.windHist[T.D.App.windHist.length - 1];
  ok(last && Math.abs(last.t - asked / 1000) < 1, "wind history logged the reading at wake time, not ask time");
});
test("#184-4 a slow answer from one endpoint doesn't age the others (no false stale)", async () => {
  const T = load();
  T.ctx.fetchImpl = (url) => {
    if (url === "/api/conditions") return json(COND);
    if (url.indexOf("/api/forecast") === 0)
      return new Promise((res) => setImmediate(() => { T.tick(8000); res({ ok: true, status: 200, json: () => Promise.resolve({ available: false }) }); }));
    return Promise.reject(new Error("down"));
  };
  await T.D.poll();
  ok(T.D.App.ages.conditions < 1000, "conditions aged " + T.D.App.ages.conditions + " ms by a slow forecast");
  ok(T.D.App.ages.forecast < 1000, "an 8 s answer inside its 9 s timeout is not old: " + T.D.App.ages.forecast);
});
test("#184-4 an answer that landed before a freeze keeps its landing time", async () => {
  const T = load();
  let releaseForecast;
  T.ctx.fetchImpl = (url) => {
    if (url === "/api/conditions") return json(COND);
    if (url.indexOf("/api/forecast") === 0) return new Promise((res) => { releaseForecast = () => res({ ok: true, status: 200, json: () => Promise.resolve({ available: false }) }); });
    return Promise.reject(new Error("down"));
  };
  const landed = T.now();
  const p = T.D.poll();
  await flush(); await flush();
  T.tick(3600e3);                        // the page froze with /forecast still pending
  releaseForecast();
  await p;
  ok(T.D.App.ages.conditions >= 3600e3 - 1000, "conditions landed before an hour's freeze, aged " + T.D.App.ages.conditions + " ms");
  const last = T.D.App.windHist[T.D.App.windHist.length - 1];
  ok(last && Math.abs(last.t - landed / 1000) < 1, "wind history logged the pre-freeze reading as now");
});
test("#184-4 a held wind reading is not logged as a new one", async () => {
  const T = load();
  pollAnswers(T, { conditions: COND });
  await T.D.poll();
  const n = T.D.App.windHist.length;
  T.tick(3000);
  pollAnswers(T, {});                    // the next poll fails: conditions are HELD
  await T.D.poll();
  ok(T.D.App.windHist.length === n, "held conditions were appended to the wind history again");
});
test("#184-4 a poll frozen mid-await does not swallow the wake poll", async () => {
  const T = load();
  T.ctx.fetchImpl = () => new Promise(() => {});   // pre-sleep poll never answers
  T.D.poll();
  const before = T.ctx.fetchLog.filter((f) => f.url === "/api/conditions").length;
  pollAnswers(T, { conditions: COND });
  T.D.onWake();
  await flush(); await flush();
  const after = T.ctx.fetchLog.filter((f) => f.url === "/api/conditions").length;
  ok(after === before + 1, "the wake did not start a poll (conditions asked " + (after - before) + " more times)");
});

/* ---------------- #45.5b, #45.5c, #45.7 ---------------- */
const SEL = { available: true, action: "hold", status: "ok", value: "Hold Plan A", why: "No lasting shift." };
test("#45.5b/c the PLAYBOOK tile ages with the selector, not /tactics", async () => {
  const T = load();
  T.ctx.fetchImpl = (url) => (url === "/api/selector" ? json(SEL) : Promise.reject(new Error("down")));
  await T.D.fetchSelector();
  ok(T.D.tileAge("playbook") === 0, "fresh selector already counted as old");
  T.tick(60e3);
  T.ctx.fetchImpl = () => Promise.reject(new Error("down"));
  await T.D.fetchSelector();
  ok(T.D.App.selector && T.D.App.selector.value === "Hold Plan A", "last good selector is still held");
  ok(T.D.tileAge("playbook") >= 60e3, "playbook tile age " + T.D.tileAge("playbook") + " ms after 60 s of failed polls");
  ok(/st-old/.test(T.D.selectorHtml()), "the selector banner doesn't say it's old");
});
test("#45.7 a held deviation read says how old it is", async () => {
  const T = load();
  T.ctx.fetchImpl = (url) => (url === "/api/deviation" ? json({ available: true, status: "ok", variant: "A", xte_nm: 0.2 }) : Promise.reject(new Error("down")));
  await T.D.fetchDeviation();
  ok(T.D.oldTag("deviation") === "", "fresh deviation tagged old");
  T.tick(5 * 60e3);
  T.ctx.fetchImpl = () => Promise.reject(new Error("down"));
  await T.D.fetchDeviation();
  ok(/5m old/.test(T.D.oldTag("deviation")), "no age on a 5 min old deviation: " + T.D.oldTag("deviation"));
  ok(/st-old/.test(T.D.deviationHtml()), "the TRACK block doesn't show its age");
});

/* ---------------- #46.1 ---------------- */
const LIVE = { conditions: { available: true }, sources: { count: 4, sources: [{ last_seen_s: 1 }] } };
function dataTile(health, p) {
  const T = load();
  T.D.App.health = health;
  return T.D.BUILD.data(Object.assign({}, LIVE, p || {}));
}
test("#46.1 health 'unknown' + fresh sources: grey, not OK, no 'All checks pass' / 'Safe to use'", () => {
  const t = dataTile({ available: true, status: "unknown", flags: [], notes: [], reason: "instruments agree" });
  ok(t.status === "na", "status " + t.status);
  ok(!/All sensor checks pass/.test(t.why), "why: " + t.why);
  ok(!/Safe to use/.test(t.consider), "consider: " + t.consider);
  ok(!t.based.some((b) => /instruments agree/.test(b)), "based: " + t.based.join(" | "));
  ok(/not checked/.test(t.sub), "sub: " + t.sub);
});
test("#46.1 health offline + fresh sources: grey, not OK", () => {
  const t = dataTile(null);
  ok(t.status === "na", "status " + t.status);
  ok(!/Safe to use/.test(t.consider), "consider: " + t.consider);
});
test("#46.1 unknown health never hides a known link warning", () => {
  const t = dataTile({ available: true, status: "unknown", flags: [], notes: [] },
    { sources: { count: 4, sources: [{ last_seen_s: 120 }] } });
  ok(t.status === "watch", "a stale source under unknown health showed " + t.status);
  const dead = dataTile({ available: false }, { conditions: { available: false } });
  ok(dead.status === "act", "no live data under offline health showed " + dead.status);
});
test("#46.1 checks that ran and pass still read OK / safe", () => {
  const t = dataTile({ available: true, status: "ok", flags: [], notes: [], reason: "instruments agree" });
  ok(t.status === "ok" && /All sensor checks pass/.test(t.why) && /Safe to use/.test(t.consider), JSON.stringify(t));
});

/* ---------------- #56 ---------------- */
test("#56 two quick sail taps keep both sails", async () => {
  const T = load();
  T.D.App.sailState = { flying: [], out_of_service: [], reef: "" };
  const posted = [];
  T.ctx.fetchImpl = (url, opts) => {
    if (url === "/api/sails/state" && opts.method === "POST") {
      const b = JSON.parse(opts.body);
      posted.push(b);
      const prev = T.D.App.sailState || {};
      return new Promise((res) => setImmediate(() => res({ ok: true, status: 200,
        json: () => Promise.resolve(Object.assign({}, prev, b)) })));
    }
    return Promise.reject(new Error("down"));
  };
  await Promise.all([T.ctx.toggleFlying("J1"), T.ctx.toggleFlying("A3")]);
  const last = posted[posted.length - 1];
  ok(last.flying.indexOf("J1") >= 0 && last.flying.indexOf("A3") >= 0,
    "second tap lost the first sail: " + JSON.stringify(posted));
  ok(T.D.App.sailState.flying.length === 2, "state after both taps: " + JSON.stringify(T.D.App.sailState));
});
test("#56 a stalled sail POST can't hold the queue; the next tap builds on the re-read state", async () => {
  const T = load();
  T.D.App.sailState = { flying: [], out_of_service: [], reef: "" };
  const posted = [];
  let first = true;
  T.ctx.fetchImpl = (url, opts) => {
    if (url === "/api/sails/state" && opts.method === "POST") {
      posted.push(JSON.parse(opts.body));
      if (first) {                       // the first POST stalls until its deadline aborts it
        first = false;
        return new Promise((res, rej) => opts.signal.addEventListener("abort", () => rej(new Error("aborted"))));
      }
      return json(Object.assign({}, T.D.App.sailState, JSON.parse(opts.body)));
    }
    if (url === "/api/sails/state") return json({ flying: ["J1"], out_of_service: [], reef: "" });   // it did land
    return Promise.reject(new Error("down"));
  };
  const a = T.ctx.toggleFlying("J1"), b = T.ctx.toggleFlying("A3");
  await flush(); await flush();
  ok(posted.length === 1, "second tap sent while the first was pending");
  T.tick(9000); T.fire();                // past the POST deadline
  await a; await b;
  ok(posted.length === 2, "the queue stayed blocked after a stalled POST: " + JSON.stringify(posted));
  const last = posted[1].flying || [];
  ok(last.indexOf("J1") >= 0 && last.indexOf("A3") >= 0, "second tap didn't build on the re-read state: " + JSON.stringify(posted[1]));
  ok(T.D.App.sailQ === null, "queue not released");
});
test("#56 a tap whose answer and re-read both fail drops the queued taps instead of guessing", async () => {
  const T = load();
  T.D.App.sailState = { flying: [], out_of_service: [], reef: "" };
  const posted = [];
  T.ctx.fetchImpl = (url, opts) => {
    if (url === "/api/sails/state" && opts.method === "POST") { posted.push(JSON.parse(opts.body)); return Promise.reject(new Error("lost")); }
    return Promise.reject(new Error("down"));
  };
  await Promise.all([T.ctx.toggleFlying("J1"), T.ctx.toggleFlying("A3")]);
  ok(posted.length === 1, "a queued tap was sent built on unknown state: " + JSON.stringify(posted));
  ok(T.D.App.sailQ === null, "queue not released");
  // a later tap, still with no way to read the state, is dropped too ...
  await T.ctx.toggleFlying("S1");
  ok(posted.length === 1, "a later tap was sent built on unknown state: " + JSON.stringify(posted));
  // ... and once a read works, it builds on what the engine really has
  T.ctx.fetchImpl = (url, opts) => {
    if (url === "/api/sails/state" && opts.method === "POST") { posted.push(JSON.parse(opts.body)); return json(JSON.parse(opts.body)); }
    if (url === "/api/sails/state") return json({ flying: ["J1"], out_of_service: [], reef: "" });
    return Promise.reject(new Error("down"));
  };
  await T.ctx.toggleFlying("A3");
  const last = posted[posted.length - 1].flying;
  ok(last.indexOf("J1") >= 0 && last.indexOf("A3") >= 0, "tap after recovery: " + JSON.stringify(last));
});
test("#56 a sail-state read started during a tap never overwrites it", async () => {
  const T = load();
  T.D.App.sailState = { flying: [], out_of_service: [], reef: "" };
  let releaseGet = null;
  T.ctx.fetchImpl = (url, opts) => {
    if (url === "/api/sails/state" && opts.method === "POST")
      return new Promise((res) => setImmediate(() => res({ ok: true, status: 200, json: () => Promise.resolve({ flying: ["J1"], out_of_service: [], reef: "" }) })));
    if (url === "/api/sails/state") return new Promise((res) => { releaseGet = () => res({ ok: true, status: 200, json: () => Promise.resolve({ flying: [], out_of_service: [], reef: "" }) }); });
    return Promise.reject(new Error("down"));
  };
  const tap = T.ctx.toggleFlying("J1");
  const get = T.D.fetchSailState();      // started while the POST is in flight
  await tap;
  if (releaseGet) releaseGet();
  await get;
  ok((T.D.App.sailState.flying || []).indexOf("J1") >= 0, "an old read overwrote the tap: " + JSON.stringify(T.D.App.sailState));
});
test("#56 a sail-state read in flight during a tap does not undo the tap", async () => {
  const T = load();
  T.D.App.sailState = { flying: [], out_of_service: [], reef: "" };
  let releaseGet;
  T.ctx.fetchImpl = (url, opts) => {
    if (url === "/api/sails/state" && opts.method === "POST")
      return json(Object.assign({}, T.D.App.sailState, JSON.parse(opts.body)));
    if (url === "/api/sails/state") return new Promise((res) => { releaseGet = () => res({ ok: true, status: 200, json: () => Promise.resolve({ flying: [], out_of_service: [], reef: "" }) }); });
    return Promise.reject(new Error("down"));
  };
  const get = T.D.fetchSailState();
  await T.ctx.toggleFlying("J1");
  releaseGet();
  await get;
  ok((T.D.App.sailState.flying || []).indexOf("J1") >= 0, "the old read overwrote the tap: " + JSON.stringify(T.D.App.sailState));
});

/* ---------------- #184-5 ---------------- */
const COURSE = (names) => ({ available: true, marks: names.map((n, i) => ({ name: n, lat: 45 + i * 0.1, lon: -82 + i * 0.1 })) });
/* the range and bearing the engine would send from nav.position to the course's next mark
   (vps/agent/app/navigator.py: haversine R = 3440.065 nm, initial great-circle bearing, rounded) */
function aim(nav, course) {
  const m = course.marks[nav.next_mark.index], r = Math.PI / 180, p = nav.position;
  const p1 = p.lat * r, p2 = m.lat * r, dl = (m.lon - p.lon) * r;
  const h = Math.sin((p2 - p1) / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
  const d = 3440.065 * 2 * Math.asin(Math.min(1, Math.sqrt(h)));
  const b = (Math.atan2(Math.sin(dl) * Math.cos(p2), Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl)) / r + 360) % 360;
  nav.next_mark.distance_nm = Math.round(d * 100) / 100;
  nav.next_mark.bearing_deg = Math.round(b * 10) / 10;
  return nav;
}
test("#184-5 the course map follows a course pushed mid-day", async () => {
  const T = load();
  T.ctx.fetchImpl = () => json(COURSE(["Start", "A", "Finish"]));
  await T.D.fetchCourse();
  T.ctx.fetchImpl = () => json(COURSE(["Start", "B", "C", "Finish"]));
  await T.D.fetchCourse();
  ok(T.D.App.courseMap.marks[1].name === "B", "still the first course: " + T.D.App.courseMap.marks.map((m) => m.name));
  T.ctx.fetchImpl = () => Promise.reject(new Error("down"));
  await T.D.fetchCourse();
  ok(T.D.App.courseMap && T.D.App.courseMap.marks.length === 4, "a failed read dropped the map");
});
test("#184-5 a next-mark index past the course's marks doesn't break the map", () => {
  const T = load();
  T.D.App.courseMap = COURSE(["Start", "A", "Finish"]);
  T.D.App.nav = { position: { lat: 45.05, lon: -81.95 }, next_mark: { index: 5, name: "Mark 6", distance_nm: 3.2, bearing_deg: 90 } };
  let html;
  try { html = T.D.courseMapHtml(); } catch (e) { throw new Error("courseMapHtml threw: " + e.message); }
  // #552: an index past these marks is another course than the one drawn: the map stays, says so,
  // and draws no next-mark line or laylines to a wrong mark
  ok(/svg/.test(html) && /Course changed/.test(html) && !/rc-tomark|ll-/.test(html), "map missing or wrong-course line drawn");
});

/* ---------------- #444 the course map across 180° ---------------- */
test("#444 a course across 180° draws as one piece, the same as the course moved to 0°", () => {
  const draw = (lon0) => {
    const T = load();
    const w = (x) => ((x + 180) % 360 + 360) % 360 - 180;   // as the engine sends them: -180..180
    T.D.App.courseMap = { available: true, marks: [
      { name: "Start", lat: 10, lon: w(lon0 - 0.1) }, { name: "Top", lat: 10.15, lon: w(lon0 + 0.1) },
      { name: "Finish", lat: 10, lon: w(lon0 - 0.08) }] };
    T.D.App.pbTrack = { variant: "v", points: [{ lat: 10, lon: w(lon0 - 0.1) }, { lat: 10.08, lon: w(lon0 + 0.05) },
      { lat: 10.15, lon: w(lon0 + 0.1) }] };
    T.D.App.pbTrackSig = T.D.courseSig(T.D.App.courseMap);
    T.D.App.nav = aim({ position: { lat: 10.05, lon: w(lon0 + 0.02) },
      next_mark: { index: 1, name: "Top", distance_nm: 6, bearing_deg: 40 } }, T.D.App.courseMap);
    return T.D.courseMapHtml();
  };
  const at0 = draw(0), at180 = draw(180);
  ok(/svg/.test(at180) && /rc-plan/.test(at180), "no map or no plan line");
  ok(at180 === at0, "the map across 180° differs from the same course at 0°");
});

/* ---------------- #390 laylines on the course map ---------------- */
const LAY390 = { starboard_from_mark: 135, port_from_mark: 225,
  bounds: { window_min: 10, starboard_from_mark: [127, 143], port_from_mark: [217, 233] },
  current: { set_deg: 90, drift_kn: 1.2 }, ground: { starboard_from_mark: 142.6, port_from_mark: 231 } };
test("#390 the course map draws the fan, the plain and the current laylines into the next mark, with a legend", () => {
  const T = load();
  T.D.App.courseMap = COURSE(["Start", "Top", "Finish"]);
  T.D.App.nav = aim({ position: { lat: 45.0, lon: -81.95 }, leg: { type: "beat", laylines: LAY390 },
    next_mark: { index: 1, name: "Top", distance_nm: 2, bearing_deg: 0 } }, T.D.App.courseMap);
  const h = T.D.courseMapHtml();
  ok((h.match(/ll-fan/g) || []).length === 2 && (h.match(/ll-plain/g) || []).length === 2 &&
     (h.match(/ll-ground/g) || []).length === 2, "laylines missing: " + h);
  ok(/Solid = with current \(1\.2 kn to 090°\)/.test(h), "legend missing");
  T.D.App.nav.leg = { type: "reach", laylines: null };
  ok(!/ll-/.test(T.D.courseMapHtml()), "laylines on a reach");
});
test("#390 the laylines across 180° draw the same as the course at 0°", () => {
  const draw = (lon0) => {
    const T = load();
    const w = (x) => ((x + 180) % 360 + 360) % 360 - 180;
    T.D.App.courseMap = { available: true, marks: [
      { name: "Start", lat: 10, lon: w(lon0 - 0.1) }, { name: "Top", lat: 10.15, lon: w(lon0 + 0.1) }] };
    T.D.App.nav = aim({ position: { lat: 10.05, lon: w(lon0 + 0.02) }, leg: { type: "beat", laylines: LAY390 },
      next_mark: { index: 1, name: "Top", distance_nm: 6, bearing_deg: 40 } }, T.D.App.courseMap);
    return T.D.courseMapHtml();
  };
  const at0 = draw(0), at180 = draw(180);
  ok(/ll-fan/.test(at180) && at180 === at0, "laylines across 180° differ from the same course at 0°");
});

/* ---------------- #246 navigator Start / Undo / pick ---------------- */
const WL = Object.assign(COURSE(["Start", "Windward", "Leeward", "Windward", "Finish"]), { route: "wl" });
const NAVR = (progress, index) => ({ available: true, route: "wl", progress: progress,
  next_mark: { index: index, name: "Windward", distance_nm: 0.4, bearing_deg: 10 } });
test("#246 no controls where the engine can't change marks (cloud: progress null)", () => {
  const T = load();
  T.D.App.courseMap = WL;
  T.D.App.nav = NAVR(null, 1);
  ok(T.D.navControlsHtml() === "", "controls shown without progress");
});
test("#246 Start, Undo and the mark picker on the navigator card; lap 2 is its own mark", () => {
  const T = load();
  T.D.App.courseMap = WL;
  T.D.App.nav = NAVR({ can_undo: false }, 3);
  const h = T.D.navControlsHtml();
  ok(/>Start</.test(h), "no Start: " + h);
  ok(/data-nav="undo" disabled>Undo last mark</.test(h), "Undo not disabled with nothing to undo: " + h);
  ok(/<option value="3" selected>4\. Windward<\/option>/.test(h), "lap 2's Windward not picked: " + h);
  T.D.App.nav = NAVR({ can_undo: true }, 1);
  ok(/data-nav="undo">Undo last mark</.test(T.D.navControlsHtml()), "Undo disabled with something to undo");
});
test("#246 Start takes two taps; Undo and a pick post to the engine", async () => {
  const T = load();
  T.D.App.courseMap = WL;
  T.D.App.nav = NAVR({ can_undo: true }, 1);
  T.ctx.fetchImpl = (url) => json(url.indexOf("/navigator/") >= 0 ? { ok: true, index: 0, next_mark: "Start" } : NAVR({ can_undo: true }, 0));
  await T.D.navAction("start");
  ok(!T.ctx.fetchLog.some((f) => /navigator\/start/.test(f.url)), "one tap started a new run");
  ok(/Tap again to start/.test(T.D.navControlsHtml()), "first tap doesn't ask for the second");
  await T.D.navAction("start");
  ok(T.ctx.fetchLog.some((f) => /\/navigator\/start$/.test(f.url) && f.opts.method === "POST"), "second tap didn't post Start");
  ok(/Next mark: Start/.test(T.D.navControlsHtml()), "no confirmation line");
  await T.D.navAction("undo");
  ok(T.ctx.fetchLog.some((f) => /\/navigator\/undo$/.test(f.url) && f.opts.method === "POST"), "Undo didn't post");
  await T.D.navAction("mark", 3);
  const m = T.ctx.fetchLog.find((f) => /\/navigator\/mark$/.test(f.url));
  ok(m && JSON.parse(m.opts.body).index === 3, "pick didn't post index 3");
});

/* ---------------- #40 settling ---------------- */
const SETTLING = Object.assign({}, SEL, { settling: { to_value: "Switch to Plan B", to_status: "act",
  to_action: "switch", why: "Lasting right shift.", held_s: 45, need_s: 120 } });
test("#40 the selector banner and PLAYBOOK tile show a settling change", () => {
  const T = load();
  T.D.App.selector = SETTLING;
  const html = T.D.selectorHtml();
  ok(/May switch\. Confirming: 0:45 of 2:00\./.test(html), "banner: " + html);
  ok(/Switch to Plan B/.test(html), "banner doesn't say what it moves to");
  ok(/HOLD/.test(html), "the call on screen must stay the held one");
  const tile = T.D.BUILD.playbook({});
  ok(/may switch/.test(tile.sub), "tile sub: " + tile.sub);
  ok(tile.status === "ok", "tile status must stay the held call's: " + tile.status);
  T.D.App.selector = SEL;
  ok(!/sr-settle/.test(T.D.selectorHtml()) && !/may /.test(T.D.BUILD.playbook({}).sub), "settling shown with no settle");
});

/* ---------------- #95 ---------------- */
test("#95 G14/G52 provenance table: lat/lon labels, rounded per unit, kts", () => {
  const T = load();
  T.D.App.health = { available: true, provenance: { channels: {
    lat: { value: 45.123456, unit: "°", device: "GPS24" }, lon: { value: -82.654321, unit: "°", device: "GPS24" },
    tws: { value: 12.123, unit: "kn", device: "Orca" }, bank_voltage: { value: 12.6789, unit: "V", device: "BMV" },
    twd: { value: 213.456, unit: "°", device: "Orca" } } } };
  const h = T.D.provenanceTableHtml();
  ok(/>lat</.test(h) && />lon</.test(h), "lat/lon both labelled position");
  ok(/45° 7\.407′ N/.test(h) && /82° 39\.259′ W/.test(h), "position not in degrees and minutes (#583): " + h);
  ok(/12\.1 kts/.test(h) && !/ kn</.test(h), "speed not in kts: " + h);
  ok(/12\.68 V/.test(h) && /213°T/.test(h), "volts/degrees not rounded, or TWD not marked true: " + h);
  ok(/prov-tab/.test(h), "no fixed-column class");
});
test("#95 G53 the trend chart's 'now' label is anchored at its end", () => {
  const T = load();
  const s = T.now() / 1000;
  const hist = []; for (let i = 0; i <= 210; i += 5) hist.push({ t: s - i * 60, tws: 10 + (i % 3), twd: 200 });
  hist.reverse();
  const html = T.D.twsTrendTile(hist);
  ok(/class="tt-lab tt-end"[^>]*>now</.test(html), "now label: " + (html.match(/<span[^>]*>now</) || ["missing"])[0]);
});
test("#95 G55 a hidden coach line is hidden", () => {
  const css = fs.readFileSync(path.join(DIR, "dashboard.css"), "utf8");
  ok(/\.coach-line\[hidden\][^{}]*\{\s*display:\s*none/.test(css),
    "no .coach-line[hidden] { display:none } rule");
});
test("#95 G56 crew energy reads as a percent", () => {
  const T = load();
  const t = T.D.BUILD.charge({ fatigue: { available: true, index: 23, level: "fresh" }, watch: null });
  ok(/^77%/.test(t.value), "value: " + t.value);
});

/* ---------------- #185-4 N2K address drift in the DATA tile ---------------- */
test("#185-4 a sensor missing from the bus (its address re-claimed) shows on the DATA tile", () => {
  const reason = "GPS24xd-NMEA2000 not found, n2k-socketcan.3 is now GST10";
  const t = dataTile({ available: true, status: "warn", flags: [reason], notes: [], reason: reason,
    provenance: { checks: { n2k_addresses: { status: "warn", reason: reason } }, channels: {} } });
  ok(t.status === "watch", "status " + t.status);
  ok(t.value === "Sensor missing" && /sensors? live/.test(t.sub), "face " + t.value + " sub: " + t.sub);   // the problem on the face
  ok(t.why.indexOf(reason) >= 0, "why: " + t.why);
});
test("#185-4 a sensor that moved and was followed is a note, not a warning", () => {
  const note = "GPS24xd-NMEA2000 moved to n2k-socketcan.20, still used";
  const t = dataTile({ available: true, status: "ok", flags: [], notes: [note], reason: "instruments agree",
    provenance: { checks: { n2k_addresses: { status: "ok", note: note } }, channels: {} } });
  ok(t.status === "ok" && !/sensor missing/i.test(t.sub + t.value) && / live$/.test(t.value), "status " + t.status + " face " + t.value + " sub " + t.sub);
  ok(t.why.indexOf(note) >= 0, "why: " + t.why);
});

/* ---------------- FLEET: no lead claimed without a ranking ---------------- */
function fleetTile(fl) { return load().D.BUILD.ais({ fleet: Object.assign({ available: true }, fl) }); }
test("FLEET: us unranked (no own rating, #271) shows the gap note, never 'Leading'", () => {
  const t = fleetTile({ gaps: ["own rating missing, no corrected gaps"],
    own_rank: { overall: null, of: 0, division: null, division_of: 1, unranked: 2 },
    standings: [{ boat: "Rival", dtf_nm: 4 }, { boat: "US", source: "own", dtf_nm: 5 }] });
  ok(!/Leading/.test(t.consider), "consider: " + t.consider);
  ok(/own rating missing/.test(t.consider) && /own rating missing/.test(t.sub), "consider: " + t.consider + " / sub: " + t.sub);
  ok(t.value === "—", "value: " + t.value);
});
test("FLEET: only us ranked (no SOG, no rival gaps) is not a lead and not '1st of 1'", () => {
  const t = fleetTile({ own_rank: { overall: 1, of: 1, division: 1, division_of: 1, unranked: 3 },
    standings: [{ boat: "US", source: "own", rank: 1, corrected_delta_s: 0 }, { boat: "Rival", dtf_nm: 4 }] });
  ok(!/Leading/.test(t.consider), "consider: " + t.consider);
  ok(t.value === "—", "value: " + t.value);
});
test("FLEET: a real lead still says so", () => {
  const t = fleetTile({ own_rank: { overall: 1, of: 2, division: 1, division_of: 2, unranked: 0 },
    standings: [{ boat: "US", source: "own", rank: 1, corrected_delta_s: 0 },
                { boat: "Rival", rank: 2, corrected_delta_s: 600 }] });
  ok(/Leading on corrected/.test(t.consider), "consider: " + t.consider);
});

/* ---------------- #247 per-channel stale limits ---------------- */
test("#247 a dead depth with every other sensor fresh turns the DATA tile, with a chip", () => {
  const g = [{ group: "depth", label: "Depth", channels: ["depth"], age_s: 20, severity: "warn" }];
  const t = dataTile({ available: true, status: "ok", flags: [], notes: [], reason: "ok" },
    { conditions: { available: true, dead_groups: g } });
  ok(t.status === "watch", "status " + t.status);
  ok(t.value === "Depth 20s old", "face: " + t.value);
  ok(/Depth: no reading for 20s/.test(t.why) && /Don't trust depth/.test(t.consider), t.why + " | " + t.consider);
  const d = dataTile({ available: true, status: "ok", flags: [], notes: [], reason: "ok" },
    { conditions: { available: true, dead_groups: [Object.assign({}, g[0], { age_s: 90, severity: "danger" })] } });
  ok(d.status === "act", "past 60 s: " + d.status);
});
test("#247 dead wind: the last number stays with a red age, no trend call", () => {
  const T = load();
  const t = T.D.BUILD.wind({ conditions: { available: true, tws: null, twd: null,
    raw: { tws: { value: 12, age_s: 20, state: "dead" }, twd: { value: 220, age_s: 20, state: "dead" } } } });
  ok(t.status === "watch" && /age-dead/.test(t.value) && /20s old/.test(t.value), JSON.stringify(t));
  ok(/12 kts/.test(t.value), "the last number is gone: " + t.value);
  ok(/no fresh wind/.test(t.sub), "sub: " + t.sub);
});
test("#247 wind silent over 30 min (gone from raw): no number, no 'Steady' advice", () => {
  const T = load();
  const t = T.D.BUILD.wind({ conditions: { available: true, tws: null, twd: null, raw: { depth: { value: 9, age_s: 1, state: "ok" } } } });
  ok(t.status === "na" && !/Steady/.test(t.consider || "") && !/kts/.test(t.value || ""), JSON.stringify(t));
});
test("#247 the provenance table keeps a reading the 5-min health read dropped, with its red age", () => {
  const T = load();
  T.D.App.health = { available: true, provenance: { channels: {
    sog: { value: 6.1, unit: "kn", age_s: 1, device: "GPS24xd" } } } };
  T.D.App.cond = { available: true, raw: { sog: { value: 6.1, age_s: 1, state: "ok" },
    depth: { value: 12.4, age_s: 400, state: "dead" } } };
  const h = T.D.provenanceTableHtml();
  ok(/12.4 m/.test(h) && /age-dead">400 s/.test(h), h);
});
test("#247 a stale bank: grey, last volts with a red age, no verdict", () => {
  const T = load();
  T.D.App.power = { available: true, status: "unknown", stale: true, volts_last: 12.31, age_s: 90,
    volts: 12.3, trend_v_per_h: -0.1, thresholds: { floor_v: 11, danger_v: 11.3 } };
  const t = T.D.BUILD.bank({});
  ok(t.status === "na" && /12.31 V/.test(t.value) && /age-dead/.test(t.value), JSON.stringify(t));
  ok(!/healthy/i.test(t.consider), "consider: " + t.consider);
});

test("bank: no hours-to-floor on the face while OK; shown on watch/act; kept in the detail", () => {
  const T = load();
  const base = { available: true, volts: 12.4, volts_min: 12.3, trend_v_per_h: -0.3, hours_to_floor: 4.7,
    charging: false, reason: "Battery 12.4 V", thresholds: { floor_v: 11, danger_v: 11.3 } };
  T.D.App.power = Object.assign({}, base, { status: "ok" });
  const okT = T.D.BUILD.bank({});
  ok(okT.status === "ok" && !/h to/.test(okT.sub), "ok sub: " + okT.sub);
  ok(/in about 4.7 h/.test(okT.why), "ok why: " + okT.why);
  for (const s of ["warn", "danger"]) {
    T.D.App.power = Object.assign({}, base, { status: s });
    const t = T.D.BUILD.bank({});
    ok(/~4.7 h to 11 V/.test(t.sub), s + " sub: " + t.sub);
  }
});

/* ---------------- #291 consumers on the per-channel table ---------------- */
test("#291 DATA tile: a source unseen past its own limit (5 s GPS aboard) is 'one stale'", () => {
  const h = { available: true, status: "ok", flags: [], notes: [], reason: "ok" };
  const t = dataTile(h, { sources: { count: 4, sources: [{ last_seen_s: 8, stale_after_s: 5 }] } });
  ok(t.status === "watch" && /one stale/.test(t.why), t.status + " | " + t.why);
  const f = dataTile(h, { sources: { count: 4, sources: [{ last_seen_s: 3, stale_after_s: 5 }] } });
  ok(f.status === "ok" && !/one stale/.test(f.why), f.status + " | " + f.why);
  const old = dataTile(h, { sources: { count: 4, sources: [{ last_seen_s: 30 }] } });
  ok(old.status === "ok", "an engine without stale_after_s keeps 45 s: " + old.status);
});
test("#291 FORECAST 'Now': no cached wind once /conditions wind is gone", () => {
  const T = load();
  const now = T.now() / 1000;
  T.D.App.windHist = [{ t: now - 25, tws: 11, twd: 230 }];
  T.D.App.seriesHist = [{ t: now - 25, tws: 11, twd: 230 }];
  const fc = { available: true, hours: [{ in_h: 1, tws: 12, twd: 235 }, { in_h: 2, tws: 13, twd: 240 }] };
  const t = T.D.BUILD.forecast({ forecast: fc, conditions: { available: true, tws: null, twd: null } });
  ok(/no wind reading/.test(t.rows[0].cols[0]), "Now row: " + JSON.stringify(t.rows[0]));
  const l = T.D.BUILD.forecast({ forecast: fc, conditions: { available: true, tws: 9, twd: 200 } });
  ok(/9/.test(l.rows[0].cols[0]), "live Now row: " + JSON.stringify(l.rows[0]));
});

/* ---------------- #295 the Orin's load shed ---------------- */
test("#295 shedding: one plain line under the top bar; the Re-route offer sees the level", async () => {
  const T = load();
  T.ctx.fetchImpl = (url) => (url === "/copilot/health"
    ? json({ status: "ok", shed: { level: 3, guard: "on", cause: "memory", paused: ["narration", "plume", "reroute"] } })
    : Promise.reject(new Error("down")));
  await T.D.fetchCopilotHealth();
  const el = T.ctx.document.getElementById("shedWarn");
  ok(el.hidden === false && el.textContent === "GPU low on memory. Full Boat Agent notes, forecast updates, re-route paused.",
    "line: " + el.hidden + " " + el.textContent);
  T.D.App.rtPress = { phase: "paused", engine: "orin", at: T.now() - 1000, armAt: 0, until: T.now() + 60000,
    detail: "Re-route paused: GPU low on memory." };
  T.D.App.cpHealthAt = T.now();
  ok(T.D.rerouteView().button.engine === "pi", "the Pi offer stays while level 3");
  T.ctx.fetchImpl = (url) => (url === "/copilot/health"
    ? json({ status: "ok", shed: { level: 0, guard: "on", cause: null, paused: [] } })
    : Promise.reject(new Error("down")));
  T.tick(1000);
  await T.D.fetchCopilotHealth();
  ok(el.hidden === true && el.textContent === "", "level 0 hides it");
  ok(T.D.rerouteView().button.engine === "orin", "back to the Orin once the shed clears");
});
test("#295 a health read asked before the press doesn't end the Pi offer", async () => {
  const T = load();
  let answer;
  T.ctx.fetchImpl = (url) => (url === "/copilot/health"
    ? new Promise((res) => { answer = () => res({ ok: true, status: 200, json: () => Promise.resolve(
      { shed: { level: 0, guard: "on" } }) }); })
    : Promise.reject(new Error("down")));
  const p = T.D.fetchCopilotHealth();
  T.tick(500);
  T.D.App.rtPress = { phase: "paused", engine: "orin", at: T.now(), armAt: 0, until: T.now() + 60000,
    detail: "Re-route paused: GPU low on memory." };
  T.tick(500);
  answer(); await p;
  ok(T.D.rerouteView().button.engine === "pi", "an older read ended the offer");
});
test("#295 overlapping health polls: an older one finishing late doesn't hide the line", async () => {
  const T = load();
  let failOld;
  T.ctx.fetchImpl = () => new Promise((res, rej) => { failOld = () => rej(new Error("timeout")); });
  const a = T.D.fetchCopilotHealth();
  T.tick(15000);
  T.ctx.fetchImpl = () => json({ shed: { level: 3, guard: "on", cause: "heat" } });
  await T.D.fetchCopilotHealth();
  failOld(); await a;
  const el = T.ctx.document.getElementById("shedWarn");
  ok(el.hidden === false && el.textContent === "GPU hot. Full Boat Agent notes, forecast updates, re-route paused.", "line: " + el.textContent);
});
test("#295 no Orin / no copilot (any boat): no line, no error", async () => {
  const T = load();
  T.D.App.rr = { orin: { reachable: false }, pi: {} }; T.D.App.rrAt = T.now();   // the Pi answers (#560)
  for (const impl of [() => Promise.reject(new Error("no route to host")),
    () => Promise.resolve({ ok: false, status: 502, json: () => Promise.resolve({}) })]) {
    T.ctx.fetchImpl = impl;
    await T.D.fetchCopilotHealth();
    const el = T.ctx.document.getElementById("shedWarn");
    ok(el.hidden === true && el.textContent === "", "a line with no copilot: " + el.textContent);
    ok(T.D.App.cpHealth === null, "held a health read with no copilot");
    ok(T.D.rerouteView().button.label === "Re-route now", "button changed with no copilot");
  }
});

/* ---------------- #312 ---------------- */
test("#312 auto day/night follows the live fix, else the course's first mark — no fixed venue", () => {
  const T = load();
  T.set(Date.UTC(2027, 5, 21, 12, 0));              // 12:00 UTC: London noon, Sydney 22:00
  const A = T.D.App;
  A.theme = "auto";
  ok(T.D.sunElevation(51.5, -0.1, new Date(T.now())) > 55, "London noon sun too low");
  A.nav = { position: { lat: -33.86, lon: 151.2 } };
  ok(T.D.resolveTheme() === "night", "Sydney at 22:00 was day");
  A.nav = { position: { lat: 51.5, lon: -0.1 } };
  ok(T.D.resolveTheme() === "day", "London at noon was night");
  A.nav = { position: { lat: null, lon: null } };    // no fix
  A.courseFirst = { lat: -33.86, lon: 151.2 };
  ok(T.D.resolveTheme() === "night", "fallback to the first mark not used");
  A.courseFirst = null;
  const r = T.D.resolveTheme();
  ok(r === "day" || r === "night", "no position at all: " + r);
});

/* ---------------- #305: the sails bar is this boat's ---------------- */
test("#305 the sails bar lists the boat's sails; an explicit [] clears another boat's", async () => {
  const T = load();
  pollAnswers(T, { conditions: COND, sail: { available: false, sails: [{ name: "G1" }, { name: "A2" }] } });
  await T.D.poll();
  ok(T.D.sailsInv().join() === "G1,A2", "first boat's sails: " + T.D.sailsInv().join());
  pollAnswers(T, { conditions: COND, sail: { available: false, sails: [] } });
  await T.D.poll();
  ok(T.D.sailsInv().length === 0, "a boat with no sails kept the last boat's: " + T.D.sailsInv().join());
  pollAnswers(T, { conditions: COND, sail: { available: false, sails: [{ name: "J1" }] } });
  await T.D.poll();
  pollAnswers(T, { conditions: COND, sail: { available: false, note: "Sail advice withheld" } });
  await T.D.poll();
  ok(T.D.sailsInv().join() === "J1", "an answer with no sails field must keep the list: " + T.D.sailsInv().join());
});
test("#305 any sail name the boat uses gets a button (spaces, long names), built as DOM", async () => {
  const T = load();
  const long = "HEAVY WEATHER JIB NUMBER FOUR";
  pollAnswers(T, { conditions: COND, sail: { available: false, sails: [{ name: "BIG RED" }, { name: long }, { name: "<b>X'" }] } });
  await T.D.poll();
  ok(T.D.sailsInv().join("|") === "BIG RED|" + long + "|<b>X'", "names dropped: " + T.D.sailsInv().join("|"));
  let tapped = null;
  const b = T.D.sailButton("sb-chip", "BIG RED", "Tap = hoist the BIG RED", () => { tapped = "BIG RED"; });
  ok(b.textContent === "BIG RED" && b.className === "sb-chip", "the button carries the name as text");
  const src = require("node:fs").readFileSync(require("node:path").join(DIR, "dashboard.js"), "utf8");
  ok(!/onclick="toggle(Flying|Gear)\(/.test(src), "sail buttons must not be inline-HTML onclick strings");
  ok(tapped === null, "no tap yet");
});
/* ---------------- #501: the race-locked sail chart lights the sail buttons ---------------- */
const SQ = (a0, a1, t0, t1) => [[a0, t0], [a0, t1], [a1, t1], [a1, t0]];
const SCV = (over) => Object.assign({ available: true, label: "Chart v3 · locked for Race 1",
  chart: { version: 3, sails: [{ name: "J1", color: "#4f6bed", polygon: SQ(30, 90, 0, 10) },
    { name: "J2", color: "#3fbf5f", polygon: SQ(30, 90, 8, 16) }, { name: "J3", color: "#36b9d6", polygon: SQ(30, 90, 16, 24) }] },
  wind: { tws: 20, twa: 45, live: true }, flying: ["J2"],
  advice: { line: "J2 is out of range here. Chart says J3.", level: "warn", lit: ["J3"], set: "J2" } }, over || {});
function sailsBar(T) {
  const got = {};
  ["sbChips", "scChips"].forEach((id) => { T.ctx.document.getElementById(id).replaceChildren = (...kids) => { got[id] = kids; }; });
  T.D.App.src = "live";
  T.D.App.sailList = ["J1", "J2", "J3", "MAIN"];
  T.D.App.sailState = { flying: ["J2"] };
  T.D.renderSailsBar();
  return { chips: (got.sbChips || []).map((b) => b.className), note: T.ctx.document.getElementById("sbNote"),
    chart: T.ctx.document.getElementById("sbChart") };
}
test("#501 no chart aboard: the sail buttons are exactly as before, no CHART button", () => {
  const T = load();
  let r = sailsBar(T);
  ok(r.chips.join() === "sb-chip,sb-chip on,sb-chip,sb-chip", "chips: " + r.chips.join());
  ok(r.chart.hidden === true, "CHART button shown with no chart");
  ok(r.note.textContent === "flying J2", "note: " + r.note.textContent);
  T.D.App.sc = { available: false, note: "No sail chart aboard." }; T.D.App.scAt = T.now();
  r = sailsBar(T);
  ok(r.chips.join() === "sb-chip,sb-chip on,sb-chip,sb-chip" && r.chart.hidden === true, "available:false changed the bar");
});
test("#501 a locked chart: in-range sails lit, the rest dimmed, every one still a button; amber advice", () => {
  const T = load();
  T.D.App.sc = SCV(); T.D.App.scAt = T.now();
  const r = sailsBar(T);
  ok(r.chips.join() === "sb-chip dim,sb-chip on dim,sb-chip lit,sb-chip", "chips: " + r.chips.join());
  ok(r.chart.hidden === false, "CHART button hidden with a chart aboard");
  ok(r.note.textContent === "J2 is out of range here. Chart says J3.", "note: " + r.note.textContent);
  ok(/sc-note warn/.test(r.note.className), "advice not amber: " + r.note.className);
});
test("#501 an old chart answer reads as no live wind: grey line, buttons not judged", () => {
  const T = load();
  T.D.App.sc = SCV(); T.D.App.scAt = T.now();
  T.tick(25000);
  const r = sailsBar(T);
  ok(r.chips.join() === "sb-chip,sb-chip on,sb-chip,sb-chip", "chips judged on old wind: " + r.chips.join());
  ok(r.note.textContent === "No live wind" && /none/.test(r.note.className), "note: " + r.note.textContent);
});
test("#501 the chart is read from /sail/chart; a failed read keeps the last answer", async () => {
  const T = load();
  T.D.App.src = "live";
  pollAnswers(T, { "sail/chart": SCV() });
  await T.D.fetchSailChart();
  ok(T.ctx.fetchLog.some((f) => f.url === "/api/sail/chart"), "no GET /api/sail/chart");
  ok(T.D.App.sc && T.D.App.sc.label === "Chart v3 · locked for Race 1", "answer not kept");
  pollAnswers(T, {});
  await T.D.fetchSailChart();
  ok(T.D.App.sc && T.D.App.sc.available, "a failed read dropped the chart");
});

test("#335 another boat sailed: the PLAYS block says the playbook is whose, plays off", () => {
  const T = load();
  T.D.App.plays = { available: false, plays_off: true, note: "The race plan is for C4. What-ifs off." };
  const h = T.D.playsHtml();
  ok(h.includes("WHAT-IFS") && h.includes("The race plan is for C4. What-ifs off."), "what-ifs-off note missing: " + h);
  ok(!h.includes("READY") && !h.includes("Watching"), "no what-ifs may show: " + h);
  T.D.App.plays = { available: false, note: "No gameplan loaded." };
  ok(T.D.playsHtml() === "", "no playbook: the block stays hidden, as before");
  T.D.App.plays = { available: true, n_plays: 2, plays: [], watchlist: [], sail_state: {} };
  ok(T.D.playsHtml().includes("No what-ifs close. Watching 2."), "same boat: what-ifs as before");
});

test("#575 what-if panel words: a watchlist with nothing ready reads right; a broken sail can trigger", () => {
  const T = load();
  const W = { name: "Gear loss", closeness: 0.7, nearest_gap: {} };
  T.D.App.plays = { available: true, n_plays: 3, plays: [], watchlist: [W], sail_state: {} };
  const h = T.D.playsHtml();
  ok(h.includes("None ready.") && h.includes("CLOSE TO KICKING IN"), "watchlist words: " + h);
  ok(!h.includes("No what-ifs close"), "says none close right above the close ones: " + h);
  T.D.App.plays = { available: true, n_plays: 3, plays: [], watchlist: [], sail_state: { out_of_service: ["J1"] } };
  const g = T.D.playsHtml();
  ok(!/what-ifs are ready/i.test(g), "a broken sail does not make what-ifs ready: " + g);
  ok(g.includes("Broken sail can trigger gear-loss what-ifs."), "broken-sail words: " + g);
});

/* #314: the console's storage keys moved from "sr33.dash.*" to "c4.dash.*". */
function mapStorage(init) {
  const m = new Map(Object.entries(init || {}));
  return { m: m, getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: (k) => { m.delete(k); } };
}
test("#314 an old storage key is carried over (theme, sound, device), the old key stays", () => {
  const local = mapStorage({ "sr33.dash.theme": "night", "sr33.dash.device": "Nav iPad" });
  const T = load(local);
  ok(T.D.App.theme === "night", "the iPad keeps its theme across the deploy: " + T.D.App.theme);
  ok(local.m.get("c4.dash.theme") === "night", "copied to the new key");
  ok(local.m.get("sr33.dash.theme") === "night", "the old key is left for a rollback");
  ok(T.D.store.get("device") === "Nav iPad", "the device name carries over");
  ok(local.m.get("c4.dash.device") === "Nav iPad", "device copied to the new key");
});
test("#314 the new key wins when both exist; writes go to the new key only", () => {
  const local = mapStorage({ "sr33.dash.theme": "night", "c4.dash.theme": "day" });
  const T = load(local);
  ok(T.D.App.theme === "day", "new key must win: " + T.D.App.theme);
  T.D.store.set("sound", "on");
  ok(local.m.get("c4.dash.sound") === "on" && !local.m.has("sr33.dash.sound"), "write to the new key only");
  ok(local.m.get("sr33.dash.theme") === "night", "the old key is never written");
});
test("#314 storage that throws reads as nothing and drops writes", () => {
  const bad = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); }, removeItem() {} };
  const T = load(bad);
  ok(T.D.store.get("theme") === null && T.D.App.theme === "auto", "falls back to auto");
  T.D.store.set("theme", "day");
});
test("#314 dashboard.js names the old prefix only inside the carry-over helper", () => {
  const src = require("node:fs").readFileSync(require("node:path").join(DIR, "dashboard.js"), "utf8");
  ok((src.match(/sr33/gi) || []).length === 1, "one mention: the helper's OLD prefix");
  ok(!/localStorage\.(get|set|remove)Item\(["']/.test(src), "every access goes through the helper");
});

/* ---------------- #391 the race chart beside the tiles + data age on every tile ---------------- */
const COND391 = { available: true, tws: 12, twd: 220, heading: 30,
  raw: { tws: { value: 12, age_s: 1, state: "ok" }, twd: { value: 220, age_s: 25, state: "late" },
    twa: { value: 40, age_s: 1, state: "ok" }, lat: { value: 45, age_s: 1, state: "ok" }, lon: { value: -82, age_s: 1, state: "ok" } } };
test("#391 every tile carries its age: quiet when current, greyed '… old' when the engine calls a sensor late", async () => {
  const T = load();
  pollAnswers(T, { conditions: COND391, sail: { available: false }, navigator: { available: false } });
  await T.D.poll();
  T.tick(2000);
  const wind = T.D.tileEl("wind", T.D.App.data.tiles.wind, false).innerHTML;
  ok(/class="t-age old" data-why="sensor"[^>]*>⏱ 27 s old/.test(wind), "wind tile: " + wind.slice(0, 300));
  const sail = T.D.tileEl("sail", T.D.App.data.tiles.sail, false).innerHTML;
  ok(/class="t-dage ok"[^>]*>3 s</.test(sail), "sail tile is current: " + sail.slice(0, 300));
  const crew = T.D.tileEl("charge", T.D.App.data.tiles.charge || { status: "na" }, false).innerHTML;
  ok(!/t-dage|t-age/.test(crew) || /no data/.test(crew), "a tile with nothing should say no data or nothing");
});
test("#391 a value the link held past its bar reads '… old' (why: link)", async () => {
  const T = load();
  pollAnswers(T, { conditions: { available: true, tws: 12, twd: 220 } });
  await T.D.poll();
  T.tick(9000);
  pollAnswers(T, {});            // the next poll gets nothing: the held value ages
  await T.D.poll();
  const h = T.D.tileEl("wind", T.D.App.data.tiles.wind, false).innerHTML;
  ok(/class="t-age old" data-why="link"[^>]*>⏱ 9 s old/.test(h), "wind tile: " + h.slice(0, 300));
});
test("#391 demo tiles carry no invented age", () => {
  const T = load();
  T.D.App.src = "demo";
  ok(T.D.tileDataAge("wind", 0) === null, "demo age");
});
const RR391 = (job, old) => ({ latest: "orin", orin: { reachable: true }, pi: {}, result: { job_id: job, age_s: 120, old_course: !!old } });
const PTS391 = [{ lat: 45.03, lon: -82.01 }, { lat: 45.06, lon: -82.03 }, { lat: 45.1, lon: -82.0 }];
test("#391 the GPU's route line is read in full once per new route, never per poll", async () => {
  const T = load();
  let full = 0;
  T.ctx.fetchImpl = (url) => {
    if (url === "/api/reroute") { full++; return json({ result: { job_id: T.D.App.rr.result.job_id, points: PTS391 } }); }
    return Promise.reject(new Error("down"));
  };
  T.D.App.courseMap = COURSE(["Start", "Top", "Finish"]);
  T.D.App.nav = aim({ position: { lat: 45.0, lon: -81.95 }, next_mark: { index: 1, name: "Top", distance_nm: 2, bearing_deg: 0 } }, T.D.App.courseMap);
  T.D.App.rr = RR391("j1"); T.D.App.rrAt = T.now();
  await T.D.syncRouteLine();
  ok(full === 1 && T.D.App.rrLine && T.D.App.rrLine.points.length === 3 && T.D.App.rrLine.by === "GPU", "first read: " + full);
  await T.D.syncRouteLine(); await T.D.syncRouteLine();
  ok(full === 1, "read again for the same route: " + full);
  const inp = T.D.chartInputs("leg", 300, 200);
  ok(inp.route && inp.route.by === "GPU" && inp.route.age === "2 min ago", "route input: " + JSON.stringify(inp.route && inp.route.age));
  T.D.App.rr = RR391("j2");
  await T.D.syncRouteLine();
  ok(full === 2 && T.D.App.rrLine.id === "orin:j2", "a new route was not read");
});
test("Codex #552: a new route whose line can't be read takes the old line off (never shown under the new name)", async () => {
  const T = load();
  T.ctx.fetchImpl = (url) => (url === "/api/reroute" ? json({ result: { job_id: "j1", points: PTS391 } }) : Promise.reject(new Error("down")));
  T.D.App.rr = RR391("j1"); T.D.App.rrAt = T.now();
  await T.D.syncRouteLine();
  ok(T.D.App.rrLine && T.D.App.rrLine.id === "orin:j1", "first route");
  T.ctx.fetchImpl = () => Promise.reject(new Error("down"));
  T.D.App.rr = RR391("j2");
  await T.D.syncRouteLine();
  ok(T.D.App.rrLine === null, "j1's line still drawn as the new route: " + JSON.stringify(T.D.App.rrLine && T.D.App.rrLine.id));
  ok(T.D.chartInputs("leg", 300, 200).route === null, "chart still gets a route");
});
test("Codex #552: an older read that lands late never overwrites a newer route (generation guard)", async () => {
  const T = load();
  let release;
  T.ctx.fetchImpl = (url) => {
    if (url !== "/api/reroute") return Promise.reject(new Error("down"));
    const id = T.D.App.rr.result.job_id;
    if (id === "j1") return new Promise((res) => { release = () => res({ ok: true, status: 200, json: () => Promise.resolve({ result: { job_id: "j1", points: PTS391 } }) }); });
    return json({ result: { job_id: "j2", points: PTS391.slice(0, 2) } });
  };
  T.D.App.rr = RR391("j1"); T.D.App.rrAt = T.now();
  const slow = T.D.syncRouteLine();          // j1's read hangs
  await flush();
  T.D.App.rr = RR391("j2");
  await T.D.syncRouteLine();                // j2's read lands first
  ok(T.D.App.rrLine && T.D.App.rrLine.id === "orin:j2", "j2 not drawn");
  release(); await slow; await flush();
  ok(T.D.App.rrLine && T.D.App.rrLine.id === "orin:j2" && T.D.App.rrLine.points.length === 2, "the late j1 read overwrote j2: " + JSON.stringify(T.D.App.rrLine && T.D.App.rrLine.id));
});
test("Codex #552: the boat points TRUE: true heading, else COG (a magnetic heading is never drawn as true)", () => {
  const T = load();
  T.D.App.cond = { available: true, heading: 30, heading_ref: "true", cog: 41 };
  ok(T.D.chartHeading() === 30, "true heading: " + T.D.chartHeading());
  T.D.App.cond = { available: true, heading: 22, heading_ref: "magnetic", cog: 41 };
  ok(T.D.chartHeading() === 41, "magnetic only: COG wanted, got " + T.D.chartHeading());
  T.D.App.cond = { available: true, heading: 22, heading_ref: "magnetic", cog: null };
  ok(T.D.chartHeading() === null, "magnetic, no COG: a dot, got " + T.D.chartHeading());
  T.D.App.cond = { available: true, heading: 22, cog: 41 };
  ok(T.D.chartHeading() === 41, "no ref (older engine): COG, got " + T.D.chartHeading());
  T.D.App.cond = { available: false, heading: 22, heading_ref: "true" };
  ok(T.D.chartHeading() === null, "no conditions");
});
test("Codex #552: 'Shoreline not shown.' has its own line, never hidden or cut, in every orientation", () => {
  const html = fs.readFileSync(path.join(DIR, "index.html"), "utf8");
  ok(/<div class="rch-noland" id="rchNoLand">Shoreline not shown\.<\/div>/.test(html), "no static notice in the chart");
  const css = fs.readFileSync(path.join(DIR, "dashboard.css"), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]*rch-noland[^{}]*)\{([^}]*)\}/g)];
  ok(rules.length >= 1, "no rule for the notice");
  for (const r of rules) ok(!/display\s*:\s*none|nowrap|ellipsis|visibility\s*:\s*hidden/.test(r[2]), "the notice can hide or cut: " + r[0]);
});
test("Codex #552: navigator and course from different courses: no next-mark line, laylines or route; /course read at once", async () => {
  const T = load();
  const map = T.ctx.document.getElementById("rchMap");
  map.clientWidth = 360; map.clientHeight = 280;
  T.D.App.courseMap = Object.assign(COURSE(["Start", "Top", "Finish"]), { route: "race-a" });
  const navA = aim({ route: "race-a", marks_total: 3, position: { lat: 45.0, lon: -81.95 }, leg: { laylines: LAY390 },
    next_mark: { index: 1, name: "Top", distance_nm: 2, bearing_deg: 0 } }, T.D.App.courseMap);
  T.D.App.nav = navA;
  ok(T.D.courseMatches(T.D.App.courseMap, navA), "the same course judged different");
  T.D.App.rrLine = { id: "orin:j1", points: PTS391, by: "GPU", old: false, ageS: 10, at: T.now() };
  T.D.drawChart(true);
  ok(/rc-tomark/.test(map.innerHTML) && /ll-plain/.test(map.innerHTML) && /rc-route/.test(map.innerHTML), "same course: layers missing");
  // the course switched aboard: the navigator has race-b, /course still race-a
  const cases = [
    Object.assign({}, navA, { route: "race-b" }),                                   // another route id
    Object.assign({}, navA, { marks_total: 5 }),                                    // marks added
    Object.assign({}, navA, { next_mark: Object.assign({}, navA.next_mark, { name: "Gate" }) }),   // another mark there
  ];
  for (const nav of cases) {
    ok(!T.D.courseMatches(T.D.App.courseMap, nav), "a different course judged the same: " + JSON.stringify(nav.route));
    T.D.App.nav = nav;
    T.tick(1500);
    T.D.drawChart(true);
    ok(/<svg/.test(map.innerHTML) && !/rc-tomark|ll-|rc-route/.test(map.innerHTML), "wrong-course layer drawn");
    ok(/Course changed/.test(T.ctx.document.getElementById("rchFoot").innerHTML), "no 'Course changed' line");
  }
  // /course is read at once on the switch, then at most every 5 s
  const urls = [];
  T.ctx.fetchImpl = (url) => { urls.push(url); return Promise.reject(new Error("down")); };
  T.D.App.nav = cases[0];
  T.tick(6000);
  T.D.checkCourse();
  T.D.checkCourse();
  ok(urls.filter((u) => u === "/api/course").length === 1, "course reads: " + urls);
  T.tick(6000);
  T.D.checkCourse();
  ok(urls.filter((u) => u === "/api/course").length === 2, "no re-read after 5 s: " + urls);
});
test("Codex round 4: a mark moved under the same name, index, route and count is a different course", () => {
  const T = load();
  const c = Object.assign(COURSE(["Start", "Top", "Finish"]), { route: "r" });
  const nav = aim({ route: "r", marks_total: 3, position: { lat: 45.0, lon: -81.95 }, leg: { laylines: LAY390 },
    next_mark: { index: 1, name: "Top" } }, c);
  ok(T.D.courseMatches(c, nav), "the same mark judged moved (" + nav.next_mark.distance_nm + " nm)");
  // the course read still has Top where it was; the navigator already has it 100 m north
  const moved = JSON.parse(JSON.stringify(c));
  moved.marks[1].lat += 100 / 1852 / 60;
  const navMoved = aim(JSON.parse(JSON.stringify(nav)), moved);
  ok(!T.D.courseMatches(c, navMoved), "a 100 m move at " + navMoved.next_mark.distance_nm + " nm not seen");
  // 10 nm off: the tolerance there is about 30 m
  const far = JSON.parse(JSON.stringify(c)); far.marks[1].lat = 45.0 + 10 / 60; far.marks[1].lon = -81.95;
  const navFar = aim({ route: "r", marks_total: 3, position: { lat: 45.0, lon: -81.95 }, next_mark: { index: 1, name: "Top" } }, far);
  ok(T.D.courseMatches(far, navFar), "the same far mark judged moved");
  const far2 = JSON.parse(JSON.stringify(far)); far2.marks[1].lat += 60 / 1852 / 60;
  ok(!T.D.courseMatches(far, aim(JSON.parse(JSON.stringify(navFar)), far2)), "a 60 m move at 10 nm not seen");
  // the layers go too
  const map = T.ctx.document.getElementById("rchMap");
  map.clientWidth = 360; map.clientHeight = 280;
  T.D.App.courseMap = c; T.D.App.nav = navMoved;
  T.D.drawChart(true);
  ok(/<svg/.test(map.innerHTML) && !/rc-tomark|ll-/.test(map.innerHTML), "lines drawn to the old mark");
  // nothing to judge with (no range/bearing): not judged
  ok(T.D.courseMatches(c, { route: "r", marks_total: 3, position: nav.position, next_mark: { index: 1, name: "Top" } }), "judged without a range");
});
test("Codex round 4: /conditions stops while /navigator answers: the position tile goes old, then 'no sensor data'", async () => {
  const T = load();
  const NAVP = { available: true, position: { lat: 45, lon: -82 }, next_mark: null };
  pollAnswers(T, { conditions: COND391, navigator: NAVP });
  await T.D.poll();
  ok(T.D.tileDataAge("eta", 0).state === "ok", "both answering: " + JSON.stringify(T.D.tileDataAge("eta", 0)));
  T.tick(10000);
  pollAnswers(T, { navigator: NAVP });               // conditions silent, navigator fine
  await T.D.poll();
  const held = T.D.tileDataAge("eta", 0);
  ok(held.state === "old" && held.why === "link" && /s old$/.test(held.text), "held conditions read: " + JSON.stringify(held));
  const tile = T.D.tileEl("eta", T.D.App.data.tiles.eta, false);
  ok(/class="t-age old" data-why="link"/.test(tile.innerHTML), "tile face: " + tile.innerHTML.slice(0, 200));
  T.tick(25000);                                     // past HOLD_MS: the held conditions are dropped
  await T.D.poll();
  const gone = T.D.tileDataAge("eta", 0);
  ok(gone.state === "old" && gone.text === "no sensor data", "dropped conditions: " + JSON.stringify(gone));
  ok(T.D.tileDataAge("ais", 0) === null || T.D.tileDataAge("ais", 0).text !== "no sensor data", "a tile with no sensors judged on conditions");
});
test("Codex round 5: GPS dropped from /conditions raw while the rest answer: Time to Mark and the chart's position are never ok", async () => {
  const T = load();
  const COND_NO_GPS = { available: true, tws: 12, twd: 220, raw: { tws: { value: 12, age_s: 1, state: "ok" },
    twd: { value: 220, age_s: 1, state: "ok" }, twa: { value: 40, age_s: 1, state: "ok" } } };
  pollAnswers(T, { conditions: COND_NO_GPS, navigator: { available: true, position: { lat: 45, lon: -82 }, next_mark: null } });
  await T.D.poll();
  const eta = T.D.tileDataAge("eta", 0);
  ok(eta.state === "old" && eta.text === "no sensor data", "eta: " + JSON.stringify(eta));
  ok(/class="t-age old" data-why="sensor"[^>]*>⏱ no sensor data/.test(T.D.tileEl("eta", T.D.App.data.tiles.eta, false).innerHTML), "tile face");
  ok(T.D.tileDataAge("wind", 0).state === "ok", "the wind tile, whose channels are fresh, went old");
});
test("Codex round 7: Time to Mark on a made-good ETA goes old on a late SOG; the chart's position doesn't", async () => {
  const T = load();
  const cond = { available: true, raw: { lat: { value: 45, age_s: 1, state: "ok" }, lon: { value: -82, age_s: 1, state: "ok" },
    sog: { value: 6, age_s: 9, state: "late" }, cog: { value: 40, age_s: 1, state: "ok" },
    tws: { value: 12, age_s: 1, state: "ok" }, twd: { value: 220, age_s: 1, state: "ok" } } };
  const nav = (basis) => ({ available: true, position: { lat: 45, lon: -82 }, next_mark: { index: 0, name: "A", eta_basis: basis } });
  pollAnswers(T, { conditions: cond, navigator: nav("made-good") });
  await T.D.poll();
  const eta = T.D.tileDataAge("eta", 0);
  ok(eta.state === "old" && eta.why === "sensor", "made-good, late SOG: " + JSON.stringify(eta));
  ok(T.D.tileDataAge("eta", 0, true).state === "ok", "the position age took SOG in");
  pollAnswers(T, { conditions: cond, navigator: nav("polar") });
  await T.D.poll();
  ok(T.D.tileDataAge("eta", 0).state === "ok", "polar ETA judged on SOG");
});
test("Codex round 7: on a course mismatch the cached plan is not drawn, and the plan is read again at once", async () => {
  const T = load();
  const map = T.ctx.document.getElementById("rchMap");
  map.clientWidth = 360; map.clientHeight = 280;
  T.D.App.courseMap = Object.assign(COURSE(["Start", "Top", "Finish"]), { route: "race-a" });
  T.D.App.pbTrack = { variant: "v", points: [{ lat: 45, lon: -82 }, { lat: 45.1, lon: -81.9 }, { lat: 45.2, lon: -81.8 }] };
  T.D.App.pbTrackSig = T.D.courseSig(T.D.App.courseMap);
  const navA = aim({ route: "race-a", marks_total: 3, position: { lat: 45.0, lon: -81.95 }, next_mark: { index: 1, name: "Top" } }, T.D.App.courseMap);
  T.D.App.nav = navA;
  T.D.drawChart(true);
  ok(/rc-plan/.test(map.innerHTML), "same course: plan missing");
  T.D.App.nav = Object.assign({}, navA, { route: "race-b" });
  ok(T.D.chartInputs("course", 300, 200).plan === null, "plan passed on a mismatch");
  T.tick(1500);
  T.D.drawChart(true);
  ok(!/rc-plan/.test(map.innerHTML), "old plan drawn over the new course");
  const urls = [];
  T.ctx.fetchImpl = (url) => { urls.push(url); return Promise.reject(new Error("down")); };
  T.tick(6000);
  T.D.checkCourse();
  await flush();
  ok(urls.indexOf("/api/course") >= 0 && urls.indexOf("/api/playbook/track") >= 0, "not both read at once: " + urls);
});
test("Codex round 8: a later mark moves (next mark unchanged): the old plan is hidden until the new plan read lands", async () => {
  const T = load();
  const map = T.ctx.document.getElementById("rchMap");
  map.clientWidth = 360; map.clientHeight = 280;
  const course = Object.assign(COURSE(["Start", "Top", "Finish"]), { route: "r" });
  const planOld = { available: true, variant: "old", points: [{ lat: 45, lon: -82 }, { lat: 45.1, lon: -81.9 }, { lat: 45.2, lon: -81.8 }] };
  const planNew = { available: true, variant: "new", points: [{ lat: 45, lon: -82 }, { lat: 45.1, lon: -81.9 }, { lat: 45.3, lon: -81.7 }] };
  let courseNow = course, planNow = planOld, releasePlan = null;
  T.ctx.fetchImpl = (url) => {
    if (url === "/api/course") return json(courseNow);
    if (url === "/api/playbook/track") {
      if (planNow === planNew) return new Promise((res) => { releasePlan = () => res({ ok: true, status: 200, json: () => Promise.resolve(planNow) }); });
      return json(planNow);
    }
    return Promise.reject(new Error("down"));
  };
  await T.D.fetchChartData(true);
  T.D.App.nav = aim({ route: "r", marks_total: 3, position: { lat: 45.0, lon: -81.95 }, next_mark: { index: 1, name: "Top" } }, course);
  T.tick(1500);
  T.D.drawChart(true);
  ok(/rc-plan/.test(map.innerHTML), "plan missing on its own course");
  // the Finish moves; Top (the next mark) and everything the navigator says stay the same
  courseNow = JSON.parse(JSON.stringify(course)); courseNow.marks[2].lat += 0.05;
  planNow = planNew;
  await T.D.fetchChartData(false);   // the 30 s course poll
  ok(T.D.courseMatches(T.D.App.courseMap, T.D.App.nav), "the next mark should still match");
  ok(T.D.chartInputs("course", 300, 200).plan === null, "the old plan still passed to the chart");
  T.tick(1500);
  T.D.drawChart(true);
  ok(!/rc-plan/.test(map.innerHTML), "the old plan drawn over the changed course");
  ok(typeof releasePlan === "function", "the plan was not read again at once");
  releasePlan(); await flush(); await flush();
  const inp = T.D.chartInputs("course", 300, 200);
  ok(inp.plan && inp.plan.variant === "new", "the new plan not drawn once read: " + JSON.stringify(inp.plan && inp.plan.variant));
});
/* #595: the engine names the course a plan is for (course_hash on /playbook/track, the same
   identity /course sends); the console draws the plan only while the two are equal */
function planCase() {
  const T = load();
  const map = T.ctx.document.getElementById("rchMap");
  map.clientWidth = 360; map.clientHeight = 280;
  const pts = (end) => [{ lat: 45, lon: -82 }, { lat: 45.1, lon: -81.9 }, { lat: end, lon: -81.8 }];
  const S = { course: Object.assign(COURSE(["Start", "Top", "Finish"]), { route: "r", course_hash: "load1:r:aaa" }),
    plan: { available: true, variant: "old", course_hash: "load1:r:aaa", points: pts(45.2) }, hold: null, release: null, urls: [] };
  T.ctx.fetchImpl = (url) => {
    S.urls.push(url);
    if (url === "/api/course") return json(S.course);
    if (url === "/api/playbook/track") {
      if (!S.hold) return json(S.plan);
      const body = S.hold; S.hold = null;
      return new Promise((res) => { S.release = () => res({ ok: true, status: 200, json: () => Promise.resolve(body) }); });
    }
    return Promise.reject(new Error("down"));
  };
  return { T: T, map: map, S: S, pts: pts };
}
test("#595 a plan read in flight across a course change is not drawn on the new course; both are read again", async () => {
  const { T, map, S, pts } = planCase();
  await T.D.fetchChartData(true);
  T.D.App.nav = aim({ route: "r", marks_total: 3, position: { lat: 45.0, lon: -81.95 }, next_mark: { index: 1, name: "Top" } }, S.course);
  T.tick(1500); T.D.drawChart(true);
  ok(/rc-plan/.test(map.innerHTML), "plan missing on its own course");
  // a plan read leaves, answered for the course aboard then (load1)...
  S.hold = S.plan;
  const inFlight = T.D.fetchTrack();
  // ...and before it lands the course is loaded again: same route, same marks (a new rounding
  // side), so nothing the console can see in the marks changed
  S.course = Object.assign({}, S.course, { course_hash: "load2:r:aaa" });
  S.plan = { available: true, variant: "new", course_hash: "load2:r:aaa", points: pts(45.3) };
  await T.D.fetchChartData(false);
  T.tick(6000);
  S.urls.length = 0;
  S.release(); await inFlight; await flush(); await flush(); await flush();
  ok(S.urls.indexOf("/api/course") >= 0 && S.urls.indexOf("/api/playbook/track") >= 0, "not read again at once: " + S.urls);
  const inp = T.D.chartInputs("course", 300, 200);
  ok(inp.plan && inp.plan.variant === "new", "the new course's plan not drawn: " + JSON.stringify(inp.plan && inp.plan.variant));
  // the case itself: the old plan landing after the course read must never pass, whatever the order
  T.D.App.pbTrack = { available: true, variant: "old", course_hash: "load1:r:aaa", points: pts(45.2) };
  T.D.App.pbTrackSig = T.D.courseSig(T.D.App.courseMap);   // #552's stamp would have let it through
  ok(!T.D.planOnCourse() && T.D.chartInputs("course", 300, 200).plan === null, "the old plan passed on the new course");
  T.tick(1500); T.D.drawChart(true);
  ok(!/rc-plan/.test(map.innerHTML), "the old plan drawn over the new course");
});
test("#595 an old playbook left aboard after a course change is not drawn", async () => {
  const { T, map, S } = planCase();
  S.plan = Object.assign({}, S.plan, { course_hash: null, course_note: "Gameplan is for another course. Not sent to GPS." });
  await T.D.fetchChartData(true);
  T.D.App.nav = aim({ route: "r", marks_total: 3, position: { lat: 45.0, lon: -81.95 }, next_mark: { index: 1, name: "Top" } }, S.course);
  ok(T.D.App.pbTrack === null && !T.D.planOnCourse(), "a plan for another course was kept");
  ok(T.D.chartInputs("course", 300, 200).plan === null, "a plan for another course passed to the chart");
  T.tick(1500); T.D.drawChart(true);
  ok(!/rc-plan/.test(map.innerHTML), "the old playbook's plan drawn");
  ok(!/plan = /.test(T.D.courseMapHtml()), "the detail names a plan that isn't drawn");
});
test("#595 hashes differ → hidden; an engine without course_hash keeps #552's check", async () => {
  const { T, S } = planCase();
  await T.D.fetchChartData(true);
  ok(T.D.planOnCourse(), "same hash, not on course");
  T.D.App.courseMap = Object.assign({}, T.D.App.courseMap, { course_hash: "load9:r:aaa" });
  ok(!T.D.planOnCourse(), "another course's hash passed");
  // an older engine: neither answer has the field; the plan is stamped with the course it landed on
  const oldCourse = Object.assign({}, S.course); delete oldCourse.course_hash;
  const oldPlan = Object.assign({}, S.plan); delete oldPlan.course_hash;
  S.course = oldCourse; S.plan = oldPlan;
  await T.D.fetchChartData(true);
  ok(T.D.planOnCourse(), "an older engine's plan not drawn on its course");
  T.D.App.courseMap = JSON.parse(JSON.stringify(oldCourse)); T.D.App.courseMap.marks[2].lat += 0.05;
  ok(!T.D.planOnCourse(), "an older engine's plan passed on a moved course");
});
test("#391 a route for an old course is not drawn; the sensor computer's route reads /reoptimize", async () => {
  const T = load();
  const urls = [];
  T.ctx.fetchImpl = (url) => {
    urls.push(url);
    if (url === "/api/reroute") return json({ result: { job_id: "j1", points: PTS391 } });
    if (url === "/api/reoptimize") return json({ available: true, computed_at: 1700, path: PTS391 });
    return Promise.reject(new Error("down"));
  };
  T.D.App.rr = RR391("j1", true); T.D.App.rrAt = T.now();
  await T.D.syncRouteLine();
  ok(T.D.chartInputs("leg", 300, 200).route === null, "an old-course route is drawn");
  T.D.App.rr = { latest: "pi", orin: { reachable: false }, pi: { result: { computed_at: 1700, age_s: 30 } }, result: null };
  await T.D.syncRouteLine();
  ok(urls.indexOf("/api/reoptimize") >= 0 && T.D.App.rrLine.by === "sensor computer", "pi route: " + urls);
  T.D.App.rr = { latest: null, pi: {} };
  await T.D.syncRouteLine();
  ok(T.D.App.rrLine === null, "a cleared route stays drawn");
});
test("#391 the chart panel draws the course, and the page is touched only when the drawing changed", () => {
  const T = load();
  const map = T.ctx.document.getElementById("rchMap");
  map.clientWidth = 360; map.clientHeight = 280;
  T.D.App.courseMap = COURSE(["Start", "Top", "Finish"]);
  T.D.App.nav = aim({ position: { lat: 45.0, lon: -81.95 }, leg: { laylines: LAY390 }, next_mark: { index: 1, name: "Top", distance_nm: 2, bearing_deg: 0 } }, T.D.App.courseMap);
  T.D.drawChart(true);
  ok(/<svg class="rc-svg" viewBox="0 0 360 280"/.test(map.innerHTML) && /ll-ground/.test(map.innerHTML), "chart: " + String(map.innerHTML).slice(0, 200));
  ok(/With current/.test(T.ctx.document.getElementById("rchKey").innerHTML), "key");
  ok(!/Shoreline not shown/.test(T.ctx.document.getElementById("rchFoot").innerHTML), "the no-land note is its own line, not in the foot");
  map.innerHTML = "untouched";
  T.tick(1500);
  T.D.drawChart(true);
  ok(map.innerHTML === "untouched", "redrew an unchanged chart");
  T.D.App.nav = Object.assign({}, T.D.App.nav, { position: { lat: 45.01, lon: -81.95 } });
  T.tick(1500);
  T.D.drawChart(true);
  ok(/<svg/.test(map.innerHTML), "a moved boat was not redrawn");
});
test("#391 the chart is rebuilt at most once a second", () => {
  const T = load();
  const map = T.ctx.document.getElementById("rchMap");
  map.clientWidth = 360; map.clientHeight = 280;
  T.D.App.courseMap = COURSE(["Start", "Top", "Finish"]);
  T.D.App.nav = aim({ position: { lat: 45.0, lon: -81.95 }, next_mark: { index: 1, name: "Top", distance_nm: 2, bearing_deg: 0 } }, T.D.App.courseMap);
  T.D.drawChart(true);
  T.D.App.nav = Object.assign({}, T.D.App.nav, { position: { lat: 45.01, lon: -81.95 } });
  map.innerHTML = "held";
  T.tick(200);
  T.D.drawChart();
  ok(map.innerHTML === "held", "redrew inside a second");
  T.tick(1000);
  T.fire();
  ok(/<svg/.test(map.innerHTML), "the held redraw never came");
});
test("#391 no map in the chart when nothing is aboard: a plain line", () => {
  const T = load();
  const map = T.ctx.document.getElementById("rchMap");
  map.clientWidth = 360; map.clientHeight = 280;
  T.D.drawChart(true);
  ok(/No course aboard/.test(map.innerHTML), "empty: " + map.innerHTML);
});

/* ---------------- #544 SAIL tile look-ahead on the sail chart ---------------- */
function sailTile(sail, exitTwa) {
  return load().D.BUILD.sail({ sail: Object.assign({ available: true, twa: 60, tws_used: 12 }, sail),
    navigator: exitTwa == null ? {} : { next_rounding: { exit_twa_deg: exitTwa, exit_mark: "M2", maneuver: "bear away" },
                                        next_mark: { eta_min: 10 } } });
}
const CHART_ZONES = [
  { sail: "J1", twa_min: 0, twa_max: 90.5 },
  { sail: "A3", twa_min: 90.5, twa_max: 104.5, ok: ["J1", "A3"] },
  { sail: "A3", twa_min: 104.5, twa_max: 149.5 },
  { sail: "S1", twa_min: 149.5, twa_max: 180 }];
test("#544 chart aboard: the next-mark look-ahead reads the chart's zones in the boat's names", () => {
  const base = { source: "chart", crew_sail: "J2", hoisted_sail: "J1", fit: "in_range", optimal_sail: "J2",
    zones: [{ sail: "J2", twa_min: 0, twa_max: 100 }, { sail: "A3", twa_min: 100, twa_max: 180 }] };
  // the J2 up: its cert equivalent (J1) is not what the chart calls, the crew's sail is
  ok(sailTile(base, 60).value === "J2", "J2 up and the chart's J2 zone: no change ahead, got " + sailTile(base, 60).value);
  const t = sailTile(base, 130);
  ok(t.value === "J2 → A3" && /at M2/.test(t.sub), "the leg after the mark wants the A3: " + t.value + " / " + t.sub);
});
test("#544 chart aboard: a sail the chart also allows there is no change", () => {
  const base = { source: "chart", crew_sail: "J1", hoisted_sail: "J1", fit: "in_range", optimal_sail: "J1", zones: CHART_ZONES };
  ok(sailTile(base, 100).value === "J1", "J1 still fits at 100° (ok): " + sailTile(base, 100).value);
  ok(sailTile(base, 120).value === "J1 → A3", "past the J1's fit: change at the mark");
  const xo = { to_sail: "A3", at_twa: 90.5, deg_away: 5, direction: "bear away", ok: ["J1", "A3"] };
  ok(sailTile(Object.assign({}, base, { next_crossover: xo }), null).value === "J1", "a crossover the J1 fits: no call");
  const xo2 = Object.assign({}, xo, { ok: ["A3"] });
  ok(sailTile(Object.assign({}, base, { next_crossover: xo2 }), null).value === "J1 → A3", "a crossover it doesn't: call");
});
test("#544 no chart aboard: the look-ahead is as before (cert sail vs the guide's zones)", () => {
  const base = { crew_sail: "J2", hoisted_sail: "J1", fit: "in_range", optimal_sail: "J1",
    zones: [{ sail: "J1", twa_min: 0, twa_max: 100 }, { sail: "A3", twa_min: 100, twa_max: 180 }] };
  ok(sailTile(base, 60).value === "J2", "J2 up, J1 zone: the cert equivalent matches, no change");
  ok(sailTile(base, 130).value === "J2 → A3", "A3 zone after the mark");
});

test("#557 mid-peel: the new sail is up, so the tile reads it and says the old one is still up, no change owed", () => {
  // the engine judges the sail the peel is going TO once it is flying, and names the one coming down
  const t = sailTile({ crew_sail: "J3", hoisted_sail: "J3", fit: "in_range", optimal_sail: "J3", peel_from: "J1",
    zones: [{ sail: "J3", twa_min: 0, twa_max: 180 }] }, null);
  ok(t.value === "J3", "the tile still calls a change: " + t.value);
  ok(t.status === "ok", "a peel under way is not an act: " + t.status);
  ok(/J1 still up/.test(t.sub) && !/change now/.test(t.sub), "sub: " + t.sub);
  ok(!/Change to/.test(t.consider), "consider: " + t.consider);
});

test("Codex on #607: a route read asked before a failed press can't clear No link", async () => {
  const T = load();
  T.D.App.src = "live";
  const IDLE = { orin: { reachable: true }, pi: {} };
  let answer;
  T.ctx.fetchImpl = () => new Promise((res) => { answer = res; });
  const poll = T.D.fetchReroute();                  // asked now...
  T.tick(2000);
  T.D.App.rtPress = { phase: "nolink", engine: "orin", at: T.now() };   // ...a press then got no answer
  T.tick(1000);
  answer({ ok: true, status: 200, json: () => Promise.resolve(IDLE) });  // the old ask lands after it
  await poll;
  ok(T.D.rerouteView().button.dim === true, "an older read cleared No link");
  T.ctx.fetchImpl = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(IDLE) });
  T.tick(1000);
  await T.D.fetchReroute();                         // a read asked after the press: link back
  ok(T.D.rerouteView().button.dim === false, "a newer read did not clear No link");
});

/* ---------------- 2026-12-22 iPad polish (#583, #585, #593, #594) ---------------- */
test("#593 PLAYBOOK tile: a selector asked for but never answered is 'no data', not a current age", async () => {
  const T = load();
  T.ctx.fetchImpl = () => Promise.reject(new Error("down"));
  await T.D.fetchSelector();                         // asked, no answer
  T.D.App.at.synthesis = T.now(); T.D.App.at.plays = T.now();   // the other two answer
  ok(T.D.tileDataAge("playbook", 0).state === "ok", "just asked: still waiting, " + JSON.stringify(T.D.tileDataAge("playbook", 0)));
  T.tick(12000);                                     // past the selector's bar (2 x 5 s + 1 s)
  T.D.App.at.synthesis = T.now(); T.D.App.at.plays = T.now();
  const a = T.D.tileDataAge("playbook", 0);
  ok(a.text === "no data", "selector never answered: " + JSON.stringify(a));
  T.ctx.fetchImpl = (url) => (url === "/api/selector" ? json(SEL) : Promise.reject(new Error("down")));
  await T.D.fetchSelector();
  ok(T.D.tileDataAge("playbook", 0).state === "ok", "answered: current again");
});
test("#593 a reader never asked for (none running) does not make a tile 'no data'", () => {
  const T = load();
  T.D.App.at.synthesis = T.now(); T.D.App.at.plays = T.now();
  T.tick(60000);
  T.D.App.at.synthesis = T.now(); T.D.App.at.plays = T.now();
  ok(T.D.tileDataAge("playbook", 0).state === "ok", JSON.stringify(T.D.tileDataAge("playbook", 0)));
});
test("#594 BATTERY chip: /power answering now with a 40 s old reading says 40 s, stale says old and red", async () => {
  const T = load();
  pollAnswers(T, {});
  T.ctx.fetchImpl = (url) => (url === "/api/power" ? json({ available: true, volts: 12.5, status: "ok", age_s: 40, stale: false,
    thresholds: { floor_v: 11 } }) : Promise.reject(new Error("down")));
  await T.D.fetchPower();
  const a = T.D.tileDataAge("bank", 0);
  ok(a.state === "ok" && a.text === "40 s", "fresh /power, 40 s old reading: " + JSON.stringify(a));
  T.ctx.fetchImpl = (url) => (url === "/api/power" ? json({ available: true, volts_last: 12.4, stale: true, age_s: 75,
    thresholds: { floor_v: 11 } }) : Promise.reject(new Error("down")));
  await T.D.fetchPower();
  const d = T.D.tileDataAge("bank", 0);
  ok(d.state === "dead" && d.text === "1 min old", "stale reading: " + JSON.stringify(d));
});
test("#585 MARK BROKEN takes two taps on the same chip; one stray tap posts nothing", async () => {
  const T = load();
  const posts = [];
  T.ctx.fetchImpl = (url, o) => {
    if (o && o.method === "POST") { posts.push(JSON.parse(o.body)); return json({ flying: [], out_of_service: posts[posts.length - 1].out_of_service }); }
    return Promise.reject(new Error("down"));
  };
  T.D.App.sailState = { flying: ["J1"], out_of_service: [] };
  T.D.gearTap("J3");
  await flush();
  ok(posts.length === 0, "one tap marked a sail broken");
  T.tick(6000);                                      // the ask lapses
  T.D.gearTap("J3");
  await flush();
  ok(posts.length === 0, "a tap after the ask lapsed counted as the second");
  T.D.gearTap("J1");                                 // a different chip only re-arms
  await flush();
  ok(posts.length === 0, "a tap on another chip confirmed");
  T.tick(1000);
  T.D.gearTap("J1");
  for (let i = 0; i < 5; i++) await flush();
  ok(posts.length === 1 && posts[0].out_of_service.join() === "J1", "second tap did not mark J1: " + JSON.stringify(posts));
});
test("Codex #596: another iPad marks J1 broken between the two taps: the confirm sends nothing, never puts it back", async () => {
  const T = load();
  const posts = [];
  T.ctx.fetchImpl = (url, o) => {
    if (o && o.method === "POST") { posts.push(JSON.parse(o.body)); return json({ flying: [], out_of_service: posts[posts.length - 1].out_of_service }); }
    return Promise.reject(new Error("down"));
  };
  T.D.App.sailState = { flying: ["J1"], out_of_service: [] };
  T.D.gearTap("J1");                                 // asks "J1 broken?"
  T.D.App.sailState = { flying: ["J1"], out_of_service: ["J1"] };   // someone else did it meanwhile
  T.D.gearTap("J1");
  for (let i = 0; i < 5; i++) await flush();
  ok(posts.length === 0, "the confirm toggled J1 back into service: " + JSON.stringify(posts));
  // and the other way: "J1 OK?" asked, J3 broken elsewhere meanwhile: J1 back, J3 kept out
  T.tick(6000);
  T.D.gearTap("J1");                                 // asks "J1 OK?"
  T.D.App.sailState = { flying: [], out_of_service: ["J1", "J3"] };
  T.D.gearTap("J1");
  for (let i = 0; i < 5; i++) await flush();
  ok(posts.length === 1 && posts[0].out_of_service.join() === "J3", "explicit set: " + JSON.stringify(posts));
});
test("#585 MARK BROKEN sits apart from the hoist chips and looks different", () => {
  const html = fs.readFileSync(path.join(DIR, "index.html"), "utf8");
  ok(/sb-sep gear-gap[\s\S]*MARK BROKEN[\s\S]*id="sbGear"/.test(html), "no wide gap before MARK BROKEN");
  const css = fs.readFileSync(path.join(DIR, "dashboard.css"), "utf8");
  ok(/\.sailsbar \.st-gear:not\(\.oos\)\s*\{[^}]*dashed/.test(css), "broken chips are not dashed");
  ok(/\.sailsbar \.st-gear\.ask/.test(css), "no look for the waiting second tap");
});
test("#583 the table marks true and magnetic, and the AGE column is words", () => {
  const T = load();
  T.D.App.health = { available: true, provenance: { channels: {
    cog: { value: 16.2, unit: "°", device: "GPS", age_s: 2 }, heading_true: { value: 283, unit: "°", device: "Orca", age_s: 1 },
    heading_mag: { value: 290, unit: "°", device: "Orca", age_s: 1 }, tws: { value: 12, unit: "kn", device: "Orca", age_s: 15, sources: 2 } } } };
  const h = T.D.provenanceTableHtml();
  ok(/16°T/.test(h) && /283°T/.test(h) && /290°M/.test(h), "T/M: " + h);
  ok(/15 s<span class="prov-n">2 sensors<\/span>/.test(h) && !/ \/2/.test(h), "age column: " + h);
  ok(T.D.provValue("lat", -33.5, "°") === "33° 30.000′ S" && T.D.provValue("lon", 151.25, "°") === "151° 15.000′ E", "S and E");
  ok(T.D.provValue("lat", 43.99999999, "°") === "44° 0.000′ N", "minutes round up to a whole degree");
});

/* ---------------- #555 #556 #559 #561 on-deck tiles ---------------- */
test("#555 Time to Mark: distance and bearing on the sub line", () => {
  const T = load();
  const t = T.D.BUILD.eta({ navigator: { available: true,
    next_mark: { name: "Windward", distance_nm: 2.43, bearing_deg: 214.6, eta_min: 18 } } });
  ok(/2\.4 nm/.test(t.sub) && /215°T/.test(t.sub) && /Windward/.test(t.sub), "sub: " + t.sub);
  const far = T.D.BUILD.eta({ navigator: { available: true,
    next_mark: { name: "Gate", distance_nm: 233.46, bearing_deg: 5, eta_min: 900 } } });
  ok(/233 nm/.test(far.sub) && /5°T/.test(far.sub), "far: " + far.sub);
  const none = T.D.BUILD.eta({ navigator: { available: true, next_mark: { name: "Gate", eta_min: 9 } } });
  ok(none.sub === "Gate", "no distance sent: " + none.sub);
  const away = T.D.BUILD.eta({ navigator: { available: true,
    next_mark: { name: "Gate", distance_nm: 3.04, bearing_deg: 100, eta_min: null } } });
  ok(away.status === "na" && /Gate · 3 nm · 100°T/.test(away.sub) && /not closing/.test(away.sub), "no ETA: " + JSON.stringify(away));
});
test("#556 Wind face carries TWD in degrees true", () => {
  const T = load();
  const t = T.D.BUILD.wind({ conditions: { available: true, tws: 14.2, twd: 247.4 } });
  ok(/14 kts/.test(t.value) && /247°T/.test(t.value), "face: " + t.value);
});
test("#556 the drawer prints TWA / AWA as port / stbd, never negative", () => {
  const T = load();
  ok(T.D.provValue("twa", -36.2, "°") === "36° port", T.D.provValue("twa", -36.2, "°"));
  ok(T.D.provValue("awa", 32, "°") === "32° stbd", T.D.provValue("awa", 32, "°"));
  ok(T.D.provValue("twa", 324, "°") === "36° port", "0-360: " + T.D.provValue("twa", 324, "°"));
  ok(T.D.provValue("twa", 180, "°") === "180°" && T.D.provValue("awa", 0.2, "°") === "0°", "dead ahead / astern");
  ok(T.D.provValue("twd", 213.4, "°") === "213°T", "TWD unchanged");
});
test("#559 FLEET with no other boat ranked is grey, not OK", () => {
  const alone = fleetTile({ own_rank: { overall: 1, of: 1, division: 1, division_of: 1, unranked: 3 },
    standings: [{ boat: "US", source: "own", rank: 1, corrected_delta_s: 0 }, { boat: "Rival", dtf_nm: 4 }] });
  ok(alone.status === "na", "alone: " + alone.status);
  const unranked = fleetTile({ gaps: ["own rating missing, no corrected gaps"],
    own_rank: { overall: null, of: 0, division: null, division_of: 1, unranked: 2 },
    standings: [{ boat: "Rival", dtf_nm: 4 }, { boat: "US", source: "own", dtf_nm: 5 }] });
  ok(unranked.status === "na", "us unranked: " + unranked.status);
  const lead = fleetTile({ own_rank: { overall: 1, of: 2, division: 1, division_of: 2, unranked: 0 },
    standings: [{ boat: "US", source: "own", rank: 1, corrected_delta_s: 0 },
                { boat: "Rival", rank: 2, corrected_delta_s: 600 }] });
  ok(lead.status === "ok", "a real ranking: " + lead.status);
});
test("#559 FLEET rows: unranked boats carry no rank dash and wrap instead of cutting the name", () => {
  const t = fleetTile({ own_rank: { overall: 1, of: 1, division: 1, division_of: 1, unranked: 1 },
    standings: [{ boat: "US", source: "own", rank: 1, corrected_delta_s: 0 }, { boat: "Heartbreaker", dtf_nm: 4 },
                { boat: "Hooligan Racing", dtf_nm: 5 }] });
  const r = t.rows.find((x) => /Heartbreaker/.test(x.label || ""));
  ok(r && !/^—/.test(r.label), "row: " + JSON.stringify(r));
  ok(t.rows.some((x) => /Hooligan Racing/.test(x.label || "")), "long name cut in the row: " + JSON.stringify(t.rows));
  const css = fs.readFileSync(path.join(DIR, "dashboard.css"), "utf8");
  ok(/\.t-rows\.wrap \.t-row \.rl\s*\{[^}]*white-space:\s*normal/.test(css), "no wrapping row style");
  ok(!/(^|\n)\.t-rows\.wrap \.t-row \.rl\s*\{[^}]*line-clamp/.test(css) &&
     /\.tile \.t-rows\.wrap \.t-row \.rl\s*\{[^}]*line-clamp:\s*2/.test(css), "the 2-line clamp must be on tile faces only");
});
test("#561 trend chart axis labels are HTML at 14 px, not viewBox-scaled SVG text", () => {
  const T = load();
  const s = T.now() / 1000;
  const hist = []; for (let i = 0; i <= 210; i += 5) hist.push({ t: s - i * 60, tws: 10 + (i % 3), twd: 200 });
  hist.reverse();
  const html = T.D.twsTrendTile(hist);
  ok(!/<text/.test(html), "SVG text still in the tile chart");
  ok(/class="tt-lab[^"]*"[^>]*>now</.test(html) && /class="tt-lab[^"]*"[^>]*>−3h</.test(html), html);
  const css = fs.readFileSync(path.join(DIR, "dashboard.css"), "utf8");
  const m = css.match(/\.tt-lab\s*\{[^}]*font-size:\s*(\d+)px/);
  ok(m && Number(m[1]) >= 14, "tt-lab font size: " + (m && m[1]));
});
test("#559 FLEET alone: our row stays but carries no place number", () => {
  const t = fleetTile({ own_rank: { overall: 1, of: 1, division: 1, division_of: 1, unranked: 2 },
    standings: [{ boat: "C4", source: "own", rank: 1, our_division: true, corrected_delta_s: 0 }, { boat: "Fjord", dtf_nm: 4 }] });
  const us = t.rows.find((x) => /C4/.test(x.label || ""));
  ok(us && !/^1\./.test(us.label) && /\(us\)/.test(us.label), "our row: " + JSON.stringify(us));
  const two = fleetTile({ own_rank: { overall: 1, of: 2, division: 1, division_of: 2, unranked: 0 },
    standings: [{ boat: "C4", source: "own", rank: 1, corrected_delta_s: 0 }, { boat: "Fjord", rank: 2, corrected_delta_s: 60 }] });
  ok(/^1\. /.test(two.rows[1].label) && /^2\. /.test(two.rows[2].label), "a real ranking keeps its numbers");
});
test("#559 the FLEET and PLAN details wrap long names too", () => {
  const T = load();
  T.D.App.src = "live";
  const fl = T.D.BUILD.ais({ fleet: { available: true, own_rank: { overall: 1, of: 2, division: 1, division_of: 2 },
    standings: [{ boat: "C4", source: "own", rank: 1, corrected_delta_s: 0 }, { boat: "Hooligan Racing", rank: 2, corrected_delta_s: 60 }] } });
  T.D.App.data = { tiles: { ais: fl }, focus: "", notes: [] };
  T.D.populateDetail("ais", false);
  const h = T.ctx.document.getElementById("detGauge").innerHTML;
  ok(/class="t-rows wrap"/.test(h) && /Hooligan Racing/.test(h), h);
});
test("demo scenarios show the wind degrees and the mark distance/bearing (#555 #556)", () => {
  const T = load();
  for (const k of Object.keys(T.D.SCENARIOS)) {
    const tl = T.D.SCENARIOS[k].tiles;
    if (!tl) continue;
    ok(/°T<\/span>/.test(tl.wind.value), k + " wind: " + tl.wind.value);
    ok(/ nm · \d+°T/.test(tl.eta.sub), k + " eta: " + tl.eta.sub);
  }
});
test("#561 the drawer's sensor name wraps and keeps the backup ⚑", () => {
  const T = load();
  T.D.App.health = { available: true, provenance: { channels: {
    heel: { value: 2, unit: "°", device: "GPS24xd-NMEA2000", rank: 2, fell_back: true, age_s: 1 } } } };
  const h = T.D.provenanceTableHtml();
  ok(/class="rc prov-sen">GPS24xd-NMEA2000 #2<span class="prov-mk"> ⚑<\/span>/.test(h), h);
  const css = fs.readFileSync(path.join(DIR, "dashboard.css"), "utf8");
  ok(/\.rc\.prov-sen\s*\{[^}]*white-space:\s*normal/.test(css), "sensor cell does not wrap");
});

(async () => {
  let fails = 0;
  for (const [name, fn] of cases) {
    try { await fn(); console.log("[OK ] " + name); }
    catch (e) { fails++; console.log("[FAIL] " + name + ": " + e.message); }
  }
  console.log(cases.length - fails + "/" + cases.length + " passed");
  process.exit(fails ? 1 : 0);
})();

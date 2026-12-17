// Jargon pass (#546 review): a what-if's start condition reads as a sentence, and a signed signal
// keeps its direction for every sign / operator combination (time_behind_min <= -60 is AHEAD).
// Run: node vps/lab/test_play_conditions.js  (CI: tools/ci/run.sh node_area)
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "web", "app.js"), "utf8");
function fnSource(name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`no function ${name}`);
  let depth = 0, j = src.indexOf("{", i);
  for (; j < src.length; j++) {
    if (src[j] === "{") depth++;
    else if (src[j] === "}" && --depth === 0) break;
  }
  return src.slice(i, j + 1);
}
const cmp = src.match(/^const PRED_CMP = .*$/m)[0];
const ctx = vm.createContext({});
vm.runInContext([cmp, fnSource("pbSigned"), fnSource("pbPredText"), "this.say = pbPredText;"].join("\n"), ctx);

let ok = true;
function check(name, cond) { ok = ok && !!cond; console.log(`  [${cond ? "OK " : "FAIL"}] ${name}`); }

const P = (signal, op, value, sustain_min) => ({ signal, op, value, sustain_min });
const TABLE = [
  // [predicate, the sentence]
  [P("time_behind_min", "<=", -60), "60 min+ ahead of the plan"],
  [P("time_behind_min", ">=", 45, 45), "45 min+ behind the plan for 45 min"],
  [P("time_behind_min", ">=", -5), "no more than 5 min ahead of the plan"],
  [P("time_behind_min", "<=", 10), "no more than 10 min behind the plan"],
  [P("time_behind_min", "<", -30), "30 min or more ahead of the plan"],
  [P("time_behind_min", ">", 30), "30 min or more behind the plan"],
  [P("drift_twd_signed_deg", ">=", 12, 20), "wind shifted 12°+ right of the forecast for 20 min"],
  [P("drift_twd_signed_deg", "<=", -12, 20), "wind shifted 12°+ left of the forecast for 20 min"],
  [P("drift_twd_signed_deg", ">=", -8), "wind shifted no more than 8° left of the forecast"],
  [P("drift_twd_signed_deg", "<=", 8), "wind shifted no more than 8° right of the forecast"],
  [P("drift_tws_kn", ">=", 1.8, 20), "1.8 kn+ more wind than forecast for 20 min"],
  [P("drift_tws_kn", "<=", -1.8, 20), "1.8 kn+ less wind than forecast for 20 min"],
  [P("upcourse_twd_shift_deg", ">=", 10), "wind up the course shifted 10°+ right"],
  [P("upcourse_tws_delta_kn", "<=", -3), "3 kn+ less wind up the course"],
  [P("polar_pct", "<=", 88, 30), "boat speed at most 88% of polar for 30 min"],
  [P("xte_nm", ">=", 1.5, 30), "at least 1.5 nm off the route for 30 min"],
  [P("tws_kn", ">", 18), "wind over 18 kn"],
  [P("shift_persistent", "==", true), "the shift holds"],
  [P("hoisted_sail", "==", "A2"), "the A2 is up"],
  [P("sail_out_of_service", "==", "J1"), "the J1 is out of use"],
];
for (const [p, want] of TABLE) {
  const got = ctx.say(p);
  check(`${p.signal} ${p.op} ${p.value} → "${want}"${got === want ? "" : ` (got "${got}")`}`, got === want);
}
check("no raw signal name or operator in any sentence",
  TABLE.every(([p]) => !/_|>=|<=|==/.test(ctx.say(p))));
process.exit(ok ? 0 : 1);

// #587: with one forecast there is nothing to agree with. The race plan's agreement pill and the
// Find route legs table say so, the same rule as Why this route (RouteWhy.confidenceWord), and
// never "100% of forecasts agree" or "high".
// Run: node vps/lab/test_agreement_one_model.js  (CI: tools/ci/run.sh node_area)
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
const ctx = vm.createContext({});
vm.runInContext([fnSource("pbAgreeText"), "this.say = pbAgreeText;"].join("\n"), ctx);

let ok = true;
function check(name, cond) { ok = ok && !!cond; console.log(`  [${cond ? "OK " : "FAIL"}] ${name}`); }
const eq = (name, got, want) => check(`${name}: "${want}"${got === want ? "" : ` (got "${got}")`}`, got === want);

const v = (...ms) => ({ supported_by: ms });
eq("one forecast fed the plan", ctx.say({ agreement: 1, provenance: { n_scenarios: 1 }, variants: [v("gfs")] }),
  "One model. No agreement check.");
eq("two models asked, one route left", ctx.say({ agreement: 1, n_scenarios: 1, variants: [v("hrrr")] }),
  "One model. No agreement check.");
eq("no count: the variants' backers say one", ctx.say({ agreement: 1, variants: [v("gfs")] }),
  "One model. No agreement check.");
eq("three forecasts, two agree", ctx.say({ agreement: 0.67, provenance: { n_scenarios: 3 },
  variants: [v("gfs", "hrrr"), v("icon")] }), "67% of forecasts agree");
eq("two agree fully", ctx.say({ agreement: 1, provenance: { n_scenarios: 2 }, variants: [v("gfs", "hrrr")] }),
  "100% of forecasts agree");
eq("no agreement figure", ctx.say({ provenance: { n_scenarios: 3 }, variants: [] }), "Agreement not known");

const render = src.slice(src.indexOf("function renderPbResult("), src.indexOf("function pbPlaysSection("));
check("the race plan pill reads pbAgreeText", render.includes("${esc(pbAgreeText(b))}")
  && !/of forecasts agree/.test(render));
const leg = fnSource("optLegRow");
check("the legs table's agreement comes from RouteWhy.legAgreement(r, l)", leg.includes("RouteWhy.legAgreement(r, l)"));
check("the legs table shows each caveat beside the word (#602)", leg.includes('ag.notes.join(", ")'));
check("renderOptResult hands the route to each leg row", src.includes("r.legs.map((l, i) => optLegRow(l, i, r))"));
process.exit(ok ? 0 : 1);

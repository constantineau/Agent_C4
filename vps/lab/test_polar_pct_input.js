// Jargon pass (#546 review): the Learnings "% of Polar" input shows the helm factor as a percent
// with one decimal, and an unchanged apply sends back exactly the suggested factor.
// Run: node vps/lab/test_polar_pct_input.js  (CI: tools/ci/run.sh node_area)
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "web", "app.js"), "utf8");
const line = (name) => {
  const m = src.match(new RegExp(`^function ${name}\\(.*$`, "m"));
  if (!m) throw new Error(`no function ${name}`);
  return m[0];
};
const ctx = vm.createContext({});
vm.runInContext([line("polarPctInput"), line("polarPctFactor"),
  "this.inp = polarPctInput; this.fac = polarPctFactor;"].join("\n"), ctx);

let ok = true;
function check(name, cond) { ok = ok && !!cond; console.log(`  [${cond ? "OK " : "FAIL"}] ${name}`); }

check("0.935 shows as 93.5", ctx.inp(0.935) === "93.5");
check("0.93 shows as 93", ctx.inp(0.93) === "93");
for (const f of [0.935, 0.931, 0.93, 1, 1.05, 0.875, 0.999])
  check(`${f} round-trips unchanged`, ctx.fac(ctx.inp(f)) === f);
check("an edit to 94 sends 0.94", ctx.fac("94") === 0.94);
check("an empty box sends NaN (refused), not 0", Number.isNaN(ctx.fac("")));
check("the apply uses the round-trip helper", /polarPctFactor\(document\.getElementById\("learnHelmEdit"\)\.value\)/.test(src));
check("the input is filled by polarPctInput", /value="\$\{polarPctInput\(p\.helm_proposed\)\}"/.test(src));
check("frame counts are not called hours", !/frames\}[^`]*hours`/.test(src) && /forecast steps in all/.test(src));
process.exit(ok ? 0 : 1);

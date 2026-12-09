// #418 router check page: the pure helpers in web/valsuite.js, and its wiring as text.
// Run: node vps/lab/test_valsuite.js  (CI: tools/ci/run.sh node_area)
"use strict";
const fs = require("fs");
const path = require("path");
const V = require(path.join(__dirname, "web", "valsuite.js"));

let ok = true;
function check(name, cond) {
  ok = ok && !!cond;
  console.log(`  [${cond ? "OK " : "FAIL"}] ${name}`);
}
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

console.log("numbers");
check("hours as h mm", V.fmtH(10.5) === "10h 30" && V.fmtH(0.05) === "0h 03" && V.fmtH(null) === "–");
check("minutes signed", V.fmtMin(-30) === "−30 min" && V.fmtMin(12.4) === "+12 min" && V.fmtMin(0) === "0 min");
check("percent signed", V.fmtPct(-5) === "−5.0%" && V.fmtPct(8) === "+8.0%");

console.log("summary line");
check("none yet", V.summaryText(null) === "No races compared yet.");
const s = { n: 5, spread_pct: 7.9, bias_pct: -4.2, p10_pct: -10, p90_pct: 6 };
check("spread and bias in words", V.summaryText(s).includes("5 races compared") &&
  V.summaryText(s).includes("Spread ±7.9%") && V.summaryText(s).includes("4.2% faster"));
check("overall line doesn't claim the tie", !V.summaryText({ n: 2, spread_pct: 3, bias_pct: 1 }).includes("tie"));

console.log("table");
const last = { ran_at: 1793560000, summary: s,
  cases: [
    { source: "fleet", race: "yb1", boat: "Alpha <b>", sailed_h: 10, routed_h: 9.5, error_min: -30, error_pct: -5 },
    { source: "own", race: "Test race", boat: "Us", sailed_h: 5, routed_h: 5.4, error_min: 24, error_pct: 8 }],
  skipped: [{ source: "own", race: "Test race", note: "Never reached the finish." }] };
const h = V.resultsHtml(last, esc);
check("one row per case", (h.match(/<tr>/g) || []).length === 3);
check("sailed vs routed and the error", h.includes("10h 00") && h.includes("9h 30") && h.includes("−30 min") && h.includes("+8.0%"));
check("who: fleet or us", h.includes("Fleet") && h.includes(">Us<"));
check("names escaped", h.includes("Alpha &lt;b") && !h.includes("Alpha <b>"));
check("spread range and when it ran", h.includes("between −10.0% and +6.0%") && h.includes("Ran "));
check("left-out cases say why", h.includes("Left out (1)") && h.includes("Never reached the finish."));
check("no results: says so", V.resultsHtml(null, esc).includes("No results yet"));

console.log("our spread sets the tie; refresh failures show (#454)");
const l2 = Object.assign({}, last, {
  summary_own: { n: 4, spread_pct: 1.3, bias_pct: -0.5 },
  refreshed: [{ race: "yb1", ran: 1, failed: [{ boat: "Golf", note: "route incomplete" }], note: null },
    { race: "yb2", ran: 0, failed: [], note: "gun wind field failed" },
    { race: "yb3", ran: 3, failed: [], note: null }] });
const h2 = V.resultsHtml(l2, esc);
check("our races line with the tie", h2.includes("Our races: 4") && h2.includes("±1.3%") && h2.includes("sets the Study tie"));
check("fleet doesn't set the tie", h2.includes("Fleet spread includes crew speed"));
check("too few of ours: says the default", V.resultsHtml(Object.assign({}, last, { summary_own: { n: 1 } }), esc).includes("default 5 min"));
check("failed re-route boats listed", h2.includes("Golf") && h2.includes("route incomplete"));
check("failed race listed", h2.includes("yb2") && h2.includes("gun wind field failed"));
check("clean race not listed as a problem", !h2.includes("yb3"));

console.log("wiring");
const html = fs.readFileSync(path.join(__dirname, "web", "index.html"), "utf8");
const app = fs.readFileSync(path.join(__dirname, "web", "app.js"), "utf8");
check("script tag", html.includes('<script src="/valsuite.js"></script>'));
check("tab", html.includes('href="#router"'));
check("route", app.includes('sec === "router") return renderValsuite()'));

if (!ok) { console.log("FAILED"); process.exit(1); }
console.log("all OK");

// #544 step 9: the sail chart's sails on other Lab screens (web/chartsails.js). The Polar tab takes
// each sail's colour and order from the chart; the Boat model card shows the chart read only.
// Run: node vps/lab/test_chartsails.js  (CI: tools/ci/run.sh node_area)
"use strict";
const path = require("path");
const C = require(path.join(__dirname, "web", "chartsails.js"));

let ok = true;
function check(name, cond) {
  ok = ok && !!cond;
  console.log(`  [${cond ? "OK " : "FAIL"}] ${name}`);
}
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const model = { boat_id: "b", chart: { version: 4, label: "Unlocked chart v4", sails: [
  { name: "A3", color: "#e04a5a", tws_min: 0, tws_max: 30, twa_min: 90, twa_max: 180, polygon: [[90, 0], [90, 30], [180, 30], [180, 0]] },
  { name: "J1", color: "#4f6bed", tws_min: 0, tws_max: 14, twa_min: 30, twa_max: 90, polygon: [[30, 0], [30, 14], [90, 14], [90, 0]] },
  { name: "Bad", color: "red", polygon: [[0, 0], [0, 1], [1, 1]] }] } };
const sails = C.fromModel(model);

console.log("colours");
check("a sail on the chart wears the chart's colour (any case)", C.colorOf("a3", sails) === "#e04a5a"
  && C.colorOf("J1", sails) === "#4f6bed");
check("a sail not on the chart has none (the Lab's own colour then)", C.colorOf("S1", sails) === null);
check("a colour that isn't #rrggbb is not used", C.colorOf("Bad", sails) === null);
check("no chart: no colours", C.colorOf("J1", []) === null && C.fromModel(null).length === 0);

console.log("order");
const fam = (s) => ({ J2: 0, SS: 5 }[s] ?? 6);
const cfgs = ["SS", "J1+SS", "J1", "A3", "J2", "—"];
const sorted = cfgs.slice().sort((x, y) => C.configRank(x, sails, fam) - C.configRank(y, sails, fam));
check("chart order first (A3 drawn before J1), single sails before sets",
  JSON.stringify(sorted.slice(0, 3)) === JSON.stringify(["A3", "J1", "J1+SS"]));
check("sails not on the chart after, by family; none last",
  JSON.stringify(sorted.slice(3)) === JSON.stringify(["J2", "SS", "—"]));
const swapped = { chart: { sails: [model.chart.sails[1], model.chart.sails[0]] } };
check("the chart's order, not a fixed one: reorder the chart, the tab follows",
  C.configRank("J1", C.fromModel(swapped), fam) < C.configRank("A3", C.fromModel(swapped), fam));

console.log("the Boat model card");
const card = C.cardHtml(model, esc);
check("names the chart and links to edit it", card.includes("Unlocked chart v4") && card.includes('href="#sailchart"'));
check("each sail with its ranges", card.includes("<b>J1</b>") && card.includes("0–14 kn, 30–90°"));
check("draws the shapes in their colours", (card.match(/<polygon /g) || []).length === 3 && card.includes('fill="#4f6bed"'));
check("read only: no inputs", !card.includes("<input"));
const none = C.cardHtml({ boat_id: "b", chart: null, note: "No sail chart for this boat yet. Draw one in Sail chart." }, esc);
check("no chart: says so and links", none.includes("No sail chart") && none.includes('href="#sailchart"'));
check("text is escaped", C.cardHtml({ chart: { label: "<x>", sails: [{ name: "<b>", color: "#000000", polygon: [] }] } }, esc).includes("&lt;b&gt;"));

console.log("loader");
(async () => {
  const got = await C.load(async (u) => ({ ok: u === "/api/boat-model", json: async () => model }));
  check("loads the active boat's chart sails", got.length === 3 && got[0].name === "A3");
  const bad = await C.load(async () => { throw new Error("down"); });
  check("a failed load is no colours, never an error", Array.isArray(bad) && bad.length === 0);
  console.log(ok ? "\nALL OK" : "\nFAILURES");
  process.exit(ok ? 0 : 1);
})();

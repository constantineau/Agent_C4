// Tap to explain (#569): one shared "?" toggle for short names (GPH, ToT, SOG...), since a hover
// title can't show on an iPad. Run: node --test tools/lab-web/explain.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "vps", "lab", "web");
const read = (f) => fs.readFileSync(path.join(web, f), "utf8");
const Explain = createRequire(import.meta.url)(path.join(web, "explain.js"));

test("a real button: keyboard and screen reader, closed at first, the note in the page", () => {
  const h = Explain.terms([["SOG", "Speed over the ground."], ["DTF", "Distance to the finish."]]);
  assert.match(h, /<button type="button" class="ghost qh-btn" aria-expanded="false" aria-label="What SOG and DTF mean"/);
  assert.match(h, /onclick="qhToggle\(event, this\)"/, "the same toggle as qhelp");
  assert.match(h, /<span class="qh-txt qh-terms" hidden>/);
  assert.match(h, /<b>SOG<\/b> Speed over the ground\./);
  assert.ok(h.indexOf("SOG") < h.indexOf("DTF"), "in the order given");
});

test("labels read as plain English; nothing to explain gives nothing", () => {
  assert.equal(Explain.label(["GPH"]), "What GPH means");
  assert.equal(Explain.label(["SOG", "COG °T", "DTF"]), "What SOG, COG °T and DTF mean");
  assert.equal(Explain.terms([]), "");
  assert.equal(Explain.terms([["GPH", ""]]), "", "a term without a meaning is left out");
});

test("escapes what it shows", () => {
  const h = Explain.terms([["<b>", 'a "quote" & <tag>']]);
  assert.ok(!h.includes("<b><b>"));
  assert.match(h, /&lt;b&gt;/);
  assert.match(h, /a &quot;quote&quot; &amp; &lt;tag&gt;/);
});

test("the Lab loads it before app.js, and the issue's terms are explained on tap", () => {
  const html = read("index.html"), app = read("app.js");
  const e = html.indexOf('<script src="/explain.js">'), a = html.indexOf('<script src="/app.js">');
  assert.ok(e > 0 && e < a, "explain.js before app.js");
  for (const t of ["GPH", "ToT", "MMSI", "ORC", "entry", "SOG", '"COG °T"', "DTF", "TWS", "TWA", "SER", '"Sail codes"'])
    assert.match(app, new RegExp("\\n  " + t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ': "'), t + " has a plain meaning");
  assert.match(app, /<h3>Our boat \$\{termsHelp\("GPH", "ToT", "MMSI"\)\}/, "Fleet: our boat");
  assert.match(app, /<h3>Boat list \$\{termsHelp\("ORC", "entry", "GPH", "ToT", "MMSI"\)\}/, "Fleet: boat list and the entry badge");
  assert.match(app, /Fleet positions .*\$\{termsHelp\("SOG", "COG °T", "DTF"\)\}/, "Monitor: fleet positions");
  assert.match(app, /Sails: \$\{inv\} \$\{termsHelp\("Sail codes"\)\}/, "Sail settings: sail codes");
  assert.match(app, /\["TWS", TERM_NOTES\.TWS\], \["TWA", TERM_NOTES\.TWA\]/, "Polar: TWS and TWA");
  assert.match(app, /\$\{termsHelp\("SER"\)\}|qhelp\("Short names in the race papers:[^"]*SER = /, "Rules: SER (its own ⓘ or the race-papers note)");
  assert.match(read("reverselines.js") + app, /ReverseLines\.optionHtml\(\) \+ qhelp\(ReverseLines\.HELP\)/, "Find route: Reverse lines");
});

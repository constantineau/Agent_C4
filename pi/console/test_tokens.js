// Design tokens (redesign U1, #372): ONE tokens.css for the iPad console and the Lab.
// Pins: both surfaces load it ahead of their own CSS (the Lab image copies it, like plume.js);
// every theme defines every colour; red is never the accent (red only means "act"); text is
// 14 px or more; the Lab's utility classes (what used to be inline style="") all exist.
// Run: node pi/console/test_tokens.js (no deps; tools/ci/run.sh runs it in node:22-alpine).
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.join(__dirname, "..", "..");
const read = (p) => fs.readFileSync(path.join(ROOT, p), "utf8");
const TOK = read("pi/console/dashboard/tokens.css");
const noComments = (css) => css.replace(/\/\*[\s\S]*?\*\//g, "");

const cases = [];
const test = (name, fn) => cases.push([name, fn]);

// the declarations of the rule whose selector list is exactly `sel`
function block(css, sel) {
  const re = new RegExp("(^|\\})\\s*" + sel.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\s*\\{([^}]*)\\}");
  const m = noComments(css).match(re);
  if (!m) return null;
  const out = {};
  for (const d of m[2].split(";")) {
    const i = d.indexOf(":");
    if (i > 0) out[d.slice(0, i).trim()] = d.slice(i + 1).trim();
  }
  return out;
}
const THEMES = {
  day: block(TOK, ':root, :root[data-theme="day"]'),
  dusk: block(TOK, ':root[data-theme="dusk"]'),
  night: block(TOK, ':root[data-theme="night"]'),
};

test("three themes, each defining the same colour tokens", () => {
  for (const [t, b] of Object.entries(THEMES)) assert.ok(b, t + " theme block missing");
  const names = (b) => Object.keys(b).filter((k) => k.startsWith("--")).sort();
  const day = names(THEMES.day);
  for (const need of ["--bg", "--panel", "--panel2", "--line", "--text", "--muted", "--accent",
    "--on-accent", "--link", "--focus", "--ok", "--watch", "--act", "--na", "--ok-fill",
    "--watch-fill", "--act-fill", "--own", "--shadow", "--scrim"]) assert.ok(day.includes(need), need);
  assert.deepEqual(names(THEMES.dusk), day, "dusk defines the same tokens as day");
  assert.deepEqual(names(THEMES.night), day, "night defines the same tokens as day");
  for (const [t, b] of Object.entries(THEMES)) assert.ok(b["color-scheme"], t + " sets color-scheme");
});

test("type, spacing and touch: a 14 px floor and a 44 px tap", () => {
  const base = block(TOK, ":root");
  assert.equal(base["--fs-sm"], "14px");
  assert.equal(base["--tap"], "44px");
  for (const [k, v] of Object.entries(base)) {
    if (k.startsWith("--fs-")) assert.ok(parseFloat(v) >= 14, k + " " + v);
  }
  for (const px of [2, 4, 6, 8, 10, 12, 14, 16, 20, 24]) assert.equal(base["--sp-" + px], px + "px");
});

function hsl(hex) {
  const n = parseInt(hex.slice(1), 16);
  const r = (n >> 16 & 255) / 255, g = (n >> 8 & 255) / 255, b = (n & 255) / 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
  let h = 0;
  if (d) h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
  const l = (mx + mn) / 2;
  return { h: (h * 60 + 360) % 360, s: d ? d / (1 - Math.abs(2 * l - 1)) : 0 };
}
const reddish = (hex) => { const c = hsl(hex); return c.s > 0.45 && (c.h < 15 || c.h > 340); };

test("red only means act: the accent, links and focus are not red (night is all red, so exempt)", () => {
  for (const t of ["day", "dusk"]) {
    for (const k of ["--accent", "--link", "--focus", "--ok", "--watch"])
      assert.ok(!reddish(THEMES[t][k]), t + " " + k + " " + THEMES[t][k] + " reads as red");
    assert.ok(reddish(THEMES[t]["--act"]), t + " --act is red");
  }
  // night: ACT is the brightest status (near-white), not another red
  assert.ok(!reddish(THEMES.night["--act"]), "night --act is near-white, not red");
  const LAB = read("vps/lab/web/styles.css");
  assert.ok(!/#ed1c24/i.test(LAB), "the Lab's old red accent is gone");
});

function lum(hex) {
  const n = parseInt(hex.slice(1), 16);
  const c = [n >> 16 & 255, n >> 8 & 255, n & 255].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
}
const contrast = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
test("#583 grey (muted) text is 3:1 or better on every panel, in every theme; night's stays red", () => {
  for (const [t, b] of Object.entries(THEMES)) {
    for (const bg of ["--bg", "--panel", "--panel2"])
      assert.ok(contrast(b["--muted"], b[bg]) >= 3, t + " --muted " + b["--muted"] + " on " + bg + " " + b[bg] + ": " + contrast(b["--muted"], b[bg]).toFixed(2));
  }
  assert.ok(reddish(THEMES.night["--muted"]), "night --muted is red");
});

test("#573 text colours are 4.5:1 or better (WCAG AA) on every panel, in every theme", () => {
  for (const [t, b] of Object.entries(THEMES)) {
    for (const fg of ["--text", "--muted", "--link", "--watch"])
      for (const bg of ["--bg", "--panel", "--panel2"])
        assert.ok(contrast(b[fg], b[bg]) >= 4.5, t + " " + fg + " " + b[fg] + " on " + bg + " " + b[bg] + ": " + contrast(b[fg], b[bg]).toFixed(2));
    assert.ok(contrast(b["--on-accent"], b["--accent"]) >= 4.5, t + " button text on the accent");
  }
});

test("#573 placeholders and the chart's empty-state link use the theme's readable colours", () => {
  const css = noComments(read("vps/lab/web/styles.css"));
  assert.match(css, /(^|\})\s*::placeholder\s*\{[^}]*color:\s*var\(--muted\)[^}]*opacity:\s*1/, "global ::placeholder rule");
  assert.match(css, /\.chart-empty a\s*\{[^}]*color:\s*var\(--link\)/, "chart empty-state link colour");
});

test("#560 the dimmed No link button stays readable in every theme: muted text + border, no fade", () => {
  const css = noComments(read("pi/console/dashboard/dashboard.css"));
  const rule = (css.match(/\.rt-btn\.rt-dim\s*\{[^}]*\}/) || [""])[0];
  assert.ok(rule, "no .rt-btn.rt-dim rule");
  assert.ok(!/opacity/.test(rule), "faded with opacity (under 3:1 on night): " + rule);
  assert.match(rule, /[^-]color:\s*var\(--muted\)/);
  assert.match(rule, /border(-color)?:[^;]*var\(--muted\)/);
  assert.match(rule, /background:\s*var\(--panel2\)/, "not filled with the accent (looks unarmed)");
  for (const [t, b] of Object.entries(THEMES))
    assert.ok(contrast(b["--muted"], b["--panel2"]) >= 3 && contrast(b["--muted"], b["--panel"]) >= 3,
      t + ": muted under 3:1 on the button or the tile");
});

test("the console loads tokens.css before dashboard.css", () => {
  const html = read("pi/console/dashboard/index.html");
  const t = html.search(/href="tokens\.css/), d = html.search(/href="dashboard\.css/);
  assert.ok(t > 0 && d > t, "tokens.css link ahead of dashboard.css");
  const css = noComments(read("pi/console/dashboard/dashboard.css"));
  assert.ok(!/:root\[data-theme="(day|night)"\]\s*\{[^}]*--bg\s*:/.test(css), "no second copy of the theme colours");
});

test("the Lab loads tokens.css before styles.css, theme.js in <head>, and its image ships the file", () => {
  const html = read("vps/lab/web/index.html");
  const head = html.slice(0, html.indexOf("</head>"));
  const t = head.indexOf('href="/tokens.css"'), s = head.indexOf('href="/styles.css"');
  assert.ok(t > 0 && s > t, "tokens.css link ahead of styles.css");
  assert.ok(head.includes('<script src="/theme.js"></script>'), "theme.js in <head> (no flash of the wrong theme)");
  assert.ok(/id="themeBtn"/.test(html), "a theme button");
  const player = read("vps/lab/web/player.html");
  assert.ok(player.indexOf("/tokens.css") > 0 && player.indexOf("/tokens.css") < player.indexOf("/styles.css"),
    "the route player loads tokens.css too");
  assert.ok(/COPY pi\/console\/dashboard\/tokens\.css \.\/web\/tokens\.css/.test(read("vps/lab/Dockerfile")),
    "vps/lab/Dockerfile copies tokens.css into the web shell");
});

// SVG text sizes are in viewBox units (scaled with the chart), not CSS px: exempt.
const SVG_TEXT = [".ax-lab", ".pl-end", ".sc-lbl", ".lab-plume .ax-lab", ".lab-plume .pl-end", ".sc-lab", ".sc-name"];
function smallFonts(css) {
  const bad = [];
  const re = /([^{}]+)\{([^}]*)\}/g;
  let m;
  for (const c = noComments(css); (m = re.exec(c));) {
    const sel = m[1].trim().replace(/^@media[^{]*\{/, "").trim();
    if (SVG_TEXT.includes(sel)) continue;
    const f = m[2].match(/font-size:\s*([0-9.]+)px/) || m[2].match(/font:\s*(?:[0-9]{3}\s+)?([0-9.]+)px/);
    if (f && parseFloat(f[1]) < 14) bad.push(sel + " " + f[1] + "px");
  }
  return bad;
}

test("no text under 14 px in the console or Lab CSS", () => {
  assert.deepEqual(smallFonts(read("pi/console/dashboard/dashboard.css")), []);
  assert.deepEqual(smallFonts(read("vps/lab/web/styles.css")), []);
});

test("no inline font-size under 14 px in the Lab's HTML strings; every utility class exists", () => {
  const dir = path.join(ROOT, "vps/lab/web");
  const css = read("vps/lab/web/styles.css");
  const used = new Set();
  for (const f of fs.readdirSync(dir)) {
    if (!f.endsWith(".js") || f === "mapview.js" || f === "feedback.js") continue;
    const js = fs.readFileSync(path.join(dir, f), "utf8");
    for (const m of js.matchAll(/style="[^"]*font-size:\s*([0-9.]+)px/g))
      assert.ok(parseFloat(m[1]) >= 14, f + ": inline font-size " + m[1] + "px");
    for (const m of js.matchAll(/class="([^"$]*)/g))
      for (const c of m[1].split(/\s+/)) if (/^(t-sm|fw-400|nowrap|pointer|m[tblr]-\d+)$/.test(c)) used.add(c);
  }
  assert.ok(used.size > 5, "utility classes in use");
  for (const c of used) assert.ok(new RegExp("\\." + c + " \\{").test(css), "styles.css defines ." + c);
});

let failed = 0;
for (const [name, fn] of cases) {
  try { fn(); console.log("[OK ] " + name); }
  catch (e) { failed++; console.log("[FAIL] " + name + "\n       " + e.message); }
}
if (failed) { console.log(failed + " failed"); process.exit(1); }

// The run's index: one Markdown file (read in a terminal or on GitHub) and one HTML page (open
// in a browser to see the shots). Pure: rows in, text out.

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

/** Every distinct problem with the shots it showed up in, worst-spread first. */
export function groupProblems(rows) {
  const by = new Map();
  for (const r of rows) {
    for (const p of r.problems) {
      const k = `${p.check}\u0000${p.what}`;
      if (!by.has(k)) by.set(k, { ...p, shots: [] });
      by.get(k).shots.push(r.label);
    }
  }
  return [...by.values()].sort((a, b) => b.shots.length - a.shots.length || a.check.localeCompare(b.check));
}

const where = (shots) => (shots.length <= 3 ? shots.join(", ") : `${shots.slice(0, 3).join(", ")} +${shots.length - 3} more`);

export function reportMd({ rows, meta }) {
  const groups = groupProblems(rows);
  const out = [
    "# iPad check",
    "",
    `${meta.started_at} · WebKit ${meta.webkit} · timeline ${meta.timeline}`,
    "",
    groups.length ? `**FAIL**: ${groups.length} problem(s) across ${rows.filter((r) => r.problems.length).length} of ${rows.length} shots.` : `**PASS**: ${rows.length} shots, no problems.`,
    "",
  ];
  if (groups.length) {
    out.push("## Problems", "");
    for (const g of groups) out.push(`- [${g.check}] ${g.what} (${g.shots.length}x: ${where(g.shots)})`);
    out.push("");
  }
  out.push("## Shots", "", "| shot | moment | problems |", "| --- | --- | --- |");
  for (const r of rows) out.push(`| [${r.label}](${r.file}) | ${r.frame_t} | ${r.problems.length || ""} |`);
  return `${out.join("\n")}\n`;
}

export function reportHtml({ rows, meta }) {
  const groups = groupProblems(rows);
  const head = groups.length ? `FAIL: ${groups.length} problem(s)` : `PASS: ${rows.length} shots`;
  const probs = groups.map((g) => `<li><b>${esc(g.check)}</b> ${esc(g.what)} <span class="n">(${g.shots.length}x: ${esc(where(g.shots))})</span></li>`).join("");
  const cards = rows
    .map(
      (r) =>
        `<figure class="${r.problems.length ? "bad" : ""}"><a href="${esc(r.file)}"><img loading="lazy" src="${esc(r.file)}" alt="${esc(r.label)}"></a>` +
        `<figcaption><b>${esc(r.label)}</b> · ${esc(r.frame_t)}${r.problems.length ? `<ul>${r.problems.map((p) => `<li>${esc(p.check)}: ${esc(p.what)}</li>`).join("")}</ul>` : ""}</figcaption></figure>`,
    )
    .join("\n");
  return `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>iPad check</title>
<style>body{font:14px system-ui,sans-serif;margin:16px;background:#fff;color:#111}h1{font-size:20px}.n{color:#666}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}figure{margin:0;border:1px solid #ccc;padding:6px}
figure.bad{border-color:#c00}img{width:100%;height:auto}figcaption{font-size:12px}figcaption ul{margin:4px 0;padding-left:16px;color:#c00}</style>
<h1>iPad check: ${esc(head)}</h1><p class="n">${esc(meta.started_at)} · WebKit ${esc(meta.webkit)} · timeline ${esc(meta.timeline)}</p>
${probs ? `<ul>${probs}</ul>` : ""}<div class="grid">${cards}</div>
`;
}

/* explain.js — tap to explain a term (#569).

   A hover title can't show on an iPad. qterms([[term, meaning], ...]) gives the same "?" toggle
   as app.js qhelp(): a 44 px button that shows or hides a short note in the page, under it. The
   note lists each term with its plain meaning. The button is a real <button> with aria-expanded
   and a label naming the terms, so it works from the keyboard and with a screen reader.
   qhToggle (app.js) opens and closes it.

   Plain logic, no DOM: node tests load it (tools/lab-web/explain.test.mjs). */
"use strict";

const Explain = (function () {
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // What the button says to a screen reader: "What GPH means", "What SOG, COG and DTF mean".
  function label(names) {
    if (names.length === 1) return "What " + names[0] + " means";
    return "What " + names.slice(0, -1).join(", ") + " and " + names[names.length - 1] + " mean";
  }

  function terms(pairs) {
    const list = (pairs || []).filter((p) => Array.isArray(p) && p[0] && p[1]);
    if (!list.length) return "";
    return `<span class="qh"><button type="button" class="ghost qh-btn" aria-expanded="false" aria-label="${esc(label(list.map((p) => p[0])))}"
    onclick="qhToggle(event, this)"><span aria-hidden="true">?</span></button><span class="qh-txt qh-terms" hidden>${
      list.map(([t, m]) => `<span class="qh-term"><b>${esc(t)}</b> ${esc(m)}</span>`).join("")}</span></span>`;
  }

  return { terms, label };
})();

const qterms = Explain.terms;

if (typeof module !== "undefined" && module.exports) module.exports = Explain;

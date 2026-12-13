/* Lab theme: day, dusk (default) or night (redesign U1, #372). The colours live in tokens.css,
   shared with the iPad console. Loaded in <head> so the page never paints in the wrong theme.
   This browser remembers the pick; nothing goes to the server. */
(function () {
  "use strict";
  var KEY = "c4lab.theme";
  var ORDER = ["dusk", "day", "night"];
  var LABEL = { day: "Day", dusk: "Dusk", night: "Night" };

  function saved() {
    try { var t = localStorage.getItem(KEY); return ORDER.indexOf(t) >= 0 ? t : "dusk"; }
    catch (e) { return "dusk"; }   // private window: the default
  }
  var cur = "dusk";
  function apply(t) {
    cur = t;
    document.documentElement.setAttribute("data-theme", t);
    var b = document.getElementById("themeBtn");
    if (b) { b.textContent = LABEL[t]; b.setAttribute("aria-label", "Theme: " + LABEL[t] + ". Tap to change"); }
    // canvases (the replay chart) read the colours when they paint: tell them to repaint
    try { document.dispatchEvent(new CustomEvent("c4-theme", { detail: t })); } catch (e) { /* old browser */ }
  }
  function next() {
    var t = ORDER[(ORDER.indexOf(cur) + 1) % ORDER.length];
    try { localStorage.setItem(KEY, t); } catch (e) { /* this visit only */ }
    apply(t);
  }

  apply(saved());
  document.addEventListener("DOMContentLoaded", function () {
    apply(cur);
    var b = document.getElementById("themeBtn");
    if (b) b.addEventListener("click", next);
  });
  if (typeof window !== "undefined") window.LabTheme = { apply: apply, next: next, saved: saved };
})();

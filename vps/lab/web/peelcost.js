/* Sail change cost (#483): the boat's `peel_cost_s`, the seconds a sail change costs on a route.
   Blank = the Lab's default. Shown next to Helm % in Boat > Profile & limits. */
const PC_MIN = 0, PC_MAX = 600;                // the range boats.peel_cost_s accepts

// "" → null (back to the default); whole seconds in range → that; anything else → NaN (ignored)
function pcParse(s) {
  const t = String(s ?? "").trim();
  if (t === "") return null;
  const v = Number(t);
  if (!Number.isFinite(v) || v < PC_MIN || v > PC_MAX) return NaN;
  return Math.round(v);
}

function pcControlHtml(ab) {
  const s = ab && ab.peel_cost_s != null && Number.isFinite(Number(ab.peel_cost_s))
    ? Number(ab.peel_cost_s) : "";
  return `<label title="Seconds a sail change costs this boat on a route. Blank = the Lab's default.">Sail change cost (s) <input type="number" id="optPeel" step="5" min="${PC_MIN}" max="${PC_MAX}" value="${s}" placeholder="default" style="width:64px" onchange="optSavePeel()"></label>`;
}

async function optSavePeel() {
  const el = document.getElementById("optPeel");
  const v = pcParse(el && el.value);
  if (Number.isNaN(v)) return;                 // out of range: not saved
  // just this field, merged on the server (#436); null clears it
  await apiPost("/api/boats/" + encodeURIComponent(Opt.activeBoat) + "/fields", { peel_cost_s: v });
  await reloadBoats(); renderBoatFields();
}

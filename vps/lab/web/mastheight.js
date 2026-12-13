/* Masthead height (#434): the boat's `air_draft_m`, in metres. The debrief uses it to bring the
   logged wind down to 10 m before comparing it with the models. Blank = not set (no correction).
   Shown next to Draft and Helm % in Boat > Profile & limits. */
const MH_MIN = 2, MH_MAX = 80;                 // the range boats.masthead_height_m accepts

// "" → null (clear it); a number in range → metres (0.1 m); anything else → NaN (ignored)
function mhParse(s) {
  const t = String(s ?? "").trim();
  if (t === "") return null;
  const v = Number(t);
  if (!Number.isFinite(v) || v < MH_MIN || v > MH_MAX) return NaN;
  return Math.round(v * 10) / 10;
}

function mhControlHtml(ab) {
  const m = ab && ab.air_draft_m != null && Number.isFinite(Number(ab.air_draft_m))
    ? Number(ab.air_draft_m) : "";
  return `<label title="Masthead height above the water, in metres. The debrief uses it to bring logged wind to 10 m. Blank = not set.">Mast height (m) <input type="number" id="optMast" step="0.1" min="${MH_MIN}" max="${MH_MAX}" value="${m}" style="width:64px" onchange="optSaveMast()"></label>`;
}

async function optSaveMast() {
  const el = document.getElementById("optMast");
  const v = mhParse(el && el.value);
  if (Number.isNaN(v)) return;                 // out of range: not saved
  // just this field, merged on the server (#436); null clears it
  await apiPost("/api/boats/" + encodeURIComponent(Opt.activeBoat) + "/fields", { air_draft_m: v });
  await reloadBoats(); renderBoatFields();
}

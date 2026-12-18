"""#544 step 7: the Boat Agent's prompt describes the sail chart the playbook routed on.

Pins:
  * a bundle with a frozen sail chart: the boat-model line names the chart (label, each sail's TWS
    and TWA range, its overlaps) and says sail calls come from it; the old crossover-table words,
    jib bands and Code 0 band are gone; the reef points stay;
  * a bundle from before the chart (old boat_model shape, no `sail_chart`), or a broken chart:
    exactly the old crossover text;
  * the chart line is compact (CHART_MAX_CHARS) even for the biggest chart the Lab allows, and the
    whole decision-brief prompt (system + the worst-case seed + tool specs) still fits the GPU's
    context (LLM_NUM_CTX 6144, with the reply reserve) — with the chart no bigger than without;
  * the sail tool's description says chart, not crossovers; deterministic texts say "chart" when
    the advice came from one.

Pure, no network.
    cd pi/orin && python3 -m copilot.test_sail_chart_prompt
"""
import copy
import sys

from . import briefs as briefs_mod
from . import config
from . import copilot
from . import llm
from . import narrate
from . import playbook as playbook_mod
from . import tools

ok = True


def check(name, cond):
    global ok
    ok = ok and bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}")


def sq(a0, a1, t0, t1):
    return [[a0, t0], [a0, t1], [a1, t1], [a1, t0]]


LOCK = {"race_id": "r1", "race_name": "Race 1", "at": 1, "boat_id": "boat-a"}
CHART = {"version": 5, "locked": LOCK, "sails": [
    {"name": "J1", "color": "#4f6bed", "polygon": sq(30, 100, 0, 14)},
    {"name": "J2", "color": "#3fbf5f", "polygon": sq(30, 100, 12, 20)},
    {"name": "A3", "color": "#e04a5a", "polygon": sq(100, 150, 0, 20)},
    {"name": "S1", "color": "#f2c230", "polygon": sq(150, 180, 0, 25)}]}

OLD_MODEL = {"boat_id": "boat-a", "name": "Boat A", "draft_ft": 6.5,
             "sail_inventory": ["J1", "J2", "J3", "C0", "A3", "S1"],
             "jib_crossovers": [{"sail": "J1", "tws_max": 14}, {"sail": "J2", "tws_min": 14,
                                                                "tws_max": 20},
                                {"sail": "J3", "tws_min": 20}],
             "code0": {"enabled": True, "tws_max": 12, "twa_min": 60, "twa_max": 110},
             "main_reefs": {"r1_tws_kn": 18}}


def variants(n=6, words=60):
    blurb = " ".join(["breeze"] * words)
    return [{"id": f"v{i}", "summary": blurb, "what_flips_it": blurb,
             "sail_plan": [{"sail": "J1"}, {"sail": "A3"}, {"sail": "J2"}]} for i in range(n)]


def bundle(chart=None, model=OLD_MODEL):
    b = {"race_id": "r1", "boat_model": copy.deepcopy(model), "variants": variants()}
    if chart is not None:
        b["sail_chart"] = chart
    return b


print("== the chart in the prompt")
d = playbook_mod.Playbook(bundle(CHART)).digest()
check("names the chart and that calls come from it",
      "Sail chart (Locked for Race 1 (v5))" in d and "frozen sail chart" in d)
check("each sail's TWS/TWA range", "J1 0–14/30–100" in d and "A3 0–20/100–150" in d)
check("its overlaps", "Overlaps (the fastest on its own polar wins): J1+J2." in d)
check("no crossover table, jib bands or Code 0 band",
      "crossover" not in d and "Upwind jib by wind" not in d and "Code 0" not in d)
check("reef points stay", "reef 1 at ~18+ kn" in d)

print("== old bundles keep the old text")
old = playbook_mod.Playbook(bundle()).digest()
check("no chart: the crossover table text", "frozen crossover table" in old
      and "Upwind jib by wind: J1 <14; J2 14–20; J3 20+." in old and "Code 0 (light-air" in old)
check("no chart: nothing about a chart", "Sail chart" not in old)
broken = copy.deepcopy(CHART)
broken["sails"][0]["polygon"] = [[30, 0]]
check("a broken chart reads as none", playbook_mod.Playbook(bundle(broken)).digest() == old)
check("an empty chart reads as none",
      playbook_mod.Playbook(bundle({"version": 1, "sails": []})).digest() == old)

print("== the GPU's context budget")
big = {"version": 99, "locked": dict(LOCK, race_name="A long race name for the biggest chart"),
       "sails": []}
for i in range(16):                       # the Lab's limits: 16 sails, 40 points each
    a0, t0 = 30.25 + i * 8.5, (i % 4) * 6.25
    pts = [[a0 + 20 * k / 19, t0 + (k % 2) * 0.5] for k in range(20)] + \
          [[a0 + 20 - 20 * k / 19, t0 + 12 + (k % 2) * 0.5] for k in range(20)]
    big["sails"].append({"name": f"SAIL-{i:02d}-LONGNAME", "color": "#336699", "polygon": pts})
txt = playbook_mod.chart_text(big)
check(f"the biggest chart's line is compact ({len(txt or '')} <= "
      f"{playbook_mod.CHART_MAX_CHARS} chars)",
      txt is not None and len(txt) <= playbook_mod.CHART_MAX_CHARS)
check("…and still names every sail", txt is not None and "SAIL-15-LONGNAME" in txt)


def worst_brief(pb):
    """The decision brief's first request at its biggest: every default fact at its trim size."""
    blob = {f"k{i}": "x" * 40 for i in range(40)}
    snap = {name: dict(blob, available=True) for name in copilot._DEFAULT_GATHER}
    msgs = [{"role": "system", "content": copilot._system_prompt(pb)},
            {"role": "user", "content": "Give me a read.\n\n" + copilot._facts_digest(snap)}]
    return llm.estimate_tokens(msgs, tools.TOOL_SPECS) + config.LLM_REPLY_RESERVE


with_chart = worst_brief(playbook_mod.Playbook(bundle(big)))
without = worst_brief(playbook_mod.Playbook(bundle()))
print(f"  worst-case brief: {with_chart} tokens with the chart, {without} without, "
      f"context {config.LLM_NUM_CTX}")
check("the brief with the biggest chart fits 6144", with_chart <= 6144)
check("check_budget lets it through", llm.check_budget(
    [{"role": "system", "content": copilot._system_prompt(playbook_mod.Playbook(bundle(big)))}],
    tools.TOOL_SPECS, 6144) > 0)
check("the chart costs no more than the crossover text it replaces + CHART_MAX_CHARS",
      with_chart - without <= playbook_mod.CHART_MAX_CHARS / config.LLM_CHARS_PER_TOKEN + 1)

print("== tool and deterministic words")
desc = next(t for t in tools.TOOL_SPECS
            if t["function"]["name"] == "get_sail_advice")["function"]["description"]
check("the sail tool says chart, not crossovers", "sail chart" in desc and "crossover" not in desc)
chart_sail = {"available": True, "optimal_sail": "A3", "wrong_sail": True, "hoisted_sail": "J1",
              "source": "chart"}
c = narrate._sail_callouts(chart_sail)
check("callout: 'sail chart says'", c and "sail chart says A3" in c[0]["detail"])
c = narrate._sail_callouts(dict(chart_sail, source=None))
check("callout with no chart: as before", c and "engine crossover says A3" in c[0]["detail"])

sys.exit(0 if ok else 1)

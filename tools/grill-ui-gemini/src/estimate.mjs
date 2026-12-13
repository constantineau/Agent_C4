// What a run will cost, printed before anything is spent: the static review (one call per
// screen x persona) and the walkthroughs (one call per step). "Expected" is a typical run;
// "worst" is every call using its whole output allowance and every task its whole step cap.
import { costUsd, IMAGE_TOKENS, textTokens } from "./models.mjs";
import { personasFor } from "./personas.mjs";
import { sourceBlock } from "./screens.mjs";

// medium thinking used ~7-8k output tokens on an 18-shot console call: 8k cut replies off
export const REVIEW_OUT_TYPICAL = 8000;
export const REVIEW_OUT_MAX = 16000;
const REVIEW_PROMPT = 2500; // system prompt + checklists + screen text, tokens
const STEP_IN_TEXT = 4000; // walker system prompt + controls list + history, tokens
const STEP_OUT_TYPICAL = 900;
export const STEP_OUT_MAX = 3000;
const TYPICAL_STEPS = 8;
export const DEFAULT_STEP_CAP = 15;

export function estimateReview(screens, { repoDir, sizes, personas, model, resolution = "high", sourceChars = 120000 }) {
  let expected = 0;
  let worst = 0;
  let calls = 0;
  for (const s of screens) {
    const shots = s.states.length * sizes.length;
    const input = REVIEW_PROMPT + textTokens(sourceBlock(repoDir, s, sourceChars)) + shots * (IMAGE_TOKENS[resolution] + 30);
    const n = personasFor(s, personas).length;
    calls += n;
    expected += n * costUsd(model, input, REVIEW_OUT_TYPICAL);
    worst += n * costUsd(model, input, REVIEW_OUT_MAX);
  }
  return { expected, worst, calls };
}

export function estimateWalk(tasks, { model, resolution = "high", cap = DEFAULT_STEP_CAP } = {}) {
  const input = STEP_IN_TEXT + IMAGE_TOKENS[resolution];
  const steps = (t) => Math.min(t.step_cap ?? cap, cap);
  return {
    expected: tasks.reduce((s, t) => s + Math.min(TYPICAL_STEPS, steps(t)) * costUsd(model, input, STEP_OUT_TYPICAL), 0),
    worst: tasks.reduce((s, t) => s + steps(t) * costUsd(model, input, STEP_OUT_MAX), 0),
  };
}

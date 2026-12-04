/**
 * Turns the analyzer's progress updates (stage, message, percent) into the
 * active step of the "Analysing your document" screen.
 */

export const ANALYSIS_STEPS = [
  { label: "Sending your document" },
  { label: "Reading your document" },
  { label: "Checking formatting rules" },
  { label: "Calculating your results" },
];

const STAGE_STEP = {
  queued: 0,
  uploading: 0,
  starting: 0,
  parsing: 1,
  checking: 2,
  running: 2,
  scoring: 3,
};

/** Stages that must not pull the UI backwards (transient network / ML blips). */
const HOLD_STAGES = new Set(["reconnecting"]);

/**
 * Lowest on-screen percent for each step. The screen shows 15 + 0.85 × the analyzer's
 * percent (see analyzeDocument), and the analyzer reports reading from 12%,
 * checks from 48%, and scoring at 92%.
 */
const PERCENT_STEP = [
  [93, 3],
  [55, 2],
  [25, 1],
];

/** Rank used so clients never regress stage across polls. */
export function stageRank(stage) {
  const key = String(stage || "").toLowerCase();
  if (key === "done") return 100;
  if (key === "failed") return 100;
  if (HOLD_STAGES.has(key)) return -1;
  return STAGE_STEP[key] ?? 0;
}

function stepFromMessage(message) {
  if (/scor|summar|comput|writing issue|explanation/i.test(message)) return 3;
  if (/checking the file/i.test(message)) return 1;
  if (/complian|rule|check/i.test(message)) return 2;
  if (/pars|read/i.test(message)) return 1;
  return 0;
}

function stepFromPercent(percent) {
  const value = Number(percent) || 0;
  return PERCENT_STEP.find(([min]) => value >= min)?.[1] ?? 0;
}

/**
 * @param {{ stage?: string, message?: string, percent?: number }} progress
 * @param {{ minStepIndex?: number }} [opts]  Floor so labels never flicker backwards.
 * @returns {{ stepIndex: number, done: boolean }}
 *   stepIndex is the active index into ANALYSIS_STEPS (ANALYSIS_STEPS.length once done).
 */
export function describeAnalysisProgress(progress, opts = {}) {
  const stage = String(progress?.stage || "queued").toLowerCase();
  const message = String(progress?.message || "");
  const minStep = Math.max(0, Number(opts.minStepIndex) || 0);

  if (stage === "done") {
    return { stepIndex: ANALYSIS_STEPS.length, done: true };
  }

  if (HOLD_STAGES.has(stage)) {
    return {
      stepIndex: Math.min(minStep, ANALYSIS_STEPS.length - 1),
      done: false,
    };
  }

  const stepIndex = Math.max(
    minStep,
    STAGE_STEP[stage] ?? 0,
    stepFromMessage(message),
    stepFromPercent(progress?.percent)
  );
  return { stepIndex, done: false };
}

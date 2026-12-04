import { describe, expect, it } from "vitest";
import { describeAnalysisProgress, stageRank } from "./analysisProgress.js";

describe("describeAnalysisProgress", () => {
  it("maps stages forward", () => {
    expect(describeAnalysisProgress({ stage: "parsing", percent: 20 }).stepIndex).toBe(1);
    expect(describeAnalysisProgress({ stage: "checking", percent: 60 }).stepIndex).toBe(2);
    expect(describeAnalysisProgress({ stage: "scoring", percent: 92 }).stepIndex).toBe(3);
    expect(describeAnalysisProgress({ stage: "done" }).done).toBe(true);
  });

  it("never drops below minStepIndex (no label flicker)", () => {
    const hold = describeAnalysisProgress(
      { stage: "parsing", percent: 4, message: "Downloading document" },
      { minStepIndex: 2 }
    );
    expect(hold.stepIndex).toBe(2);

    const reconnect = describeAnalysisProgress(
      { stage: "reconnecting", percent: null, message: "Connection lost - retrying…" },
      { minStepIndex: 2 }
    );
    expect(reconnect.stepIndex).toBe(2);
  });

  it("treats writing-explanations as calculating results", () => {
    expect(
      describeAnalysisProgress({
        stage: "checking",
        percent: 84,
        message: "Writing issue explanations",
      }).stepIndex
    ).toBe(3);
  });
});

describe("stageRank", () => {
  it("ranks hold stages below real work so clients can keep previous", () => {
    expect(stageRank("reconnecting")).toBe(-1);
    expect(stageRank("checking")).toBeGreaterThan(stageRank("parsing"));
    expect(stageRank("done")).toBe(100);
  });
});

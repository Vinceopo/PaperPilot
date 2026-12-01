import { describe, expect, it } from "vitest";
import {
  reconcileDisplayedUnits,
  resolveCategoryUnitDisplays,
} from "./scoreFormat.js";

describe("unit vs issue vocabulary", () => {
  it("keeps Total = Compliant + Non-Compliant even when issue cards exceed failed units", () => {
    const categoryCards = resolveCategoryUnitDisplays([
      { metric: "Fonts", unitsChecked: 100, unitsPassed: 90, unitsFailed: 10, issueCount: 40 },
      { metric: "Captions", unitsChecked: 20, unitsPassed: 18, unitsFailed: 2, issueCount: 8 },
    ]);
    const tracedIssueCards = 48; // can exceed unit failures
    const units = reconcileDisplayedUnits(
      { unitsChecked: 120, unitsPassed: 108, unitsFailed: 12 },
      categoryCards,
    );
    expect(units.total).toBe(120);
    expect(units.nonCompliant).toBe(12);
    expect(units.compliant).toBe(108);
    expect(units.compliant + units.nonCompliant).toBe(units.total);
    expect(tracedIssueCards).toBeGreaterThan(units.nonCompliant);
    // Guard: never derive compliant units by subtracting issue cards from total.
    const wrongCompliant = Math.max(0, units.total - tracedIssueCards);
    expect(wrongCompliant).toBe(72);
    expect(units.compliant).not.toBe(wrongCompliant);
  });

  it("never lets non-compliant units exceed total", () => {
    const units = reconcileDisplayedUnits(
      { unitsChecked: 10, unitsPassed: 0, unitsFailed: 25 },
      resolveCategoryUnitDisplays([
        { metric: "Fonts", unitsChecked: 10, unitsPassed: 0, unitsFailed: 25 },
      ]),
    );
    expect(units.nonCompliant).toBeLessThanOrEqual(units.total);
    expect(units.compliant + units.nonCompliant).toBe(units.total);
  });
});

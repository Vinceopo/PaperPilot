import { describe, expect, it } from "vitest";
import {
  alignHeaderTilesToTracedIssues,
  reconcileDisplayedUnits,
  resolveCategoryUnitDisplays,
} from "./scoreFormat.js";

describe("header tiles use failed units (not Issue Tracing cards)", () => {
  it("keeps Compliant/Non-Compliant on unit counts even when issue cards are higher", () => {
    const categoryCards = resolveCategoryUnitDisplays([
      { metric: "Fonts", unitsChecked: 100, unitsPassed: 90, unitsFailed: 10, issueCount: 40 },
      { metric: "Captions", unitsChecked: 20, unitsPassed: 18, unitsFailed: 2, issueCount: 8 },
    ]);
    const header = reconcileDisplayedUnits(
      { unitsChecked: 120, unitsPassed: 108, unitsFailed: 12 },
      categoryCards,
    );

    expect(header.total).toBe(120);
    expect(header.nonCompliant).toBe(12);
    expect(header.compliant).toBe(108);
    expect(header.compliant + header.nonCompliant).toBe(header.total);
  });

  it("does not treat a lower issue-card count as extra compliant units", () => {
    const unitTiles = reconcileDisplayedUnits(
      { unitsChecked: 287, unitsPassed: 0, unitsFailed: 287 },
      resolveCategoryUnitDisplays([
        { metric: "Line Spacing", unitsChecked: 287, unitsPassed: 0, unitsFailed: 287 },
      ]),
    );
    // 285 Issue Tracing cards must not invent 2 "compliant" units.
    const header = alignHeaderTilesToTracedIssues(unitTiles, 285);

    expect(header.total).toBe(287);
    expect(header.nonCompliant).toBe(287);
    expect(header.compliant).toBe(0);
    expect(header.compliant + header.nonCompliant).toBe(header.total);
  });

  it("never lets unit-based non-compliant exceed total", () => {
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

import { describe, expect, it } from "vitest";
import {
  alignHeaderTilesToTracedIssues,
  reconcileDisplayedUnits,
  resolveCategoryUnitDisplays,
} from "./scoreFormat.js";

describe("header tiles vs Issue Tracing (any file / any rules)", () => {
  it("keeps Total as checked units, Non-Compliant as traced issues, and Total = Compliant + Non-Compliant", () => {
    const categoryCards = resolveCategoryUnitDisplays([
      { metric: "Fonts", unitsChecked: 100, unitsPassed: 90, unitsFailed: 10, issueCount: 40 },
      { metric: "Captions", unitsChecked: 20, unitsPassed: 18, unitsFailed: 2, issueCount: 8 },
    ]);
    const unitTiles = reconcileDisplayedUnits(
      { unitsChecked: 120, unitsPassed: 108, unitsFailed: 12 },
      categoryCards,
    );
    // Multi-finding units: issue cards can exceed failed units on any manuscript.
    const tracedIssueCards = 48;
    const header = alignHeaderTilesToTracedIssues(unitTiles, tracedIssueCards);

    expect(header.total).toBe(120);
    expect(header.nonCompliant).toBe(tracedIssueCards);
    expect(header.compliant).toBe(120 - 48);
    expect(header.compliant + header.nonCompliant).toBe(header.total);
  });

  it("stays consistent when issue cards are below failed units after filtering", () => {
    const unitTiles = reconcileDisplayedUnits(
      { unitsChecked: 50, unitsPassed: 40, unitsFailed: 10 },
      resolveCategoryUnitDisplays([
        { metric: "Fonts", unitsChecked: 50, unitsPassed: 40, unitsFailed: 10 },
      ]),
    );
    const tracedIssueCards = 7;
    const header = alignHeaderTilesToTracedIssues(unitTiles, tracedIssueCards);

    expect(header.total).toBe(50);
    expect(header.nonCompliant).toBe(7);
    expect(header.compliant).toBe(43);
    expect(header.compliant + header.nonCompliant).toBe(header.total);
  });

  it("raises Total when issue cards exceed checked units so Compliant stays non-negative", () => {
    const header = alignHeaderTilesToTracedIssues(
      { total: 10, compliant: 8, nonCompliant: 2 },
      25,
    );
    expect(header.nonCompliant).toBe(25);
    expect(header.total).toBe(25);
    expect(header.compliant).toBe(0);
    expect(header.compliant + header.nonCompliant).toBe(header.total);
  });

  it("handles zero units with only issue findings (unit-less checks)", () => {
    const header = alignHeaderTilesToTracedIssues(
      { total: 0, compliant: 0, nonCompliant: 0 },
      3,
    );
    expect(header.nonCompliant).toBe(3);
    expect(header.compliant).toBe(0);
    expect(header.total).toBe(3);
  });

  it("never lets unit-based non-compliant exceed total before issue alignment", () => {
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

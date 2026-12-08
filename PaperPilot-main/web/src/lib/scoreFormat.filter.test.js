import { describe, expect, it } from "vitest";
import {
  activeScoreCategoriesFromRules,
  displayScoreCategory,
  filterIssuesByActiveRules,
  filterScoreBreakdownByRules,
  formatCategoryIssuesDetail,
  formatOverallScore,
  resolveScoreCategory,
} from "./scoreFormat.js";

describe("formatCategoryIssuesDetail", () => {
  it("shows traced finding counts (can differ from failed units)", () => {
    expect(formatCategoryIssuesDetail(285, 287)).toBe(
      "285 issues found on 287 total units checked"
    );
    expect(formatCategoryIssuesDetail(40, 10)).toBe(
      "40 issues found on 10 total units checked"
    );
    expect(formatCategoryIssuesDetail(0, 50)).toBe(
      "0 issues found on 50 total units checked"
    );
  });

  it("appends undetermined lines when present", () => {
    expect(formatCategoryIssuesDetail(3, 10, 2)).toBe(
      "3 issues found on 10 total units checked · 2 lines not evaluated"
    );
  });
});

describe("formatOverallScore", () => {
  it("never rounds up to 100 when issues remain", () => {
    expect(formatOverallScore(99.6, { issueCount: 1 })).toBe("99");
    expect(formatOverallScore(99.9, { issueCount: 3 })).toBe("99");
    expect(formatOverallScore(100, { issueCount: 1 })).toBe("99");
  });

  it("shows 100 only when perfect and issue-free", () => {
    expect(formatOverallScore(100, { issueCount: 0 })).toBe("100");
    expect(formatOverallScore(99.2, { issueCount: 0 })).toBe("99");
  });
});

describe("score breakdown rule filtering", () => {
  it("maps Spacing to Line Spacing for display", () => {
    expect(displayScoreCategory("Spacing")).toBe("Line Spacing");
    expect(displayScoreCategory("Captions")).toBe("Captions");
  });

  it("activates Margins for set sides / landscape and Alignment for page overrides", () => {
    const gutterOnly = activeScoreCategoriesFromRules({
      margins_inches: { gutter: 0.5 },
    });
    // Gutter alone is not a unit side — it only adjusts left when left is set.
    expect(gutterOnly.has("Margins")).toBe(false);

    const active = activeScoreCategoriesFromRules({
      margins_inches: { left: 1.0, gutter: 0.5 },
      paper: { landscape_pages: "none" },
      alignment_page_overrides: { page_2: "center" },
      table_layout_requirements: ["Table 1 TITLE"],
    });
    expect(active.has("Margins")).toBe(true);
    expect(active.has("Alignment")).toBe(true);
    expect(active.has("Captions")).toBe(true);
  });

  it("keeps Spacing rows and hides IGNORE / not_applicable categories", () => {
    const rows = filterScoreBreakdownByRules(
      [
        { metric: "Spacing", status: "fail", unitsChecked: 10, unitsFailed: 2 },
        { metric: "Captions", status: "not_applicable", unitsChecked: 0 },
        { metric: "Citations", status: "not_applicable", unitsChecked: 0 },
      ],
      { line_spacing: 2 },
    );
    expect(rows).toHaveLength(1);
    expect(rows[0].metric).toBe("Line Spacing");
    expect(rows.every((row) => row.status !== "not_applicable")).toBe(true);
  });

  it("hides categories whose Format Mechanics rules are blank / IGNORE", () => {
    const rows = filterScoreBreakdownByRules(
      [
        { metric: "Fonts", status: "pass", unitsChecked: 5, unitsFailed: 0 },
        { metric: "Captions", status: "pass", unitsChecked: 2, unitsFailed: 0 },
        { metric: "Citations", status: "fail", unitsChecked: 3, unitsFailed: 1 },
      ],
      {
        font: { type: "Times New Roman", body_size: 12 },
        citation_style: "IGNORE",
        table_layout_requirements: "",
        figure_layout_requirements: "IGNORE",
      },
    );
    expect(rows.map((row) => row.metric)).toEqual(["Fonts"]);
  });

  it("does not wipe breakdown when rules are empty", () => {
    const rows = filterScoreBreakdownByRules(
      [
        { metric: "Fonts", status: "pass", unitsChecked: 3, unitsFailed: 0 },
        { metric: "Captions", status: "not_applicable", unitsChecked: 0 },
      ],
      {},
    );
    expect(rows).toHaveLength(1);
    expect(rows[0].metric).toBe("Fonts");
  });

  it("keeps issues whose section is General but type maps to an active category", () => {
    const issues = filterIssuesByActiveRules(
      [
        { section: "General", issue_type: "line_spacing", finding: "bad spacing" },
        { section: "Spacing", issue_type: "line_spacing", finding: "also spacing" },
        { section: "Captions", issue_type: "table_caption", finding: "caption" },
      ],
      { line_spacing: 2 },
    );
    expect(issues).toHaveLength(2);
    expect(issues.every((item) => resolveScoreCategory(item) === "Line Spacing")).toBe(true);
  });
});

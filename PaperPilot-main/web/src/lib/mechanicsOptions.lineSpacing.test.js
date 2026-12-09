import { describe, expect, it } from "vitest";
import {
  canonicalLineSpacing,
  isIncompleteNumericEntry,
} from "./mechanicsOptions.js";
import { formToRules, parseLineSpacing } from "./formatMechanicsForm.js";

describe("manual Format Fields line spacing entry", () => {
  it("keeps incomplete decimals intact so typing 2.4 does not become 24", () => {
    expect(isIncompleteNumericEntry("2.")).toBe(true);
    expect(isIncompleteNumericEntry(".")).toBe(true);
    expect(isIncompleteNumericEntry("2.4")).toBe(false);

    expect(canonicalLineSpacing("2.")).toBe("2.");
    expect(canonicalLineSpacing(".")).toBe(".");
    expect(canonicalLineSpacing("2.4")).toBe("2.4");
  });

  it("accepts arbitrary complete multiples outside the preset list", () => {
    expect(canonicalLineSpacing("1.08")).toBe("1.08");
    expect(canonicalLineSpacing("2.25")).toBe("2.25");
    expect(canonicalLineSpacing("1,75")).toBe("1.75");
  });

  it("still maps named / exact-preset values after a complete entry", () => {
    expect(canonicalLineSpacing("Double")).toBe("2");
    expect(canonicalLineSpacing("single")).toBe("1");
    expect(canonicalLineSpacing("2.0")).toBe("2");
    expect(canonicalLineSpacing("1.50")).toBe("1.5");
  });

  it("keeps any complete custom multiple the user typed (no near-preset snap)", () => {
    for (const value of ["0.95", "1.08", "1.23", "1.37", "1.62", "1.88", "2.25", "2.75"]) {
      expect(canonicalLineSpacing(value)).toBe(value);
    }
  });

  it("saves typed multiples into rules without forcing a preset", () => {
    for (const value of ["2.4", "1.23", "1.88"]) {
      const rules = formToRules({
        name: "School Guide",
        spacing: value,
        headings: [],
      });
      expect(rules.spacing).toBe(value);
      expect(rules.line_spacing).toBe(Number(value));
      expect(parseLineSpacing(value)).toBe(Number(value));
    }
  });

  it("does not invent a line-spacing number for unrelated wording", () => {
    expect(parseLineSpacing("use publisher template")).toBe(null);
    expect(canonicalLineSpacing("use publisher template")).toBe("use publisher template");
  });
});

import { describe, expect, it } from "vitest";
import { resolveGeneratedAt } from "./scanMapper.js";

describe("resolveGeneratedAt", () => {
  it("prefers completed_at over everything else", () => {
    expect(
      resolveGeneratedAt({
        completed_at: "2026-12-10T11:05:00.000Z",
        updated_at: "2026-12-10T11:99:00.000Z",
        status: "done",
        generatedAt: "2026-01-01T00:00:00.000Z",
      })
    ).toBe("2026-12-10T11:05:00.000Z");
  });

  it("uses updated_at only for finished legacy scans", () => {
    expect(
      resolveGeneratedAt({ status: "done", updated_at: "2026-12-10T11:05:00.000Z" })
    ).toBe("2026-12-10T11:05:00.000Z");
    expect(
      resolveGeneratedAt({ status: "failed", updated_at: "2026-12-10T11:06:00.000Z" })
    ).toBe("2026-12-10T11:06:00.000Z");
  });

  it("does not use updated_at while running or invent the current time", () => {
    expect(resolveGeneratedAt({ status: "running", updated_at: "2026-12-10T11:04:00.000Z" })).toBe(
      null
    );
    expect(resolveGeneratedAt({})).toBe(null);
    expect(resolveGeneratedAt({ status: "done" })).toBe(null);
  });
});

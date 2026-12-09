import { describe, expect, it } from "vitest";
import {
  latestScanTimeMs,
  latestVersion,
  scanTimeMs,
  sortManuscriptsByLatestScan,
} from "./scoreBand.js";
import { dedupeManuscriptsByTitle, upsertFromScanResult } from "./scannedLibrary.js";

describe("scanTimeMs", () => {
  it("parses full ISO ahead of an earlier date-only day", () => {
    expect(scanTimeMs("2026-12-09T20:00:00.000Z")).toBeGreaterThan(scanTimeMs("2026-12-08"));
  });

  it("orders same-day clock times by instant, not string prefix", () => {
    expect(scanTimeMs("2026-12-09T18:00:00.000Z")).toBeGreaterThan(
      scanTimeMs("2026-12-09T09:00:00.000Z")
    );
  });
});

describe("sortManuscriptsByLatestScan", () => {
  it("puts the most recently scanned manuscript first within the same calendar day", () => {
    const items = [
      {
        id: "older",
        title: "Paperpilot",
        versions: [
          {
            versionNumber: 53,
            scannedAt: "2026-12-09T09:00:00.000Z",
            scannedDate: "2026-12-09",
            score: 97,
          },
        ],
      },
      {
        id: "mid",
        title: "ieee",
        versions: [
          {
            versionNumber: 18,
            scannedAt: "2026-12-09T10:00:00.000Z",
            scannedDate: "2026-12-09",
            score: 47,
          },
        ],
      },
      {
        id: "newest",
        title: "ALL",
        versions: [
          {
            versionNumber: 8,
            scannedAt: "2026-12-09T12:30:00.000Z",
            scannedDate: "2026-12-09",
            score: 55,
          },
        ],
      },
    ];
    const sorted = sortManuscriptsByLatestScan(items);
    expect(sorted.map((m) => m.id)).toEqual(["newest", "mid", "older"]);
  });

  it("uses the newest scan activity across versions, not only the highest version number", () => {
    const manuscript = {
      id: "m1",
      title: "Mixed",
      versions: [
        {
          versionNumber: 10,
          scannedAt: "2026-12-01T08:00:00.000Z",
          scannedDate: "2026-12-01",
        },
        {
          versionNumber: 9,
          scannedAt: "2026-12-09T15:00:00.000Z",
          scannedDate: "2026-12-09",
        },
      ],
    };
    expect(latestVersion(manuscript).versionNumber).toBe(10);
    expect(latestScanTimeMs(manuscript)).toBe(scanTimeMs("2026-12-09T15:00:00.000Z"));
  });
});

describe("upsertFromScanResult pin", () => {
  it("surfaces the just-scanned manuscript at the top without relying on a refresh", () => {
    const prior = dedupeManuscriptsByTitle([
      {
        id: "doc-a",
        title: "Paperpilot",
        versions: [
          {
            id: "v1",
            versionNumber: 1,
            scannedAt: "2026-12-09T09:00:00.000Z",
            scannedDate: "2026-12-09",
            score: 90,
          },
        ],
      },
      {
        id: "doc-b",
        title: "ieee",
        versions: [
          {
            id: "v2",
            versionNumber: 1,
            scannedAt: "2026-12-09T10:00:00.000Z",
            scannedDate: "2026-12-09",
            score: 40,
          },
        ],
      },
    ]);
    const next = upsertFromScanResult(prior, {
      documentId: "doc-c",
      documentTitle: "ALL",
      overallScore: 55,
      scannedAt: "2026-12-09T11:00:00.000Z",
      scanId: "scan-all-1",
      formatChecks: [],
      scoreBreakdown: [],
    });
    expect(next[0].title).toBe("ALL");
    expect(next[0].id).toBe("doc-c");
  });
});

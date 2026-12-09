import { describe, expect, it } from "vitest";
import { mergeServerScans } from "./scannedLibrary.js";

function manuscriptWithVersions(versions) {
  return [
    {
      id: "ms-1",
      title: "Thesis",
      versions,
    },
  ];
}

describe("mergeServerScans", () => {
  it("drops trimmed local versions whose scan is absent from the live inventory", () => {
    const local = manuscriptWithVersions([
      {
        id: "ver-gone",
        versionNumber: 1,
        score: 54,
        scanId: "scan-gone",
        trimmed: true,
        scanResult: null,
        issues: [],
        breakdown: [],
      },
      {
        id: "ver-live",
        versionNumber: 2,
        score: 80,
        scanId: "scan-live",
        trimmed: true,
        scanResult: null,
        issues: [],
        breakdown: [],
      },
    ]);
    const { items, changed } = mergeServerScans(
      local,
      [{ id: "scan-live", version_number: 2, overall_score: 80, title: "Thesis", manuscript_id: "ms-1" }],
      new Set(),
      []
    );
    expect(changed).toBeGreaterThan(0);
    expect(items).toHaveLength(1);
    expect(items[0].versions.map((v) => v.scanId)).toEqual(["scan-live"]);
  });

  it("keeps a full local scanResult even when the server inventory no longer lists it", () => {
    const local = manuscriptWithVersions([
      {
        id: "ver-full",
        versionNumber: 1,
        score: 70,
        scanId: "scan-full",
        trimmed: false,
        scanResult: { scanId: "scan-full", overallScore: 70 },
        issues: [],
        breakdown: [{ section: "General", score: 70 }],
      },
    ]);
    const { items, changed } = mergeServerScans(local, [], new Set(), []);
    expect(changed).toBe(0);
    expect(items[0].versions).toHaveLength(1);
    expect(items[0].versions[0].scanId).toBe("scan-full");
  });

  it("still drops versions listed in deleted tombstones", () => {
    const local = manuscriptWithVersions([
      {
        id: "ver-del",
        versionNumber: 1,
        score: 40,
        scanId: "scan-del",
        trimmed: false,
        scanResult: { scanId: "scan-del", overallScore: 40 },
        issues: [],
        breakdown: [],
      },
    ]);
    const { items, changed } = mergeServerScans(local, [], new Set(), ["scan-del"]);
    expect(changed).toBeGreaterThan(0);
    expect(items).toHaveLength(0);
  });
});

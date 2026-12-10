import { describe, expect, it } from "vitest";
import {
  excerptNeedles,
  findPdfWordItem,
  isApproximateTracing,
  isIndentationIssue,
  isValidNormalizedBbox,
  pageAlign,
  pageRegion,
  pickBestRects,
  resolveDocxHighlight,
  resolveDocxPageIndex,
  resolvePdfMarkY,
  shouldUsePaginationEdge,
  slicePdfItemBox,
  visualLineTarget,
  resolveIssuePaintPlan,
  wantsWordHighlight,
  wordMatchIndexes,
} from "./documentPreviewLocate.js";

describe("visualLineTarget", () => {
  const blocks = [
    { lineHeight: 20, height: 20, leadingLines: 3, trailingLines: 2 },
    { lineHeight: 20, height: 40, leadingLines: 0, trailingLines: 0 },
  ];

  it("snaps leading blank gaps onto the first content line", () => {
    expect(visualLineTarget(blocks, 1)).toEqual({ index: 0, delta: 0 });
    expect(visualLineTarget(blocks, 2)).toEqual({ index: 0, delta: 0 });
    expect(visualLineTarget(blocks, 3)).toEqual({ index: 0, delta: 0 });
  });

  it("keeps content lines inside the paragraph", () => {
    // lines 1-3 leading (snapped), line 4 = first content line of block 0
    expect(visualLineTarget(blocks, 4)).toEqual({ index: 0, delta: 0 });
  });

  it("snaps trailing blank gaps onto the last content line", () => {
    // block0: 3 leading + 1 content + 2 trailing = 6; block1 starts at 7
    // line 5-6 were trailing of block0 → last content (delta 0 for 1-line block)
    expect(visualLineTarget(blocks, 5)).toEqual({ index: 0, delta: 0 });
    expect(visualLineTarget(blocks, 6)).toEqual({ index: 0, delta: 0 });
  });

  it("keeps distinct content lines inside a multi-line block unique", () => {
    const multi = [{ lineHeight: 18, height: 54, leadingLines: 0, trailingLines: 0 }];
    expect(visualLineTarget(multi, 1)).toEqual({ index: 0, delta: 0 });
    expect(visualLineTarget(multi, 2)).toEqual({ index: 0, delta: 18 });
    expect(visualLineTarget(multi, 3)).toEqual({ index: 0, delta: 36 });
  });
});

describe("excerptNeedles", () => {
  it("keeps short titles locatable", () => {
    expect(excerptNeedles("By:")).toContain("by:");
    expect(excerptNeedles("A Research Proposal")[0]).toBe("a research proposal");
  });

  it("ignores empty excerpts", () => {
    expect(excerptNeedles("")).toEqual([]);
    expect(excerptNeedles(" ")).toEqual([]);
  });

  it("skips tail needles for paragraph-start / indent excerpts", () => {
    const text =
      "students prepare manuscripts with careful attention to indent rules across pages and chapters";
    const tail = text.slice(-40).trim();
    const normal = excerptNeedles(text);
    const startOnly = excerptNeedles(text, { paragraphStart: true });
    expect(normal).toContain(tail);
    expect(startOnly).not.toContain(tail);
    expect(startOnly[0]).toBe(text);
  });

  it("keeps exact-only needles for word pins", () => {
    expect(excerptNeedles("their registered email", { exactOnly: true })).toEqual([
      "their registered email",
    ]);
  });
});

describe("isIndentationIssue", () => {
  it("recognizes first_line_indent and Indentation section", () => {
    expect(isIndentationIssue({ issue_type: "first_line_indent" })).toBe(true);
    expect(isIndentationIssue({ section: "Indentation" })).toBe(true);
    expect(isIndentationIssue({ issue_type: "font_size", section: "Font" })).toBe(false);
  });
});

describe("pickBestRects / resolveDocxHighlight", () => {
  const line13 = [{ top: 260, left: 40, width: 400, height: 16 }];
  const line14 = [{ top: 280, left: 40, width: 400, height: 16 }];
  const line15 = [{ top: 300, left: 40, width: 400, height: 16 }];

  it("picks the rect closest to the line estimate even when only one needle hit exists", () => {
    // Same single excerpt candidate pool for every issue - line estimate must decide.
    const pool = [line13, line14, line15];
    expect(pickBestRects(pool, 260)[0].top).toBe(260);
    expect(pickBestRects(pool, 280)[0].top).toBe(280);
    expect(pickBestRects(pool, 300)[0].top).toBe(300);
  });

  it("never collapses lines 13/14/15 onto one highlight when estimates differ", () => {
    const groups = [
      { page: 1, candidates: [line13, line14, line15] },
    ];
    const tops = [13, 14, 15].map((line, index) => {
      const estimateTop = 260 + index * 20;
      return resolveDocxHighlight({
        candidateGroups: groups,
        estimateTop,
        line,
      })[0].top;
    });
    expect(new Set(tops).size).toBe(3);
    expect(tops).toEqual([260, 280, 300]);
  });

  it("falls back to the first candidate when no line is provided", () => {
    const groups = [{ page: 1, candidates: [line14, line15] }];
    expect(resolveDocxHighlight({ candidateGroups: groups, line: null })[0].top).toBe(280);
  });
});

describe("resolvePdfMarkY", () => {
  const ys = [40, 60, 80, 100, 120]; // lines 1..5

  it("prefers scanner line over a conflicting bbox", () => {
    // Coarse bbox near line 1 while the issue reports line 4.
    expect(resolvePdfMarkY({ line: 4, ys, bboxY: 42, pageHeight: 800 })).toBe(100);
  });

  it("keeps adjacent lines distinct", () => {
    expect(resolvePdfMarkY({ line: 2, ys, pageHeight: 800 })).toBe(60);
    expect(resolvePdfMarkY({ line: 3, ys, pageHeight: 800 })).toBe(80);
    expect(resolvePdfMarkY({ line: 4, ys, pageHeight: 800 })).toBe(100);
  });

  it("clamps past-the-end line numbers onto the last measured row when no bbox", () => {
    expect(resolvePdfMarkY({ line: 99, ys, pageHeight: 800 })).toBe(120);
  });

  it("prefers bbox when the scanner line is past preview row count", () => {
    // pdf.js clustered fewer rows than PyMuPDF - do not clamp onto the last row.
    expect(resolvePdfMarkY({ line: 99, ys, bboxY: 55, pageHeight: 800 })).toBe(55);
  });

  it("uses bbox when no line pin exists", () => {
    expect(resolvePdfMarkY({ line: null, ys, bboxY: 55, pageHeight: 800 })).toBe(55);
  });

  it("keeps indent marks on the scanner bbox when line rows disagree", () => {
    expect(
      resolvePdfMarkY({ line: 4, ys, bboxY: 42, pageHeight: 800, preferBbox: true })
    ).toBe(42);
  });

  it("prefers ink bbox for fonts/captions/figures when preferBbox is set", () => {
    // Drifted line row must not steal the highlight onto a nearby table cell.
    expect(
      resolvePdfMarkY({ line: 4, ys, bboxY: 210, pageHeight: 800, preferBbox: true })
    ).toBe(210);
  });
});

describe("resolveDocxPageIndex", () => {
  const sections = [
    { innerText: "Title page content" },
    { innerText: "CHAPTER I INTRODUCTION methods overview" },
    { innerText: "Results and discussion" },
  ];

  it("maps exact pages when the preview has that sheet", () => {
    expect(resolveDocxPageIndex(sections, { page: 2 })).toEqual({
      index: 1,
      pageNumber: 2,
      approximate: false,
    });
  });

  it("uses excerpt search when the scanner page is beyond preview sheets", () => {
    expect(
      resolveDocxPageIndex(sections, { page: 9, excerpt: "CHAPTER I INTRODUCTION" })
    ).toEqual({ index: 1, pageNumber: 2, approximate: true });
  });

  it("does not invent a page via proportional remap when nothing matches", () => {
    expect(resolveDocxPageIndex(sections, { page: 9, excerpt: "" }, 9)).toBeNull();
  });

  it("keeps the stored page even when the excerpt also appears elsewhere", () => {
    // Cross-page first-match rematch used to steal highlights onto the wrong sheet.
    expect(
      resolveDocxPageIndex(sections, {
        page: 1,
        excerpt: "CHAPTER I INTRODUCTION",
        highlight_from: "word_excerpt",
      })
    ).toEqual({ index: 0, pageNumber: 1, approximate: false });
  });
});

describe("isValidNormalizedBbox", () => {
  it("accepts in-page fraction boxes with positive size", () => {
    expect(isValidNormalizedBbox({ x: 0.1, y: 0.2, w: 0.01, h: 0.02 })).toBe(true);
  });

  it("rejects empty, NaN, or off-page boxes", () => {
    expect(isValidNormalizedBbox({ x: 0.1, y: 0.2, w: 0, h: 0.02 })).toBe(false);
    expect(isValidNormalizedBbox({ x: 0.1, y: 0.2, w: 0.01, h: NaN })).toBe(false);
    expect(isValidNormalizedBbox({ x: 0.9, y: 0.2, w: 0.3, h: 0.02 })).toBe(false);
    expect(isValidNormalizedBbox(null)).toBe(false);
  });
});

describe("isApproximateTracing", () => {
  it("flags estimated DOCX pagination", () => {
    expect(isApproximateTracing({ fidelity: "estimated" })).toBe(true);
    expect(isApproximateTracing({ fidelity: "pdf_source" })).toBe(false);
    expect(isApproximateTracing({ fidelity: "word_rendered" })).toBe(false);
  });
});

describe("pagination edge highlight", () => {
  it("always uses the header/footer chip for pagination, even with a body line/excerpt", () => {
    expect(
      shouldUsePaginationEdge({
        section: "Pagination",
        line: 1,
        excerpt: "CHAPTER I INTRODUCTION",
      })
    ).toBe(true);
    expect(shouldUsePaginationEdge({ section: "Fonts", line: 1 })).toBe(false);
  });

  it("reads top-right placement from recommendation wording", () => {
    expect(pageRegion({ recommendation: "Add a page number at the top right of the page." })).toBe("top");
    expect(pageAlign({ recommendation: "Add a page number at the top right of the page." })).toBe("right");
  });
});

describe("findPdfWordItem", () => {
  const lineA = {
    str: "Research papers and thesis manuscripts are fundamental tools",
    left: 72,
    top: 120,
    width: 420,
    height: 14,
  };
  const lineB = {
    str: "students' knowledge, critical thinking, and research com",
    left: 72,
    top: 138,
    width: 400,
    height: 14,
  };

  it("slices the exact word instead of painting a longer run that contains it", () => {
    const hit = findPdfWordItem([lineA, lineB], "Research", 120);
    expect(hit).toBeTruthy();
    expect(hit.top).toBe(120);
    // "Research" is the first 8 chars of the 61-char run.
    expect(hit.left).toBeCloseTo(72, 1);
    expect(hit.width).toBeLessThan(90);
    expect(hit.width).toBeGreaterThan(40);
  });

  it("does not jump to a later soft-wrapped line that also contains the word", () => {
    const hit = findPdfWordItem([lineA, lineB], "Research", 120);
    expect(hit.top).toBe(120);
    expect(String(hit.str || "").toLowerCase()).toContain("research");
    expect(hit.width).toBeLessThan(lineB.width);
  });

  it("uses word boundaries so partial letters inside another word do not match", () => {
    expect(wordMatchIndexes("researching methods", "research")).toEqual([]);
    expect(wordMatchIndexes("research papers", "research")).toEqual([0]);
  });

  it("joins adjacent split glyph items into one word box", () => {
    const hit = findPdfWordItem(
      [
        { str: "Res", left: 72, top: 200, width: 24, height: 14 },
        { str: "earch", left: 96, top: 200, width: 40, height: 14 },
      ],
      "Research",
      200
    );
    expect(hit).toBeTruthy();
    expect(hit.left).toBe(72);
    expect(hit.width).toBeCloseTo(64, 0);
  });

  it("picks the occurrence nearest the scanner Y when the word repeats", () => {
    const hit = findPdfWordItem([lineA, lineB], "research", 138);
    expect(hit.top).toBe(138);
    expect(hit.left).toBeGreaterThan(200);
  });

  it("does not treat word_index as Nth page occurrence", () => {
    // Detection word_index is line-local; using it as occurrence index painted the wrong twin.
    const hit = findPdfWordItem([lineA, lineB], "research", 120, 1);
    expect(hit.top).toBe(120);
  });

  it("returns null when the same token repeats with no Y/X pin", () => {
    // Number(null)===0 must not count as a Y pin (that picked the first twin).
    expect(findPdfWordItem([lineA, lineB], "research", null)).toBeNull();
  });

  it("disambiguates same-row repeats with targetLeft from a stored bbox", () => {
    const twins = [
      { str: "data", left: 70, top: 100, width: 30, height: 12 },
      { str: "data", left: 200, top: 100, width: 30, height: 12 },
    ];
    const hit = findPdfWordItem(twins, "data", 100, { targetLeft: 200 });
    expect(hit.left).toBe(200);
  });

  it("flags single-word font excerpts for word highlighting", () => {
    expect(
      wantsWordHighlight({
        section: "Fonts",
        excerpt: "Research",
        highlight_from: "word_excerpt",
      })
    ).toBe(true);
    expect(
      wantsWordHighlight({
        section: "Fonts",
        excerpt: "their",
        highlight_from: "stored_bbox",
      })
    ).toBe(true);
    expect(wantsWordHighlight({ section: "Fonts", excerpt: "a whole line of text here" })).toBe(false);
    expect(
      wantsWordHighlight({
        section: "Fonts",
        excerpt: "a whole line of text here",
        highlight_from: "line",
      })
    ).toBe(false);
  });

  it("does not word-rematch indentation stored_bbox anchors", () => {
    // Regression: stored_bbox + short excerpt used to force word rematch and paint
    // the opening phrase on a continuation line instead of the first-line indent.
    expect(
      wantsWordHighlight({
        issue_type: "first_line_indent",
        section: "Indentation",
        highlight_from: "stored_bbox",
        excerpt: "This opening sentence",
      })
    ).toBe(false);
    const plan = resolveIssuePaintPlan({
      issue_type: "first_line_indent",
      section: "Indentation",
      highlight_from: "stored_bbox",
      excerpt: "This opening sentence",
      bbox: { x: 0.15, y: 0.22, w: 0.4, h: 0.02 },
    });
    expect(plan.indent).toBe(true);
    expect(plan.wordHighlight).toBe(false);
    expect(plan.preferBbox).toBe(true);
    expect(plan.paragraphStart).toBe(true);
  });

  it("proportionally slices pdf item boxes", () => {
    const slice = slicePdfItemBox({ text: "abcd", left: 100, top: 10, width: 40, height: 12 }, 1, 2);
    expect(slice.left).toBe(110);
    expect(slice.width).toBe(20);
  });

  it("keeps the full ink box when the slice is the whole token", () => {
    // Regression: proportional fraction of "  Research  " under-covered the word.
    const full = slicePdfItemBox(
      { text: "  Research  ", left: 50, top: 10, width: 130, height: 14 },
      2,
      8
    );
    expect(full.left).toBe(50);
    expect(full.width).toBe(130);
    expect(full.str).toBe("Research");
  });
});

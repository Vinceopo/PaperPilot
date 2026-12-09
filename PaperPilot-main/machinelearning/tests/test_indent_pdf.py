"""Indentation checker tests using real PDF bytes (PyMuPDF), not only synthetic units.

Fixtures are generated at known geometry so exporters differ only by how we place
text — clean set must produce zero indent issues; dirty set must flag known misses.
"""

from __future__ import annotations

import unittest
from io import BytesIO

import fitz

from app.compliance import CategoryStats, IssueCollector, _check_indentation, _check_margins, _check_pagination
from app.documents import normalize_mechanics_rules, parse_document
from app.indent_check import (
    INDENT_DEFAULT_TOLERANCE_IN,
    INDENT_SAFETY_MARGIN_IN,
    check_pdf_indentation,
    indent_prose_paragraphs,
    resolve_indent_rule,
)
from app.scoring import build_scoring_payload


PT = 72.0
PAGE_W, PAGE_H = 612.0, 792.0
BODY_LEFT = 72.0  # 1" left margin body edge


def _pdf_with_paragraphs(paragraphs, *, indent_in=0.5, page_label=None):
    """Build a one-page PDF. paragraphs: list of list[str] (lines of each para)."""
    doc = fitz.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    y = 100.0
    fontsize = 11
    for lines in paragraphs:
        for index, text in enumerate(lines):
            x = BODY_LEFT + (indent_in * PT if index == 0 else 0.0)
            page.insert_text((x, y), text, fontsize=fontsize, fontname="helv")
            y += 16
        y += 10  # paragraph gap
    if page_label is not None:
        page.insert_text((PAGE_W / 2 - 10, PAGE_H - 36), str(page_label), fontsize=10, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


def _pdf_list_and_body():
    doc = fitz.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    y = 100.0
    # Numbered list with wrap
    page.insert_text((BODY_LEFT + 36, y), "1. Students will submit the research proposal before the deadline.", fontsize=11, fontname="helv")
    y += 16
    page.insert_text((BODY_LEFT + 54, y), "and include the signed ethics form with the packet.", fontsize=11, fontname="helv")
    y += 28
    # Proper body paragraph with 0.5" indent
    page.insert_text((BODY_LEFT + 36, y), "Body paragraph opening that follows the list and should be checked.", fontsize=11, fontname="helv")
    y += 16
    page.insert_text((BODY_LEFT, y), "Continuation of the body paragraph sits flush on the body edge here.", fontsize=11, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


def _pdf_flush_continuation_after_fullwidth():
    """Dense lines then a flush-left line after a full-width line (must NOT flag)."""
    doc = fitz.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    y = 80.0
    page.insert_text((BODY_LEFT + 36, y), "Opening indented line for a long paragraph that fills the measure.", fontsize=11, fontname="helv")
    y += 16
    for i in range(6):
        page.insert_text(
            (BODY_LEFT, y),
            f"Full width continuation line {i} that reaches near the right margin edge xx.",
            fontsize=11,
            fontname="helv",
        )
        y += 16
    # Larger gap, still flush-left continuation after full-width prior line
    y += 12
    page.insert_text(
        (BODY_LEFT, y),
        "Flush left continuation after full-width prior line must stay one paragraph.",
        fontsize=11,
        fontname="helv",
    )
    data = doc.tobytes()
    doc.close()
    return data


def _pdf_page_top_table_midpara_regression():
    """Real multi-page PDF: page-top continuation, bordered table, mid-para flush line.

    With a correct 0.5\" indent rule this must produce zero indentation flags.
    """
    doc = fitz.open()
    # Page 0: indented body that will continue onto page 1.
    page0 = doc.new_page(width=PAGE_W, height=PAGE_H)
    y = 72.0
    page0.insert_text(
        (BODY_LEFT + 36, y),
        "Opening of a long body paragraph that will continue across the page break soon.",
        fontsize=11,
        fontname="helv",
    )
    y += 16
    for i in range(38):
        page0.insert_text(
            (BODY_LEFT, y),
            f"Full width body line {i:02d} that fills the measure toward the right edge here.",
            fontsize=11,
            fontname="helv",
        )
        y += 16

    # Page 1: page number (chrome), continuation, table, then indented para with mid wrap.
    page1 = doc.new_page(width=PAGE_W, height=PAGE_H)
    page1.insert_text((PAGE_W / 2 - 4, 36), "2", fontsize=10, fontname="helv")
    y = 72.0
    # Page-top continuation (flush) — must never be flagged.
    page1.insert_text(
        (BODY_LEFT, y),
        "Continuation across the page break stays flush on the body edge of the column.",
        fontsize=11,
        fontname="helv",
    )
    y += 28
    # Bordered 2x2 table (drawn rectangles + cell text).
    table_top, table_left = y, BODY_LEFT
    col_w, row_h = 200.0, 22.0
    for r in range(2):
        for c in range(2):
            x0 = table_left + c * col_w
            y0 = table_top + r * row_h
            rect = fitz.Rect(x0, y0, x0 + col_w, y0 + row_h)
            page1.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page1.insert_text((x0 + 8, y0 + 14), f"Cell {r}-{c} value", fontsize=10, fontname="helv")
    y = table_top + 2 * row_h + 28
    # Properly indented paragraph with a mid-paragraph flush line after a small gap.
    page1.insert_text(
        (BODY_LEFT + 36, y),
        "Fresh indented paragraph after the table opens with the required half inch indent.",
        fontsize=11,
        fontname="helv",
    )
    y += 16
    page1.insert_text(
        (BODY_LEFT, y),
        "Full width continuation line that reaches near the right margin of the page body.",
        fontsize=11,
        fontname="helv",
    )
    y += 16
    page1.insert_text(
        (BODY_LEFT, y),
        "Another full width line of the same paragraph filling the typed measure fully.",
        fontsize=11,
        fontname="helv",
    )
    y += 20  # small gap bump — must remain the same paragraph, not a new start
    page1.insert_text(
        (BODY_LEFT, y),
        "Mid paragraph flush line after a small gap must not become a false paragraph start.",
        fontsize=11,
        fontname="helv",
    )
    data = doc.tobytes()
    doc.close()
    return data


def _parse(data: bytes) -> dict:
    return parse_document(data, "pdf")


def _run_indent(parsed, rules):
    from app.compliance import _document_units, _annotate_roles

    units = _document_units(parsed, rules)
    _annotate_roles(units, rules)
    stats = CategoryStats()
    collector = IssueCollector()
    _check_indentation(units, rules, stats, collector)
    return stats, collector, units


class IndentRuleResolveTests(unittest.TestCase):
    def test_rule_matrix(self):
        cases = [
            ({"first_line_indent_inches": 0.5}, "first_line", 0.5),
            ({"indention": "0.5 inch"}, "first_line", 0.5),
            ({"indention": "1.27 cm"}, "first_line", unittest.mock.ANY),
            ({"indention": "36 pt"}, "first_line", 0.5),
            ({"indention": "0.5 inch TAB"}, "first_line", 0.5),
            ({"indention": "one tab"}, "first_line", 0.5),  # 1 tab = 0.5 in
            ({"indention": "1 tab"}, "first_line", 0.5),
            ({"indention": "IGNORE"}, None, None),
            ({}, None, None),
            ({"indent_type": "hanging", "first_line_indent_inches": 0.5}, "hanging", 0.5),
            ({"indent_type": "none", "first_line_indent_inches": 0}, "none", 0.0),
            ({"first_line_indent_inches": 0.5, "indent_tolerance_inches": 0.05}, "first_line", 0.5),
        ]
        for rules, expected_type, expected_val in cases:
            with self.subTest(rules=rules):
                resolved = resolve_indent_rule(rules)
                if expected_type is None:
                    self.assertIsNone(resolved)
                else:
                    self.assertIsNotNone(resolved)
                    self.assertEqual(resolved["indent_type"], expected_type)
                    if expected_val is not unittest.mock.ANY:
                        self.assertAlmostEqual(resolved["value_in"], float(expected_val), places=2)

    def test_normalize_one_tab_is_half_inch(self):
        """Guides that say '1 tab' mean the standard 0.5 in first-line indent — not 1 inch."""
        for wording in ("one tab", "1 tab"):
            rules = normalize_mechanics_rules({"indention": wording})
            self.assertAlmostEqual(rules["first_line_indent_inches"], 0.5, places=2, msg=wording)
            resolved = resolve_indent_rule(rules)
            self.assertIsNotNone(resolved)
            self.assertAlmostEqual(resolved["value_in"], 0.5, places=2)

    def test_normalize_tab_with_equivalent(self):
        rules = normalize_mechanics_rules({"indention": "0.5 inch TAB"})
        self.assertAlmostEqual(rules["first_line_indent_inches"], 0.5, places=2)


class IndentPdfCleanDirtyTests(unittest.TestCase):
    def test_clean_half_inch_zero_issues(self):
        data = _pdf_with_paragraphs(
            [
                [
                    "First paragraph opens with a half inch indent on this line of text.",
                    "Its continuation stays on the body edge for the rest of the paragraph.",
                ],
                [
                    "Second paragraph also opens with a half inch indent as required here.",
                    "Continuation remains flush left at the block baseline edge tonight.",
                ],
            ],
            indent_in=0.5,
        )
        parsed = _parse(data)
        stats, collector, _units = _run_indent(parsed, {"first_line_indent_inches": 0.5})
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)
        self.assertGreater(stats.checked, 0)

    def test_dirty_zero_indent_flags_correct_bbox(self):
        data = _pdf_with_paragraphs(
            [
                [
                    "Bad paragraph opens flush left instead of the required half inch indent.",
                    "Continuation stays on the body edge so measurement uses following lines.",
                ],
            ],
            indent_in=0.0,
            page_label="7",
        )
        parsed = _parse(data)
        stats, collector, _units = _run_indent(parsed, {"first_line_indent_inches": 0.5, "indention": "0.5 inch"})
        issues = collector.result()
        self.assertEqual(len(issues), 1)
        self.assertEqual(stats.failed, 1)
        self.assertEqual(stats.failed, issues[0]["count"])
        loc = issues[0]["locations"][0]
        self.assertIn("paragraph_id", loc)
        self.assertIn("measured_x0", loc)
        self.assertIn("baseline_x0", loc)
        self.assertIn("rule_snapshot", loc)
        self.assertEqual(loc.get("highlight_from"), "stored_bbox")
        self.assertEqual(loc.get("printed_page_label"), "7")
        self.assertLess(abs(loc["bbox"][0] - BODY_LEFT), 2.0)

    def test_list_wrap_not_flagged(self):
        parsed = _parse(_pdf_list_and_body())
        stats, collector, _units = _run_indent(parsed, {"first_line_indent_inches": 0.5})
        locs = [loc for iss in collector.result() for loc in iss["locations"]]
        for loc in locs:
            self.assertNotIn("signed ethics form", (loc.get("excerpt") or "").lower())

    def test_flush_after_fullwidth_not_new_paragraph(self):
        parsed = _parse(_pdf_flush_continuation_after_fullwidth())
        from app.compliance import _document_units, _annotate_roles

        units = _document_units(parsed, {"first_line_indent_inches": 0.5})
        _annotate_roles(units, {"first_line_indent_inches": 0.5})
        paras = indent_prose_paragraphs(units)
        # Should be a single body paragraph (plus maybe nothing else).
        body = [p for p in paras if len(p["lines"]) >= 2]
        self.assertTrue(body)
        joined = " ".join(line.get("text") or "" for line in body[0]["lines"])
        self.assertIn("Flush left continuation", joined)

    def test_page_top_table_midpara_zero_indent_flags(self):
        """Page-top continuation + table + mid-para flush line → zero indent flags."""
        parsed = _parse(_pdf_page_top_table_midpara_regression())
        stats, collector, _units = _run_indent(parsed, {"first_line_indent_inches": 0.5})
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_body_after_page_top_table_missing_indent_is_flagged(self):
        """First body under a page-top Table/Figure must still be indent-checked.

        page_top_body may skip soft wraps across a break, but not a real paragraph
        that opens below an object. Line spacing separately measures that gap.
        """
        doc = fitz.open()
        page0 = doc.new_page(width=PAGE_W, height=PAGE_H)
        page0.insert_text(
            (BODY_LEFT + 36, 100),
            "Prior page body paragraph with half inch indent opening line here.",
            fontsize=11,
            fontname="helv",
        )
        page0.insert_text(
            (BODY_LEFT, 116),
            "Prior page continuation flush left on the body edge of the column.",
            fontsize=11,
            fontname="helv",
        )
        page1 = doc.new_page(width=PAGE_W, height=PAGE_H)
        table_top, table_left = 72.0, BODY_LEFT
        col_w, row_h = 200.0, 22.0
        for r in range(3):
            for c in range(2):
                x0 = table_left + c * col_w
                y0 = table_top + r * row_h
                page1.draw_rect(fitz.Rect(x0, y0, x0 + col_w, y0 + row_h), color=(0, 0, 0), width=0.8)
                page1.insert_text((x0 + 8, y0 + 14), f"Cell {r}-{c}", fontsize=10, fontname="helv")
        y = table_top + 3 * row_h + 36
        page1.insert_text(
            (BODY_LEFT, y),
            "Body after the table opens flush left missing the required half inch indent.",
            fontsize=11,
            fontname="helv",
        )
        page1.insert_text(
            (BODY_LEFT, y + 16),
            "Full width continuation line that reaches near the right margin of the page body.",
            fontsize=11,
            fontname="helv",
        )
        data = doc.tobytes()
        doc.close()

        parsed = _parse(data)
        stats, collector, _units = _run_indent(parsed, {"first_line_indent_inches": 0.5})
        self.assertGreaterEqual(stats.failed, 1)
        excerpts = " ".join(
            (loc.get("excerpt") or "")
            for issue in collector.result()
            for loc in issue.get("locations") or []
        ).lower()
        self.assertIn("body after the table", excerpts)

    def test_ignore_rule_zero_units(self):
        data = _pdf_with_paragraphs(
            [
                [
                    "Paragraph text that would otherwise be checked for indentation rules.",
                    "Continuation line of the same paragraph on the body edge tonight.",
                ],
            ],
            indent_in=0.0,
        )
        parsed = _parse(data)
        stats, collector, _units = _run_indent(parsed, {})
        self.assertEqual(stats.checked, 0)
        self.assertEqual(stats.failed, 0)
        self.assertFalse(stats.applicable)
        self.assertEqual(collector.result(), [])

    def test_count_consistency_one_issue_per_failed_unit(self):
        data = _pdf_with_paragraphs(
            [
                [
                    "Alpha paragraph missing indent and long enough to form two visual lines.",
                    "Alpha continuation stays on the body edge of the column block here.",
                ],
                [
                    "Beta paragraph also missing indent with a second line for measurement.",
                    "Beta continuation remains flush at the shared block baseline edge.",
                ],
            ],
            indent_in=0.0,
        )
        parsed = _parse(data)
        stats, collector, _units = _run_indent(parsed, {"first_line_indent_inches": 0.5})
        issues = collector.result()
        total_locs = sum(iss["count"] for iss in issues)
        self.assertEqual(stats.failed, total_locs)
        payload = build_scoring_payload({"Indentation": stats, **{
            name: CategoryStats() for name in ("Fonts", "Margins", "Spacing", "Alignment", "Pagination", "Citations")
        }}, issues)
        indent = next(c for c in payload["scoring"]["categories"] if c["category"] == "Indentation")
        self.assertEqual(indent["units_failed"], indent["issue_occurrences"])

    def test_consistently_unindented_emits_real_issues_not_unreliable(self):
        """Many flush-left paragraphs vs a 0.5 inch rule are real fails, not unreliable."""
        from app.compliance import _unit_location
        from app.indent_check import INDENT_RELIABILITY_MIN_ELIGIBLE, check_pdf_indentation

        units = []
        y = 72.0
        n = INDENT_RELIABILITY_MIN_ELIGIBLE + 2
        for i in range(n):
            for j, text in enumerate(
                (
                    f"Unindented paragraph {i} opens flush left instead of the required half inch indent.",
                    f"Continuation {i} of that paragraph stays on the body edge for measurement work.",
                )
            ):
                units.append(
                    {
                        "page_index": 0,
                        "line_index": len(units),
                        "text": text,
                        "bbox": [BODY_LEFT, y, PAGE_W - 72, y + 12],
                        "page_width": PAGE_W,
                        "page_height": PAGE_H,
                        "column": (BODY_LEFT, PAGE_W - 72),
                        "formatting": {},
                        "source": "body",
                        "role": "body",
                        "spans": [{"size": 11, "text": text}],
                        "dominant_size": 11,
                    }
                )
                y += 16
            y += 40  # clear flush-paragraph blank (> 2× line pitch)
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertFalse(getattr(stats, "unreliable", False))
        self.assertGreaterEqual(stats.failed, INDENT_RELIABILITY_MIN_ELIGIBLE)
        self.assertEqual(stats.failed, sum(iss["count"] for iss in collector.result()))

    def test_one_inch_rule_with_half_inch_doc_emits_issues_not_unreliable(self):
        """User rule 1 inch + manuscript at 0.5 inch → real fails, never 'could not check'."""
        from app.compliance import _unit_location
        from app.indent_check import INDENT_RELIABILITY_MIN_ELIGIBLE, check_pdf_indentation

        units = []
        y = 72.0
        indent_pt = 0.5 * PT
        n = INDENT_RELIABILITY_MIN_ELIGIBLE + 2
        for i in range(n):
            for j, text in enumerate(
                (
                    f"Half inch opening {i} that should fail a one inch first line indent rule.",
                    f"Continuation {i} stays on the body edge so first line indent can be measured.",
                )
            ):
                x0 = BODY_LEFT + (indent_pt if j == 0 else 0.0)
                units.append(
                    {
                        "page_index": 0,
                        "line_index": len(units),
                        "text": text,
                        "bbox": [x0, y, PAGE_W - 72, y + 12],
                        "page_width": PAGE_W,
                        "page_height": PAGE_H,
                        "column": (BODY_LEFT, PAGE_W - 72),
                        "formatting": {},
                        "source": "body",
                        "role": "body",
                        "spans": [{"size": 11, "text": text}],
                        "dominant_size": 11,
                    }
                )
                y += 16
            y += 40
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 1.0, "indention": "1 inch"},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertFalse(getattr(stats, "unreliable", False))
        self.assertIsNone(getattr(stats, "notice", None))
        self.assertGreaterEqual(stats.failed, INDENT_RELIABILITY_MIN_ELIGIBLE)
        self.assertEqual(stats.failed, sum(iss["count"] for iss in collector.result()))

    def test_high_fail_share_never_suppresses_when_rule_set(self):
        """Scattered wrong indents vs a set rule still emit issues (no flood suppress)."""
        from app.compliance import _unit_location
        from app.indent_check import INDENT_RELIABILITY_MIN_ELIGIBLE, check_pdf_indentation

        # Varied first-line offsets so there is no single mode share ≥ 55%.
        offsets_in = [0.0, 0.25, 0.35, 0.45, 0.55, 0.65, 0.2, 0.3, 0.4, 0.5]
        units = []
        y = 72.0
        for i, inches in enumerate(offsets_in[: INDENT_RELIABILITY_MIN_ELIGIBLE + 2]):
            for j, text in enumerate(
                (
                    f"Varied opening {i} under a one inch rule should still be scored.",
                    f"Continuation {i} anchors the body edge for measurement.",
                )
            ):
                x0 = BODY_LEFT + (inches * PT if j == 0 else 0.0)
                units.append(
                    {
                        "page_index": 0,
                        "line_index": len(units),
                        "text": text,
                        "bbox": [x0, y, PAGE_W - 72, y + 12],
                        "page_width": PAGE_W,
                        "page_height": PAGE_H,
                        "column": (BODY_LEFT, PAGE_W - 72),
                        "formatting": {},
                        "source": "body",
                        "role": "body",
                        "spans": [{"size": 11, "text": text}],
                        "dominant_size": 11,
                    }
                )
                y += 16
            y += 40
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 1.0, "indention": "1 inch"},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertFalse(getattr(stats, "unreliable", False))
        self.assertIsNone(getattr(stats, "notice", None))
        self.assertGreaterEqual(stats.failed, INDENT_RELIABILITY_MIN_ELIGIBLE)
        self.assertGreater(len(collector.result()), 0)

    def test_unreliable_category_excluded_from_overall_mean(self):
        fonts = CategoryStats()
        for _ in range(4):
            fonts.observe(True)
        fonts.applicable = True
        indent = CategoryStats()
        indent.applicable = True
        indent.unreliable = True
        indent.notice = "Could not check reliably: test notice."
        payload = build_scoring_payload(
            {
                "Fonts": fonts,
                "Margins": CategoryStats(),
                "Indentation": indent,
                "Spacing": CategoryStats(),
                "Alignment": CategoryStats(),
                "Pagination": CategoryStats(),
                "Citations": CategoryStats(),
            },
            [],
        )
        scoring = payload["scoring"]
        indent_row = next(c for c in scoring["categories"] if c["category"] == "Indentation")
        self.assertEqual(indent_row["status"], "could_not_check_reliably")
        self.assertEqual(indent_row["units_checked"], 0)
        self.assertEqual(indent_row["notice"], "Could not check reliably: test notice.")
        self.assertEqual(scoring["overall"]["categories"], ["Fonts"])
        self.assertAlmostEqual(scoring["overall"]["value"], 100.0, places=5)

    def test_scanned_empty_text_unreliable(self):
        doc = fitz.open()
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        # Image-only page: no text layer
        page.insert_image(fitz.Rect(72, 72, 300, 300), stream=_tiny_png())
        data = doc.tobytes()
        doc.close()
        # parse may still yield empty lines
        parsed = {
            "text": "",
            "metadata": {"format": "pdf"},
            "pages": [{"page_index": 0, "width_points": PAGE_W, "height_points": PAGE_H, "lines": [], "images": []}],
        }
        stats = CategoryStats()
        collector = IssueCollector()
        from app.compliance import _unit_location

        meta = check_pdf_indentation(
            [],
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        # empty units → no text → unreliable
        self.assertEqual(meta["status"], "unreliable")
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.checked, 0)


def _tiny_png() -> bytes:
    # 1x1 PNG
    import base64

    return base64.b64decode(
        b"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )


def _unit(page, y, x0, text, *, x1=None, page_w=PAGE_W, page_h=PAGE_H, source="body", table_row=False, has_drawing=False):
    right = x1 if x1 is not None else min(page_w - 72.0, x0 + max(120.0, len(text) * 5.5))
    return {
        "page_index": page,
        "line_index": 0,
        "text": text,
        "bbox": [x0, y, right, y + 12],
        "page_width": page_w,
        "page_height": page_h,
        "column": (BODY_LEFT, page_w - 72.0),
        "formatting": {},
        "source": source,
        "role": "body",
        "table_row": table_row,
        "has_drawing": has_drawing,
        "spans": [{"size": 11, "text": text, "bbox": [x0, y, right, y + 12]}],
        "dominant_size": 11,
    }


class IndentFalseNegativeAndFalsePositiveTests(unittest.TestCase):
    def test_cross_page_table_grow_does_not_swallow_body(self):
        """TOC/table seeds on page 0 must not mark same-y body lines on page 1 as tables."""
        from app.indent_check import _mark_indent_table_units

        units = [
            # Page 0: borderless two-column TOC-like row (table seed).
            _unit(0, 120, BODY_LEFT, "Chapter One Title Entry", x1=BODY_LEFT + 200),
            _unit(0, 120, BODY_LEFT + 280, "12", x1=BODY_LEFT + 300),
            # Page 1: page-top chrome/body line, then a later 0.5" paragraph.
            # Same y/left as the TOC seed must not be absorbed as a table cell.
            _unit(
                1,
                120,
                BODY_LEFT,
                "Page top continuation line that shares the TOC left edge and vertical band.",
                x1=PAGE_W - 72,
            ),
            _unit(
                1,
                200,
                BODY_LEFT + 36,
                "Body paragraph opening with half inch indent below the page top band.",
                x1=PAGE_W - 72,
            ),
            _unit(
                1,
                216,
                BODY_LEFT,
                "Continuation of the body paragraph stays flush on the shared column edge here.",
                x1=PAGE_W - 72,
            ),
        ]
        table_ids = _mark_indent_table_units(units)
        self.assertIn(0, table_ids)
        self.assertIn(1, table_ids)
        self.assertNotIn(2, table_ids)
        self.assertNotIn(3, table_ids)
        self.assertNotIn(4, table_ids)

        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        # With a 1.0 inch rule, the 0.5 inch body paragraph must be flagged (no FN).
        stats = CategoryStats()
        collector = IssueCollector()
        meta = check_pdf_indentation(
            units,
            {"first_line_indent_inches": 1.0, "indention": "1 inch"},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertGreaterEqual(meta["eligible"], 1)
        self.assertGreaterEqual(stats.failed, 1)

    def test_mid_sentence_short_wrap_not_zero_indent_false_positive(self):
        """Short last wrap + lowercase continuation stays one 0.5 inch paragraph."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation, indent_prose_paragraphs

        units = [
            _unit(
                0,
                100,
                BODY_LEFT + 36,
                "Opening line with the required half inch indent for this body paragraph text.",
                x1=PAGE_W - 90,
            ),
            _unit(
                0,
                116,
                BODY_LEFT,
                "Full width continuation that nearly reaches the right margin of the page body xx.",
                x1=PAGE_W - 72,
            ),
            _unit(
                0,
                132,
                BODY_LEFT,
                "Short wrap end,",
                x1=BODY_LEFT + 110,
            ),
            _unit(
                0,
                148,
                BODY_LEFT,
                "and families for their unconditional love continue the same sentence here.",
                x1=PAGE_W - 100,
            ),
        ]
        paras = indent_prose_paragraphs(units)
        self.assertEqual(len(paras), 1)
        self.assertEqual(len(paras[0]["lines"]), 4)

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_mid_sentence_shallow_inset_wrap_not_indent_false_positive(self):
        """Wrap jitter inset past the visible-indent floor must not mint a new paragraph."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation, indent_prose_paragraphs

        # ~0.25" inset looks "indented" vs baseline but is still a soft wrap.
        shallow = BODY_LEFT + 18.0
        units = [
            _unit(
                0,
                100,
                BODY_LEFT + 36,
                "Opening line with the required half inch indent for this body paragraph text.",
                x1=PAGE_W - 90,
            ),
            _unit(
                0,
                116,
                BODY_LEFT,
                "Full width continuation that nearly reaches the right margin of the page body xx.",
                x1=PAGE_W - 72,
            ),
            _unit(
                0,
                132,
                BODY_LEFT,
                "Short wrap ends without terminal punctuation yet",
                x1=BODY_LEFT + 160,
            ),
            _unit(
                0,
                148,
                shallow,
                "continues the same sentence after a shallow left inset from wrap jitter.",
                x1=PAGE_W - 100,
            ),
        ]
        paras = indent_prose_paragraphs(units)
        self.assertEqual(len(paras), 1, paras)
        self.assertEqual(len(paras[0]["lines"]), 4)

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_real_indent_after_sentence_end_still_splits(self):
        """Capitalized first-line indent after a finished previous line remains a new paragraph."""
        from app.indent_check import indent_prose_paragraphs

        units = [
            _unit(
                0,
                100,
                BODY_LEFT + 36,
                "Opening line with the required half inch indent for this body paragraph text.",
                x1=PAGE_W - 90,
            ),
            _unit(
                0,
                116,
                BODY_LEFT,
                "Full width continuation that nearly reaches the right margin of the page body.",
                x1=PAGE_W - 72,
            ),
            _unit(
                0,
                140,
                BODY_LEFT + 36,
                "Next paragraph opens with a capital letter and the mechanics first-line indent.",
                x1=PAGE_W - 90,
            ),
            _unit(
                0,
                156,
                BODY_LEFT,
                "Its continuation stays flush on the shared body edge for measurement here.",
                x1=PAGE_W - 100,
            ),
        ]
        paras = indent_prose_paragraphs(units)
        self.assertEqual(len(paras), 2)
        self.assertTrue(paras[1]["lines"][0]["text"].startswith("Next paragraph"))

    def test_capitalized_mla_soft_wrap_not_zero_indent_false_positive(self):
        """MLA soft wraps often start with a capital; they must not become 0\" paragraphs."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation, indent_prose_paragraphs

        units = [
            _unit(
                0,
                100,
                BODY_LEFT + 36,
                "Opening line with the required half inch indent for this body paragraph text.",
                x1=PAGE_W - 90,
            ),
            _unit(
                0,
                116,
                BODY_LEFT,
                "Full width continuation that nearly reaches the right margin of the page body xx.",
                x1=PAGE_W - 72,
            ),
            _unit(
                0,
                132,
                BODY_LEFT,
                "Short wrap ends without a period",
                x1=BODY_LEFT + 160,
            ),
            _unit(
                0,
                148,
                BODY_LEFT,
                "And families for their unconditional love continue the same sentence here.",
                x1=PAGE_W - 100,
            ),
        ]
        paras = indent_prose_paragraphs(units)
        self.assertEqual(len(paras), 1)
        self.assertEqual(len(paras[0]["lines"]), 4)

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_label_value_cv_field_block_not_indent_false_positive(self):
        """Multi-line Label: value biodata blocks must not require first-line indent.

        RULE #1: synthetic Label: value shape only — no manuscript field names as logic.
        """
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation, indent_prose_paragraphs

        # Similar right edges so fields merge into one flush paragraph (live FP shape).
        # Keep the control body on the next page so its wider right edge does not
        # make every field line look "short" inside the same column block.
        units = [
            _unit(0, 120, BODY_LEFT, "LabelOne: Example Person Name Here", x1=BODY_LEFT + 320),
            _unit(0, 136, BODY_LEFT, "LabelTwo: Example street city region details", x1=BODY_LEFT + 320),
            _unit(0, 152, BODY_LEFT, "LabelThree: 0000-000-0000", x1=BODY_LEFT + 320),
            _unit(0, 168, BODY_LEFT, "LabelFour: person.example@email.test", x1=BODY_LEFT + 320),
            _unit(
                1,
                120,
                BODY_LEFT + 36,
                "Body paragraph after the field block still uses the required half inch indent.",
                x1=PAGE_W - 72,
            ),
            _unit(
                1,
                136,
                BODY_LEFT,
                "Continuation of the body paragraph stays flush on the manuscript column edge.",
                x1=PAGE_W - 72,
            ),
        ]
        paras = indent_prose_paragraphs(units)
        self.assertGreaterEqual(len(paras), 1)
        field_para = next(
            paragraph
            for paragraph in paras
            if (paragraph["lines"][0].get("text") or "").startswith("LabelOne:")
        )
        self.assertGreaterEqual(len(field_para["lines"]), 2)

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        for loc in [loc for issue in collector.result() for loc in issue["locations"]]:
            excerpt = (loc.get("excerpt") or "").lower()
            self.assertNotIn("labelone", excerpt)
            self.assertNotIn("labeltwo", excerpt)
            self.assertNotIn("labelthree", excerpt)
            self.assertNotIn("labelfour", excerpt)
        self.assertEqual(stats.failed, 0)

    def test_prose_note_colon_still_checked_for_indent(self):
        """A body sentence that merely contains a colon must still be indent-checked."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        units = [
            _unit(
                0,
                120,
                BODY_LEFT,
                "Note: The following results show a clear difference across the measured cohorts.",
                x1=PAGE_W - 90,
            ),
            _unit(
                0,
                136,
                BODY_LEFT,
                "Continuation of that body paragraph stays flush left without a required indent.",
                x1=PAGE_W - 72,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertIn("first_line_indent", {issue["issue_type"] for issue in collector.result()})
        self.assertGreaterEqual(stats.failed, 1)

    def test_heading_other_title_case_soft_wrap_does_not_split_paragraph(self):
        """Title-Case soft wraps labeled heading_other must not mint a mid-sentence 0\" indent.

        Live FP: excerpt/highlight landed on \"Diagram\" after a dropped heading_other wrap.
        """
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation, indent_prose_paragraphs

        units = [
            _unit(
                0,
                100,
                BODY_LEFT + 36,
                "This chapter uses a functional decomposition approach throughout the study methods.",
                x1=PAGE_W - 80,
            ),
            _unit(
                0,
                116,
                BODY_LEFT,
                "Manuscript Management, AI Analysis Structure, Overall Results, Notification, and",
                x1=PAGE_W - 72,
            ),
            _unit(
                0,
                132,
                BODY_LEFT,
                "Diagram to define the project's objectives, scope, and research boundaries clearly.",
                x1=PAGE_W - 90,
            ),
            _unit(
                0,
                148,
                BODY_LEFT,
                "Continuation flush left keeps the body edge available for first-line measurement.",
                x1=PAGE_W - 72,
            ),
        ]
        # Role annotation often marks Title-Case wraps as weak headings.
        units[1]["role"] = "heading_other"

        paras = indent_prose_paragraphs(units)
        self.assertEqual(len(paras), 1, msg=[(p["lines"][0]["text"][:40], len(p["lines"])) for p in paras])
        joined = " ".join(line["text"] for line in paras[0]["lines"])
        self.assertIn("Diagram to define", joined)

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)
        for loc in [
            loc
            for issue in collector.result()
            for loc in issue.get("locations") or []
        ]:
            self.assertNotIn("Diagram", loc.get("excerpt") or "")

    def test_amount_wrap_not_heading1_zero_indent_false_positive(self):
        """Live FP: '500 for domain…' as Heading 1 broke the para; next line got 0\" indent.

        Budget prose after a table often wraps onto a bare amount. That shape must stay
        body so indent/alignment/spacing keep one paragraph.
        """
        from app.compliance import _annotate_roles, _unit_location
        from app.indent_check import check_pdf_indentation, indent_prose_paragraphs

        units = [
            _unit(
                0,
                100,
                BODY_LEFT + 36,
                "The project allocates Php 250 for UI tools, Php",
                x1=PAGE_W - 80,
            ),
            _unit(
                0,
                116,
                BODY_LEFT,
                "500 for domain registration and Php",
                x1=BODY_LEFT + 210,
            ),
            _unit(
                0,
                132,
                BODY_LEFT,
                "1,500 for web hosting to ensure the website remains accessible online.",
                x1=PAGE_W - 90,
            ),
        ]
        _annotate_roles(
            units,
            {
                "font": {
                    "heading1_size": 14,
                    "body_size": 11,
                    "heading_styles": {"heading1": {"bold": "Yes"}},
                }
            },
        )
        for unit in units:
            self.assertEqual(unit.get("role"), "body", msg=unit.get("text"))

        paras = indent_prose_paragraphs(units)
        self.assertEqual(len(paras), 1, msg=[(p["lines"][0]["text"][:40], len(p["lines"])) for p in paras])

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_borderless_role_table_wraps_excluded_from_indent(self):
        """Right-column wraps of a borderless role/description table must not score as body indent.

        Seed row is marked table via span gaps; solo wraps at the description x0 stay unmarked
        unless growth uses interior span edges (live FP on ~0.006\" cell wraps).
        """
        from app.compliance import _promote_pdf_table_cells, _unit_location
        from app.indent_check import _mark_indent_table_units, check_pdf_indentation

        role_x = BODY_LEFT
        desc_x = BODY_LEFT + 200.0
        seed = _unit(
            0,
            140,
            role_x,
            "Back-end Developer Develops server-side functionalities of the platform services.",
            x1=desc_x + 220,
        )
        seed["table_row"] = True
        seed["spans"] = [
            {"text": "Back-end Developer", "bbox": [role_x, 140, role_x + 110, 152], "size": 11},
            {
                "text": "Develops server-side functionalities of the platform services.",
                "bbox": [desc_x, 140, desc_x + 220, 152],
                "size": 11,
            },
        ]
        wrap_a = _unit(
            0,
            156,
            desc_x,
            "Develops server-side functionalities for APIs and data pipelines.",
            x1=desc_x + 220,
        )
        wrap_b = _unit(
            0,
            172,
            desc_x,
            "Develops and maintains the document analysis and compliance engine modules.",
            x1=desc_x + 230,
        )
        wrap_c = _unit(
            0,
            188,
            desc_x,
            "Conducts functional, usability, compatibility, and security test activities.",
            x1=desc_x + 230,
        )
        # Control body paragraph with correct 0.5" indent below the table band.
        body0 = _unit(
            0,
            260,
            BODY_LEFT + 36,
            "Body paragraph after the staffing table still uses the required half inch indent.",
            x1=PAGE_W - 72,
        )
        body1 = _unit(
            0,
            276,
            BODY_LEFT,
            "Continuation of the body paragraph stays flush on the manuscript column edge here.",
            x1=PAGE_W - 72,
        )
        units = [seed, wrap_a, wrap_b, wrap_c, body0, body1]

        _promote_pdf_table_cells(units)
        table_ids = _mark_indent_table_units(units)
        self.assertIn(0, table_ids)
        self.assertIn(1, table_ids)
        self.assertIn(2, table_ids)
        self.assertIn(3, table_ids)
        self.assertNotIn(4, table_ids)
        self.assertNotIn(5, table_ids)

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        locs = [loc for issue in collector.result() for loc in issue["locations"]]
        for loc in locs:
            excerpt = (loc.get("excerpt") or "").lower()
            self.assertNotIn("develops", excerpt)
            self.assertNotIn("conducts", excerpt)
        self.assertEqual(stats.failed, 0)

    def test_bordered_and_single_cell_table_excluded_from_indent(self):
        """Drawn table cells (including single-cell boxes) must not produce indent FPs."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        units = [
            # Proper body paragraph with 0.5" indent (control).
            _unit(
                0,
                72,
                BODY_LEFT + 36,
                "Body paragraph before the table opens with a correct half inch indent line.",
                x1=PAGE_W - 72,
            ),
            _unit(
                0,
                88,
                BODY_LEFT,
                "Body continuation stays on the flush left edge of the column for measurement.",
                x1=PAGE_W - 72,
            ),
            # Drawing rectangles for a 2x2 table + one single-cell box.
            {
                "page_index": 0,
                "line_index": 10,
                "text": "",
                "bbox": [BODY_LEFT, 140, BODY_LEFT + 200, 162],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "source": "figure",
                "has_drawing": True,
                "spans": [],
            },
            {
                "page_index": 0,
                "line_index": 11,
                "text": "",
                "bbox": [BODY_LEFT + 200, 140, BODY_LEFT + 400, 162],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "source": "figure",
                "has_drawing": True,
                "spans": [],
            },
            {
                "page_index": 0,
                "line_index": 12,
                "text": "",
                "bbox": [BODY_LEFT, 162, BODY_LEFT + 200, 184],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "source": "figure",
                "has_drawing": True,
                "spans": [],
            },
            {
                "page_index": 0,
                "line_index": 13,
                "text": "",
                "bbox": [BODY_LEFT + 200, 162, BODY_LEFT + 400, 184],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "source": "figure",
                "has_drawing": True,
                "spans": [],
            },
            {
                "page_index": 0,
                "line_index": 14,
                "text": "",
                "bbox": [BODY_LEFT, 200, BODY_LEFT + 220, 230],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "source": "figure",
                "has_drawing": True,
                "spans": [],
            },
            _unit(0, 145, BODY_LEFT + 8, "Cell A1 Gen 2)", x1=BODY_LEFT + 180),
            _unit(0, 145, BODY_LEFT + 208, "Cell B1 value", x1=BODY_LEFT + 380),
            _unit(0, 167, BODY_LEFT + 8, "Cell A2 value", x1=BODY_LEFT + 180),
            _unit(0, 167, BODY_LEFT + 208, "Cell B2 value", x1=BODY_LEFT + 380),
            _unit(0, 210, BODY_LEFT + 10, "Merged single cell note", x1=BODY_LEFT + 200),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        locs = [loc for iss in collector.result() for loc in iss["locations"]]
        for loc in locs:
            excerpt = (loc.get("excerpt") or "").lower()
            self.assertNotIn("cell", excerpt)
            self.assertNotIn("gen 2", excerpt)
            self.assertNotIn("merged single", excerpt)
        self.assertEqual(stats.failed, 0)

    def test_real_pdf_vector_table_wraps_excluded_from_indent(self):
        """Production path: vector borders from get_drawings + multi-line cell wraps.

        Previously drawings were never extracted, so wrapped left-column cell text
        looked like an unindented body paragraph and falsely failed Indentation.
        """
        doc = fitz.open()
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        # Correct body paragraph before the table.
        page.insert_text(
            (BODY_LEFT + 36, 72),
            "Body paragraph before the table opens with a correct half inch indent line.",
            fontsize=11,
            fontname="helv",
        )
        page.insert_text(
            (BODY_LEFT, 88),
            "Body continuation stays on the flush left edge of the column for measurement.",
            fontsize=11,
            fontname="helv",
        )
        table_top, table_left = 120.0, BODY_LEFT
        col_w, row_h = 200.0, 48.0
        # Tall bordered cells; left cell wraps, right cell is a single short line —
        # the wrap line has no horizontal peer, so cell-gap merge alone cannot save it.
        for r in range(2):
            for c in range(2):
                x0 = table_left + c * col_w
                y0 = table_top + r * row_h
                page.draw_rect(fitz.Rect(x0, y0, x0 + col_w, y0 + row_h), color=(0, 0, 0), width=0.8)
        page.insert_text((table_left + 8, table_top + 14), "Cell A1 first line of wrap", fontsize=10, fontname="helv")
        page.insert_text((table_left + 8, table_top + 28), "Cell A1 wrap continuation", fontsize=10, fontname="helv")
        page.insert_text((table_left + col_w + 8, table_top + 14), "Cell B1", fontsize=10, fontname="helv")
        page.insert_text((table_left + 8, table_top + row_h + 14), "Cell A2 value here", fontsize=10, fontname="helv")
        page.insert_text(
            (table_left + col_w + 8, table_top + row_h + 14), "Cell B2 value here", fontsize=10, fontname="helv"
        )
        y = table_top + 2 * row_h + 36
        page.insert_text(
            (BODY_LEFT + 36, y),
            "Fresh indented paragraph after the table opens with the required half inch indent.",
            fontsize=11,
            fontname="helv",
        )
        page.insert_text(
            (BODY_LEFT, y + 16),
            "Full width continuation line that reaches near the right margin of the page body.",
            fontsize=11,
            fontname="helv",
        )
        data = doc.tobytes()
        doc.close()

        parsed = _parse(data)
        drawings = (parsed.get("pages") or [{}])[0].get("drawings") or []
        self.assertGreaterEqual(len(drawings), 4, "vector cell borders must be extracted from the PDF")

        from app.compliance import _annotate_roles, _document_units, _unit_location
        from app.indent_check import check_pdf_indentation

        units = _document_units(parsed, {"first_line_indent_inches": 0.5})
        self.assertTrue(any(u.get("has_drawing") for u in units), "drawing units must reach indent checks")
        _annotate_roles(units, {"first_line_indent_inches": 0.5})
        for unit in units:
            text = (unit.get("text") or "").lower()
            if "cell" in text:
                # Indent/spacing skip uses source/table_row; interior role may be
                # table or figure depending on which object region matched.
                self.assertEqual(unit.get("source"), "table")
                self.assertTrue(
                    unit.get("table_row") or unit.get("role") in {"table", "figure"},
                    msg=unit.get("text"),
                )

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        for issue in collector.result():
            for loc in issue["locations"]:
                excerpt = (loc.get("excerpt") or "").lower()
                self.assertNotIn("cell", excerpt)
        self.assertEqual(stats.failed, 0)

    def test_multi_expected_indent_values_on_half_inch_body(self):
        """Same 0.5 inch body: pass at 0.5, fail at 0.7 and 1.0 (parameterized, not one MS)."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        units = []
        y = 80.0
        for i in range(4):
            units.append(
                _unit(
                    0,
                    y,
                    BODY_LEFT + 36,
                    f"Half inch opening paragraph {i} that should match a half inch rule exactly.",
                    x1=PAGE_W - 72,
                )
            )
            y += 16
            units.append(
                _unit(
                    0,
                    y,
                    BODY_LEFT,
                    f"Continuation {i} of that paragraph stays flush on the body edge for measure.",
                    x1=PAGE_W - 72,
                )
            )
            y += 40

        outcomes = {}
        for expected in (0.5, 0.7, 1.0):
            stats = CategoryStats()
            collector = IssueCollector()
            meta = check_pdf_indentation(
                units,
                {"first_line_indent_inches": expected},
                stats,
                collector,
                unit_location_fn=_unit_location,
            )
            outcomes[expected] = (meta["eligible"], stats.failed, len(collector.result()))
        self.assertGreaterEqual(outcomes[0.5][0], 3)
        self.assertEqual(outcomes[0.5][1], 0)
        self.assertGreaterEqual(outcomes[0.7][1], 3)
        self.assertGreaterEqual(outcomes[1.0][1], 3)


class IndentDoesNotChangeMarginsPagination(unittest.TestCase):
    def test_margins_pagination_untouched_on_same_pdf(self):
        data = _pdf_with_paragraphs(
            [
                [
                    "Margin and pagination control paragraph with half inch first line indent.",
                    "Continuation line used only so indentation has something to measure against.",
                ],
            ],
            indent_in=0.5,
            page_label="3",
        )
        parsed = _parse(data)
        rules = {
            "first_line_indent_inches": 0.5,
            "margins_inches": {"top": 1.0, "bottom": 1.0, "left": 1.0, "right": 1.0},
            "pagination": {"position": "bottom center"},
        }
        from app.compliance import _document_units, _annotate_roles

        units = _document_units(parsed, rules)
        _annotate_roles(units, rules)

        margin_a, margin_b = CategoryStats(), CategoryStats()
        page_a, page_b = CategoryStats(), CategoryStats()
        ca, cb = IssueCollector(), IssueCollector()
        _check_margins(parsed, units, rules, margin_a, ca)
        _check_margins(parsed, units, rules, margin_b, cb)
        _check_pagination(units, rules, page_a, ca, parsed)
        _check_pagination(units, rules, page_b, cb, parsed)
        self.assertEqual(margin_a.checked, margin_b.checked)
        self.assertEqual(margin_a.failed, margin_b.failed)
        self.assertEqual(page_a.checked, page_b.checked)
        self.assertEqual(page_a.failed, page_b.failed)


class IndentMechanicsPdfDocxParity(unittest.TestCase):
    def test_same_rule_wording_pdf_and_docx_mechanics(self):
        from app.documents import derive_mechanics_rules
        from docx import Document

        wording = "Indention: 0.5 inch first-line indent for body paragraphs."
        # PDF mechanics → extract text then derive
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), wording, fontsize=12, fontname="helv")
        pdf_bytes = doc.tobytes()
        doc.close()
        pdf_parsed = parse_document(pdf_bytes, "pdf")
        pdf_rules = derive_mechanics_rules(pdf_parsed.get("text") or wording)

        # DOCX mechanics
        word = Document()
        word.add_paragraph(wording)
        buf = BytesIO()
        word.save(buf)
        docx_parsed = parse_document(buf.getvalue(), "docx")
        docx_rules = derive_mechanics_rules(docx_parsed.get("text") or wording)

        self.assertAlmostEqual(
            float(pdf_rules.get("first_line_indent_inches")),
            float(docx_rules.get("first_line_indent_inches")),
            places=2,
        )


class IndentGeometryHardeningTests(unittest.TestCase):
    """Centered titles / mixed Label:value must not raise indent FPs; reverse cases stay checked."""

    def test_centered_title_not_indent_false_positive(self):
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        # Short Title Case centered, then flush body soft-merged into one paragraph.
        # Live FP measured ~2.3" first-line indent from centering vs body edge.
        col_left, col_right = BODY_LEFT, PAGE_W - 72.0
        mid = (col_left + col_right) / 2.0
        title = "Questionnaire - Students"
        title_w = max(80.0, len(title) * 5.5)
        title_x0 = mid - title_w / 2.0
        units = [
            _unit(0, 100, title_x0, title, x1=title_x0 + title_w),
            _unit(
                0,
                116,
                BODY_LEFT,
                "Dear Respondents this opening body line continues after the centered title line.",
                x1=PAGE_W - 80,
            ),
            _unit(
                0,
                132,
                BODY_LEFT,
                "Continuation of the letter body stays flush on the manuscript column edge below.",
                x1=PAGE_W - 72,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        excerpts = " ".join(
            (loc.get("excerpt") or "")
            for issue in collector.result()
            for loc in issue.get("locations") or []
        ).lower()
        self.assertNotIn("questionnaire", excerpts)
        self.assertEqual(
            0,
            sum(
                1
                for issue in collector.result()
                for loc in issue.get("locations") or []
                if "questionnaire" in (loc.get("excerpt") or "").lower()
            ),
        )

    def test_mixed_cv_name_label_block_not_indent_false_positive(self):
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        # Majority Label: value with one non-colon stub (mixed CV) — must not require 0.5".
        # Keep similar right edges so fields stay one flush paragraph (live FP shape).
        # CV sits on page 1 so cover/title-page skip does not hide the regression.
        units = [
            _unit(
                0,
                120,
                BODY_LEFT + 36,
                "Opening body paragraph on the first page establishes manuscript body structure.",
                x1=PAGE_W - 72,
            ),
            _unit(
                0,
                136,
                BODY_LEFT,
                "Continuation of that opening body paragraph stays flush on the column edge.",
                x1=PAGE_W - 72,
            ),
            # Prior body paragraph so Name is not skipped as page-top continuation.
            # Large gap before the biodata block so fields form their own paragraph.
            _unit(
                1,
                100,
                BODY_LEFT + 36,
                "A short body sentence precedes the biodata block on this manuscript page.",
                x1=PAGE_W - 100,
            ),
            _unit(
                1,
                116,
                BODY_LEFT,
                "That prior sentence continues flush left before the personal information fields.",
                x1=BODY_LEFT + 220,
            ),
            _unit(1, 200, BODY_LEFT, "Name: Example Person Name Here", x1=BODY_LEFT + 320),
            _unit(1, 216, BODY_LEFT, "Address: Example street city region", x1=BODY_LEFT + 320),
            _unit(1, 232, BODY_LEFT, "Region details without a colon mark", x1=BODY_LEFT + 320),
            _unit(1, 248, BODY_LEFT, "Contact: 0000-000-0000", x1=BODY_LEFT + 320),
            _unit(1, 264, BODY_LEFT, "Email: person.example@email.test", x1=BODY_LEFT + 320),
            _unit(
                2,
                120,
                BODY_LEFT + 36,
                "Body paragraph after the field block still uses the required half inch indent.",
                x1=PAGE_W - 72,
            ),
            _unit(
                2,
                136,
                BODY_LEFT,
                "Continuation of the body paragraph stays flush on the manuscript column edge.",
                x1=PAGE_W - 72,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        excerpts = " ".join(
            (loc.get("excerpt") or "")
            for issue in collector.result()
            for loc in issue.get("locations") or []
        ).lower()
        self.assertNotIn("name:", excerpts)
        self.assertNotIn("address:", excerpts)

    def test_real_indented_title_case_body_still_flagged(self):
        """Title Case opening that is a real indented body line (flush right) still fails at 0\"."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        units = [
            _unit(
                0,
                120,
                BODY_LEFT,
                "Students Examine How Formatting Rules Affect Manuscript Quality Over Time Periods.",
                x1=PAGE_W - 80,
            ),
            _unit(
                0,
                136,
                BODY_LEFT,
                "Continuation of that body paragraph stays flush left without a required indent.",
                x1=PAGE_W - 72,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertIn("first_line_indent", {issue["issue_type"] for issue in collector.result()})
        self.assertGreaterEqual(stats.failed, 1)

    def test_prose_note_colon_still_checked_reverse(self):
        """Hard override: Note: prose must remain indent-checked even with hardening on."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        units = [
            _unit(
                0,
                120,
                BODY_LEFT,
                "Note: The following results show a clear difference across the measured cohorts.",
                x1=PAGE_W - 90,
            ),
            _unit(
                0,
                136,
                BODY_LEFT,
                "Continuation of that body paragraph stays flush left without a required indent.",
                x1=PAGE_W - 72,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertIn("first_line_indent", {issue["issue_type"] for issue in collector.result()})
        self.assertGreaterEqual(stats.failed, 1)


class IndentMeasurementInkTests(unittest.TestCase):
    """First-line indent follows glyph ink and a reliable body edge."""

    def test_contaminated_follow_edge_does_not_collapse_real_indent(self):
        """Follow x0 near the opener must not turn a half-inch indent into ~0.04\"."""
        from app.indent_check import measure_paragraph_indent

        first = _unit(
            0,
            200,
            BODY_LEFT + 36,
            "Table 8 presents the data dictionary for the entity on this page.",
            x1=PAGE_W - 72,
        )
        # Contaminated continuation: ink almost as far right as the opener.
        follow = _unit(
            0,
            216,
            BODY_LEFT + 33,
            "manages subscription changes over time for billing and audit work.",
            x1=PAGE_W - 72,
        )
        # Line box lies left of the first glyph (PDF writer padding).
        first["bbox"] = [BODY_LEFT + 3.0, 200, PAGE_W - 72, 212]
        first["spans"] = [
            {
                "text": first["text"],
                "size": 11,
                "bbox": [BODY_LEFT + 36.0, 200, PAGE_W - 90, 212],
            }
        ]
        follow["spans"] = [
            {
                "text": follow["text"],
                "size": 11,
                "bbox": [BODY_LEFT + 33.0, 216, PAGE_W - 90, 228],
            }
        ]
        paragraph = {
            "paragraph_id": "p0-1",
            "lines": [first, follow],
            "baseline_x0": BODY_LEFT,
            "block_right": PAGE_W - 72,
        }
        measured = measure_paragraph_indent(paragraph, "first_line")
        self.assertIsNotNone(measured)
        self.assertGreaterEqual(measured["measured_in"], 0.35)
        self.assertAlmostEqual(measured["measured_in"], 0.5, delta=0.12)

    def test_contaminated_baseline_and_follow_still_rescue_half_inch(self):
        """Block baseline stuck near the opener must not keep a collapsed ~0.042\" reading."""
        from app.indent_check import measure_paragraph_indent

        first = _unit(
            0,
            200,
            BODY_LEFT + 36,
            "Table 8 presents the data dictionary for the entity on this page.",
            x1=PAGE_W - 72,
        )
        follow = _unit(
            0,
            216,
            BODY_LEFT + 33,
            "manages subscription changes over time for billing and audit work.",
            x1=PAGE_W - 72,
        )
        first["bbox"] = [BODY_LEFT + 3.0, 200, PAGE_W - 72, 212]
        follow["bbox"] = [BODY_LEFT, 216, PAGE_W - 72, 228]
        first["column"] = (BODY_LEFT, PAGE_W - 72.0)
        follow["column"] = (BODY_LEFT, PAGE_W - 72.0)
        first["spans"] = [
            {
                "text": first["text"],
                "size": 11,
                "bbox": [BODY_LEFT + 36.0, 200, PAGE_W - 90, 212],
            }
        ]
        follow["spans"] = [
            {
                "text": follow["text"],
                "size": 11,
                "bbox": [BODY_LEFT + 33.0, 216, PAGE_W - 90, 228],
            }
        ]
        paragraph = {
            "paragraph_id": "p0-1",
            "lines": [first, follow],
            # Contaminated block baseline near the opener (live 0.042\" shape).
            "baseline_x0": BODY_LEFT + 33.0,
            "block_right": PAGE_W - 72,
        }
        measured = measure_paragraph_indent(paragraph, "first_line")
        self.assertIsNotNone(measured)
        self.assertGreaterEqual(measured["measured_in"], 0.35)
        self.assertAlmostEqual(measured["measured_in"], 0.5, delta=0.12)

    def test_flush_opener_still_measures_near_zero(self):
        """A true flush first line must not be rescued into a fake half-inch indent."""
        from app.indent_check import measure_paragraph_indent

        first = _unit(
            0,
            200,
            BODY_LEFT,
            "Table 8 presents the data dictionary for the entity on this page.",
            x1=PAGE_W - 72,
        )
        follow = _unit(
            0,
            216,
            BODY_LEFT,
            "manages subscription changes over time for billing and audit work.",
            x1=PAGE_W - 72,
        )
        paragraph = {
            "paragraph_id": "p0-1",
            "lines": [first, follow],
            "baseline_x0": BODY_LEFT,
            "block_right": PAGE_W - 72,
        }
        measured = measure_paragraph_indent(paragraph, "first_line")
        self.assertIsNotNone(measured)
        self.assertLess(abs(measured["measured_in"]), 0.12)

    def test_whole_paragraph_left_indent_is_not_first_line_indent(self):
        """Every line inset from the column is left indent — still ~0 first-line."""
        from app.indent_check import measure_paragraph_indent

        inset = BODY_LEFT + 36.0
        first = _unit(
            0,
            200,
            inset,
            "Table 8 presents the data dictionary for the entity on this page.",
            x1=PAGE_W - 72,
        )
        follow = _unit(
            0,
            216,
            inset,
            "manages subscription changes over time for billing and audit work.",
            x1=PAGE_W - 72,
        )
        first["column"] = (BODY_LEFT, PAGE_W - 72.0)
        follow["column"] = (BODY_LEFT, PAGE_W - 72.0)
        paragraph = {
            "paragraph_id": "p0-1",
            "lines": [first, follow],
            "baseline_x0": inset,
            "block_right": PAGE_W - 72,
        }
        measured = measure_paragraph_indent(paragraph, "first_line")
        self.assertIsNotNone(measured)
        self.assertLess(abs(measured["measured_in"]), 0.12)

    def test_glued_indented_openers_rescue_to_column_body(self):
        """A second first-line opener glued as follow must not read as 0\" indent."""
        from app.indent_check import measure_paragraph_indent

        inset = BODY_LEFT + 36.0
        first = _unit(
            0,
            200,
            inset,
            "Table 13 presents the data dictionary for the payments entity records.",
            x1=PAGE_W - 72,
        )
        follow = _unit(
            0,
            220,
            inset,
            "Table 14 presents the data dictionary for the manuscripts entity records.",
            x1=PAGE_W - 72,
        )
        first["column"] = (BODY_LEFT, PAGE_W - 72.0)
        follow["column"] = (BODY_LEFT, PAGE_W - 72.0)
        paragraph = {
            "paragraph_id": "p0-1",
            "lines": [first, follow],
            # Contaminated block baseline from an openers-only column block.
            "baseline_x0": inset,
            "block_right": PAGE_W - 72,
        }
        measured = measure_paragraph_indent(paragraph, "first_line")
        self.assertIsNotNone(measured)
        self.assertGreaterEqual(measured["measured_in"], 0.35)
        self.assertAlmostEqual(measured["measured_in"], 0.5, delta=0.12)

    def test_consecutive_object_openers_split_into_separate_paragraphs(self):
        """Two Table/Figure openers at the indent band must not form one paragraph."""
        from app.indent_check import indent_prose_paragraphs

        inset = BODY_LEFT + 36.0
        first = _unit(
            0,
            200,
            inset,
            "Table 13 presents the data dictionary for the payments entity records.",
            x1=PAGE_W - 72,
        )
        second = _unit(
            0,
            220,
            inset,
            "Table 14 presents the data dictionary for the manuscripts entity records.",
            x1=PAGE_W - 72,
        )
        first["column"] = (BODY_LEFT, PAGE_W - 72.0)
        second["column"] = (BODY_LEFT, PAGE_W - 72.0)
        paras = indent_prose_paragraphs([first, second])
        self.assertEqual(len(paras), 2)
        self.assertTrue(paras[0]["lines"][0]["text"].startswith("Table 13"))
        self.assertTrue(paras[1]["lines"][0]["text"].startswith("Table 14"))


class IndentOpenerAndTableScopeTests(unittest.TestCase):
    """Paragraph openers and table cells — structure only, no manuscript literals."""

    def test_large_font_body_clause_not_heading_break(self):
        """13pt+ clause-length body must stay with its soft wrap (not a 0\" orphan)."""
        from app.compliance import _unit_location
        from app.indent_check import _is_heading_unit, check_pdf_indentation, indent_prose_paragraphs

        opener = _unit(
            0,
            100,
            BODY_LEFT + 36,
            "The Assurance Phase ensures that the system",
            x1=PAGE_W - 90,
        )
        opener["dominant_size"] = 13.5
        opener["spans"] = [
            {
                "text": opener["text"],
                "size": 13.5,
                "bbox": list(opener["bbox"]),
            }
        ]
        wrap = _unit(
            0,
            116,
            BODY_LEFT,
            "fulfills all specified requirements for this stage of work here.",
            x1=PAGE_W - 72,
        )
        wrap["dominant_size"] = 13.5
        self.assertFalse(_is_heading_unit(opener))

        paras = indent_prose_paragraphs([opener, wrap])
        self.assertEqual(len(paras), 1)
        self.assertEqual(len(paras[0]["lines"]), 2)
        self.assertTrue(paras[0]["lines"][0]["text"].startswith("The Assurance"))

        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            [opener, wrap],
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        for issue in collector.result():
            for loc in issue.get("locations") or []:
                self.assertNotIn("fulfills", (loc.get("excerpt") or "").lower())

    def test_lowercase_soft_wrap_opener_never_flagged(self):
        """A paragraph whose first line starts lowercase is not a body indent target."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        orphan = _unit(
            0,
            120,
            BODY_LEFT,
            "fulfills all specified requirements for this stage of the work item.",
            x1=PAGE_W - 72,
        )
        follow = _unit(
            0,
            136,
            BODY_LEFT,
            "Continuation stays flush on the body edge after the orphan soft wrap line.",
            x1=PAGE_W - 72,
        )
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            [orphan, follow],
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        self.assertEqual(collector.result(), [])

    def test_text_inside_table_object_not_indent_flagged(self):
        """Cell text inside a drawn table region must not require first-line indent."""
        from app.compliance import _unit_location
        from app.indent_check import check_pdf_indentation

        units = [
            {
                "text": "",
                "role": "figure",
                "source": "figure",
                "page_index": 0,
                "line_index": 0,
                "bbox": [70.0, 140.0, 520.0, 260.0],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "has_drawing": True,
                "spans": [],
            },
            _unit(
                0,
                160,
                BODY_LEFT + 8,
                "Access the dashboard to explore the available system features today.",
                x1=BODY_LEFT + 400,
            ),
            _unit(
                0,
                190,
                BODY_LEFT + 8,
                "Second cell line also sits inside the same drawn table frame region.",
                x1=BODY_LEFT + 400,
            ),
            # Control: real body under the table with correct indent.
            _unit(
                0,
                280,
                BODY_LEFT + 36,
                "Body paragraph after the table opens with the required half inch indent.",
                x1=PAGE_W - 72,
            ),
            _unit(
                0,
                296,
                BODY_LEFT,
                "Body continuation stays flush on the column edge below the table object.",
                x1=PAGE_W - 72,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units,
            {"first_line_indent_inches": 0.5},
            stats,
            collector,
            unit_location_fn=_unit_location,
        )
        for issue in collector.result():
            for loc in issue.get("locations") or []:
                excerpt = (loc.get("excerpt") or "").lower()
                self.assertNotIn("access the dashboard", excerpt)
                self.assertNotIn("second cell line", excerpt)


# Allow unittest.mock.ANY without importing mock at top for the matrix sentinel
import unittest.mock  # noqa: E402


if __name__ == "__main__":
    unittest.main()

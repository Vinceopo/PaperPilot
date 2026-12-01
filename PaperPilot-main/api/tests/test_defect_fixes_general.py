"""General regressions for navigation-adjacent scoring, indent scope, pagination, captions.

Uses varied synthetic inputs — not the manuscripts that first exposed the defects.
"""

from __future__ import annotations

import unittest

from app.compliance import (
    CategoryStats,
    IssueCollector,
    _check_indentation,
    _check_one_caption,
    _layout_expectations,
    _page_token_from_unit,
    _pdf_page_marks,
    FIGURE_LABEL_RE,
    TABLE_LABEL_RE,
)
from app.documents import normalize_mechanics_rules
from app.indent_check import eligibility


def _pdf_line(text: str, **kwargs):
    page_w = kwargs.get("page_width", 612.0)
    page_h = kwargs.get("page_height", 792.0)
    y0 = kwargs.get("y0", 72.0)
    x0 = kwargs.get("x0", 72.0)
    height = kwargs.get("height", 12.0)
    width = kwargs.get("width", min(400.0, 8.0 * max(1, len(text))))
    bbox = kwargs.get("bbox") or [x0, y0, x0 + width, y0 + height]
    spans = kwargs.get("spans")
    if spans is None:
        spans = [{"text": text, "bbox": list(bbox), "size": kwargs.get("size", 12.0)}]
    return {
        "text": text,
        "role": kwargs.get("role", "body"),
        "source": kwargs.get("source", "body"),
        "page_index": kwargs.get("page", 0),
        "line_index": kwargs.get("line", 0),
        "paragraph_index": kwargs.get("paragraph_index", kwargs.get("line", 0)),
        "bbox": list(bbox),
        "page_width": page_w,
        "page_height": page_h,
        "spans": spans,
        "table_row": kwargs.get("table_row", False),
        "has_drawing": False,
        "dominant_size": kwargs.get("size", 12.0),
        "formatting": kwargs.get("formatting", {}),
    }


class IndentNonBodyScopeTests(unittest.TestCase):
    def test_date_and_title_page_lines_skip_first_line_indent(self):
        rule = {"first_line_indent_inches": 0.5, "applies_to": "body_paragraphs"}
        date = _pdf_line("March 14, 2024", x0=72.0, y0=120.0, role="body")
        title_meta = _pdf_line("Approved by the Committee", x0=72.0, y0=200.0, role="title_page")
        body = _pdf_line(
            "This opening body sentence is long enough to be a real paragraph candidate.",
            x0=108.0,
            y0=320.0,
            role="body",
        )
        body2 = _pdf_line(
            "Continuation of the body paragraph stays on the left margin of the column.",
            x0=72.0,
            y0=336.0,
            role="body",
        )
        units = [date, title_meta, body, body2]

        def _para(*lines, baseline=None):
            first = lines[0]
            return {
                "lines": list(lines),
                "baseline_x0": baseline if baseline is not None else first["bbox"][0],
            }

        ok, reason = eligibility(_para(date), units, rule)
        self.assertFalse(ok)
        self.assertEqual(reason, "date")

        ok, reason = eligibility(_para(title_meta), units, rule)
        self.assertFalse(ok)
        self.assertEqual(reason, "title_page")

        # Even when a date is merged with later title-page chrome, skip as non-body.
        ok, reason = eligibility(_para(date, title_meta), units, rule)
        self.assertFalse(ok)
        self.assertIn(reason, {"date", "title_page"})

        collector = IssueCollector()
        _check_indentation(units, rule, CategoryStats(), collector)
        for issue in collector.items.values():
            for loc in issue.get("locations") or []:
                excerpt = (loc.get("excerpt") or "").lower()
                self.assertNotIn("march 14", excerpt)
                self.assertNotIn("approved by the committee", excerpt)


class PageNumberDetectionTests(unittest.TestCase):
    def test_merged_running_head_with_trailing_number(self):
        unit = _pdf_line(
            "Nguyen 1",
            x0=72.0,
            y0=36.0,
            width=468.0,
            height=12.0,
            spans=[
                {"text": "Nguyen", "bbox": [72.0, 36.0, 120.0, 48.0]},
                {"text": "1", "bbox": [520.0, 36.0, 532.0, 48.0]},
            ],
        )
        found = _page_token_from_unit(unit)
        self.assertIsNotNone(found)
        (value, style), geo = found
        self.assertEqual(value, 1)
        self.assertEqual(style, "arabic")
        self.assertGreater(geo["bbox"][0], 400.0)

        marks = _pdf_page_marks({"metadata": {"format": "pdf"}}, [unit], 1)
        self.assertTrue(marks[0]["shown"])
        self.assertEqual(marks[0]["value"], 1)
        self.assertEqual(marks[0]["horizontal"], "right")

    def test_roman_trailing_folio_on_edge_line(self):
        unit = _pdf_line("PREFACE  iv", x0=200.0, y0=40.0, width=200.0)
        found = _page_token_from_unit(unit)
        self.assertIsNotNone(found)
        (value, style), _geo = found
        self.assertEqual(value, 4)
        self.assertEqual(style, "roman_lower")

    def test_chapter_heading_is_not_a_page_folio(self):
        unit = _pdf_line(
            "CHAPTER I",
            x0=72.0,
            y0=40.0,
            width=200.0,
            role="heading1",
            spans=[{"text": "CHAPTER I", "bbox": [72.0, 40.0, 220.0, 54.0]}],
        )
        self.assertIsNone(_page_token_from_unit(unit))
        marks = _pdf_page_marks({"metadata": {"format": "pdf"}}, [unit], 1)
        self.assertFalse(marks[0]["shown"])

    def test_cover_date_year_near_bottom_is_not_a_page_folio(self):
        """Body cover dates in the footer band must not count as printed page numbers."""
        year = _pdf_line("2019", x0=280.0, y0=740.0, width=40.0, source="body", role="body")
        dated = _pdf_line(
            "October 2019",
            x0=240.0,
            y0=740.0,
            width=140.0,
            source="body",
            role="title_page",
        )
        self.assertIsNone(_page_token_from_unit(year, page_count=12))
        self.assertIsNone(_page_token_from_unit(dated, page_count=12))
        marks = _pdf_page_marks({"metadata": {"format": "pdf"}}, [year, dated], 12)
        self.assertFalse(marks[0]["shown"])

    def test_real_footer_folio_still_wins_over_nearby_year(self):
        year = _pdf_line("2019", x0=280.0, y0=720.0, width=40.0, source="body")
        folio = _pdf_line("12", x0=300.0, y0=760.0, width=20.0, source="footer", role="pagination")
        marks = _pdf_page_marks({"metadata": {"format": "pdf"}}, [year, folio], 20)
        self.assertTrue(marks[0]["shown"])
        self.assertEqual(marks[0]["value"], 12)


class CaptionScopeAndLocationTests(unittest.TestCase):
    def test_heading_title_case_list_entry_does_not_arm_caption_casing(self):
        expect = _layout_expectations(
            [
                "Heading 1: Bold, Title Case, centered on the title page",
                "Table number above the table; caption optional",
            ]
        )
        self.assertFalse(expect["title_case"])
        self.assertFalse(expect["upper"])

    def test_title_page_title_case_with_tables_mention_does_not_arm(self):
        """Title Case on the manuscript title must not become a caption casing rule."""
        expect = _layout_expectations(
            "Manuscript title in Title Case. Tables and figures included in one document."
        )
        self.assertFalse(expect["title_case"])
        self.assertFalse(expect["wants_title"])

    def test_one_document_packaging_note_is_not_caption_casing(self):
        expect = _layout_expectations(
            "All manuscript sections must be contained in one document"
        )
        self.assertFalse(expect["title_case"])
        self.assertFalse(expect["wants_title"])

    def test_bare_title_case_token_does_not_want_caption_title(self):
        expect = _layout_expectations("Title Case")
        self.assertFalse(expect["title_case"])
        self.assertFalse(expect["wants_title"])

    def test_caption_scoped_title_case_still_arms(self):
        expect = _layout_expectations(
            ["Figure captions use Title Case and sit below the figure."]
        )
        self.assertTrue(expect["title_case"])

    def test_title_case_flag_points_at_title_line_not_label(self):
        label = _pdf_line("Table 3", line=4, y0=300.0, role="caption")
        title = _pdf_line("sensor readings over time", line=5, y0=316.0, role="caption")
        units = [label, title]
        match = TABLE_LABEL_RE.match(label["text"])
        expect = {"title_case": True, "wants_title": True, "line_structure": None}
        collector = IssueCollector()
        _check_one_caption(label, "table", match, expect, collector, units=units, index=0)
        issue = collector.items["table_caption"]
        loc = issue["locations"][0]
        # UI locations are 1-based (line_index 5 → page line 6).
        self.assertEqual(loc.get("line"), 6)
        self.assertEqual(loc.get("excerpt"), "sensor readings over time")
        self.assertNotEqual(loc.get("line"), 5)  # label was line_index 4 → UI line 5

    def test_inline_title_case_flag_uses_title_excerpt_not_label_only(self):
        text = "Figure 2. sensor fusion overview"
        title = "sensor fusion overview"
        unit = _pdf_line(
            text,
            role="caption",
            spans=[
                {"text": "Figure 2. ", "bbox": [72.0, 200.0, 130.0, 214.0]},
                {"text": title, "bbox": [130.0, 200.0, 310.0, 214.0]},
            ],
            bbox=[72.0, 200.0, 310.0, 214.0],
        )
        match = FIGURE_LABEL_RE.match(text)
        expect = {"title_case": True, "wants_title": True, "line_structure": None}
        collector = IssueCollector()
        _check_one_caption(unit, "figure", match, expect, collector)
        loc = collector.items["figure_caption"]["locations"][0]
        self.assertEqual(loc.get("excerpt"), title)
        self.assertEqual(loc.get("bbox"), [130.0, 200.0, 310.0, 214.0])


class CaptionLayoutNormalizePreserveTests(unittest.TestCase):
    """Saving Format Fields must not destroy title-placement / style arrangement."""

    def test_normalize_keeps_multiline_title_placement_and_styles(self):
        raw = {
            "table_layout_requirements": [
                "Table <number[1..n]>\nTABLE TITLE <bold, underlined>"
            ],
            "figure_layout_requirements": [
                "Figure number in bold with the title underlined below the image"
            ],
        }
        before_table = _layout_expectations(raw["table_layout_requirements"])
        self.assertEqual(before_table["line_structure"], "label_then_title")
        self.assertTrue(before_table["title_bold"] and before_table["title_underline"])

        normalized = normalize_mechanics_rules(raw)
        table_lines = normalized.get("table_layout_requirements") or []
        self.assertTrue(any("\n" in line for line in table_lines), table_lines)
        after_table = _layout_expectations(table_lines)
        self.assertEqual(after_table["line_structure"], "label_then_title")
        self.assertTrue(after_table["title_bold"] and after_table["title_underline"])

        after_figure = _layout_expectations(
            normalized.get("figure_layout_requirements") or []
        )
        self.assertTrue(after_figure["number_bold"])
        self.assertTrue(after_figure["title_underline"])
        self.assertTrue(after_figure["below"])


class ScoringVocabularyNoteTests(unittest.TestCase):
    """Backend unit arithmetic stays consistent; UI mix-up is covered separately."""

    def test_caption_case_still_flags_when_rule_is_caption_scoped_string(self):
        text = "Figure 1. an uncased title"
        match = FIGURE_LABEL_RE.match(text)
        expect = _layout_expectations(
            "Each figure must include a caption title in Title Case below the figure."
        )
        self.assertTrue(expect["title_case"])
        unit = _pdf_line(text, role="caption")
        collector = IssueCollector()
        _check_one_caption(unit, "figure", match, expect, collector)
        self.assertIn("figure_caption", collector.items)


if __name__ == "__main__":
    unittest.main()

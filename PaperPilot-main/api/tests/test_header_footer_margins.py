"""Header/Footer Format Field margins must be checked when set (and skipped when IGNORE)."""

from __future__ import annotations

import io
import unittest

from docx import Document
from docx.shared import Inches, Pt

from app.compliance import (
    CategoryStats,
    IssueCollector,
    _check_margins,
    _expected_margin_sides,
    _is_running_edge,
    _pdf_header_footer_margins,
    _pdf_page_margins,
    _pdf_text_columns,
    run_compliance_scan,
)
from app.documents import parse_document


def _pdf_page(*, width=612.0, height=792.0, lines=None):
    return {
        "page_index": 0,
        "width_points": width,
        "height_points": height,
        "lines": list(lines or []),
    }


def _line(text, x0, y0, x1, y1):
    return {
        "text": text,
        "bbox": [float(x0), float(y0), float(x1), float(y1)],
        "line_index": 0,
    }


class PdfHeaderFooterMarginMeasureTests(unittest.TestCase):
    def test_measures_chrome_above_and_below_body(self):
        page = _pdf_page(
            lines=[
                _line("RUNNING HEAD", 72, 36, 200, 48),  # 0.5" from top
                _line("Body paragraph starts here with enough words to count.", 72, 108, 500, 120),
                _line("More body text continues on the next visual row of prose.", 72, 124, 480, 136),
                _line("12", 300, 744, 320, 756),  # 0.5" from bottom (792-756=36pt)
            ]
        )
        measured = _pdf_header_footer_margins(
            page,
            {"margins_inches": {"header": 0.5, "footer": 0.5, "top": 1.0, "bottom": 1.0}},
        )
        self.assertAlmostEqual(measured["header"], 0.5, places=2)
        self.assertAlmostEqual(measured["footer"], 0.5, places=2)

    def test_wrong_header_footer_flagged_on_pdf(self):
        page = _pdf_page(
            lines=[
                _line("TITLE HEADER", 72, 18, 220, 30),  # 0.25" from top — too close
                _line("Body text block one with enough characters for body detection.", 72, 108, 500, 120),
                _line("Body text block two keeps the paragraph multi-line for margins.", 72, 124, 480, 136),
                _line("Body text block three fills the page enough for setup helpers.", 72, 140, 470, 152),
                _line("99", 300, 770, 320, 782),  # ~0.14" from bottom — too close
            ]
        )
        parsed = {
            "metadata": {"format": "pdf"},
            "pages": [page],
            "text": "body",
        }
        units = [
            {
                "page_index": 0,
                "line_index": i,
                "text": line["text"],
                "bbox": line["bbox"],
                "page_width": 612.0,
                "page_height": 792.0,
                "role": "body",
                "source": "body",
            }
            for i, line in enumerate(page["lines"][1:4])
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_margins(
            parsed,
            units,
            {"margins_inches": {"header": 0.5, "footer": 0.5}},
            stats,
            collector,
        )
        types = set(collector.items)
        self.assertIn("header_margin", types)
        self.assertIn("footer_margin", types)
        self.assertGreaterEqual(stats.failed, 2)

    def test_matching_header_footer_pass(self):
        page = _pdf_page(
            lines=[
                _line("RUNNING HEAD", 72, 36, 200, 48),
                _line("Body paragraph starts here with enough words to count as body.", 72, 108, 500, 120),
                _line("More body text continues on the next visual row of prose text.", 72, 124, 480, 136),
                _line("12", 300, 744, 320, 756),
            ]
        )
        parsed = {"metadata": {"format": "pdf"}, "pages": [page], "text": "body"}
        units = []
        stats = CategoryStats()
        collector = IssueCollector()
        _check_margins(
            parsed,
            units,
            {"margins_inches": {"header": 0.5, "footer": 0.5}},
            stats,
            collector,
        )
        self.assertNotIn("header_margin", collector.items)
        self.assertNotIn("footer_margin", collector.items)
        self.assertGreaterEqual(stats.checked, 2)
        self.assertEqual(stats.failed, 0)

    def test_ignore_header_footer_not_checked(self):
        page = _pdf_page(
            lines=[
                _line("HEAD", 72, 10, 100, 22),
                _line("Body paragraph starts here with enough words to count as body.", 72, 108, 500, 120),
                _line("More body text continues on the next visual row of prose text.", 72, 124, 480, 136),
                _line("1", 300, 780, 310, 790),
            ]
        )
        parsed = {"metadata": {"format": "pdf"}, "pages": [page], "text": "body"}
        stats = CategoryStats()
        collector = IssueCollector()
        # No header/footer keys → IGNORE / unset for those sides.
        _check_margins(parsed, [], {"margins_inches": {"top": 1.0}}, stats, collector)
        self.assertNotIn("header_margin", collector.items)
        self.assertNotIn("footer_margin", collector.items)

    def test_measurements_invariant_to_expected_rules(self):
        """XAI measured inches must not change when only expected rules change."""
        # Body dips into a large expected-footer band (old bug: rule 0.8 ate body
        # and reported ~0.99" as footer instead of the real 0.5" chrome).
        page = _pdf_page(
            lines=[
                _line("RUNNING HEAD", 72, 36, 200, 48),
                _line("Body one with enough words to count as a real prose line here.", 72, 108, 500, 120),
                _line("Body two with enough words to count as a real prose line here.", 72, 124, 480, 136),
                _line("Body three with enough words to count as a real prose line.", 72, 140, 470, 152),
                _line("Body four with enough words to count as a real prose line.", 72, 680, 500, 692),
                _line("Last body line that slightly enters an expected footer band.", 72, 710, 500, 724),
                _line("12", 300, 744, 320, 756),
            ]
        )
        rule_sets = [
            {"margins_inches": {"header": 0.5, "footer": 0.5, "top": 1.0, "bottom": 1.0, "left": 1.0, "right": 1.0}},
            {"margins_inches": {"header": 0.8, "footer": 0.8, "top": 1.25, "bottom": 1.25, "left": 1.25, "right": 1.25}},
            {"margins_inches": {"header": 1.0, "footer": 0.25, "top": 0.75, "bottom": 0.75, "left": 0.75, "right": 0.75}},
            {},
        ]
        hf_values = [_pdf_header_footer_margins(page, rules) for rules in rule_sets]
        page_values = [_pdf_page_margins(page, rules) for rules in rule_sets]
        for other in hf_values[1:]:
            self.assertEqual(hf_values[0], other)
        for other in page_values[1:]:
            self.assertEqual(page_values[0], other)
        self.assertAlmostEqual(hf_values[0]["header"], 0.5, places=2)
        self.assertAlmostEqual(hf_values[0]["footer"], 0.5, places=2)
        # Body clearance may ignore lines inside the fixed chrome band; the
        # critical contract is rule-invariance + correct header/footer chrome.
        self.assertGreaterEqual(page_values[0]["bottom"], 0.9)

    def test_running_edge_and_columns_ignore_expected_margins(self):
        unit = {
            "bbox": [72.0, 720.0, 200.0, 732.0],
            "page_height": 792.0,
            "text": "edge",
        }
        self.assertEqual(
            _is_running_edge(unit, {"margins_inches": {"header": 0.1, "footer": 0.1}}),
            _is_running_edge(unit, {"margins_inches": {"header": 1.5, "footer": 1.5}}),
        )
        parsed = {
            "pages": [
                {
                    "page_index": 0,
                    "width_points": 612.0,
                    "height_points": 792.0,
                    "lines": [],
                }
            ]
        }
        # Empty-page column fallback uses Format Fields left/right (Rule #1),
        # not a fixed 1" inset — so different rules yield different columns.
        cols_a = _pdf_text_columns(parsed, {"margins_inches": {"left": 0.5, "right": 0.5}})
        cols_b = _pdf_text_columns(parsed, {"margins_inches": {"left": 1.5, "right": 1.5}})
        self.assertEqual(cols_a[0], (0.5 * 72.0, 612.0 - 0.5 * 72.0))
        self.assertEqual(cols_b[0], (1.5 * 72.0, 612.0 - 1.5 * 72.0))

    def test_pdf_units_equal_pages_times_set_measurable_sides(self):
        """Margins units_checked = pages × set measurable sides (gutter is not a unit)."""
        def pages(n, with_chrome=True):
            out = []
            for i in range(n):
                lines = [
                    _line("Body one with enough words to count as a real prose line here.", 72, 108, 500, 120),
                    _line("Body two with enough words to count as a real prose line here.", 72, 124, 480, 136),
                    _line("Body three with enough words to count as a real prose line.", 72, 140, 470, 152),
                    _line("Body near bottom with enough words for a real prose line xx.", 72, 700, 500, 712),
                ]
                if with_chrome:
                    lines = [_line("RUNNING HEAD", 72, 36, 200, 48)] + lines + [
                        _line(str(i + 1), 300, 744, 320, 756)
                    ]
                out.append(_pdf_page(lines=lines))
                out[-1]["page_index"] = i
            return out

        n = 7

        def checked(rules, with_chrome=True):
            parsed = {"metadata": {"format": "pdf"}, "pages": pages(n, with_chrome), "text": "x"}
            stats = CategoryStats()
            _check_margins(parsed, [], rules, stats, IssueCollector())
            return stats.checked

        self.assertEqual(
            checked({"margins_inches": {"top": 1, "bottom": 1, "left": 1, "right": 1}}),
            n * 4,
        )
        # Footer IGNORE/blank → not a unit side.
        self.assertEqual(
            checked(
                {
                    "margins_inches": {
                        "top": 1,
                        "bottom": 1,
                        "left": 1,
                        "right": 1,
                        "header": 0.5,
                    }
                }
            ),
            n * 5,
        )
        # All six scorable sides + gutter still ×6 (gutter folds into left).
        self.assertEqual(
            checked(
                {
                    "margins_inches": {
                        "top": 1,
                        "bottom": 1,
                        "left": 1,
                        "right": 1,
                        "header": 0.5,
                        "footer": 0.5,
                        "gutter": 0.5,
                    }
                }
            ),
            n * 6,
        )
        # IGNORE strings must not become sides.
        sides = _expected_margin_sides(
            {"margins_inches": {"top": 1, "footer": "IGNORE", "gutter": 0.5, "header": ""}}
        )
        self.assertEqual(set(sides), {"top"})


class DocxHeaderFooterMarginTests(unittest.TestCase):
    def test_docx_header_footer_distance_is_checked(self):
        doc = Document()
        section = doc.sections[0]
        section.page_width = Inches(8.5)
        section.page_height = Inches(11)
        section.top_margin = Inches(1)
        section.bottom_margin = Inches(1)
        section.left_margin = Inches(1)
        section.right_margin = Inches(1)
        section.header_distance = Inches(0.25)
        section.footer_distance = Inches(0.25)
        paragraph = doc.add_paragraph(
            "Body prose with enough words so the compliance scan treats this as a real manuscript page."
        )
        paragraph.runs[0].font.size = Pt(12)
        buffer = io.BytesIO()
        doc.save(buffer)
        parsed = parse_document(buffer.getvalue(), "docx")
        section_meta = (parsed.get("sections") or [{}])[0]
        self.assertAlmostEqual(float(section_meta.get("header_margin_inches") or 0), 0.25, places=2)
        self.assertAlmostEqual(float(section_meta.get("footer_margin_inches") or 0), 0.25, places=2)

        result = run_compliance_scan(
            parsed,
            {"margins_inches": {"header": 0.5, "footer": 0.5}},
        )
        types = {issue["issue_type"] for issue in result.get("issues") or []}
        self.assertIn("header_margin", types)
        self.assertIn("footer_margin", types)


if __name__ == "__main__":
    unittest.main()

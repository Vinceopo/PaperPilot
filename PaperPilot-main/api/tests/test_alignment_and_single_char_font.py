"""General regressions for PDF alignment classification and single-character font checks.

Uses synthetic geometry — not the manuscripts that first exposed the defects.
"""

from __future__ import annotations

import unittest

from app.compliance import (
    CategoryStats,
    IssueCollector,
    _check_alignment,
    _check_fonts,
    _classify_block_alignment,
    _pdf_alignment,
)


def _pdf_body_line(
    text: str,
    *,
    page: int = 0,
    line: int = 0,
    para: int = 0,
    x0: float = 72.0,
    x1: float | None = None,
    y0: float = 100.0,
    column: tuple[float, float] = (72.0, 540.0),
    page_width: float = 612.0,
    size: float = 12.0,
    font: str = "TimesNewRomanPSMT",
    spans: list[dict] | None = None,
):
    right = x1 if x1 is not None else min(column[1] - 8.0, x0 + max(80.0, 6.2 * len(text)))
    bbox = [x0, y0, right, y0 + size + 2.0]
    if spans is None:
        spans = [{"text": text, "bbox": list(bbox), "size": size, "font": font}]
    return {
        "text": text,
        "role": "body",
        "source": "body",
        "page_index": page,
        "line_index": line,
        "paragraph_index": para,
        "bbox": bbox,
        "page_width": page_width,
        "page_height": 792.0,
        "column": column,
        "spans": spans,
        "formatting": {},
        "dominant_size": size,
        "alignment": _pdf_alignment(bbox, column, font_size=size),
    }


class PdfAlignmentClassificationTests(unittest.TestCase):
    def test_single_line_full_width_never_claims_justify(self):
        column = (72.0, 540.0)
        # Nearly full line — old classifier returned "justify" from one bbox.
        bbox = [72.0, 120.0, 532.0, 134.0]
        self.assertNotEqual(_pdf_alignment(bbox, column, font_size=12.0), "justify")
        self.assertEqual(_pdf_alignment(bbox, column, font_size=12.0), "left")

    def test_left_aligned_block_not_reported_as_justified(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Students examine how formatting rules affect manuscript quality over time.",
                line=0,
                para=0,
                x0=72.0,
                x1=510.0,
                y0=120.0,
                column=column,
            ),
            _pdf_body_line(
                "They compare left edges and ragged right edges across several printed pages.",
                line=1,
                para=0,
                x0=72.0,
                x1=470.0,
                y0=138.0,
                column=column,
            ),
            _pdf_body_line(
                "A final measured sentence stays shorter on purpose for the paragraph end.",
                line=2,
                para=0,
                x0=72.0,
                x1=390.0,
                y0=156.0,
                column=column,
            ),
        ]
        self.assertEqual(_classify_block_alignment(lines[:-1]), "left")

        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "left"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertGreaterEqual(stats.checked, 1)
        self.assertEqual(stats.failed, 0)

        bad = CategoryStats()
        bad_collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, bad, bad_collector)
        self.assertIn("alignment", bad_collector.items)
        explanations = " ".join(
            loc.get("explanation") or ""
            for loc in bad_collector.items["alignment"]["locations"]
        )
        self.assertIn("left-aligned", explanations)
        self.assertNotIn("appears justify", explanations)

    def test_justified_block_classified_from_flush_edges(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Justified manuscripts stretch the final word of each full printed line out.",
                line=0,
                para=0,
                x0=72.0,
                x1=540.0,
                y0=120.0,
                column=column,
            ),
            _pdf_body_line(
                "The next full line also meets the right margin with the same flush edge.",
                line=1,
                para=0,
                x0=72.0,
                x1=539.5,
                y0=138.0,
                column=column,
            ),
            _pdf_body_line(
                "Last line is short.",
                line=2,
                para=0,
                x0=72.0,
                x1=220.0,
                y0=156.0,
                column=column,
            ),
        ]
        self.assertEqual(_classify_block_alignment(lines[:-1]), "justify")

        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])

    def test_unset_and_ignore_alignment_raise_no_issue(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line("Body line alpha with enough words for a real paragraph check.", line=0, x1=500, column=column),
            _pdf_body_line("Body line beta continues the same paragraph with more prose text.", line=1, x1=460, column=column, y0=140),
            _pdf_body_line("Body line gamma ends the paragraph a little earlier than peers.", line=2, x1=300, column=column, y0=160),
        ]
        for raw in (None, "", "IGNORE", "ignore"):
            stats = CategoryStats()
            collector = IssueCollector()
            rules = {} if raw is None else {"alignment": raw}
            _check_alignment(lines, rules, stats, collector)
            self.assertEqual(collector.result(), [])
            self.assertFalse(stats.applicable)
            self.assertEqual(stats.checked, 0)


class SingleCharacterFontTests(unittest.TestCase):
    def test_single_character_wrong_size_is_flagged(self):
        line = _pdf_body_line(
            "A sample sentence surrounds the lone letter marker X inside body text.",
            spans=[
                {
                    "text": "A sample sentence surrounds the lone letter marker ",
                    "bbox": [72.0, 120.0, 400.0, 134.0],
                    "size": 12.0,
                    "font": "TimesNewRomanPSMT",
                },
                {
                    "text": "X",
                    "bbox": [400.0, 120.0, 408.0, 134.0],
                    "size": 18.0,
                    "font": "TimesNewRomanPSMT",
                },
                {
                    "text": " inside body text.",
                    "bbox": [408.0, 120.0, 520.0, 134.0],
                    "size": 12.0,
                    "font": "TimesNewRomanPSMT",
                },
            ],
        )
        line["text"] = "A sample sentence surrounds the lone letter marker X inside body text."
        stats = CategoryStats()
        collector = IssueCollector()
        _check_fonts(
            [line],
            {"font": {"families": ["Times New Roman"], "body_size": 12.0, "sizes_points": [12.0]}},
            stats,
            collector,
        )
        self.assertIn("font_size", collector.items)
        excerpts = [loc.get("excerpt") for loc in collector.items["font_size"]["locations"]]
        self.assertIn("X", excerpts)
        self.assertGreaterEqual(stats.failed, 1)

    def test_single_character_wrong_family_is_flagged(self):
        line = _pdf_body_line(
            "Marker Z sits alone among compliant words on this measured line of prose.",
            spans=[
                {
                    "text": "Marker ",
                    "bbox": [72.0, 120.0, 120.0, 134.0],
                    "size": 12.0,
                    "font": "TimesNewRomanPSMT",
                },
                {
                    "text": "Z",
                    "bbox": [120.0, 120.0, 128.0, 134.0],
                    "size": 12.0,
                    "font": "ABCDEF+ArialMT",
                },
                {
                    "text": " sits alone among compliant words on this measured line of prose.",
                    "bbox": [128.0, 120.0, 520.0, 134.0],
                    "size": 12.0,
                    "font": "TimesNewRomanPSMT",
                },
            ],
        )
        line["text"] = "Marker Z sits alone among compliant words on this measured line of prose."
        stats = CategoryStats()
        collector = IssueCollector()
        _check_fonts(
            [line],
            {"font": {"families": ["Times New Roman"], "body_size": 12.0}},
            stats,
            collector,
        )
        self.assertIn("font_family", collector.items)
        excerpts = [loc.get("excerpt") for loc in collector.items["font_family"]["locations"]]
        self.assertIn("Z", excerpts)

    def test_single_character_correct_font_not_flagged(self):
        line = _pdf_body_line(
            "Compliant letter Q remains inside the required typeface and size.",
            spans=[
                {
                    "text": "Compliant letter ",
                    "bbox": [72.0, 120.0, 200.0, 134.0],
                    "size": 12.0,
                    "font": "TimesNewRomanPSMT",
                },
                {
                    "text": "Q",
                    "bbox": [200.0, 120.0, 208.0, 134.0],
                    "size": 12.0,
                    "font": "TimesNewRomanPSMT",
                },
                {
                    "text": " remains inside the required typeface and size.",
                    "bbox": [208.0, 120.0, 520.0, 134.0],
                    "size": 12.0,
                    "font": "TimesNewRomanPSMT",
                },
            ],
        )
        line["text"] = "Compliant letter Q remains inside the required typeface and size."
        stats = CategoryStats()
        collector = IssueCollector()
        _check_fonts(
            [line],
            {"font": {"families": ["Times New Roman"], "body_size": 12.0}},
            stats,
            collector,
        )
        self.assertNotIn("font_size", collector.items)
        self.assertNotIn("font_family", collector.items)


if __name__ == "__main__":
    unittest.main()

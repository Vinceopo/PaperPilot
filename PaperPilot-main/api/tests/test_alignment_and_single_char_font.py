"""General regressions for PDF alignment classification and single-character font checks.

Uses synthetic geometry — not the manuscripts that first exposed the defects.
"""

from __future__ import annotations

import unittest

from app.compliance import (
    CategoryStats,
    IssueCollector,
    _alignment_contiguous_highlight_units,
    _alignment_issue_anchor_and_location,
    _alignment_placement_segments,
    _alignment_split_on_objects,
    _block_first_line_indent_signal,
    _body_line_width_stats,
    _check_alignment,
    _check_fonts,
    _classify_block_alignment,
    _classify_paragraph_block_alignment,
    _line_looks_like_paragraph_end,
    _line_placement_signature,
    _paragraph_alignment_evidence_lines,
    _paragraph_line_alignment_geometry,
    _pdf_alignment,
    _placement_segment_break,
    _prose_paragraphs,
    _starts_paragraph,
)
from app.scoring import build_scoring_payload, validate_scoring


def _char_width(size: float) -> float:
    return max(4.0, 0.5 * float(size))


def _word_width(word: str, size: float) -> float:
    return max(_char_width(size), _char_width(size) * max(1, len(word)))


def _constant_gap_spans(
    text: str,
    *,
    x0: float,
    y0: float,
    size: float,
    font: str,
    gap: float,
) -> list[dict]:
    """Left-aligned style: constant inter-word gaps; line ends where words end."""
    spans: list[dict] = []
    x = float(x0)
    for word in text.split():
        width = _word_width(word, size)
        spans.append(
            {"text": word, "bbox": [x, y0, x + width, y0 + size + 2.0], "size": size, "font": font}
        )
        x += width + gap
    return spans


def _stretched_gap_spans(
    text: str,
    *,
    x0: float,
    x1: float,
    y0: float,
    size: float,
    font: str,
) -> list[dict]:
    """Justified style: words packed into [x0, x1] with uneven inter-word gaps."""
    words = text.split()
    if not words:
        return []
    widths = [_word_width(word, size) for word in words]
    free = max(0.0, float(x1) - float(x0) - sum(widths))
    n_gaps = max(0, len(words) - 1)
    if n_gaps == 0:
        return [
            {
                "text": words[0],
                "bbox": [x0, y0, x0 + widths[0], y0 + size + 2.0],
                "size": size,
                "font": font,
            }
        ]
    # Uneven weights so gap range exceeds a natural space width.
    weights = [1.0 + (index % 3) * 0.85 for index in range(n_gaps)]
    weight_sum = sum(weights)
    gaps = [free * weight / weight_sum for weight in weights]
    spans: list[dict] = []
    x = float(x0)
    for index, word in enumerate(words):
        width = widths[index]
        spans.append(
            {"text": word, "bbox": [x, y0, x + width, y0 + size + 2.0], "size": size, "font": font}
        )
        if index < n_gaps:
            x += width + gaps[index]
    return spans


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
    spacing: str | None = None,
    gap: float | None = None,
):
    """Build a synthetic body line.

    ``spacing``:
      - ``"left"``: constant word gaps; ``x1`` defaults to the natural ragged end
      - ``"justify"``: stretched gaps filling ``[x0, x1]`` (``x1`` required/defaulted to column)
      - ``None``: legacy single-span box (caller may pass ``spans``)
    """
    natural_gap = float(gap) if gap is not None else max(2.0, 0.25 * float(size))
    if spacing == "left" and spans is None:
        spans = _constant_gap_spans(
            text, x0=x0, y0=y0, size=size, font=font, gap=natural_gap
        )
        if spans and x1 is None:
            x1 = float(spans[-1]["bbox"][2])
    elif spacing == "justify" and spans is None:
        right = x1 if x1 is not None else float(column[1])
        spans = _stretched_gap_spans(
            text, x0=x0, x1=right, y0=y0, size=size, font=font
        )
        x1 = right
    right = x1 if x1 is not None else min(column[1] - 8.0, x0 + max(80.0, 6.2 * len(text)))
    bbox = [x0, y0, right, y0 + size + 2.0]
    if spans is None:
        spans = [{"text": text, "bbox": list(bbox), "size": size, "font": font}]
    elif spans and x1 is None:
        # Keep bbox right edge consistent with the last span when caller omitted x1.
        right = float(spans[-1]["bbox"][2])
        bbox = [x0, y0, right, y0 + size + 2.0]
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
                "Students examine how formatting rules affect manuscript quality over time and across cohorts.",
                line=0,
                para=0,
                x0=72.0,
                y0=120.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "They compare left edges and ragged right edges.",
                line=1,
                para=0,
                x0=72.0,
                y0=138.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Short measured end line.",
                line=2,
                para=0,
                x0=72.0,
                y0=156.0,
                column=column,
                spacing="left",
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
        locations = bad_collector.items["alignment"]["locations"]
        self.assertEqual(len(locations), 1)
        explanations = " ".join(loc.get("explanation") or "" for loc in locations)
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
                spacing="justify",
            ),
            _pdf_body_line(
                "The next full line also meets the right margin with the same flush edge.",
                line=1,
                para=0,
                x0=72.0,
                x1=539.5,
                y0=138.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Last line is short.",
                line=2,
                para=0,
                x0=72.0,
                y0=156.0,
                column=column,
                spacing="left",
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

    def test_justified_noisy_right_edge_not_classified_left(self):
        """PDF extraction jitter on the right edge must not flip justify → left."""
        column = (72.0, 540.0)
        # Interior lines only (caller already drops the short last line).
        lines = [
            _pdf_body_line(
                "Justified manuscripts stretch words so each full line meets the margin.",
                line=0,
                para=0,
                x0=72.0,
                x1=540.0,
                y0=120.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "The next full line also aims for the right edge with extraction noise.",
                line=1,
                para=0,
                x0=72.0,
                x1=525.0,
                y0=138.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "A third full line stays near the margin despite a few points of jitter.",
                line=2,
                para=0,
                x0=72.0,
                x1=533.0,
                y0=156.0,
                column=column,
                spacing="justify",
            ),
        ]
        self.assertEqual(_classify_block_alignment(lines), "justify")
        self.assertNotEqual(_classify_block_alignment(lines), "left")

        full_para = lines + [
            _pdf_body_line(
                "Short last line.",
                line=3,
                para=0,
                x0=72.0,
                y0=174.0,
                column=column,
                spacing="left",
            )
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(full_para, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_justified_with_first_line_indent_not_left_or_right(self):
        """Indented first line + short last must not yield a false left/right label."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Indented opening line of a justified body paragraph with real prose.",
                line=0,
                para=0,
                x0=96.0,
                x1=538.0,
                y0=120.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Second full justified line meeting the right margin approximately here.",
                line=1,
                para=0,
                x0=72.0,
                x1=535.0,
                y0=138.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Third justified full line also near the right edge with slight jitter.",
                line=2,
                para=0,
                x0=72.0,
                x1=528.0,
                y0=156.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Short end.",
                line=3,
                para=0,
                x0=72.0,
                y0=174.0,
                column=column,
                spacing="left",
            ),
        ]
        # Qualifying interior (indent + two body lines): must classify justify, not right/left.
        self.assertEqual(_classify_block_alignment(lines[:-1]), "justify")

        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_indent_plus_one_body_never_false_right(self):
        """Live FP: indent + one full line + short last looked 'right-aligned'."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "During the Planning Conception Initiation phase the projects objectives scope and deliverables.",
                line=0,
                x0=108.0,
                x1=540.0,
                y0=120.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Second full justified line meeting the right margin with stretched word gaps here.",
                line=1,
                x0=72.0,
                x1=540.0,
                y0=138.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line("Short end.", line=2, x0=72.0, y0=156.0, column=column, spacing="left"),
        ]
        actual = _classify_block_alignment(lines[:-1], floor_lines=lines)
        self.assertNotEqual(actual, "right")
        self.assertIn(actual, {"justify", None})

        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_indent_with_noisy_body_left_edges_still_justify(self):
        """Body left-edge PDF jitter must not block indent drop into a right FP."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Indented opening line of a justified body paragraph with real prose words here.",
                line=0,
                x0=108.0,
                x1=540.0,
                y0=120.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Second full justified line meeting the right margin approximately here now.",
                line=1,
                x0=72.0,
                x1=540.0,
                y0=138.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Third justified full line also near the right edge with slight jitter today.",
                line=2,
                x0=80.0,
                x1=539.0,
                y0=156.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Fourth justified full line stays on the measure for block evidence as well.",
                line=3,
                x0=72.0,
                x1=540.0,
                y0=174.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line("Short end.", line=4, x0=72.0, y0=192.0, column=column, spacing="left"),
        ]
        self.assertEqual(
            _classify_block_alignment(lines[:-1], floor_lines=lines),
            "justify",
        )
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)

    def test_indent_with_large_body_left_jitter_never_right(self):
        """Hardened FP: large body left jitter used to skip indent detection → false right."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Opening indented line with enough words to stay an alignment evidence line here.",
                line=0,
                x0=108.0,
                x1=540.0,
                y0=100.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Body line two flush left and stretched to the right margin of the column.",
                line=1,
                x0=72.0,
                x1=540.0,
                y0=118.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Body line three shifted a lot from extraction noise on the left edge only.",
                line=2,
                x0=95.0,
                x1=540.0,
                y0=136.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Body line four flush left meeting the right edge for justify evidence again.",
                line=3,
                x0=72.0,
                x1=539.0,
                y0=154.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line("Short end.", line=4, x0=72.0, y0=172.0, column=column, spacing="left"),
        ]
        actual = _classify_block_alignment(lines[:-1], floor_lines=lines)
        self.assertNotEqual(actual, "right")
        self.assertEqual(actual, "justify")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        explanations = " ".join(
            loc.get("explanation") or ""
            for issue in collector.result()
            for loc in issue.get("locations") or []
        )
        self.assertNotIn("right-aligned", explanations)
        self.assertEqual(stats.failed, 0)

    def test_indent_with_near_opener_body_jitter_never_right(self):
        """Residual FP: body left near the indent x0 used to skip indent → false right."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Opening indented line with enough words to stay an alignment evidence line here.",
                line=0,
                x0=108.0,
                x1=540.0,
                y0=100.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Body line two flush left and stretched to the right margin of the column.",
                line=1,
                x0=72.0,
                x1=540.0,
                y0=118.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Body line three shifted near the opener from extraction noise on the left.",
                line=2,
                x0=105.0,
                x1=540.0,
                y0=136.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line("Short end.", line=3, x0=72.0, y0=154.0, column=column, spacing="left"),
        ]
        self.assertTrue(_block_first_line_indent_signal(lines[:-1]))
        actual = _classify_block_alignment(lines[:-1], floor_lines=lines)
        self.assertNotEqual(actual, "right")
        self.assertEqual(actual, "justify")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        explanations = " ".join(
            loc.get("explanation") or ""
            for issue in collector.result()
            for loc in issue.get("locations") or []
        )
        self.assertNotIn("right-aligned", explanations)
        self.assertEqual(stats.failed, 0)

    def test_left_with_first_line_indent_never_right(self):
        """Acceptance: LEFT + first-line indent must stay LEFT, never RIGHT."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Opening indented left paragraph with enough words for evidence on this first line.",
                line=0,
                x0=108.0,
                x1=480.0,
                y0=100.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Body continuation flush left with a ragged right edge for left alignment evidence.",
                line=1,
                x0=72.0,
                x1=450.0,
                y0=118.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Another body line also flush left ending unevenly for left geometry here.",
                line=2,
                x0=72.0,
                x1=500.0,
                y0=136.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line("Short end.", line=3, x0=72.0, y0=154.0, column=column, spacing="left"),
        ]
        self.assertTrue(_block_first_line_indent_signal(lines[:-1]))
        self.assertEqual(_classify_block_alignment(lines[:-1], floor_lines=lines), "left")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "left"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)
        self.assertGreaterEqual(stats.checked, 1)

    def test_six_line_indented_left_analyzes_every_line(self):
        """Every line is measured; collective evidence keeps indented LEFT as LEFT."""
        column = (72.0, 540.0)
        y0 = 100.0
        lines = [
            _pdf_body_line(
                "Indented opener with enough words for first-line geometry evidence on this row.",
                line=0,
                x0=108.0,
                x1=500.0,
                y0=y0,
                column=column,
                spacing="left",
            )
        ]
        y0 += 16.0
        for index in range(1, 5):
            lines.append(
                _pdf_body_line(
                    f"Body line {index} stays flush left with a ragged right edge for left alignment.",
                    line=index,
                    x0=72.0,
                    x1=460.0 + index * 8.0,
                    y0=y0,
                    column=column,
                    spacing="left",
                )
            )
            y0 += 16.0
        lines.append(
            _pdf_body_line("Short end.", line=5, x0=72.0, y0=y0, column=column, spacing="left")
        )
        evidence = _paragraph_alignment_evidence_lines(lines)
        self.assertEqual(len(evidence), 6)
        geom = _paragraph_line_alignment_geometry(evidence, floor_lines=lines)
        self.assertEqual(len(geom), 6)
        self.assertTrue(geom[0]["is_first"])
        self.assertTrue(geom[-1]["is_final"])
        self.assertEqual(_classify_paragraph_block_alignment(lines), "left")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "left"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)
        self.assertGreaterEqual(stats.checked, 1)

    def test_alignment_issue_not_traced_to_indented_opener_alone(self):
        """Genuine mismatch must highlight the paragraph body, not only the indent opener."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Opening indented left paragraph with enough words for evidence on this first line.",
                line=0,
                x0=108.0,
                x1=480.0,
                y0=100.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Body continuation flush left with a ragged right edge for left alignment evidence.",
                line=1,
                x0=72.0,
                x1=450.0,
                y0=118.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Another body line also flush left ending unevenly for left geometry here.",
                line=2,
                x0=72.0,
                x1=500.0,
                y0=136.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line("Short end.", line=3, x0=72.0, y0=154.0, column=column, spacing="left"),
        ]
        anchor, location = _alignment_issue_anchor_and_location(lines, lines[:-1])
        self.assertIsNotNone(anchor)
        self.assertIsNotNone(location)
        self.assertNotEqual(int(anchor.get("line_index") or 0), 0)
        self.assertGreaterEqual(float(location["bbox"][3]), float(lines[-1]["bbox"][3]) - 0.1)
        self.assertLessEqual(float(location["bbox"][1]), float(lines[0]["bbox"][1]) + 0.1)

        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertIn("alignment", collector.items)
        loc = collector.items["alignment"]["locations"][0]
        self.assertIn("paragraph appears", (loc.get("explanation") or "").lower())
        self.assertNotIn("this line appears", (loc.get("explanation") or "").lower())
        self.assertNotEqual(int(loc.get("line") or 1), 1)
        self.assertTrue(loc.get("paragraph_id"))

    def test_highlight_excludes_figure_and_splits_paragraphs(self):
        """Body above/below a picture must be separate issues; bbox never covers the image."""
        column = (72.0, 540.0)
        above = [
            _pdf_body_line(
                "Upper body paragraph line one with enough words for left alignment evidence here.",
                line=0,
                para=0,
                x0=72.0,
                y0=100.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Upper body paragraph line two also ragged on the right edge for left geometry.",
                line=1,
                para=0,
                x0=72.0,
                y0=118.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Upper body paragraph line three finishes this block before the figure below.",
                line=2,
                para=0,
                x0=72.0,
                y0=136.0,
                column=column,
                spacing="left",
            ),
        ]
        figure = {
            "text": "",
            "role": "figure",
            "source": "figure",
            "page_index": 0,
            "line_index": 3,
            "paragraph_index": None,
            "bbox": [120.0, 170.0, 480.0, 320.0],
            "page_width": 612.0,
            "page_height": 792.0,
            "column": column,
            "spans": [],
            "formatting": {},
            "dominant_size": None,
            "has_drawing": True,
        }
        below = [
            _pdf_body_line(
                "Lower body paragraph line one with enough words for left alignment evidence here.",
                line=4,
                para=1,
                x0=72.0,
                y0=340.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Lower body paragraph line two also ragged on the right for left geometry evidence.",
                line=5,
                para=1,
                x0=72.0,
                y0=358.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Lower body paragraph line three ends this second block under the picture.",
                line=6,
                para=1,
                x0=72.0,
                y0=376.0,
                column=column,
                spacing="left",
            ),
        ]
        # Simulate a bad merge: text rows on both sides of the figure in one list.
        merged = above + [figure] + below
        chunks = _alignment_split_on_objects(merged, units=merged)
        self.assertEqual(len(chunks), 2)

        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(merged, {"alignment": "justify"}, stats, collector)
        self.assertIn("alignment", collector.items)
        locations = collector.items["alignment"]["locations"]
        self.assertEqual(len(locations), 2)
        ids = {loc.get("paragraph_id") for loc in locations}
        self.assertEqual(len(ids), 2)
        for loc in locations:
            box = loc.get("bbox") or []
            self.assertEqual(len(box), 4)
            # Highlight must not swallow the figure band (y 170..320).
            self.assertFalse(float(box[1]) < 170.0 and float(box[3]) > 320.0)
            self.assertNotEqual(loc.get("element"), "figure")

        # Direct anchor helper also drops the figure from the union bbox.
        _, location = _alignment_issue_anchor_and_location(merged, above + below)
        self.assertIsNotNone(location)
        box = location["bbox"]
        self.assertFalse(float(box[1]) < 170.0 and float(box[3]) > 320.0)

    def test_two_paragraphs_emit_two_distinct_alignment_locations(self):
        """Two noncompliant paragraphs → two locations with distinct paragraph_id values."""
        column = (72.0, 540.0)
        para_a = [
            _pdf_body_line(
                "First left paragraph opener with enough words for alignment evidence on this page.",
                line=0,
                para=0,
                x0=72.0,
                y0=100.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "First left paragraph continuation stays flush left with a ragged right edge.",
                line=1,
                para=0,
                x0=72.0,
                y0=118.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "First left paragraph third line also ends unevenly for left geometry here.",
                line=2,
                para=0,
                x0=72.0,
                y0=136.0,
                column=column,
                spacing="left",
            ),
        ]
        para_b = [
            _pdf_body_line(
                "Second left paragraph opener with enough words for a separate alignment decision.",
                line=3,
                para=1,
                x0=72.0,
                y0=180.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Second left paragraph continuation also flush left ending unevenly on purpose.",
                line=4,
                para=1,
                x0=72.0,
                y0=198.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Second left paragraph third line keeps this block independent from the first.",
                line=5,
                para=1,
                x0=72.0,
                y0=216.0,
                column=column,
                spacing="left",
            ),
        ]
        units = para_a + para_b
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(units, {"alignment": "justify"}, stats, collector)
        locations = collector.items["alignment"]["locations"]
        self.assertEqual(len(locations), 2)
        self.assertEqual(len({loc.get("paragraph_id") for loc in locations}), 2)
        # Each highlight stays on its own vertical band.
        tops = sorted(float(loc["bbox"][1]) for loc in locations)
        bottoms = sorted(float(loc["bbox"][3]) for loc in locations)
        self.assertLess(bottoms[0], tops[1])

    def test_true_right_with_uneven_lefts_still_right(self):
        """Genuine right-align with ragged lefts must not be vetoed as first-line indent."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Right aligned opener with enough words for geometry evidence here now.",
                line=0,
                x0=220.0,
                x1=540.0,
                y0=100.0,
                column=column,
            ),
            _pdf_body_line(
                "Right aligned continuation meets the column right edge as well.",
                line=1,
                x0=180.0,
                x1=540.0,
                y0=118.0,
                column=column,
            ),
            _pdf_body_line(
                "Right aligned third line also flush on the column right edge.",
                line=2,
                x0=200.0,
                x1=540.0,
                y0=136.0,
                column=column,
            ),
        ]
        self.assertFalse(_block_first_line_indent_signal(lines))
        self.assertEqual(_classify_block_alignment(lines), "right")

    def test_indent_never_right_when_column_estimate_is_wide(self):
        """Ink-relative indent must veto right even if column left is too far left."""
        # Fake column starts at 40 so body at x0=72 looks "inset" by column-gap math.
        column = (40.0, 540.0)
        lines = [
            _pdf_body_line(
                "Opening indented manuscript line with enough words for alignment evidence.",
                line=0,
                x0=108.0,
                x1=540.0,
                y0=100.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Body continuation flush on the true text edge and stretched to the right.",
                line=1,
                x0=72.0,
                x1=540.0,
                y0=118.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Another body line on the same left edge meeting the right margin here.",
                line=2,
                x0=72.0,
                x1=539.0,
                y0=136.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line("Short end.", line=3, x0=72.0, y0=154.0, column=column, spacing="left"),
        ]
        actual = _classify_block_alignment(lines[:-1], floor_lines=lines)
        self.assertNotEqual(actual, "right")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        explanations = " ".join(
            loc.get("explanation") or ""
            for issue in collector.result()
            for loc in issue.get("locations") or []
        )
        self.assertNotIn("right-aligned", explanations)
        self.assertEqual(stats.failed, 0)

    def test_two_line_left_classifies_and_mismatches_justify_rule(self):
        """Two-line geometry classifies when evidence is clear; no silent skip."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Only two visual lines still share a clear left edge with ragged rights.",
                line=0,
                para=0,
                x0=72.0,
                y0=120.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Short end.",
                line=1,
                para=0,
                x0=72.0,
                y0=138.0,
                column=column,
                spacing="left",
            ),
        ]
        self.assertEqual(_classify_block_alignment(lines), "left")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(stats.checked, 1)
        self.assertEqual(stats.failed, 1)
        self.assertEqual(len(collector.items["alignment"]["locations"]), 1)

    def test_right_keeps_final_line_in_majority(self):
        """RIGHT includes the final line — a short final must still meet the right edge."""
        column = (72.0, 540.0)
        flush = [
            _pdf_body_line(
                "Right aligned opener with enough words for geometry evidence here now.",
                line=0,
                x0=220.0,
                x1=540.0,
                y0=100.0,
                column=column,
            ),
            _pdf_body_line(
                "Right aligned continuation meets the column right edge as well.",
                line=1,
                x0=180.0,
                x1=540.0,
                y0=118.0,
                column=column,
            ),
            _pdf_body_line(
                "End.",
                line=2,
                x0=480.0,
                x1=540.0,
                y0=136.0,
                column=column,
            ),
        ]
        self.assertEqual(_classify_block_alignment(flush), "right")

        ragged_final = [
            flush[0],
            flush[1],
            _pdf_body_line(
                "End.",
                line=2,
                x0=400.0,
                x1=460.0,
                y0=136.0,
                column=column,
            ),
        ]
        self.assertNotEqual(_classify_block_alignment(ragged_final), "right")

    def test_right_and_center_blocks_still_classify(self):
        column = (72.0, 540.0)
        packer = RightCenterSyntheticGeometryTests
        right_lines = [
            packer._pack_right(
                "Right aligned body line one with enough words for evidence here.",
                column=column,
                y0=120.0,
                line=0,
            ),
            packer._pack_right(
                "Right short.",
                column=column,
                y0=138.0,
                line=1,
            ),
            packer._pack_right(
                "Right aligned body line three also flush on the column right edge.",
                column=column,
                y0=156.0,
                line=2,
            ),
        ]
        self.assertEqual(_classify_block_alignment(right_lines), "right")

        center_lines = [
            packer._pack_center(
                "Centered title-like body line with symmetric gaps around ink.",
                column=column,
                y0=120.0,
                line=0,
            ),
            packer._pack_center(
                "Centered short.",
                column=column,
                y0=138.0,
                line=1,
            ),
            packer._pack_center(
                "Third centered measured line still inset from both column edges.",
                column=column,
                y0=156.0,
                line=2,
            ),
        ]
        self.assertEqual(_classify_block_alignment(center_lines), "center")

    def test_table_cells_excluded_from_alignment_check(self):
        column = (72.0, 540.0)
        cells = [
            _pdf_body_line(
                "Table cell line alpha with enough words to look like body prose.",
                line=0,
                para=0,
                x0=72.0,
                x1=200.0,
                y0=120.0,
                column=column,
            ),
            _pdf_body_line(
                "Table cell line beta continues under alpha inside the same grid.",
                line=1,
                para=0,
                x0=72.0,
                x1=210.0,
                y0=138.0,
                column=column,
            ),
        ]
        for unit in cells:
            unit["table_row"] = True
            unit["source"] = "table"
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(cells, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.checked, 0)

    def test_two_line_ambiguous_geometry_stays_undetermined(self):
        """Conflicting two-line edges → UNCERTAIN, never a false violation."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "First line starts inset and ends early without a shared edge cluster.",
                line=0,
                para=0,
                x0=120.0,
                x1=400.0,
                y0=120.0,
                column=column,
            ),
            _pdf_body_line(
                "Second line uses a different left and right entirely.",
                line=1,
                para=0,
                x0=200.0,
                x1=520.0,
                y0=138.0,
                column=column,
            ),
        ]
        self.assertIsNone(_classify_block_alignment(lines))
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)
        self.assertEqual(stats.checked, 0)
        self.assertGreaterEqual(getattr(stats, "undetermined", 0), 1)

    def test_label_block_excluded_from_alignment_evidence(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line("Name: Example Person Name Here", line=0, x0=72.0, x1=320.0, y0=120.0, column=column),
            _pdf_body_line("Address: Example street city region", line=1, x0=72.0, x1=340.0, y0=138.0, column=column),
            _pdf_body_line("Contact: 0000-000-0000", line=2, x0=72.0, x1=280.0, y0=156.0, column=column),
            _pdf_body_line("Email: person.example@email.test", line=3, x0=72.0, x1=330.0, y0=174.0, column=column),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.checked, 0)

    def test_left_ragged_body_classified_left(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Students examine how formatting rules affect manuscript quality over time and across cohorts.",
                line=0,
                x0=72.0,
                y0=120.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "They compare left edges and ragged right edges.",
                line=1,
                x0=72.0,
                y0=138.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "A measured sentence stays shorter on purpose.",
                line=2,
                x0=72.0,
                y0=156.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Short end.",
                line=3,
                x0=72.0,
                y0=174.0,
                column=column,
                spacing="left",
            ),
        ]
        self.assertEqual(_classify_block_alignment(lines[:-1]), "left")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "left"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertGreaterEqual(stats.checked, 1)
        self.assertEqual(stats.failed, 0)


class LeftVsJustifySyntheticGeometryTests(unittest.TestCase):
    """Varied synthetic geometries only — no manuscript-tuned thresholds."""

    def _left_para(self, column, size, *, near_margin=False, hyphenate=False, page_width=612.0):
        # Longer lines naturally end nearer the margin under constant word gaps.
        if near_margin:
            texts = [
                "Alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi.",
                "Rho sigma tau upsilon phi chi psi omega alpha beta gamma delta epsilon.",
                "A shorter measured line ends earlier so the right edge remains ragged.",
                "Short end.",
            ]
        else:
            texts = [
                "Students examine how formatting rules affect manuscript quality over time and across cohorts.",
                "They compare left edges and ragged right edges.",
                "A measured sentence ends earlier on purpose.",
                "Short end.",
            ]
        if hyphenate:
            texts[1] = texts[1].rstrip(".") + "-"
        lines = []
        for index, text in enumerate(texts):
            lines.append(
                _pdf_body_line(
                    text,
                    line=index,
                    para=0,
                    x0=column[0],
                    y0=120.0 + 18.0 * index,
                    column=column,
                    page_width=page_width,
                    size=size,
                    spacing="left",
                )
            )
        return lines

    def _just_para(self, column, size, *, hyphenate=False, jitter=0.0, page_width=612.0):
        texts = [
            "Justified manuscripts stretch the final word of each full printed line out now.",
            "The next full line also meets the right margin with the same flush edge value.",
            "A third justified full line remains near the right margin for block evidence.",
            "Short end.",
        ]
        if hyphenate:
            texts[1] = "The next full line also meets the right margin with the same flush ed-"
        lines = []
        for index, text in enumerate(texts):
            if index == 3:
                lines.append(
                    _pdf_body_line(
                        text,
                        line=index,
                        para=0,
                        x0=column[0],
                        y0=120.0 + 18.0 * index,
                        column=column,
                        page_width=page_width,
                        size=size,
                        spacing="left",
                    )
                )
                continue
            x1 = column[1] - (jitter if index == 1 else (jitter * 0.4 if index == 2 else 0.0))
            lines.append(
                _pdf_body_line(
                    text,
                    line=index,
                    para=0,
                    x0=column[0],
                    x1=x1,
                    y0=120.0 + 18.0 * index,
                    column=column,
                    page_width=page_width,
                    size=size,
                    spacing="justify",
                )
            )
        return lines

    def test_ragged_right_near_margin_never_justified(self):
        geometries = [
            {"col": (72.0, 540.0), "size": 12.0, "page_w": 612.0},
            {"col": (48.0, 420.0), "size": 10.0, "page_w": 595.0},
            {"col": (90.0, 500.0), "size": 11.0, "page_w": 612.0},
        ]
        for geo in geometries:
            for near_margin, hyphenate in ((False, False), (True, False), (True, True)):
                lines = self._left_para(
                    geo["col"],
                    geo["size"],
                    near_margin=near_margin,
                    hyphenate=hyphenate,
                    page_width=geo["page_w"],
                )
                actual = _classify_block_alignment(lines[:-1])
                self.assertIn(
                    actual,
                    {"left", None},
                    msg=f"geo={geo} near={near_margin} hyph={hyphenate} got {actual}",
                )
                stats = CategoryStats()
                collector = IssueCollector()
                _check_alignment(lines, {"alignment": "left"}, stats, collector)
                self.assertEqual(collector.result(), [], msg=geo)
                if actual == "left":
                    self.assertEqual(stats.failed, 0)
                    self.assertGreaterEqual(stats.checked, 1)
                else:
                    self.assertEqual(stats.checked, 0)
                    self.assertGreaterEqual(stats.undetermined, 1)

    def test_true_justified_including_hyphen_and_short_last(self):
        geometries = [
            {"col": (72.0, 540.0), "size": 12.0, "page_w": 612.0, "jitter": 0.0},
            {"col": (48.0, 420.0), "size": 10.0, "page_w": 595.0, "jitter": 8.0},
        ]
        for geo in geometries:
            for hyphenate in (False, True):
                lines = self._just_para(
                    geo["col"],
                    geo["size"],
                    hyphenate=hyphenate,
                    jitter=geo["jitter"],
                    page_width=geo["page_w"],
                )
                self.assertEqual(
                    _classify_block_alignment(lines[:-1]),
                    "justify",
                    msg=f"geo={geo} hyph={hyphenate}",
                )
                stats = CategoryStats()
                collector = IssueCollector()
                _check_alignment(lines, {"alignment": "justify"}, stats, collector)
                self.assertEqual(collector.result(), [])
                self.assertEqual(stats.failed, 0)
                self.assertGreaterEqual(stats.checked, 1)

    def test_same_logic_two_very_different_geometries(self):
        left_a = self._left_para((72.0, 540.0), 12.0, near_margin=True, page_width=612.0)
        left_b = self._left_para((36.0, 360.0), 9.0, near_margin=True, page_width=420.0)
        for lines in (left_a, left_b):
            actual = _classify_block_alignment(lines[:-1])
            self.assertIn(actual, {"left", None})
            self.assertNotEqual(actual, "justify")

        just_a = self._just_para((72.0, 540.0), 12.0, jitter=12.0, page_width=612.0)
        just_b = self._just_para((40.0, 380.0), 10.0, jitter=6.0, page_width=450.0)
        for lines in (just_a, just_b):
            self.assertEqual(_classify_block_alignment(lines[:-1]), "justify")

    def test_one_issue_per_paragraph_and_unit_invariants(self):
        column = (72.0, 540.0)
        lines = self._left_para(column, 12.0)
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertIn("alignment", collector.items)
        self.assertEqual(len(collector.items["alignment"]["locations"]), 1)
        self.assertEqual(stats.checked, stats.failed + (stats.checked - stats.failed))
        self.assertEqual(stats.checked, 1)
        self.assertEqual(stats.failed, 1)

        # Undetermined stays outside checked/pass/fail (ambiguous geometry only).
        ambiguous = [
            _pdf_body_line(
                "First line starts inset and ends early without a shared edge cluster.",
                line=0,
                x0=120.0,
                x1=400.0,
                y0=120.0,
                column=column,
            ),
            _pdf_body_line(
                "Second line uses a different left and right entirely.",
                line=1,
                x0=200.0,
                x1=520.0,
                y0=138.0,
                column=column,
            ),
        ]
        thin_stats = CategoryStats()
        _check_alignment(ambiguous, {"alignment": "left"}, thin_stats, IssueCollector())
        self.assertEqual(thin_stats.checked, 0)
        self.assertGreaterEqual(thin_stats.undetermined, 1)

        payload_stats = {
            name: CategoryStats()
            for name in (
                "Fonts",
                "Margins",
                "Indentation",
                "Spacing",
                "Alignment",
                "Pagination",
                "Captions",
                "Citations",
            )
        }
        payload_stats["Alignment"] = stats
        payload_stats["Alignment"].observe_undetermined(thin_stats.undetermined)
        payload = build_scoring_payload(
            payload_stats,
            [
                {
                    "issue_type": "alignment",
                    "severity": "moderate",
                    "category": "Alignment",
                    "count": 1,
                    "locations": [{"section": "Alignment"}],
                }
            ],
        )
        consistency = validate_scoring(payload["scoring"])
        self.assertTrue(consistency["ok"], consistency["errors"])
        units = payload["scoring"]["units"]
        self.assertEqual(units["checked"], units["passed"] + units["failed"])
        self.assertGreaterEqual(units["undetermined"], 1)


class RightCenterSyntheticGeometryTests(unittest.TestCase):
    """Right/center block classification from varied synthetic geometries only."""

    @staticmethod
    def _pack_right(text: str, *, column, y0, line, size=12.0, page_width=612.0):
        unit = _pdf_body_line(
            text,
            line=line,
            x0=column[0],
            y0=y0,
            column=column,
            page_width=page_width,
            size=size,
            spacing="left",
        )
        shift = column[1] - float(unit["bbox"][2])
        unit["bbox"][0] += shift
        unit["bbox"][2] = column[1]
        for span in unit["spans"]:
            span["bbox"][0] += shift
            span["bbox"][2] += shift
        unit["alignment"] = _pdf_alignment(unit["bbox"], column, font_size=size)
        return unit

    @staticmethod
    def _pack_center(text: str, *, column, y0, line, size=12.0, page_width=612.0):
        unit = _pdf_body_line(
            text,
            line=line,
            x0=column[0],
            y0=y0,
            column=column,
            page_width=page_width,
            size=size,
            spacing="left",
        )
        width = float(unit["bbox"][2]) - float(unit["bbox"][0])
        col_mid = 0.5 * (column[0] + column[1])
        new_x0 = col_mid - width / 2.0
        shift = new_x0 - float(unit["bbox"][0])
        unit["bbox"][0] = new_x0
        unit["bbox"][2] = new_x0 + width
        for span in unit["spans"]:
            span["bbox"][0] += shift
            span["bbox"][2] += shift
        unit["alignment"] = _pdf_alignment(unit["bbox"], column, font_size=size)
        return unit

    def test_right_and_center_varied_geometries(self):
        geometries = [
            {"col": (72.0, 540.0), "size": 12.0, "page_w": 612.0},
            {"col": (48.0, 420.0), "size": 10.0, "page_w": 595.0},
            {"col": (90.0, 500.0), "size": 11.0, "page_w": 612.0},
        ]
        for geo in geometries:
            col = geo["col"]
            size = geo["size"]
            # Multi-line right with a short middle line.
            right_lines = [
                self._pack_right(
                    "Right aligned body line one with enough words for evidence here.",
                    column=col,
                    y0=120.0,
                    line=0,
                    size=size,
                    page_width=geo["page_w"],
                ),
                self._pack_right(
                    "Right short line.",
                    column=col,
                    y0=138.0,
                    line=1,
                    size=size,
                    page_width=geo["page_w"],
                ),
                self._pack_right(
                    "Right aligned body line three also flush on the column right edge.",
                    column=col,
                    y0=156.0,
                    line=2,
                    size=size,
                    page_width=geo["page_w"],
                ),
                self._pack_right(
                    "End.",
                    column=col,
                    y0=174.0,
                    line=3,
                    size=size,
                    page_width=geo["page_w"],
                ),
            ]
            self.assertEqual(
                _classify_block_alignment(right_lines[:-1]),
                "right",
                msg=geo,
            )
            stats = CategoryStats()
            collector = IssueCollector()
            _check_alignment(right_lines, {"alignment": "right"}, stats, collector)
            self.assertEqual(collector.result(), [], msg=geo)
            self.assertEqual(stats.failed, 0, msg=geo)
            self.assertGreaterEqual(stats.checked, 1, msg=geo)

            # Multi-line center with a short middle line.
            center_lines = [
                self._pack_center(
                    "Centered body line one with enough words for evidence on this page.",
                    column=col,
                    y0=120.0,
                    line=0,
                    size=size,
                    page_width=geo["page_w"],
                ),
                self._pack_center(
                    "Centered short.",
                    column=col,
                    y0=138.0,
                    line=1,
                    size=size,
                    page_width=geo["page_w"],
                ),
                self._pack_center(
                    "Centered body line three still balanced inside the column edges.",
                    column=col,
                    y0=156.0,
                    line=2,
                    size=size,
                    page_width=geo["page_w"],
                ),
                self._pack_center(
                    "End.",
                    column=col,
                    y0=174.0,
                    line=3,
                    size=size,
                    page_width=geo["page_w"],
                ),
            ]
            self.assertEqual(
                _classify_block_alignment(center_lines[:-1]),
                "center",
                msg=geo,
            )
            stats_c = CategoryStats()
            collector_c = IssueCollector()
            _check_alignment(center_lines, {"alignment": "center"}, stats_c, collector_c)
            self.assertEqual(collector_c.result(), [], msg=geo)
            self.assertEqual(stats_c.failed, 0, msg=geo)

    def test_left_and_justify_never_read_as_right_or_center(self):
        helper = LeftVsJustifySyntheticGeometryTests()
        for col, size in (((72.0, 540.0), 12.0), ((40.0, 380.0), 10.0)):
            left = helper._left_para(col, size, near_margin=True)
            actual_left = _classify_block_alignment(left[:-1])
            self.assertIn(actual_left, {"left", None})
            self.assertNotIn(actual_left, {"right", "center", "justify"})

            just = helper._just_para(col, size, jitter=8.0)
            self.assertEqual(_classify_block_alignment(just[:-1]), "justify")
            self.assertNotEqual(_classify_block_alignment(just[:-1]), "right")
            self.assertNotEqual(_classify_block_alignment(just[:-1]), "center")

    def test_right_and_center_never_read_as_left_or_justify(self):
        col = (72.0, 540.0)
        right = [
            self._pack_right("Right line alpha with enough words for block evidence.", column=col, y0=120, line=0),
            self._pack_right("Right line beta shorter.", column=col, y0=138, line=1),
            self._pack_right("Right line gamma also flush against the column right.", column=col, y0=156, line=2),
        ]
        self.assertEqual(_classify_block_alignment(right), "right")
        self.assertNotIn(_classify_block_alignment(right), {"left", "justify", "center"})

        center = [
            self._pack_center("Center line alpha with enough words for block evidence.", column=col, y0=120, line=0),
            self._pack_center("Center line beta short.", column=col, y0=138, line=1),
            self._pack_center("Center line gamma stays balanced in the column.", column=col, y0=156, line=2),
        ]
        self.assertEqual(_classify_block_alignment(center), "center")
        self.assertNotIn(_classify_block_alignment(center), {"left", "justify", "right"})

    def test_two_line_right_and_center_classify_when_geometry_clear(self):
        col = (72.0, 540.0)
        thin_right = [
            self._pack_right(
                "Two right-aligned lines still share the column right edge clearly.",
                column=col,
                y0=120,
                line=0,
            ),
            self._pack_right("Short end.", column=col, y0=138, line=1),
        ]
        self.assertEqual(_classify_block_alignment(thin_right), "right")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(thin_right, {"alignment": "right"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)
        self.assertGreaterEqual(stats.checked, 1)

        thin_center = [
            self._pack_center(
                "Two centered lines still keep symmetric gaps around their ink.",
                column=col,
                y0=120,
                line=0,
            ),
            self._pack_center("Short end.", column=col, y0=138, line=1),
        ]
        self.assertEqual(_classify_block_alignment(thin_center), "center")
        stats_c = CategoryStats()
        _check_alignment(thin_center, {"alignment": "center"}, stats_c, IssueCollector())
        self.assertEqual(stats_c.failed, 0)
        self.assertGreaterEqual(stats_c.checked, 1)

    def test_unset_ignore_alignment_silent_for_right_center_blocks(self):
        col = (72.0, 540.0)
        lines = [
            self._pack_right("Right line one with enough words for a silent ignore check.", column=col, y0=120, line=0),
            self._pack_right("Right line two continues flush on the column right edge.", column=col, y0=138, line=1),
            self._pack_right("End.", column=col, y0=156, line=2),
        ]
        for raw in (None, "", "IGNORE", "ignore"):
            stats = CategoryStats()
            collector = IssueCollector()
            rules = {} if raw is None else {"alignment": raw}
            _check_alignment(lines, rules, stats, collector)
            self.assertEqual(collector.result(), [])
            self.assertFalse(stats.applicable)
            self.assertEqual(stats.checked, 0)

    def test_unit_invariants_with_right_mismatch(self):
        col = (72.0, 540.0)
        lines = [
            self._pack_right("Right line one with enough words for a mismatch invariant.", column=col, y0=120, line=0),
            self._pack_right("Right line two shorter.", column=col, y0=138, line=1),
            self._pack_right("Right line three flush on the column right edge here.", column=col, y0=156, line=2),
            self._pack_right("End.", column=col, y0=174, line=3),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "left"}, stats, collector)
        self.assertIn("alignment", collector.items)
        self.assertEqual(len(collector.items["alignment"]["locations"]), 1)
        self.assertEqual(stats.checked, 1)
        self.assertEqual(stats.failed, 1)
        self.assertEqual(stats.checked, stats.failed + (stats.checked - stats.failed))


class AlignmentScopeExclusionTests(unittest.TestCase):
    """References / hanging bibliography must not be scored as body alignment."""

    def test_reference_section_entries_not_flagged_for_body_alignment(self):
        """Live FP: References entries were labeled left vs justified body rule."""
        column = (72.0, 540.0)
        header = _pdf_body_line(
            "References",
            line=0,
            x0=72.0,
            x1=160.0,
            y0=72.0,
            column=column,
            size=14.0,
        )
        header["role"] = "heading1"
        # Flush-left citation lines that would classify as left under a justify rule
        # if the References section were scored as body.
        entry = [
            _pdf_body_line(
                "Zhang, Z., & Hyland, K. (2022). Academic writing and digital support systems in higher education research.",
                line=1,
                x0=72.0,
                y0=120.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Smith, A. (2021). Another reference entry that continues the bibliography block on this page.",
                line=2,
                x0=72.0,
                y0=138.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Lee, B. (2020). Third citation line stays flush left with a ragged right edge here.",
                line=3,
                x0=72.0,
                y0=156.0,
                column=column,
                spacing="left",
            ),
        ]
        units = [header, *entry]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(units, {"alignment": "justify"}, stats, collector)
        explanations = " ".join(
            loc.get("explanation") or ""
            for issue in collector.result()
            for loc in issue.get("locations") or []
        )
        self.assertNotIn("left-aligned", explanations)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.failed, 0)
        self.assertEqual(stats.checked, 0)

    def test_hanging_indent_paragraph_excluded_even_outside_named_section(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Author, A. (2020). Title of the work that wraps under a hanging indent style.",
                line=0,
                x0=72.0,
                x1=540.0,
                y0=120.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Continuation line stays inset under the hanging indent for this entry.",
                line=1,
                x0=108.0,
                x1=480.0,
                y0=138.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Second wrap line also inset from the body left edge of the entry.",
                line=2,
                x0=108.0,
                x1=450.0,
                y0=156.0,
                column=column,
                spacing="left",
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.checked, 0)

    def test_docx_hanging_formatting_excluded(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Doe, J. (2019). Explicit hanging indent formatting on a bibliography style entry.",
                line=0,
                x0=72.0,
                x1=500.0,
                y0=120.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Wrapped continuation under the hanging indent remains on the next visual line.",
                line=1,
                x0=108.0,
                x1=460.0,
                y0=138.0,
                column=column,
                spacing="left",
            ),
        ]
        for unit in lines:
            unit["formatting"] = {"alignment": "left", "first_line_indent_inches": -0.5}
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.checked, 0)

    def test_normal_body_paragraph_still_checked_after_exclusions(self):
        """Reverse: ordinary left body under a justify rule still raises one issue."""
        helper = LeftVsJustifySyntheticGeometryTests()
        lines = helper._left_para((72.0, 540.0), 12.0)
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertIn("alignment", collector.items)
        self.assertEqual(stats.failed, 1)
        self.assertGreaterEqual(stats.checked, 1)


class JustifyParagraphSplitRegressionTests(unittest.TestCase):
    """Live FP: justified+indent opening after a short last line was merged → left."""

    def test_short_mla_indented_left_paragraphs_are_evaluated(self):
        """2–3 line MLA left paras with first-line indent must not all stay undetermined."""
        column = (72.0, 540.0)
        units: list[dict] = []
        y0 = 72.0
        for para in range(8):
            units.append(
                _pdf_body_line(
                    f"Paragraph {para} opens with a normal MLA first-line indent on this line of text.",
                    line=0,
                    para=para,
                    x0=108.0,
                    x1=500.0,
                    y0=y0,
                    column=column,
                    spacing="left",
                )
            )
            y0 += 16.0
            units.append(
                _pdf_body_line(
                    f"Continuation line stays flush left with a ragged right edge for left alignment {para}.",
                    line=1,
                    para=para,
                    x0=72.0,
                    x1=470.0 if para % 2 == 0 else 510.0,
                    y0=y0,
                    column=column,
                    spacing="left",
                )
            )
            y0 += 16.0
            if para % 2 == 0:
                units.append(
                    _pdf_body_line(
                        f"Short last line {para}.",
                        line=2,
                        para=para,
                        x0=72.0,
                        x1=260.0,
                        y0=y0,
                        column=column,
                        spacing="left",
                    )
                )
                y0 += 16.0
            y0 += 10.0
        # One intentional right-aligned block under a left rule.
        units.extend(
            [
                _pdf_body_line(
                    "Right aligned mismatch opener with enough words for geometry evidence.",
                    line=0,
                    para=99,
                    x0=220.0,
                    x1=540.0,
                    y0=y0,
                    column=column,
                ),
                _pdf_body_line(
                    "Right aligned mismatch continuation meets the column right edge.",
                    line=1,
                    para=99,
                    x0=240.0,
                    x1=540.0,
                    y0=y0 + 16.0,
                    column=column,
                ),
                _pdf_body_line(
                    "Right short.",
                    line=2,
                    para=99,
                    x0=460.0,
                    x1=540.0,
                    y0=y0 + 32.0,
                    column=column,
                ),
            ]
        )
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(units, {"alignment": "left"}, stats, collector)
        self.assertGreaterEqual(stats.checked, 6, "short MLA left paras must be scored")
        self.assertEqual(stats.failed, 1)
        self.assertIn("alignment", collector.items)
        # Thin undetermined share: most indented left paras should resolve.
        denom = stats.checked + int(getattr(stats, "undetermined", 0) or 0)
        self.assertGreater(denom, 0)
        self.assertLessEqual(
            (getattr(stats, "undetermined", 0) or 0) / denom,
            0.35,
            "too many short MLA paras left undetermined",
        )

    def test_modest_indent_after_short_last_line_starts_new_paragraph(self):
        column = (72.0, 540.0)
        prev = _pdf_body_line(
            "and improve the quality of their academic documents.",
            line=4,
            x0=72.0,
            x1=320.0,
            y0=120.0,
            column=column,
            spacing="left",
        )
        nxt = _pdf_body_line(
            "This study is significant because it offers a practical solution for writers.",
            line=5,
            x0=108.0,
            x1=540.0,
            y0=138.0,
            column=column,
            spacing="justify",
        )
        # Geometry path only — synthetic paragraph_index would short-circuit.
        prev.pop("paragraph_index", None)
        nxt.pop("paragraph_index", None)
        self.assertTrue(_starts_paragraph(nxt, prev, {0: 18.0}))

    def test_adjacent_justified_indented_paras_not_flagged_left(self):
        """Two justified paras sharing a page must not merge into a left false positive."""
        column = (151.0, 543.0)
        lines = [
            _pdf_body_line(
                "The development of PaperPilot is driven by the need for a dedicated system that",
                line=0,
                para=0,
                x0=187.0,
                x1=543.0,
                y0=100.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "assists students in evaluating the compliance of their academic documents before",
                line=1,
                para=0,
                x0=151.0,
                x1=543.0,
                y0=118.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "submission. The system automatically analyzes formatting requirements carefully.",
                line=2,
                para=0,
                x0=151.0,
                x1=543.0,
                y0=136.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "and improve the quality of their academic documents.",
                line=3,
                para=0,
                x0=151.0,
                x1=391.0,
                y0=154.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "This study is significant because it offers a practical solution for improving",
                line=4,
                para=1,
                x0=187.0,
                x1=543.0,
                y0=178.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "academic document preparation and compliance verification through automation.",
                line=5,
                para=1,
                x0=151.0,
                x1=543.0,
                y0=196.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "checking and guided assessment aims to reduce common student document errors.",
                line=6,
                para=1,
                x0=151.0,
                x1=543.0,
                y0=214.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "and submission-ready academic documents.",
                line=7,
                para=1,
                x0=151.0,
                x1=347.0,
                y0=232.0,
                column=column,
                spacing="left",
            ),
        ]
        # Geometry-only split (ignore synthetic para indexes): clear for this regression.
        for unit in lines:
            unit.pop("paragraph_index", None)
            unit["role"] = "body"
            unit["source"] = "body"
        paras = _prose_paragraphs(lines)
        self.assertGreaterEqual(len(paras), 2, msg="indent after short last must split")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        explanations = " ".join(
            loc.get("explanation") or ""
            for issue in collector.result()
            for loc in issue.get("locations") or []
        )
        self.assertNotIn("left-aligned", explanations)
        self.assertEqual(stats.failed, 0)

    def test_stretch_with_short_mid_line_never_labels_left(self):
        """Even a wrongly merged short peer must not turn stretched gaps into left."""
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Justified body line one stretches words so the ink meets the right margin.",
                line=0,
                x0=72.0,
                x1=540.0,
                y0=120.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Justified body line two also stretches gaps across the full measure width.",
                line=1,
                x0=72.0,
                x1=540.0,
                y0=138.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Short peer.",
                line=2,
                x0=72.0,
                x1=160.0,
                y0=156.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Justified body line four restores the flush right edge with stretched gaps.",
                line=3,
                x0=72.0,
                x1=540.0,
                y0=174.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Justified body line five keeps meeting the column right with word stretch.",
                line=4,
                x0=72.0,
                x1=540.0,
                y0=192.0,
                column=column,
                spacing="justify",
            ),
        ]
        actual = _classify_block_alignment(lines)
        self.assertNotEqual(actual, "left")
        self.assertEqual(actual, "justify")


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


class JustifyVsLeftWithoutSpanGapsTests(unittest.TestCase):
    """Justified PDF lines without measurable word-gap spans must not become 'left'."""

    def test_near_flush_right_without_gap_spans_not_left(self):
        column = (72.0, 540.0)
        # Full-measure lines with no per-word span boxes (gap_stretch → None).
        lines = [
            _pdf_body_line(
                "The study brings multiple benefits to various stakeholders involved in research work.",
                line=0,
                para=0,
                x0=72.0,
                x1=528.0,
                y0=120.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "These groups include students preparing manuscripts and advisers reviewing drafts carefully.",
                line=1,
                para=0,
                x0=72.0,
                x1=535.0,
                y0=138.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Institutions also gain clearer compliance feedback before final academic submission occurs.",
                line=2,
                para=0,
                x0=72.0,
                x1=530.0,
                y0=156.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Short end.",
                line=3,
                para=0,
                x0=72.0,
                x1=160.0,
                y0=174.0,
                column=column,
                spacing="left",
            ),
        ]
        for unit in lines:
            unit["spans"] = [{"text": unit["text"], "size": 12.0, "bbox": list(unit["bbox"])}]
            unit["role"] = "body"
        actual = _classify_block_alignment(lines[:-1], floor_lines=lines)
        self.assertNotEqual(actual, "left")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        explanations = " ".join(
            loc.get("explanation") or ""
            for issue in collector.result()
            for loc in issue.get("locations") or []
        )
        self.assertNotIn("left-aligned", explanations)

    def test_true_left_with_constant_gaps_still_left(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Left aligned body line one keeps natural word spacing and a ragged right edge.",
                line=0,
                para=0,
                x0=72.0,
                x1=480.0,
                y0=120.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Left aligned body line two also ends well before the column right margin here.",
                line=1,
                para=0,
                x0=72.0,
                x1=460.0,
                y0=138.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Left aligned body line three stays ragged on the right with constant gaps.",
                line=2,
                para=0,
                x0=72.0,
                x1=450.0,
                y0=156.0,
                column=column,
                spacing="left",
            ),
        ]
        self.assertEqual(_classify_block_alignment(lines), "left")

    def test_equal_space_dual_edge_not_left(self):
        """Flush-both lines with constant inter-word gaps must not become 'left'."""
        column = (72.0, 540.0)
        texts = [
            "Equal space justification stretches every gap the same amount to meet both margins.",
            "A second full line also meets the right edge with the same constant gap pattern here.",
            "Third full line stays dual-edge flush even though word gaps look left-aligned.",
        ]
        lines = []
        for index, text in enumerate(texts):
            unit = _pdf_body_line(
                text,
                line=index,
                para=0,
                x0=72.0,
                x1=540.0,
                y0=120.0 + index * 18.0,
                column=column,
                spacing="left",
            )
            # Rebuild as equal-space fill to the right margin (constant gaps, dual-edge).
            words = text.split()
            natural = 3.0
            widths = [_word_width(word, 12.0) for word in words]
            free = max(0.0, 540.0 - 72.0 - sum(widths))
            n_gaps = max(1, len(words) - 1)
            gap = free / n_gaps
            spans = []
            x = 72.0
            for word_index, word in enumerate(words):
                width = widths[word_index]
                spans.append(
                    {
                        "text": word,
                        "bbox": [x, unit["bbox"][1], x + width, unit["bbox"][3]],
                        "size": 12.0,
                        "font": "TimesNewRomanPSMT",
                    }
                )
                x += width + (gap if word_index < n_gaps else 0.0)
            unit["spans"] = spans
            unit["bbox"][2] = 540.0
            unit["role"] = "body"
            lines.append(unit)
        lines.append(
            _pdf_body_line(
                "Short end.",
                line=3,
                para=0,
                x0=72.0,
                x1=160.0,
                y0=174.0,
                column=column,
                spacing="left",
            )
        )
        actual = _classify_block_alignment(lines[:-1], floor_lines=lines)
        self.assertEqual(actual, "justify")
        self.assertNotEqual(actual, "left")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(stats.failed, 0)
        explanations = " ".join(
            loc.get("explanation") or ""
            for issue in collector.result()
            for loc in issue.get("locations") or []
        )
        self.assertNotIn("left-aligned", explanations)


class SoftCenterNotRightTests(unittest.TestCase):
    """Soft symmetric insets near the column must not lock as right-aligned."""

    def test_soft_symmetric_insets_not_right(self):
        column = (72.0, 540.0)
        # Small equal insets: rights sit inside edge_tol (soft "flush") while
        # midpoints stay centered — classic right/center ruler lookalike.
        lines = []
        for index, text in enumerate(
            (
                "Soft centered line one with balanced insets inside the measure.",
                "Soft centered line two also balanced with matching side gaps.",
                "Soft centered line three keeps both edges slightly inset.",
            )
        ):
            unit = _pdf_body_line(
                text,
                line=index,
                para=0,
                x0=72.0,
                y0=120.0 + index * 18.0,
                column=column,
                spacing="left",
            )
            width = float(unit["bbox"][2]) - float(unit["bbox"][0])
            # Force a near-full centered box with ~3pt equal insets.
            inset = 3.0
            new_x0 = column[0] + inset
            new_x1 = column[1] - inset
            # Keep natural width if shorter; otherwise pin to near-full center band.
            if width < (new_x1 - new_x0):
                mid = 0.5 * (column[0] + column[1])
                new_x0 = mid - width / 2.0
                new_x1 = mid + width / 2.0
            shift = new_x0 - float(unit["bbox"][0])
            unit["bbox"][0] = new_x0
            unit["bbox"][2] = new_x1
            for span in unit["spans"]:
                span["bbox"][0] += shift
                span["bbox"][2] += shift
            unit["role"] = "body"
            lines.append(unit)
        actual = _classify_block_alignment(lines)
        self.assertNotEqual(actual, "right")
        self.assertIn(actual, {"center", None})


class RoleBasedAlignmentEligibilityTests(unittest.TestCase):
    """Body prose that mentions Table/Figure must still be alignment-evaluated."""

    def test_body_paragraph_starting_with_table_shows_is_evaluated(self):
        column = (72.0, 540.0)
        lines = [
            _pdf_body_line(
                "Table 3 shows the measured values collected during the validation period for this study.",
                line=0,
                para=0,
                x0=108.0,
                x1=540.0,
                y0=120.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "The same paragraph continues with justified gaps that meet the column right edge.",
                line=1,
                para=0,
                x0=72.0,
                x1=540.0,
                y0=138.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "A third justified line keeps both edges flush with stretched inter-word spaces.",
                line=2,
                para=0,
                x0=72.0,
                x1=540.0,
                y0=156.0,
                column=column,
                spacing="justify",
            ),
            _pdf_body_line(
                "Short end.",
                line=3,
                para=0,
                x0=72.0,
                x1=180.0,
                y0=174.0,
                column=column,
                spacing="left",
            ),
        ]
        for unit in lines:
            unit["role"] = "body"
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertGreaterEqual(stats.checked, 1)
        self.assertEqual(stats.failed, 0)
        self.assertNotIn("alignment", collector.items)

    def test_mid_paragraph_left_jitter_does_not_start_paragraph(self):
        """Deep left alone mid-sentence must not shred a body paragraph."""
        column = (72.0, 540.0)
        prev = _pdf_body_line(
            "research coordinators. Although existing writing applications can assist with",
            line=0,
            x0=72.0,
            x1=520.0,
            y0=120.0,
            column=column,
            spacing="left",
        )
        nxt = _pdf_body_line(
            "correction, they provide limited support for verifying compliance with rules.",
            line=1,
            x0=97.5,
            x1=500.0,
            y0=139.0,
            column=column,
            spacing="left",
        )
        prev.pop("paragraph_index", None)
        nxt.pop("paragraph_index", None)
        self.assertFalse(_starts_paragraph(nxt, prev, {0: 19.0}))

    def test_looser_leading_near_median_is_not_paragraph_break(self):
        """~1.3× page median pitch is still body leading, not a blank-line break."""
        column = (72.0, 540.0)
        prev = _pdf_body_line(
            "Maintaining proper document structure, formatting consistency, and clear writing is",
            line=0,
            x0=108.0,
            x1=540.0,
            y0=120.0,
            column=column,
            spacing="justify",
        )
        nxt = _pdf_body_line(
            "essential because these elements contribute to the quality of scholarly work.",
            line=1,
            x0=72.0,
            x1=540.0,
            y0=145.3,
            column=column,
            spacing="justify",
        )
        prev.pop("paragraph_index", None)
        nxt.pop("paragraph_index", None)
        self.assertFalse(_starts_paragraph(nxt, prev, {0: 19.0}))

    def test_short_sentence_end_then_flush_starts_paragraph(self):
        """Short previous sentence can open the next paragraph even without indent."""
        column = (72.0, 540.0)
        prev = _pdf_body_line(
            "approach to ensuring compliance before submission (Rezeki, 2018).",
            line=0,
            x0=72.0,
            x1=380.0,
            y0=120.0,
            column=column,
            spacing="left",
        )
        nxt = _pdf_body_line(
            "In response to these challenges, there is a growing need for an intelligent system.",
            line=1,
            x0=72.0,
            x1=540.0,
            y0=139.0,
            column=column,
            spacing="justify",
        )
        prev.pop("paragraph_index", None)
        nxt.pop("paragraph_index", None)
        self.assertTrue(_starts_paragraph(nxt, prev, {0: 19.0}))

    def test_sentence_end_full_line_then_indent_starts_paragraph(self):
        """Full-width sentence/citation end + first-line indent starts a new paragraph."""
        column = (72.0, 540.0)
        prev = _pdf_body_line(
            "the workload of both students and evaluators while prolonging the review process (Bulqiyah et al., 2021).",
            line=0,
            x0=72.0,
            x1=540.0,
            y0=120.0,
            column=column,
            spacing="justify",
        )
        nxt = _pdf_body_line(
            "Maintaining proper document structure, formatting consistency, and clear writing is",
            line=1,
            x0=108.0,
            x1=540.0,
            y0=139.0,
            column=column,
            spacing="justify",
        )
        prev.pop("paragraph_index", None)
        nxt.pop("paragraph_index", None)
        self.assertTrue(_starts_paragraph(nxt, prev, {0: 19.0}))

    def test_definite_placement_change_starts_paragraph_for_any_pair(self):
        """Confirmed placement change (finished previous line) starts a paragraph."""
        column = (72.0, 540.0)
        left = _pdf_body_line(
            "Flush left body line with a ragged right edge for placement evidence.",
            line=0,
            x0=72.0,
            y0=120.0,
            column=column,
            spacing="left",
        )
        center = _pdf_body_line(
            "Centered body line with symmetric insets inside the text column.",
            line=1,
            x0=186.0,
            x1=426.0,
            y0=138.0,
            column=column,
        )
        right = _pdf_body_line(
            "Right packed body line flush to the column right edge here.",
            line=2,
            x0=220.0,
            x1=540.0,
            y0=156.0,
            column=column,
        )
        for unit in (left, center, right):
            unit.pop("paragraph_index", None)
        self.assertEqual(_line_placement_signature(left), "left")
        self.assertEqual(_line_placement_signature(center), "center")
        self.assertEqual(_line_placement_signature(right), "right")
        # Finished previous line confirms each definite pair change.
        self.assertTrue(_starts_paragraph(center, left, {0: 18.0}))
        self.assertTrue(_starts_paragraph(left, center, {0: 18.0}))
        self.assertTrue(_starts_paragraph(right, left, {0: 18.0}))
        self.assertTrue(_starts_paragraph(center, right, {0: 18.0}))
        # Same placement + normal leading must not invent a break.
        # Keep previous mid-wrap (no sentence end) so only placement is tested.
        left_mid = _pdf_body_line(
            "Flush left body line continuing without a terminal sentence mark yet",
            line=0,
            x0=72.0,
            y0=120.0,
            column=column,
            spacing="left",
        )
        left2 = _pdf_body_line(
            "and another flush left continuation with a ragged right edge as well",
            line=3,
            x0=72.0,
            y0=138.0,
            column=column,
            spacing="left",
        )
        left_mid.pop("paragraph_index", None)
        left2.pop("paragraph_index", None)
        self.assertFalse(_starts_paragraph(left2, left_mid, {0: 18.0}))

    def test_adjacent_distinct_placements_keep_separate_issues_and_bboxes(self):
        """Tight-gap left then centered blocks stay separate; highlights must not overlap.

        Uses synthetic geometry only (no manuscript literals). Expected mechanics rule
        is an arbitrary fixture so both blocks fail — not a product assumption.
        """
        column = (72.0, 540.0)
        # Mid-wrap wording inside each block so sentence-end splits are not the signal.
        left_block = [
            _pdf_body_line(
                "Left block opener with enough words for left placement evidence on",
                line=0,
                x0=72.0,
                y0=100.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "this page while the continuation stays flush left ending unevenly and",
                line=1,
                x0=72.0,
                y0=118.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "the third line also stays ragged on the right for left geometry here",
                line=2,
                x0=72.0,
                y0=136.0,
                column=column,
                spacing="left",
            ),
        ]
        center_block = [
            _pdf_body_line(
                "Center block opener keeps symmetric insets inside the measure while",
                line=3,
                x0=186.0,
                x1=426.0,
                y0=154.0,
                column=column,
            ),
            _pdf_body_line(
                "the continuation also stays balanced from both column edges and then",
                line=4,
                x0=190.0,
                x1=422.0,
                y0=172.0,
                column=column,
            ),
            _pdf_body_line(
                "the third line remains inset left and right alike across the band",
                line=5,
                x0=188.0,
                x1=424.0,
                y0=190.0,
                column=column,
            ),
        ]
        units = left_block + center_block
        for unit in units:
            unit.pop("paragraph_index", None)

        paragraphs = _prose_paragraphs(units)
        self.assertEqual(len(paragraphs), 2)

        # Fixture rule only — any expected value both blocks miss works.
        for expected in ("justify", "right"):
            stats = CategoryStats()
            collector = IssueCollector()
            _check_alignment(units, {"alignment": expected}, stats, collector)
            self.assertIn("alignment", collector.items)
            locations = collector.items["alignment"]["locations"]
            self.assertEqual(len(locations), 2, expected)
            self.assertEqual(len({loc.get("paragraph_id") for loc in locations}), 2, expected)
            tops = sorted(float(loc["bbox"][1]) for loc in locations)
            bottoms = sorted(float(loc["bbox"][3]) for loc in locations)
            self.assertLess(bottoms[0], tops[1], expected)
            measured = {loc.get("measured_value") for loc in locations}
            self.assertEqual(measured, {"left", "center"}, expected)

    def test_near_full_right_then_near_full_center_still_split(self):
        """Near-full right/center lines often look 'left' per line — still split blocks.

        Real PDFs pack most right-aligned rows almost to the left edge and keep
        centered rows only slightly inset. Weak per-line signatures must not fuse
        those finished blocks into one undetermined/centered unit.
        """
        column = (72.0, 540.0)
        units = [
            _pdf_body_line(
                "Despite manuals being available authors still struggle with institutional",
                line=0,
                x0=79.0,
                x1=539.5,
                y0=100.0,
                column=column,
            ),
            _pdf_body_line(
                "formatting rules citation accuracy and repeated revision cycles before",
                line=1,
                x0=75.0,
                x1=539.7,
                y0=118.0,
                column=column,
            ),
            _pdf_body_line(
                "manually reviewing documents before submission ieee Smith et al. [1]",
                line=2,
                x0=204.0,
                x1=539.9,
                y0=136.0,
                column=column,
            ),
            _pdf_body_line(
                "The compliance checking process is largely performed manually by advisors",
                line=3,
                x0=88.0,
                x1=524.0,
                y0=154.0,
                column=column,
            ),
            _pdf_body_line(
                "and coordinators although writing tools help with grammar they still miss",
                line=4,
                x0=79.0,
                x1=533.0,
                y0=172.0,
                column=column,
            ),
            _pdf_body_line(
                "structure and academic writing standards for formal evaluation windows",
                line=5,
                x0=90.0,
                x1=522.0,
                y0=190.0,
                column=column,
            ),
            _pdf_body_line(
                "students and evaluators while prolonging the review process overall",
                line=6,
                x0=120.0,
                x1=492.0,
                y0=208.0,
                column=column,
            ),
        ]
        for unit in units:
            unit.pop("paragraph_index", None)
        paragraphs = _prose_paragraphs(units)
        self.assertGreaterEqual(len(paragraphs), 2)
        preds = [_classify_paragraph_block_alignment(block) for block in paragraphs]
        self.assertIn("right", preds)
        self.assertIn("center", preds)

        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(units, {"alignment": "justify"}, stats, collector)
        locations = collector.items["alignment"]["locations"]
        measured = {loc.get("measured_value") for loc in locations}
        self.assertEqual(measured, {"right", "center"})
        self.assertEqual(stats.failed, 2)

    def test_adjacent_right_and_center_keep_separate_issues_and_whys(self):
        """Right then center blocks must not fuse into one centered finding."""
        column = (72.0, 540.0)
        right_block = [
            _pdf_body_line(
                "Right packed opener flush to the column right edge for this block.",
                line=0,
                x0=220.0,
                x1=540.0,
                y0=100.0,
                column=column,
            ),
            _pdf_body_line(
                "Right packed closer also flush to the column right edge as well.",
                line=1,
                x0=230.0,
                x1=540.0,
                y0=118.0,
                column=column,
            ),
        ]
        center_block = [
            _pdf_body_line(
                "Center block opener keeps symmetric insets inside the measure while",
                line=2,
                x0=186.0,
                x1=426.0,
                y0=136.0,
                column=column,
            ),
            _pdf_body_line(
                "the continuation also stays balanced from both column edges here",
                line=3,
                x0=190.0,
                x1=422.0,
                y0=154.0,
                column=column,
            ),
        ]
        units = right_block + center_block
        for unit in units:
            unit.pop("paragraph_index", None)

        segments = _alignment_placement_segments(units)
        self.assertEqual(len(segments), 2)
        self.assertEqual(_classify_paragraph_block_alignment(segments[0]), "right")
        self.assertEqual(_classify_paragraph_block_alignment(segments[1]), "center")

        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(units, {"alignment": "justify"}, stats, collector)
        locations = collector.items["alignment"]["locations"]
        self.assertEqual(len(locations), 2)
        measured = {loc.get("measured_value") for loc in locations}
        self.assertEqual(measured, {"right", "center"})
        whys = {loc.get("explanation") or "" for loc in locations}
        self.assertTrue(any("right-aligned" in why for why in whys))
        self.assertTrue(any("centered" in why for why in whys))
        tops = sorted(float(loc["bbox"][1]) for loc in locations)
        bottoms = sorted(float(loc["bbox"][3]) for loc in locations)
        self.assertLess(bottoms[0], tops[1])

    def test_terminal_right_then_center_line_still_segments(self):
        """A final center line after an established right placement must segment."""
        column = (72.0, 540.0)
        units = [
            _pdf_body_line(
                "Right packed opener flush to the column right edge for this block",
                line=0,
                x0=220.0,
                x1=540.0,
                y0=100.0,
                column=column,
            ),
            _pdf_body_line(
                "Right packed mid line also flush to the column right edge here",
                line=1,
                x0=230.0,
                x1=540.0,
                y0=118.0,
                column=column,
            ),
            _pdf_body_line(
                "Centered closer with symmetric insets inside the measure band",
                line=2,
                x0=186.0,
                x1=426.0,
                y0=136.0,
                column=column,
            ),
        ]
        for unit in units:
            unit.pop("paragraph_index", None)
        self.assertTrue(
            _placement_segment_break(
                units[1],
                units[2],
                None,
                width_stats=_body_line_width_stats(units),
                prior=units[0],
            )
        )
        self.assertEqual(len(_alignment_placement_segments(units)), 2)

    def test_highlight_cluster_does_not_bridge_placement_change(self):
        """Even a wrongly merged line list must not union left+center into one bbox."""
        column = (72.0, 540.0)
        left_lines = [
            _pdf_body_line(
                "Upper left line one with enough words for left placement evidence.",
                line=0,
                x0=72.0,
                y0=100.0,
                column=column,
                spacing="left",
            ),
            _pdf_body_line(
                "Upper left line two also flush left with a ragged right edge.",
                line=1,
                x0=72.0,
                y0=118.0,
                column=column,
                spacing="left",
            ),
        ]
        center_lines = [
            _pdf_body_line(
                "Lower center line one with symmetric insets inside the column.",
                line=2,
                x0=186.0,
                x1=426.0,
                y0=136.0,
                column=column,
            ),
            _pdf_body_line(
                "Lower center line two also balanced from both column edges.",
                line=3,
                x0=190.0,
                x1=422.0,
                y0=154.0,
                column=column,
            ),
        ]
        merged = left_lines + center_lines
        for unit in merged:
            unit.pop("paragraph_index", None)
        # Contiguous clustering is the safety net when reconstruction still merges.
        center_cluster = _alignment_contiguous_highlight_units(merged, center_lines[0])
        left_ids = {id(row) for row in left_lines}
        center_ids = {id(row) for row in center_lines}
        self.assertTrue(all(id(unit) in center_ids for unit in center_cluster))
        self.assertFalse(any(id(unit) in left_ids for unit in center_cluster))
        left_cluster = _alignment_contiguous_highlight_units(merged, left_lines[0])
        self.assertTrue(all(id(unit) in left_ids for unit in left_cluster))
        self.assertFalse(any(id(unit) in center_ids for unit in left_cluster))


class PlacementPersistenceSegmentationTests(unittest.TestCase):
    """Rule-agnostic regressions for confirmed placement breaks (Step 1)."""

    def _strip_para(self, units: list[dict]) -> list[dict]:
        for unit in units:
            unit.pop("paragraph_index", None)
        return units

    def test_noisy_mid_wrap_placement_flips_stay_one_block(self):
        """One-line left/right flips mid-wrap must not shred a visual paragraph."""
        column = (72.0, 540.0)
        lines = self._strip_para(
            [
                _pdf_body_line(
                    "Opening left body line with enough words for flush left evidence and",
                    line=0,
                    x0=72.0,
                    y0=100.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "a noisy right packed mid wrap that should not open a new unit alone",
                    line=1,
                    x0=220.0,
                    x1=540.0,
                    y0=118.0,
                    column=column,
                ),
                _pdf_body_line(
                    "then back to flush left continuation with a ragged right edge again",
                    line=2,
                    x0=72.0,
                    y0=136.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "and another left continuation keeping the same visual paragraph open",
                    line=3,
                    x0=72.0,
                    y0=154.0,
                    column=column,
                    spacing="left",
                ),
            ]
        )
        self.assertEqual(_line_placement_signature(lines[0]), "left")
        self.assertEqual(_line_placement_signature(lines[1]), "right")
        self.assertEqual(_line_placement_signature(lines[2]), "left")
        # One-line flip: previous unfinished, next placement differs from the flip.
        self.assertFalse(
            _placement_segment_break(lines[0], lines[1], lines[2], width_stats=_body_line_width_stats(lines))
        )
        self.assertFalse(_starts_paragraph(lines[1], lines[0], {0: 18.0}, nxt=lines[2]))
        paragraphs = _prose_paragraphs(lines)
        self.assertEqual(len(paragraphs), 1)
        measured = _classify_paragraph_block_alignment(paragraphs[0])
        self.assertEqual(measured, "left")

    def test_finished_block_then_different_placement_still_splits(self):
        column = (72.0, 540.0)
        left = self._strip_para(
            [
                _pdf_body_line(
                    "Finished left block opener with enough words for placement evidence and",
                    line=0,
                    x0=72.0,
                    y0=100.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "Finished left block closer that ends the sentence cleanly here.",
                    line=1,
                    x0=72.0,
                    y0=118.0,
                    column=column,
                    spacing="left",
                ),
            ]
        )
        right = self._strip_para(
            [
                _pdf_body_line(
                    "Right packed opener flush to the column right edge for this block.",
                    line=2,
                    x0=220.0,
                    x1=540.0,
                    y0=136.0,
                    column=column,
                ),
                _pdf_body_line(
                    "Right packed closer also flush to the column right edge as well.",
                    line=3,
                    x0=230.0,
                    x1=540.0,
                    y0=154.0,
                    column=column,
                ),
            ]
        )
        units = left + right
        paragraphs = _prose_paragraphs(units)
        self.assertEqual(len(paragraphs), 2)
        self.assertEqual(_classify_paragraph_block_alignment(paragraphs[0]), "left")
        self.assertEqual(_classify_paragraph_block_alignment(paragraphs[1]), "right")

    def test_short_unpunctuated_last_line_then_new_placement_splits(self):
        """Visibly short previous line (no punctuation) still confirms a placement break."""
        column = (72.0, 540.0)
        units = self._strip_para(
            [
                _pdf_body_line(
                    "Full width left body line filling most of the column measure with words here",
                    line=0,
                    x0=72.0,
                    x1=520.0,
                    y0=100.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "Short tail",
                    line=1,
                    x0=72.0,
                    x1=150.0,
                    y0=118.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "Centered opener keeps symmetric insets inside the measure while wrapping",
                    line=2,
                    x0=186.0,
                    x1=426.0,
                    y0=136.0,
                    column=column,
                ),
                _pdf_body_line(
                    "Centered closer also balanced from both column edges across the band",
                    line=3,
                    x0=190.0,
                    x1=422.0,
                    y0=154.0,
                    column=column,
                ),
            ]
        )
        width_stats = _body_line_width_stats(units)
        self.assertTrue(
            _placement_segment_break(units[1], units[2], units[3], width_stats=width_stats)
        )
        paragraphs = _prose_paragraphs(units)
        self.assertEqual(len(paragraphs), 2)

    def test_full_width_last_line_then_persistent_new_placement_splits(self):
        """Full-width unfinished previous line still splits when the new placement persists."""
        column = (72.0, 540.0)
        units = self._strip_para(
            [
                _pdf_body_line(
                    "Full width left body line filling the column without a terminal mark yet",
                    line=0,
                    x0=72.0,
                    x1=540.0,
                    y0=100.0,
                    column=column,
                    spacing="justify",
                ),
                _pdf_body_line(
                    "Centered opener keeps symmetric insets inside the measure while wrapping",
                    line=1,
                    x0=186.0,
                    x1=426.0,
                    y0=118.0,
                    column=column,
                ),
                _pdf_body_line(
                    "Centered closer also balanced from both column edges across the band",
                    line=2,
                    x0=190.0,
                    x1=422.0,
                    y0=136.0,
                    column=column,
                ),
            ]
        )
        self.assertFalse(_line_looks_like_paragraph_end(units[0]["text"]))
        self.assertTrue(
            _placement_segment_break(
                units[0], units[1], units[2], width_stats=_body_line_width_stats(units)
            )
        )
        paragraphs = _prose_paragraphs(units)
        self.assertEqual(len(paragraphs), 2)

    def test_abbreviation_decimal_et_al_do_not_cause_extra_shards(self):
        column = (72.0, 540.0)
        self.assertFalse(
            _line_looks_like_paragraph_end(
                "manual review before submission with coauthors Smith et al. continuing"
            )
        )
        # Trailing bibliographic markers end the clause even after ``et al.``.
        self.assertTrue(
            _line_looks_like_paragraph_end(
                "manual review before submission with coauthors Smith et al. [12]"
            )
        )
        self.assertTrue(
            _line_looks_like_paragraph_end(
                "review process continues for both audiences (Bulqiyah et al., 2021)"
            )
        )
        self.assertFalse(_line_looks_like_paragraph_end("measured value reached about 3."))
        self.assertTrue(
            _line_looks_like_paragraph_end(
                "This complete sentence ends with an ordinary closing word."
            )
        )
        units = self._strip_para(
            [
                _pdf_body_line(
                    "Left body opener continues across the measure with ordinary wording and",
                    line=0,
                    x0=72.0,
                    y0=100.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "mentions a short author form like Smith et al. before more left text",
                    line=1,
                    x0=72.0,
                    y0=118.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "then keeps the same left placement on the following wrapped body line",
                    line=2,
                    x0=72.0,
                    y0=136.0,
                    column=column,
                    spacing="left",
                ),
            ]
        )
        # Mid-line false end must not invent a placement break by itself.
        self.assertFalse(_starts_paragraph(units[2], units[1], {0: 18.0}, nxt=None))
        self.assertEqual(len(_prose_paragraphs(units)), 1)

    def test_several_failing_blocks_of_same_kind_are_all_reported(self):
        column = (72.0, 540.0)
        blocks = []
        y = 100.0
        for block_i in range(3):
            blocks.extend(
                self._strip_para(
                    [
                        _pdf_body_line(
                            f"Right packed block {block_i} opener flush to the column right edge.",
                            line=block_i * 2,
                            x0=220.0,
                            x1=540.0,
                            y0=y,
                            column=column,
                        ),
                        _pdf_body_line(
                            f"Right packed block {block_i} closer also flush to the right edge.",
                            line=block_i * 2 + 1,
                            x0=230.0,
                            x1=540.0,
                            y0=y + 18.0,
                            column=column,
                        ),
                    ]
                )
            )
            # Clear blank-line gap so same-placement blocks stay separate units.
            y += 70.0
        paragraphs = _prose_paragraphs(blocks)
        self.assertEqual(len(paragraphs), 3)
        for expected in ("left", "justify", "center"):
            stats = CategoryStats()
            collector = IssueCollector()
            _check_alignment(blocks, {"alignment": expected}, stats, collector)
            self.assertEqual(stats.failed, 3, expected)
            self.assertEqual(len(collector.items["alignment"]["locations"]), 3, expected)

    def test_different_expected_rules_score_correctly(self):
        column = (72.0, 540.0)
        right_block = self._strip_para(
            [
                _pdf_body_line(
                    "Right packed opener flush to the column right edge for scoring.",
                    line=0,
                    x0=220.0,
                    x1=540.0,
                    y0=100.0,
                    column=column,
                ),
                _pdf_body_line(
                    "Right packed closer also flush to the column right edge here.",
                    line=1,
                    x0=230.0,
                    x1=540.0,
                    y0=118.0,
                    column=column,
                ),
            ]
        )
        for expected, should_fail in (("left", True), ("right", False), ("justify", True)):
            stats = CategoryStats()
            collector = IssueCollector()
            _check_alignment(right_block, {"alignment": expected}, stats, collector)
            if should_fail:
                self.assertEqual(stats.failed, 1, expected)
                self.assertIn("alignment", collector.items)
            else:
                self.assertEqual(stats.failed, 0, expected)
                self.assertNotIn("alignment", collector.items)

    def test_unset_alignment_rule_stays_ignore(self):
        column = (72.0, 540.0)
        units = self._strip_para(
            [
                _pdf_body_line(
                    "Left body opener with enough words for flush left placement evidence.",
                    line=0,
                    x0=72.0,
                    y0=100.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "Left body closer also flush left with a ragged right edge here.",
                    line=1,
                    x0=72.0,
                    y0=118.0,
                    column=column,
                    spacing="left",
                ),
            ]
        )
        for raw in (None, "", "IGNORE", "ignore"):
            stats = CategoryStats()
            collector = IssueCollector()
            rules = {} if raw is None else {"alignment": raw}
            _check_alignment(units, rules, stats, collector)
            self.assertEqual(collector.result(), [])
            self.assertFalse(stats.applicable)
            self.assertEqual(stats.checked, 0)
            self.assertEqual(stats.failed, 0)

    def test_every_highlight_box_sits_inside_exactly_one_scored_unit(self):
        column = (72.0, 540.0)
        left = self._strip_para(
            [
                _pdf_body_line(
                    "Left block opener with enough words for left placement evidence on",
                    line=0,
                    x0=72.0,
                    y0=100.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "this page while the continuation stays flush left ending unevenly.",
                    line=1,
                    x0=72.0,
                    y0=118.0,
                    column=column,
                    spacing="left",
                ),
            ]
        )
        right = self._strip_para(
            [
                _pdf_body_line(
                    "Right packed opener flush to the column right edge for this block.",
                    line=2,
                    x0=220.0,
                    x1=540.0,
                    y0=136.0,
                    column=column,
                ),
                _pdf_body_line(
                    "Right packed closer also flush to the column right edge as well.",
                    line=3,
                    x0=230.0,
                    x1=540.0,
                    y0=154.0,
                    column=column,
                ),
            ]
        )
        units = left + right
        paragraphs = _prose_paragraphs(units)
        self.assertEqual(len(paragraphs), 2)
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(units, {"alignment": "justify"}, stats, collector)
        locations = collector.items["alignment"]["locations"]
        self.assertEqual(len(locations), 2)
        for loc in locations:
            bbox = loc["bbox"]
            owners = []
            for para_i, para in enumerate(paragraphs):
                ys = [float(u["bbox"][1]) for u in para] + [float(u["bbox"][3]) for u in para]
                xs = [float(u["bbox"][0]) for u in para] + [float(u["bbox"][2]) for u in para]
                if (
                    float(bbox[1]) >= min(ys) - 1.0
                    and float(bbox[3]) <= max(ys) + 1.0
                    and float(bbox[0]) >= min(xs) - 1.0
                    and float(bbox[2]) <= max(xs) + 1.0
                ):
                    owners.append(para_i)
            self.assertEqual(len(owners), 1, loc)

    def test_odd_layouts_produce_no_false_positives(self):
        """Indented quote / short poetry-like lines must not shred or false-flag left."""
        column = (72.0, 540.0)
        # Indented quote: shared left inset, near-full continuations (not a
        # short-then-indent paragraph boundary under the existing indent cues).
        quote = self._strip_para(
            [
                _pdf_body_line(
                    "Indented quotation line one stays inset from the body left edge here",
                    line=0,
                    x0=108.0,
                    x1=520.0,
                    y0=100.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "Indented quotation line two also stays inset from the body left edge",
                    line=1,
                    x0=108.0,
                    x1=500.0,
                    y0=118.0,
                    column=column,
                    spacing="left",
                ),
            ]
        )
        poetry = self._strip_para(
            [
                _pdf_body_line(
                    "Short poetic line one",
                    line=2,
                    x0=72.0,
                    x1=220.0,
                    y0=150.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "Short poetic line two",
                    line=3,
                    x0=72.0,
                    x1=210.0,
                    y0=168.0,
                    column=column,
                    spacing="left",
                ),
                _pdf_body_line(
                    "Short poetic line three",
                    line=4,
                    x0=72.0,
                    x1=230.0,
                    y0=186.0,
                    column=column,
                    spacing="left",
                ),
            ]
        )
        leftover = self._strip_para(
            [
                _pdf_body_line(
                    "Leftover narrow column line one stays flush in its own measure",
                    line=5,
                    x0=320.0,
                    x1=540.0,
                    y0=220.0,
                    column=(320.0, 540.0),
                    spacing="left",
                ),
                _pdf_body_line(
                    "Leftover narrow column line two also flush in that same measure",
                    line=6,
                    x0=320.0,
                    x1=520.0,
                    y0=238.0,
                    column=(320.0, 540.0),
                    spacing="left",
                ),
            ]
        )
        # Same placement throughout each block — no confirmed placement break,
        # and left-expected scoring must not invent issues on these layouts.
        for block in (quote, poetry, leftover):
            paragraphs = _prose_paragraphs(block)
            self.assertEqual(len(paragraphs), 1)
            measured = _classify_paragraph_block_alignment(paragraphs[0])
            # Determined placements must stay left; undetermined must not be guessed.
            if measured is not None:
                self.assertEqual(measured, "left")
            stats = CategoryStats()
            collector = IssueCollector()
            _check_alignment(block, {"alignment": "left"}, stats, collector)
            self.assertEqual(stats.failed, 0)
            self.assertNotIn("alignment", collector.items)


if __name__ == "__main__":
    unittest.main()

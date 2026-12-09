"""Screenshot regressions: body under Table/Figure must be spacing/indent/align checked.

Live miss: Table → large white gap → "Table N presents…" was silently dropped
(object→paragraph path found no body / absorbed prose / padded bbox zeroed the gap).
"""

from __future__ import annotations

import unittest

import fitz

from app.compliance import (
    CategoryStats,
    IssueCollector,
    _annotate_roles,
    _check_alignment,
    _check_spacing,
    _classify_block_alignment,
    _document_units,
    _first_prose_line_below_object,
    _object_gap_anchor_bottom,
    _refuse_table_growth_for_prose,
    _spacing_boundary_objects,
    _substantial_objects_for_paragraph_gap,
    _unit_location,
)
from app.documents import parse_document
from app.indent_check import check_pdf_indentation


PT = 72.0
PAGE_W, PAGE_H = 612.0, 792.0
BODY_LEFT = 72.0


def _pdf_table_then_presents_body(*, gap_pt: float, indent_in: float = 0.0) -> bytes:
    """Bordered table, then body starting with 'Table 11 presents…' after ``gap_pt``."""
    doc = fitz.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    page.insert_text(
        (BODY_LEFT + 36, 72),
        "Body above the table opens with indent before the object region starts.",
        fontsize=11,
        fontname="helv",
    )
    page.insert_text(
        (BODY_LEFT, 88),
        "Continuation above the table fills the measure toward the right margin edge.",
        fontsize=11,
        fontname="helv",
    )
    table_top = 120.0
    col_w, row_h = 220.0, 22.0
    for r in range(4):
        for c in range(2):
            x0 = BODY_LEFT + c * col_w
            y0 = table_top + r * row_h
            page.draw_rect(fitz.Rect(x0, y0, x0 + col_w, y0 + row_h), color=(0, 0, 0), width=0.8)
            label = "NOTIFICATIONS" if r == 0 and c == 0 else f"cell-{r}-{c}"
            page.insert_text((x0 + 6, y0 + 14), label, fontsize=9, fontname="helv")
    y = table_top + 4 * row_h + gap_pt
    x = BODY_LEFT + indent_in * PT
    page.insert_text(
        (x, y),
        "Table 11 presents the data dictionary for the NOTIFICATIONS entity, which manages",
        fontsize=11,
        fontname="helv",
    )
    page.insert_text(
        (BODY_LEFT, y + 16),
        "alerts and delivery status for researchers using the PaperPilot notification system.",
        fontsize=11,
        fontname="helv",
    )
    page.insert_text(
        (BODY_LEFT, y + 32),
        "Further body text keeps the paragraph long enough for alignment measurement edges.",
        fontsize=11,
        fontname="helv",
    )
    data = doc.tobytes()
    doc.close()
    return data


def _parse_units(data: bytes, rules: dict) -> list[dict]:
    parsed = parse_document(data, "pdf")
    units = _document_units(parsed, rules)
    _annotate_roles(units, rules)
    return units


class PostObjectSpacingTests(unittest.TestCase):
    def test_oversized_gap_before_presents_body_is_flagged(self):
        rules = {"line_spacing": 1.5}
        units = _parse_units(_pdf_table_then_presents_body(gap_pt=90.0, indent_in=0.5), rules)
        # Under-table narrative must not be absorbed as a table cell.
        presents = [
            u
            for u in units
            if "presents the data dictionary" in (u.get("text") or "").lower()
        ]
        self.assertTrue(presents)
        for unit in presents:
            self.assertTrue(_refuse_table_growth_for_prose(unit), msg=unit.get("text"))
            self.assertNotEqual(unit.get("role"), "table")
            self.assertFalse(unit.get("table_row"), msg=unit.get("text"))

        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, rules, stats, collector)
        excerpts = " ".join(
            (loc.get("excerpt") or "")
            for issue in collector.result()
            for loc in issue.get("locations") or []
        ).lower()
        self.assertIn("presents", excerpts)
        self.assertGreaterEqual(stats.failed, 1)

    def test_object_ink_bottom_ignores_presents_body(self):
        rules = {"line_spacing": 1.5}
        units = _parse_units(_pdf_table_then_presents_body(gap_pt=90.0, indent_in=0.5), rules)
        objects = _substantial_objects_for_paragraph_gap(
            units, 0, _spacing_boundary_objects(units, 0)
        )
        self.assertTrue(objects)
        obj = max(objects, key=lambda box: box[3] - box[1])
        bottom, _anchor, status = _object_gap_anchor_bottom(obj, units, 0)
        self.assertEqual(status, "ok")
        self.assertIsNotNone(bottom)
        below = _first_prose_line_below_object(obj, units, 0, after_y=float(bottom))
        self.assertIsNotNone(below)
        self.assertIn("presents", (below.get("text") or "").lower())
        gap = float(below["bbox"][1]) - float(bottom)
        self.assertGreater(gap, 40.0, msg="padded object bbox must not zero the visual gap")

    def test_true_caption_is_not_spacing_target(self):
        doc = fitz.open()
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        table_top = 100.0
        for r in range(2):
            for c in range(2):
                x0 = BODY_LEFT + c * 200
                y0 = table_top + r * 22
                page.draw_rect(fitz.Rect(x0, y0, x0 + 200, y0 + 22), color=(0, 0, 0), width=0.8)
                page.insert_text((x0 + 6, y0 + 14), f"c{r}{c}", fontsize=9, fontname="helv")
        page.insert_text(
            (BODY_LEFT, table_top + 2 * 22 + 8),
            "Table 11. NOTIFICATIONS",
            fontsize=11,
            fontname="helv",
        )
        page.insert_text(
            (BODY_LEFT + 36, table_top + 2 * 22 + 80),
            "Ordinary body paragraph after a true caption still uses half inch indent.",
            fontsize=11,
            fontname="helv",
        )
        page.insert_text(
            (BODY_LEFT, table_top + 2 * 22 + 96),
            "Continuation of the body paragraph stays flush on the column body edge here.",
            fontsize=11,
            fontname="helv",
        )
        data = doc.tobytes()
        doc.close()
        units = _parse_units(data, {"line_spacing": 1.5})
        objects = _substantial_objects_for_paragraph_gap(
            units, 0, _spacing_boundary_objects(units, 0)
        )
        self.assertTrue(objects)
        obj = max(objects, key=lambda box: box[3] - box[1])
        bottom, anchor, status = _object_gap_anchor_bottom(obj, units, 0)
        self.assertEqual(status, "ok")
        if anchor is not None:
            self.assertNotIn("presents", (anchor.get("text") or "").lower())
            self.assertIn("table 11", (anchor.get("text") or "").lower())


class PostObjectIndentTests(unittest.TestCase):
    def test_missing_indent_under_table_is_flagged(self):
        rules = {"first_line_indent_inches": 0.5, "line_spacing": 1.5}
        units = _parse_units(_pdf_table_then_presents_body(gap_pt=48.0, indent_in=0.0), rules)
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units, rules, stats, collector, unit_location_fn=_unit_location
        )
        self.assertGreaterEqual(stats.failed, 1)
        excerpts = " ".join(
            (loc.get("excerpt") or "")
            for issue in collector.result()
            for loc in issue.get("locations") or []
        ).lower()
        self.assertTrue("presents" in excerpts or "table 11" in excerpts)

    def test_correct_indent_under_table_is_clean(self):
        rules = {"first_line_indent_inches": 0.5}
        units = _parse_units(_pdf_table_then_presents_body(gap_pt=48.0, indent_in=0.5), rules)
        stats = CategoryStats()
        collector = IssueCollector()
        check_pdf_indentation(
            units, rules, stats, collector, unit_location_fn=_unit_location
        )
        for issue in collector.result():
            for loc in issue.get("locations") or []:
                self.assertNotIn("presents", (loc.get("excerpt") or "").lower())


class ObjectInkBottomSpacingTests(unittest.TestCase):
    """Ink bottom must follow cell ink, not incomplete header rules alone."""

    def test_sentence_like_cells_keep_normal_gap_from_inflating(self):
        """Marked description cells + partial header drawings must not mint ~13× spacing.

        Structure only: tall object, incomplete top rule, sentence-like cells near
        the real floor, then body under a normal pitch gap.
        """
        from app.compliance import _check_spacing, _object_gap_anchor_bottom, _visible_object_content_bottom

        obj = [70.0, 120.0, 520.0, 300.0]
        units = [
            {
                "text": "",
                "role": "figure",
                "source": "figure",
                "page_index": 0,
                "line_index": 0,
                "bbox": [70.0, 120.0, 520.0, 140.0],  # incomplete header rule only
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "has_drawing": True,
                "spans": [],
            },
            {
                "text": "Header",
                "role": "table",
                "source": "table",
                "table_row": True,
                "page_index": 0,
                "line_index": 1,
                "bbox": [80.0, 125.0, 200.0, 137.0],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "dominant_size": 11.0,
                "spans": [{"text": "Header", "size": 11.0}],
            },
            {
                "text": (
                    "Access the dashboard to explore the available system features "
                    "for this installation step."
                ),
                "role": "body",
                "source": "table",
                "table_row": True,
                "page_index": 0,
                "line_index": 2,
                "bbox": [80.0, 270.0, 500.0, 282.0],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "dominant_size": 11.0,
                "spans": [{"text": "Access the dashboard", "size": 11.0}],
            },
            # Structural object bbox used by boundary merge (empty drawing covering table).
            {
                "text": "",
                "role": "figure",
                "source": "figure",
                "page_index": 0,
                "line_index": 3,
                "bbox": list(obj),
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "has_drawing": True,
                "spans": [],
            },
            {
                "text": (
                    "Table 20 presents the data dictionary for the entity which stores "
                    "version rows for each manuscript."
                ),
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 4,
                "bbox": [BODY_LEFT + 36.0, 318.0, 520.0, 330.0],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "dominant_size": 11.0,
                "spans": [{"text": "Table 20 presents", "size": 11.0}],
            },
            {
                "text": (
                    "Continuation of the under-table paragraph stays flush on the body "
                    "edge for measurement."
                ),
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 5,
                "bbox": [BODY_LEFT, 334.0, 520.0, 346.0],
                "page_width": PAGE_W,
                "page_height": PAGE_H,
                "dominant_size": 11.0,
                "spans": [{"text": "Continuation of the under-table", "size": 11.0}],
            },
        ]

        ink = _visible_object_content_bottom(obj, units, 0)
        self.assertIsNotNone(ink)
        self.assertGreaterEqual(float(ink), 280.0, msg="cell ink must reach near the table floor")

        bottom, _anchor, status = _object_gap_anchor_bottom(obj, units, 0)
        self.assertEqual(status, "ok")
        gap = 318.0 - float(bottom)
        self.assertLess(gap, 50.0, msg="normal under-table gap must stay small after ink fix")

        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, stats, collector)
        measured = [
            float(loc.get("measured_value"))
            for issue in collector.result()
            for loc in issue.get("locations") or []
            if loc.get("measured_value") is not None
        ]
        self.assertFalse(
            any(value >= 8.0 for value in measured),
            msg=f"double-digit / near-table inflated multiples: {measured}",
        )

    def test_true_large_under_table_gap_still_flags(self):
        """Ink-bottom fix must not suppress a genuinely oversized object→body gap."""
        rules = {"line_spacing": 1.5}
        units = _parse_units(_pdf_table_then_presents_body(gap_pt=90.0, indent_in=0.5), rules)
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, rules, stats, collector)
        excerpts = " ".join(
            (loc.get("excerpt") or "")
            for issue in collector.result()
            for loc in issue.get("locations") or []
        ).lower()
        self.assertIn("presents", excerpts)
        self.assertGreaterEqual(stats.failed, 1)


class PostObjectAlignmentTests(unittest.TestCase):
    def test_both_flush_unknown_stretch_is_justify_not_left(self):
        column = (72.0, 540.0)
        lines = []
        y = 100.0
        for index, (x0, text) in enumerate(
            [
                (108.0, "Table 11 presents the data dictionary for the NOTIFICATIONS entity which"),
                (72.0, "manages alerts and delivery status for researchers across the system now."),
                (72.0, "Further body text keeps the paragraph long enough for alignment edges here."),
            ]
        ):
            lines.append(
                {
                    "text": text,
                    "bbox": [x0, y, 540.0, y + 12],
                    "column": column,
                    "page_width": PAGE_W,
                    "page_height": PAGE_H,
                    "page_index": 0,
                    "line_index": index,
                    "role": "body",
                    "source": "body",
                    "dominant_size": 11.0,
                    "spans": [
                        {
                            "text": text,
                            "size": 11.0,
                            "bbox": [x0, y, 540.0, y + 12],
                        }
                    ],
                }
            )
            y += 16
        actual = _classify_block_alignment(lines)
        self.assertNotEqual(actual, "left")
        self.assertIn(actual, {"justify", None})

    def test_alignment_check_scores_body_under_table(self):
        rules = {"alignment": "justify", "line_spacing": 1.5, "first_line_indent_inches": 0.5}
        units = _parse_units(_pdf_table_then_presents_body(gap_pt=48.0, indent_in=0.5), rules)
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(units, rules, stats, collector)
        # Must evaluate at least one unit (pass or fail) — not silently skip under-object body.
        self.assertGreaterEqual(stats.checked + getattr(stats, "undetermined", 0), 1)


if __name__ == "__main__":
    unittest.main()

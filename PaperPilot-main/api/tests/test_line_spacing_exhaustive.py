"""Line spacing must check every in-scope visual line, with full evidence on flags."""

from __future__ import annotations

import unittest

from app.compliance import CategoryStats, IssueCollector, _check_spacing


def _para(text: str, *, spacing: float, page=0, line=0, paragraph_index=0, role="body"):
    return {
        "text": text,
        "role": role,
        "paragraph_type": role,
        "source": "body",
        "page_index": page,
        "line_index": line,
        "paragraph_index": paragraph_index,
        "dominant_size": 12.0,
        "formatting": {"line_spacing": spacing},
        "spans": [{"text": text, "size": 12.0, "font": "Times New Roman"}],
    }


class LineSpacingExhaustiveTests(unittest.TestCase):
    def test_one_wrong_paragraph_produces_exactly_one_flag(self):
        units = [
            _para("First compliant body paragraph on page one with enough words here.", spacing=1.5, paragraph_index=0),
            _para(
                "Second body paragraph deliberately uses double spacing instead of one point five.",
                spacing=2.0,
                line=1,
                paragraph_index=1,
            ),
            _para(
                "Third compliant body paragraph continues on the same page with correct spacing.",
                spacing=1.5,
                line=2,
                paragraph_index=2,
            ),
            _para(
                "Fourth compliant body paragraph on page two still matches the required spacing.",
                spacing=1.5,
                page=1,
                line=0,
                paragraph_index=3,
            ),
        ]
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, CategoryStats(), collector)
        self.assertIn("line_spacing", collector.items)
        issue = collector.items["line_spacing"]
        self.assertEqual(len(issue["locations"]), 1)
        loc = issue["locations"][0]
        self.assertEqual(loc.get("paragraph_index"), 1)
        self.assertEqual(loc.get("rule_id"), "line_spacing")
        self.assertTrue(loc.get("rule_source"))
        self.assertEqual(loc.get("measured_value"), "2")
        self.assertEqual(loc.get("expected_value"), "1.5")
        self.assertTrue(loc.get("excerpt"))
        self.assertTrue(loc.get("paragraph_type"))

    def test_fully_compliant_document_produces_zero_flags(self):
        units = [
            _para("Compliant paragraph one with the required spacing for this test case.", spacing=1.5, paragraph_index=0),
            _para("Compliant paragraph two also uses the same required spacing value.", spacing=1.5, line=1, paragraph_index=1),
            _para(
                "Compliant paragraph three on another page remains within the spacing rule.",
                spacing=1.5,
                page=1,
                line=0,
                paragraph_index=2,
            ),
        ]
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, CategoryStats(), collector)
        self.assertNotIn("line_spacing", collector.items)

    def test_every_paragraph_on_every_page_is_checked(self):
        """A wrong spacing on the last page is still flagged (not sampled away)."""
        units = [
            _para("Page one paragraph remains compliant with the required line spacing.", spacing=1.5, paragraph_index=0),
            _para(
                "Page two paragraph is the only violation and must still be detected here.",
                spacing=1.0,
                page=1,
                line=0,
                paragraph_index=1,
            ),
        ]
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, CategoryStats(), collector)
        self.assertIn("line_spacing", collector.items)
        self.assertEqual(len(collector.items["line_spacing"]["locations"]), 1)
        self.assertEqual(collector.items["line_spacing"]["locations"][0].get("page"), 2)

    def test_soft_wrapped_docx_paragraph_counts_each_visual_line(self):
        """One Word paragraph soft-wrapped into 3 visual lines → 3 spacing units."""
        units = [
            _para("First visual line of a soft-wrapped body paragraph here.", spacing=2.0, line=0, paragraph_index=0),
            _para("Second visual line continues the same paragraph index.", spacing=2.0, line=1, paragraph_index=0),
            _para("Third visual line still belongs to that same paragraph.", spacing=2.0, line=2, paragraph_index=0),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, stats, collector)
        self.assertEqual(stats.checked, 3)
        self.assertEqual(stats.failed, 3)
        self.assertIn("line_spacing", collector.items)
        self.assertEqual(len(collector.items["line_spacing"]["locations"]), 3)

    def test_pdf_table_cells_never_produce_spacing_issues(self):
        """Table rows (and pairs touching them) are excluded; body↔body still scores."""
        units = [
            {
                "text": "cell a",
                "role": "body",
                "source": "table",
                "table_row": True,
                "page_index": 0,
                "line_index": 0,
                "bbox": [72, 100, 200, 112],
                "page_width": 612,
                "dominant_size": 12.0,
                "spans": [{"text": "cell a", "size": 12.0}],
            },
            {
                "text": "cell b",
                "role": "body",
                "source": "table",
                "table_row": True,
                "page_index": 0,
                "line_index": 1,
                "bbox": [72, 130, 200, 142],
                "page_width": 612,
                "dominant_size": 12.0,
                "spans": [{"text": "cell b", "size": 12.0}],
            },
            {
                "text": "Body sentence under the table that continues the manuscript discussion here.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 2,
                "bbox": [72, 220, 500, 232],
                "page_width": 612,
                "dominant_size": 12.0,
                "spans": [{"text": "Body sentence under the table", "size": 12.0}],
            },
            {
                "text": "Next body line immediately below with the expected leading for this page.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 3,
                "bbox": [72, 236, 500, 248],
                "page_width": 612,
                "dominant_size": 12.0,
                "spans": [{"text": "Next body line immediately below", "size": 12.0}],
            },
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, stats, collector)
        # Table↔table and table↔body skipped; only the body↔body pair is observed.
        self.assertGreaterEqual(stats.checked, 1)
        for loc in (collector.items.get("line_spacing") or {}).get("locations") or []:
            excerpt = str(loc.get("excerpt") or "").lower()
            self.assertNotIn("cell a", excerpt)
            self.assertNotIn("cell b", excerpt)

    def test_pdf_oversized_body_gap_still_flagged_without_tables(self):
        units = [
            {
                "text": "First body line with enough words for a real spacing observation here.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 0,
                "bbox": [72, 100, 500, 112],
                "page_width": 612,
                "dominant_size": 12.0,
                "spans": [{"text": "First body line", "size": 12.0}],
            },
            {
                "text": "Second body line after an oversized blank band on the same page.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 1,
                "bbox": [72, 220, 500, 232],
                "page_width": 612,
                "dominant_size": 12.0,
                "spans": [{"text": "Second body line", "size": 12.0}],
            },
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, stats, collector)
        self.assertIn("line_spacing", collector.items)
        measured = [
            float(loc.get("measured_value"))
            for loc in collector.items["line_spacing"]["locations"]
        ]
        self.assertTrue(any(value >= 3.0 for value in measured))

    def test_figure_between_paragraphs_not_line_spacing_false_positive(self):
        """Object between text lines is a boundary — never measure across its height."""
        units = [
            {
                "text": "Line above the figure with enough words for a spacing measurement here.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 0,
                "bbox": [72, 100, 500, 112],
                "page_width": 612,
                "page_height": 792,
                "dominant_size": 12.0,
                "has_drawing": False,
                "spans": [{"text": "Line above the figure", "size": 12.0}],
            },
            {
                "text": "Second line above still at normal leading for the paragraph body text.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 1,
                "bbox": [72, 121, 500, 133],
                "page_width": 612,
                "page_height": 792,
                "dominant_size": 12.0,
                "has_drawing": False,
                "spans": [{"text": "Second line above", "size": 12.0}],
            },
            # Extracted image/drawing (empty text) between the paragraphs.
            {
                "text": "",
                "role": "figure",
                "source": "figure",
                "page_index": 0,
                "line_index": 2,
                "bbox": [72, 140, 500, 220],
                "page_width": 612,
                "page_height": 792,
                "has_drawing": True,
                "spans": [],
            },
            {
                "text": "Line below the figure resumes body text with enough words for spacing.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 3,
                "bbox": [72, 240, 500, 252],
                "page_width": 612,
                "page_height": 792,
                "dominant_size": 12.0,
                "has_drawing": False,
                "spans": [{"text": "Line below the figure", "size": 12.0}],
            },
            {
                "text": "Next line below continues at the required leading for this manuscript page.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 4,
                "bbox": [72, 261, 500, 273],
                "page_width": 612,
                "page_height": 792,
                "dominant_size": 12.0,
                "has_drawing": False,
                "spans": [{"text": "Next line below continues", "size": 12.0}],
            },
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, stats, collector)
        self.assertEqual(collector.result(), [])
        # Above-pair + below-pair (across-figure text pair is not a unit) plus the
        # separate object→paragraph gap unit when that gap matches the rule.
        self.assertEqual(stats.checked, 3)
        self.assertEqual(stats.failed, 0)

    def test_unset_line_spacing_raises_no_issue(self):
        units = [
            {
                "text": "Body line alpha with enough words for a spacing observation on this page.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 0,
                "bbox": [72, 100, 500, 112],
                "page_width": 612,
                "dominant_size": 12.0,
                "spans": [{"text": "Body line alpha", "size": 12.0}],
            },
            {
                "text": "Body line beta continues immediately under alpha for the pair measurement.",
                "role": "body",
                "source": "body",
                "page_index": 0,
                "line_index": 1,
                "bbox": [72, 121, 500, 133],
                "page_width": 612,
                "dominant_size": 12.0,
                "spans": [{"text": "Body line beta", "size": 12.0}],
            },
        ]
        for raw in (None, "", "IGNORE", "ignore"):
            stats = CategoryStats()
            collector = IssueCollector()
            rules = {} if raw is None else {"line_spacing": raw}
            _check_spacing(units, rules, stats, collector)
            self.assertEqual(collector.result(), [])
            self.assertFalse(stats.applicable)
            self.assertEqual(stats.checked, 0)

    def test_title_cover_page_never_flagged_for_line_spacing(self):
        """Decorative page-1 cover (PaperPilot / school title) is not body spacing."""
        from app.compliance import _check_alignment, _mark_title_page

        title_units = [
            _para("PAPERPILOT", spacing=1.0, paragraph_index=0, page=0, line=0),
            _para("An AI Formatting Assistant", spacing=2.5, paragraph_index=1, page=0, line=1),
            _para("Submitted to the College of Computing", spacing=3.0, paragraph_index=2, page=0, line=2),
            _para(
                "Chapter body paragraph on page two uses the required line spacing for scoring.",
                spacing=1.5,
                paragraph_index=3,
                page=1,
                line=0,
            ),
        ]
        # Shorten cover lines so they are not mistaken for body structure.
        for unit in title_units[:3]:
            unit["text"] = unit["text"][:40]
        _mark_title_page(title_units, {})
        self.assertTrue(any(u.get("role") == "title_page" for u in title_units[:3]))

        spacing_stats = CategoryStats()
        spacing_c = IssueCollector()
        _check_spacing(title_units, {"line_spacing": 1.5}, spacing_stats, spacing_c)
        self.assertNotIn("line_spacing", spacing_c.items)
        for loc in (spacing_c.items.get("line_spacing") or {}).get("locations") or []:
            self.assertNotEqual(loc.get("page"), 1)

        align_stats = CategoryStats()
        align_c = IssueCollector()
        _check_alignment(title_units, {"alignment": "left"}, align_stats, align_c)
        for loc in (align_c.items.get("alignment") or {}).get("locations") or []:
            self.assertNotEqual(loc.get("page"), 1)


class ObjectBoundarySpacingTests(unittest.TestCase):
    """Varied synthetic tables/figures — no manuscript-tuned thresholds."""

    @staticmethod
    def _line(text, y0, *, line=0, size=12.0, x0=72.0, x1=500.0, page=0, role="body", **extra):
        y1 = y0 + size
        unit = {
            "text": text,
            "role": role,
            "source": "body",
            "page_index": page,
            "line_index": line,
            "bbox": [x0, y0, x1, y1],
            "page_width": extra.pop("page_width", 612.0),
            "page_height": extra.pop("page_height", 792.0),
            "dominant_size": size,
            "has_drawing": False,
            "spans": [{"text": text, "size": size}],
            "formatting": {},
        }
        unit.update(extra)
        return unit

    @staticmethod
    def _object(bbox, *, page=0, line=90):
        return {
            "text": "",
            "role": "figure",
            "source": "figure",
            "page_index": page,
            "line_index": line,
            "bbox": list(bbox),
            "page_width": 612.0,
            "page_height": 792.0,
            "has_drawing": True,
            "spans": [],
            "formatting": {},
        }

    @staticmethod
    def _pitch(size: float, multiple: float) -> float:
        return float(size) * 1.15 * float(multiple)

    def test_tables_figures_varied_geometries_no_false_spacing(self):
        cases = [
            # Bordered table with cell padding; caption below.
            {
                "size": 12.0,
                "rule": 1.5,
                "page_w": 612.0,
                "page_h": 792.0,
                "col": (72.0, 500.0),
                "obj": [70.0, 140.0, 510.0, 260.0],
                "cells": [
                    (150.0, "Alpha cell prose with enough words for a fake body line."),
                    (150.0 + 28.0, "Beta cell prose continues in the next padded table row."),
                    (150.0 + 56.0, "Gamma cell wraps another padded row inside the grid."),
                ],
                "caption_below": True,
                "caption_above": False,
            },
            # Taller figure on a narrower page; caption above; different rule.
            {
                "size": 11.0,
                "rule": 2.0,
                "page_w": 595.0,
                "page_h": 842.0,
                "col": (48.0, 420.0),
                "obj": [50.0, 180.0, 400.0, 360.0],
                "cells": [],
                "caption_below": False,
                "caption_above": True,
            },
            # Multi-line cells + caption below; single spacing rule.
            {
                "size": 10.0,
                "rule": 1.0,
                "page_w": 612.0,
                "page_h": 792.0,
                "col": (90.0, 520.0),
                "obj": [88.0, 160.0, 522.0, 300.0],
                "cells": [
                    (170.0, "Inner label one sitting inside the drawing frame on this page."),
                    (170.0 + 22.0, "Inner label two also inside the same figure or table object."),
                ],
                "caption_below": True,
                "caption_above": False,
            },
        ]
        for case in cases:
            size = case["size"]
            rule = case["rule"]
            pitch = self._pitch(size, rule)
            x0, x1 = case["col"]
            y = 80.0
            units = []
            # Two correctly spaced body lines above the object.
            units.append(
                self._line(
                    "Body line above object one with enough words for spacing evidence.",
                    y,
                    line=len(units),
                    size=size,
                    x0=x0,
                    x1=x1,
                    page_width=case["page_w"],
                    page_height=case["page_h"],
                )
            )
            y += pitch
            units.append(
                self._line(
                    "Body line above object two continues at the required leading value.",
                    y,
                    line=len(units),
                    size=size,
                    x0=x0,
                    x1=x1,
                    page_width=case["page_w"],
                    page_height=case["page_h"],
                )
            )
            if case["caption_above"]:
                # Caption at required pitch under the body above, still above the object.
                y += pitch
                self.assertLess(y + size, case["obj"][1], msg=case)
                units.append(
                    self._line(
                        "Figure 1. Caption placed above the object on this synthetic page.",
                        y,
                        line=len(units),
                        size=size,
                        x0=x0,
                        x1=x1,
                        role="caption",
                        page_width=case["page_w"],
                        page_height=case["page_h"],
                    )
                )
            units.append(self._object(case["obj"], line=50))
            for cell_y, cell_text in case["cells"]:
                units.append(
                    self._line(
                        cell_text,
                        cell_y,
                        line=len(units),
                        size=size,
                        x0=x0 + 8.0,
                        x1=min(x1, case["obj"][2] - 8.0),
                        page_width=case["page_w"],
                        page_height=case["page_h"],
                    )
                )
            caption_y = None
            if case["caption_below"]:
                caption_y = case["obj"][3] + 2.0
                units.append(
                    self._line(
                        "Table 1. Caption under the object describing the synthetic grid.",
                        caption_y,
                        line=len(units),
                        size=size,
                        x0=x0,
                        x1=x1,
                        role="caption",
                        page_width=case["page_w"],
                        page_height=case["page_h"],
                    )
                )
            # First body below at one required pitch under the caption (or a short
            # object→body gap when there is no caption — undetermined, not a pair).
            if caption_y is not None:
                y = caption_y + pitch
            else:
                y = case["obj"][3] + 16.0
            units.append(
                self._line(
                    "Body line below object one resumes manuscript text at required leading.",
                    y,
                    line=len(units),
                    size=size,
                    x0=x0,
                    x1=x1,
                    page_width=case["page_w"],
                    page_height=case["page_h"],
                )
            )
            y += pitch
            units.append(
                self._line(
                    "Body line below object two stays on the same required leading multiple.",
                    y,
                    line=len(units),
                    size=size,
                    x0=x0,
                    x1=x1,
                    page_width=case["page_w"],
                    page_height=case["page_h"],
                )
            )
            stats = CategoryStats()
            collector = IssueCollector()
            _check_spacing(units, {"line_spacing": rule}, stats, collector)
            self.assertEqual(collector.result(), [], msg=case)
            self.assertEqual(stats.failed, 0, msg=case)
            self.assertEqual(stats.checked, stats.failed + (stats.checked - stats.failed))
            # Caption lines count as text↔text pairs. Across-object pairs stay out.
            # Object→paragraph runs only when no caption covers that gap.
            # caption_below: body↔body above + caption↔body + body↔body below = 3
            # caption_above: body↔body + body↔caption + body↔body below = 3
            #   (+ undetermined object→body when the ink gap is undersized)
            self.assertEqual(stats.checked, 3, msg=case)
            if case["caption_above"]:
                self.assertGreaterEqual(stats.undetermined, 1, msg=case)

    def test_true_wrong_spacing_still_flagged_around_objects(self):
        size = 12.0
        # Wrong leading below the figure (gap ~2.0 multiple while rule is 1.5).
        units = [
            self._line("Body above one with enough words for a real spacing observation.", 100.0, line=0),
            self._line("Body above two continues at a correct one point five leading.", 120.7, line=1),
            self._object([72.0, 140.0, 500.0, 240.0], line=2),
            self._line("Body below one after the figure with enough words for spacing.", 260.0, line=3),
            self._line("Body below two uses an oversized gap that must still be flagged.", 300.0, line=4),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": 1.5}, stats, collector)
        self.assertIn("line_spacing", collector.items)
        self.assertEqual(len(collector.items["line_spacing"]["locations"]), 1)
        self.assertEqual(stats.failed, 1)
        # Above text pair + below text pair + matching object→paragraph unit.
        self.assertEqual(stats.checked, 3)
        self.assertEqual(stats.checked, stats.failed + (stats.checked - stats.failed))
        loc = collector.items["line_spacing"]["locations"][0]
        self.assertEqual(loc.get("page"), 1)
        self.assertIn("Body below one", loc.get("excerpt") or "")

    def test_two_layouts_two_rules_same_logic(self):
        layouts = [
            {"col": (72.0, 540.0), "size": 12.0, "rule": 1.5, "obj": [80.0, 160.0, 500.0, 280.0]},
            {"col": (40.0, 380.0), "size": 10.0, "rule": 2.0, "obj": [42.0, 150.0, 360.0, 310.0]},
        ]
        for layout in layouts:
            pitch = self._pitch(layout["size"], layout["rule"])
            x0, x1 = layout["col"]
            y0 = 90.0
            units = [
                self._line("Above one for dual-layout spacing regression with enough words.", y0, size=layout["size"], x0=x0, x1=x1),
                self._line("Above two continues at the layout's required leading multiple.", y0 + pitch, size=layout["size"], x0=x0, x1=x1, line=1),
                self._object(layout["obj"], line=2),
                self._line(
                    "Inside object label must never mint a spacing issue on this page.",
                    (layout["obj"][1] + layout["obj"][3]) / 2.0,
                    size=layout["size"],
                    x0=x0 + 10.0,
                    x1=x1 - 10.0,
                    line=3,
                ),
                self._line(
                    "Figure 2. Caption under the object on this dual-layout fixture.",
                    layout["obj"][3] + 3.0,
                    size=layout["size"],
                    x0=x0,
                    x1=x1,
                    line=4,
                    role="caption",
                ),
                self._line(
                    "Below one resumes after the object at the required leading value.",
                    layout["obj"][3] + 3.0 + pitch,
                    size=layout["size"],
                    x0=x0,
                    x1=x1,
                    line=5,
                ),
                self._line(
                    "Below two stays matched to the same required leading multiple.",
                    layout["obj"][3] + 3.0 + 2 * pitch,
                    size=layout["size"],
                    x0=x0,
                    x1=x1,
                    line=6,
                ),
            ]
            stats = CategoryStats()
            collector = IssueCollector()
            _check_spacing(units, {"line_spacing": layout["rule"]}, stats, collector)
            self.assertEqual(collector.result(), [], msg=layout)
            # body↔body above + caption↔body + body↔body below (no object→paragraph).
            self.assertEqual(stats.checked, 3, msg=layout)
            self.assertEqual(stats.failed, 0, msg=layout)

    def test_caption_below_and_above_are_spacing_units(self):
        """Caption/title lines are checked with the same Format Fields spacing rule."""
        size = 12.0
        rule = 1.5
        pitch = self._pitch(size, rule)
        # Caption below: body↔body, caption↔body, body↔body — no object→paragraph.
        below_units = [
            self._line("Body above one with enough words for a real spacing observation.", 90.0, line=0),
            self._line("Body above two continues at the required leading on this page.", 90.0 + pitch, line=1),
            self._object([72.0, 140.0, 500.0, 220.0], line=2),
            self._line(
                "Table 3. Caption under the figure describing the synthetic layout.",
                222.0,
                line=3,
                role="caption",
            ),
            self._line(
                "Body below one resumes after the caption at the required leading.",
                222.0 + pitch,
                line=4,
            ),
            self._line(
                "Body below two stays matched to the same required leading multiple.",
                222.0 + 2 * pitch,
                line=5,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(below_units, {"line_spacing": rule}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.checked, 3)
        self.assertEqual(stats.failed, 0)
        self.assertTrue(any(u.get("role") == "caption" for u in below_units))

        # Caption above: body↔body, body↔caption, body↔body below; object→body still
        # runs (no caption under the object) when that gap matches the rule.
        y0 = 80.0
        obj_bottom = 280.0
        above_units = [
            self._line("Body above one with enough words for a real spacing observation.", y0, line=0),
            self._line("Body above two continues at the required leading on this page.", y0 + pitch, line=1),
            self._line(
                "Figure 4. Caption above the figure on this synthetic page layout.",
                y0 + 2 * pitch,
                line=2,
                role="caption",
            ),
            self._object([72.0, y0 + 2 * pitch + size + 8.0, 500.0, obj_bottom], line=3),
            self._line(
                "Body below one resumes after the figure at the required leading.",
                obj_bottom + pitch,
                line=4,
            ),
            self._line(
                "Body below two stays matched to the same required leading multiple.",
                obj_bottom + 2 * pitch,
                line=5,
            ),
        ]
        stats_a = CategoryStats()
        collector_a = IssueCollector()
        _check_spacing(above_units, {"line_spacing": rule}, stats_a, collector_a)
        self.assertEqual(collector_a.result(), [])
        self.assertEqual(stats_a.checked, 4)
        self.assertEqual(stats_a.failed, 0)

    def test_multiline_caption_pairs_are_checked_once(self):
        """Multi-line captions: label↔title and title↔body count; no object→paragraph double count."""
        size = 12.0
        rule = 1.5
        pitch = self._pitch(size, rule)
        label_y = 230.0
        title_y = label_y + pitch
        body_y = title_y + pitch
        units = [
            self._line("Body above one with enough words for a real spacing observation.", 90.0, line=0),
            self._line("Body above two continues at the required leading on this page.", 90.0 + pitch, line=1),
            self._object([72.0, 140.0, 500.0, 220.0], line=2),
            self._line("Table 5.", label_y, line=3, role="caption"),
            self._line("Measured results for the synthetic multi-line caption case.", title_y, line=4, role="caption"),
            self._line(
                "Body below one resumes after the caption title at required leading.",
                body_y,
                line=5,
            ),
            self._line(
                "Body below two stays matched to the same required leading multiple.",
                body_y + pitch,
                line=6,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": rule}, stats, collector)
        self.assertEqual(collector.result(), [])
        # above body↔body + label↔title + title↔body + below body↔body = 4
        self.assertEqual(stats.checked, 4)
        self.assertEqual(stats.failed, 0)

    def test_wrong_caption_spacing_is_flagged(self):
        """Oversized caption↔body gap uses the same line_spacing rule and points at the caption."""
        size = 12.0
        rule = 1.5
        pitch = self._pitch(size, rule)
        units = [
            self._line("Body above one with enough words for a real spacing observation.", 90.0, line=0),
            self._line("Body above two continues at the required leading on this page.", 90.0 + pitch, line=1),
            self._object([72.0, 140.0, 500.0, 220.0], line=2),
            self._line(
                "Figure 6. Caption under the figure with an oversized gap below it.",
                222.0,
                line=3,
                role="caption",
            ),
            self._line(
                "Body below after an oversized blank band under the caption line.",
                222.0 + 2 * pitch,
                line=4,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": rule}, stats, collector)
        self.assertIn("line_spacing", collector.items)
        self.assertEqual(stats.failed, 1)
        loc = collector.items["line_spacing"]["locations"][0]
        self.assertIn("Figure 6", loc.get("excerpt") or "")
        self.assertEqual(loc.get("paragraph_type"), "caption")
        self.assertEqual(loc.get("expected_value"), "1.5")

    def test_caption_still_checked_when_table_marked_or_inside_object_frame(self):
        """Captions stay spacing units even when table detectors / frames also claim them."""
        size = 12.0
        rule = 1.5
        pitch = self._pitch(size, rule)
        # Object frame extends through the caption band (common padded table bbox).
        obj = [72.0, 140.0, 500.0, 250.0]
        caption_y = 230.0
        units = [
            self._line("Body above one with enough words for a real spacing observation.", 90.0, line=0),
            self._line("Body above two continues at the required leading on this page.", 90.0 + pitch, line=1),
            self._object(obj, line=2),
            self._line(
                "Table 9. Caption claimed by table_row and object frame still counts.",
                caption_y,
                line=3,
                role="caption",
                table_row=True,
                source="table",
            ),
            self._line(
                "Body below after an oversized blank band under the caption line.",
                caption_y + 2 * pitch,
                line=4,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": rule}, stats, collector)
        self.assertIn("line_spacing", collector.items)
        self.assertGreaterEqual(stats.failed, 1)
        loc = collector.items["line_spacing"]["locations"][0]
        self.assertIn("Table 9", loc.get("excerpt") or "")
        self.assertEqual(loc.get("paragraph_type"), "caption")

    def test_inside_object_text_never_spacing_unit(self):
        """Text inside a table/figure is not paired; caption outside still is."""
        size = 12.0
        rule = 1.5
        pitch = self._pitch(size, rule)
        obj = [72.0, 140.0, 500.0, 240.0]
        units = [
            self._line("Body above one with enough words for a real spacing observation.", 90.0, line=0),
            self._line("Body above two continues at the required leading on this page.", 90.0 + pitch, line=1),
            self._object(obj, line=2),
            self._line(
                "Inner cell label must never mint a spacing issue on this page.",
                180.0,
                line=3,
                x0=80.0,
                x1=400.0,
            ),
            self._line(
                "Table 7. Caption outside the object still participates in spacing.",
                242.0,
                line=4,
                role="caption",
            ),
            self._line(
                "Body below one resumes after the caption at the required leading.",
                242.0 + pitch,
                line=5,
            ),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(units, {"line_spacing": rule}, stats, collector)
        self.assertEqual(collector.result(), [])
        # above body↔body + caption↔body = 2 (inner cell dropped; no object→paragraph)
        self.assertEqual(stats.checked, 2)
        self.assertEqual(stats.failed, 0)
        excerpts = " ".join(
            (loc.get("excerpt") or "")
            for issue in collector.result()
            for loc in issue.get("locations") or []
        )
        self.assertNotIn("Inner cell", excerpts)

    def test_document_without_objects_unchanged(self):
        size = 12.0
        pitch = self._pitch(size, 1.5)
        good = [
            self._line("Plain body line one with enough words for spacing on a clean page.", 100.0, line=0),
            self._line("Plain body line two continues immediately under line one here.", 100.0 + pitch, line=1),
            self._line("Plain body line three keeps the same required leading multiple.", 100.0 + 2 * pitch, line=2),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_spacing(good, {"line_spacing": 1.5}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.checked, 2)
        self.assertEqual(stats.failed, 0)

        bad = [
            self._line("Plain body line one with enough words for spacing on a clean page.", 100.0, line=0),
            self._line("Plain body line two after an oversized blank band on the page.", 160.0, line=1),
        ]
        stats_b = CategoryStats()
        collector_b = IssueCollector()
        _check_spacing(bad, {"line_spacing": 1.5}, stats_b, collector_b)
        self.assertIn("line_spacing", collector_b.items)
        self.assertEqual(stats_b.failed, 1)
        self.assertEqual(stats_b.checked, 1)
        self.assertEqual(len(collector_b.items["line_spacing"]["locations"]), stats_b.failed)

    def test_unset_ignore_still_silent_with_objects(self):
        units = [
            self._line("Body above with enough words near a figure on this ignore-rule page.", 100.0, line=0),
            self._object([72.0, 130.0, 500.0, 220.0], line=1),
            self._line("Body below resumes after the figure with enough words for spacing.", 240.0, line=2),
        ]
        for raw in (None, "", "IGNORE", "ignore"):
            stats = CategoryStats()
            collector = IssueCollector()
            rules = {} if raw is None else {"line_spacing": raw}
            _check_spacing(units, rules, stats, collector)
            self.assertEqual(collector.result(), [])
            self.assertFalse(stats.applicable)
            self.assertEqual(stats.checked, 0)


if __name__ == "__main__":
    unittest.main()

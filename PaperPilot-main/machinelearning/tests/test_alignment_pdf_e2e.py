"""End-to-end PDF alignment tests for LEFT / RIGHT / CENTER / JUSTIFIED.

Generates synthetic PDFs with PyMuPDF (not user sample manuscripts — Rule #1).
Geometries vary by page size, margin, and font size so thresholds stay
document-derived. Verifies classification, mismatch issues, and highlight
location fields (page + bbox).
"""

from __future__ import annotations

import unittest

import fitz

from app.compliance import (
    CategoryStats,
    IssueCollector,
    _check_alignment,
    _classify_block_alignment,
    _document_units,
    _annotate_roles,
    _is_alignment_eligible_line,
    _prose_paragraphs,
    run_compliance_scan,
)
from app.documents import parse_document


BODY_A = (
    "Researchers examined how manuscript formatting rules interact with layout engines "
    "across different page sizes and column widths in academic writing environments. "
    "The study compared measured edge geometry against declared paragraph styles to "
    "determine whether alignment labels remain reliable after PDF extraction. "
    "A final short sentence ends here."
)
BODY_B = (
    "Analysts repeated the measurement on a second body paragraph with different wording "
    "so the checker must handle multiple paragraphs on the same page without collapsing "
    "them into a single alignment decision or inventing issues on compliant blocks. "
    "Another short closing line finishes this paragraph."
)
BODY_C = (
    "Additional coverage uses a third paragraph of moderate length to exercise indent "
    "handling, short final lines, and column-relative tolerances that come from the "
    "document geometry rather than any fixed sample threshold. "
    "Ends short."
)

ALIGN_CODES = {
    "left": fitz.TEXT_ALIGN_LEFT,
    "center": fitz.TEXT_ALIGN_CENTER,
    "right": fitz.TEXT_ALIGN_RIGHT,
    "justify": fitz.TEXT_ALIGN_JUSTIFY,
}

GEOMETRIES = (
    {"page_w": 612.0, "page_h": 792.0, "margin": 72.0, "fontsize": 12.0},
    {"page_w": 595.0, "page_h": 842.0, "margin": 48.0, "fontsize": 11.0},
    {"page_w": 612.0, "page_h": 792.0, "margin": 90.0, "fontsize": 12.0},
)


def _make_alignment_pdf(
    align: str,
    *,
    page_w: float = 612.0,
    page_h: float = 792.0,
    margin: float = 72.0,
    fontsize: float = 12.0,
    paragraphs: list[str] | None = None,
    mixed_wrong: str | None = None,
) -> bytes:
    """Build a single-column PDF. ``mixed_wrong`` inserts one mismatched paragraph."""
    doc = fitz.open()
    page = doc.new_page(width=page_w, height=page_h)
    texts = list(paragraphs or [BODY_A, BODY_B, BODY_C])
    y = 96.0
    for index, text in enumerate(texts):
        style = mixed_wrong if (mixed_wrong and index == 1) else align
        rect = fitz.Rect(margin, y, page_w - margin, y + 150.0)
        page.insert_textbox(
            rect,
            text,
            fontsize=fontsize,
            fontname="times-roman",
            align=ALIGN_CODES[style],
        )
        y += 170.0
    data = doc.tobytes()
    doc.close()
    return data


def _paragraph_predictions(units: list[dict]) -> list[str | None]:
    preds: list[str | None] = []
    for paragraph in _prose_paragraphs(units):
        qualifying = [
            unit
            for index, unit in enumerate(paragraph)
            if _is_alignment_eligible_line(unit, paragraph, is_last=index == len(paragraph) - 1)
        ]
        if len(qualifying) < 2:
            preds.append(None)
            continue
        preds.append(_classify_block_alignment(qualifying, floor_lines=paragraph))
    return preds


class PdfAlignmentE2ETests(unittest.TestCase):
    """Real PDF → parse → classify for every alignment type across geometries."""

    @staticmethod
    def _rules_for(align: str, geo: dict, **extra) -> dict:
        """User mechanics for this PDF — margins match the generated page (Rule #1)."""
        margin_in = float(geo["margin"]) / 72.0
        rules = {
            "alignment": align,
            "margins_inches": {"left": margin_in, "right": margin_in},
        }
        rules.update(extra)
        return rules

    def _units_for(self, pdf_bytes: bytes, rules: dict) -> list[dict]:
        parsed = parse_document(pdf_bytes, "pdf")
        units = _document_units(parsed, rules)
        _annotate_roles(units, rules)
        return units

    def test_each_alignment_type_across_geometries(self):
        summary = {name: {"ok": 0, "wrong": 0, "undet": 0, "n": 0} for name in ALIGN_CODES}
        for align in ("left", "right", "center", "justify"):
            for geo in GEOMETRIES:
                with self.subTest(align=align, **geo):
                    pdf = _make_alignment_pdf(align, **geo)
                    rules = self._rules_for(align, geo)
                    units = self._units_for(pdf, rules)
                    preds = _paragraph_predictions(units)
                    self.assertGreaterEqual(len(preds), 2, msg="need multiple paragraphs")
                    for pred in preds:
                        summary[align]["n"] += 1
                        if pred is None:
                            summary[align]["undet"] += 1
                        elif pred == align:
                            summary[align]["ok"] += 1
                        else:
                            summary[align]["wrong"] += 1
                    # Compliant rule → no alignment issues on determined paragraphs.
                    stats = CategoryStats()
                    collector = IssueCollector()
                    _check_alignment(units, rules, stats, collector)
                    self.assertEqual(collector.result(), [])
                    self.assertEqual(stats.failed, 0)
                    # At least one paragraph must be determined correctly (not all undet).
                    self.assertGreaterEqual(
                        sum(1 for pred in preds if pred == align),
                        1,
                        msg=f"{align} never detected under {geo}; preds={preds}",
                    )
                    self.assertEqual(
                        sum(1 for pred in preds if pred not in {align, None}),
                        0,
                        msg=f"{align} misclassified under {geo}; preds={preds}",
                    )

        # Measurable improvement gate: every type has ≥50% determined-correct among paras,
        # and zero wrong labels. Undetermined is allowed when evidence is thin.
        for align, counts in summary.items():
            determined = counts["ok"] + counts["wrong"]
            self.assertEqual(counts["wrong"], 0, msg=f"{align}: {counts}")
            self.assertGreaterEqual(counts["ok"], 2, msg=f"{align}: {counts}")
            if determined:
                self.assertGreaterEqual(counts["ok"] / determined, 0.99, msg=counts)
        # Publish for the final report (printed under -v).
        print("PDF_E2E_ALIGNMENT_SUMMARY", summary)

    def test_mismatch_emits_issue_with_highlight_location(self):
        geo = {"page_w": 612.0, "page_h": 792.0, "margin": 72.0, "fontsize": 12.0}
        for align, wrong in (
            ("left", "justify"),
            ("justify", "left"),
            ("right", "left"),
            ("center", "left"),
        ):
            with self.subTest(align=align, wrong=wrong):
                pdf = _make_alignment_pdf(align, **geo)
                rules = self._rules_for(wrong, geo)
                units = self._units_for(pdf, rules)
                stats = CategoryStats()
                collector = IssueCollector()
                _check_alignment(units, rules, stats, collector)
                self.assertIn("alignment", collector.items, msg=f"{align} vs rule {wrong}")
                locations = collector.items["alignment"]["locations"]
                self.assertGreaterEqual(len(locations), 1)
                loc = locations[0]
                self.assertIn("page_index", loc)
                self.assertEqual(loc["page_index"], 0)
                self.assertIn("bbox", loc)
                self.assertEqual(len(loc["bbox"]), 4)
                self.assertTrue(loc.get("excerpt"))
                # Highlight must land on body ink inside the page.
                x0, y0, x1, y1 = loc["bbox"]
                self.assertLess(x0, x1)
                self.assertLess(y0, y1)
                self.assertGreaterEqual(x0, 0)
                self.assertLessEqual(x1, 612)

    def test_compliant_paragraphs_not_flagged_when_one_is_wrong(self):
        """Mixed page: two matching + one mismatched paragraph → issues only for mismatch."""
        geo = {"page_w": 612.0, "page_h": 792.0, "margin": 72.0, "fontsize": 12.0}
        pdf = _make_alignment_pdf(
            "justify",
            mixed_wrong="left",
            paragraphs=[BODY_A, BODY_B, BODY_C],
            **geo,
        )
        rules = self._rules_for("justify", geo)
        units = self._units_for(pdf, rules)
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(units, rules, stats, collector)
        self.assertIn("alignment", collector.items)
        # One issue per mismatched paragraph (not every line).
        self.assertEqual(len(collector.items["alignment"]["locations"]), 1)
        self.assertGreaterEqual(stats.checked, 2)
        self.assertEqual(stats.failed, 1)
        # Compliant justified paragraphs still pass.
        self.assertGreaterEqual(stats.checked - stats.failed, 1)

    def test_unset_and_ignore_remain_silent_on_real_pdfs(self):
        geo = {"page_w": 612.0, "page_h": 792.0, "margin": 72.0, "fontsize": 12.0}
        pdf = _make_alignment_pdf("justify", **geo)
        units = self._units_for(pdf, self._rules_for("justify", geo))
        for raw in (None, "", "IGNORE"):
            stats = CategoryStats()
            collector = IssueCollector()
            rules = {} if raw is None else {"alignment": raw}
            _check_alignment(units, rules, stats, collector)
            self.assertEqual(collector.result(), [])
            self.assertFalse(stats.applicable)
            self.assertEqual(stats.checked, 0)

    def test_run_compliance_scan_alignment_path_no_regression(self):
        """Full scan still scores alignment and leaves other categories runnable."""
        geo = {"page_w": 612.0, "page_h": 792.0, "margin": 72.0, "fontsize": 12.0}
        pdf = _make_alignment_pdf("left", **geo)
        parsed = parse_document(pdf, "pdf")
        result = run_compliance_scan(
            parsed,
            {
                "alignment": "left",
                "margins_inches": {"left": 1.0, "right": 1.0},
                "font": {"families": ["Times"], "body_size": 12.0},
                "line_spacing": 1.0,
                "first_line_indent_inches": 0.0,
            },
            tier="free",
        )
        scoring = result["scoring"]
        self.assertIn("units", scoring)
        self.assertEqual(
            scoring["units"]["checked"],
            scoring["units"]["passed"] + scoring["units"]["failed"],
        )
        align_issues = [item for item in result["issues"] if item.get("issue_type") == "alignment"]
        self.assertEqual(align_issues, [])


if __name__ == "__main__":
    unittest.main()

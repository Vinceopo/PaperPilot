"""Follow-up regressions for geometry hardening — no sample-manuscript dependence.

All fixtures are synthetic geometry. Rules and page/column/font sizes vary.
"""

from __future__ import annotations

import unittest

from app.compliance import (
    CategoryStats,
    IssueCollector,
    _check_alignment,
    _classify_block_alignment,
    _pdf_alignment,
)
from app.indent_check import check_pdf_indentation, geometry_hardening_enabled
from app.scoring import build_scoring_payload, validate_scoring
from tests.test_alignment_and_single_char_font import (
    _constant_gap_spans,
    _stretched_gap_spans,
)


def _unit(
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
    page_height: float = 792.0,
    size: float = 12.0,
    role: str = "body",
    spacing: str | None = None,
):
    font = "TimesNewRomanPSMT"
    spans = None
    if spacing == "left":
        spans = _constant_gap_spans(
            text, x0=x0, y0=y0, size=size, font=font, gap=max(2.0, 0.25 * size)
        )
        if spans and x1 is None:
            x1 = float(spans[-1]["bbox"][2])
    elif spacing == "justify":
        right = x1 if x1 is not None else float(column[1])
        spans = _stretched_gap_spans(text, x0=x0, x1=right, y0=y0, size=size, font=font)
        x1 = right
    right = x1 if x1 is not None else min(column[1] - 4.0, x0 + max(60.0, 5.8 * len(text)))
    bbox = [x0, y0, right, y0 + size + 2.0]
    if spans is None:
        spans = [{"text": text, "bbox": list(bbox), "size": size, "font": font}]
    return {
        "text": text,
        "role": role,
        "source": "body",
        "page_index": page,
        "line_index": line,
        "paragraph_index": para,
        "bbox": bbox,
        "page_width": page_width,
        "page_height": page_height,
        "column": column,
        "spans": spans,
        "formatting": {},
        "dominant_size": size,
        "alignment": _pdf_alignment(bbox, column, font_size=size),
    }


def _indent_loc(unit, category):
    return {
        "section": category,
        "page": int(unit.get("page_index") or 0) + 1,
        "line": int(unit.get("line_index") or 0) + 1,
        "excerpt": " ".join(str(unit.get("text") or "").split())[:100],
        "bbox": list(unit.get("bbox") or []),
        "page_index": unit.get("page_index"),
        "line_index": unit.get("line_index"),
    }


def _run_indent(units, rules):
    stats = CategoryStats()
    collector = IssueCollector()
    check_pdf_indentation(units, rules, stats, collector, unit_location_fn=_indent_loc)
    return stats, collector


def _undetermined_share(stats: CategoryStats) -> float:
    checked = int(stats.checked or 0)
    undetermined = int(getattr(stats, "undetermined", 0) or 0)
    denom = checked + undetermined
    return (undetermined / denom) if denom else 0.0


class OverSkippingShortBodyTests(unittest.TestCase):
    """Ordinary short body lines must stay evaluated (not undetermined)."""

    def test_short_left_body_lines_not_undetermined(self):
        self.assertTrue(geometry_hardening_enabled())
        column = (72.0, 540.0)
        # Left-aligned body with a shorter opening line still joins a full continuation
        # (opening meets enough of the measure that it is not a paragraph break alone).
        units = [
            _unit(
                "Short left body opening without the required indent on this page fills more.",
                line=0,
                x0=72.0,
                x1=500.0,
                y0=120.0,
                column=column,
            ),
            _unit(
                "Continuation stays flush left so first-line indent can be measured here.",
                line=1,
                x0=72.0,
                x1=520.0,
                y0=138.0,
                column=column,
            ),
            # Explicitly short last visual row — must not flip the paragraph to undetermined.
            _unit(
                "Brief end.",
                line=2,
                x0=72.0,
                x1=140.0,
                y0=156.0,
                column=column,
            ),
        ]
        stats, collector = _run_indent(units, {"first_line_indent_inches": 0.5})
        self.assertEqual(getattr(stats, "undetermined", 0), 0, "short left body must not be undetermined")
        self.assertGreaterEqual(stats.checked, 1)
        self.assertIn("first_line_indent", {issue["issue_type"] for issue in collector.result()})
        share = _undetermined_share(stats)
        self.assertLessEqual(share, 0.25, f"undetermined share too high: {share:.2f}")

    def test_short_justified_block_stays_classified(self):
        column = (90.0, 500.0)
        lines = [
            _unit(
                "Justified short block line one meets the right margin of this column.",
                line=0,
                x0=90.0,
                x1=500.0,
                y0=120.0,
                column=column,
                size=11.0,
                spacing="justify",
            ),
            _unit(
                "Justified short block line two also meets the right margin edge here.",
                line=1,
                x0=90.0,
                x1=499.0,
                y0=136.0,
                column=column,
                size=11.0,
                spacing="justify",
            ),
            _unit(
                "Short end.",
                line=2,
                x0=90.0,
                y0=152.0,
                column=column,
                size=11.0,
                spacing="left",
            ),
        ]
        self.assertEqual(_classify_block_alignment(lines[:-1]), "justify")
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertGreaterEqual(stats.checked, 1)
        self.assertEqual(stats.failed, 0)
        share = _undetermined_share(stats)
        self.assertLessEqual(share, 0.25, f"undetermined share too high: {share:.2f}")


class VariedGeometryGateTests(unittest.TestCase):
    """Same gates under two different rule sets / page geometries."""

    def test_centered_title_gate_two_rule_sets_and_page_sizes(self):
        cases = [
            # Letter, 1" margins, 0.5" indent rule
            {
                "page_w": 612.0,
                "col": (72.0, 540.0),
                "rules": {"first_line_indent_inches": 0.5},
                "size": 12.0,
            },
            # A4-ish wider column, 0" indent rule (none), smaller font
            {
                "page_w": 595.0,
                "col": (56.0, 539.0),
                "rules": {"first_line_indent_inches": 0.0, "indent_type": "none"},
                "size": 10.0,
            },
        ]
        for case in cases:
            col = case["col"]
            mid = (col[0] + col[1]) / 2.0
            title = "Appendix Research Instrument Title Line"
            title_w = max(70.0, len(title) * (case["size"] * 0.45))
            x0 = mid - title_w / 2.0
            units = [
                _unit(
                    title,
                    x0=x0,
                    x1=x0 + title_w,
                    y0=100.0,
                    column=col,
                    page_width=case["page_w"],
                    size=case["size"],
                ),
                _unit(
                    "Body sentence continues after the centered display title on this page.",
                    x0=col[0],
                    x1=col[1] - 20.0,
                    y0=118.0,
                    column=col,
                    page_width=case["page_w"],
                    size=case["size"],
                    line=1,
                ),
                _unit(
                    "Second body line stays flush so any false indent would be measured here.",
                    x0=col[0],
                    x1=col[1] - 10.0,
                    y0=134.0,
                    column=col,
                    page_width=case["page_w"],
                    size=case["size"],
                    line=2,
                ),
            ]
            stats, collector = _run_indent(units, case["rules"])
            excerpts = " ".join(
                (loc.get("excerpt") or "")
                for issue in collector.result()
                for loc in issue.get("locations") or []
            ).lower()
            self.assertNotIn("appendix", excerpts, msg=case)
            share = _undetermined_share(stats)
            self.assertLessEqual(share, 0.5, f"undetermined share {share:.2f} for {case}")

    def test_label_field_gate_two_indent_rules(self):
        for expected in (0.5, 1.0):
            col = (72.0, 540.0)
            units = [
                _unit(
                    "Prior body sentence establishes structure before the field block starts.",
                    x0=col[0] + expected * 72.0,
                    x1=col[1] - 40.0,
                    y0=80.0,
                    column=col,
                    line=0,
                ),
                _unit(
                    "That prior sentence continues flush left above the short field rows.",
                    x0=col[0],
                    x1=col[0] + 260.0,
                    y0=96.0,
                    column=col,
                    line=1,
                ),
                _unit("FieldOne: Sample value alpha", x0=col[0], x1=col[0] + 240.0, y0=160.0, column=col, line=2),
                _unit("FieldTwo: Sample value beta", x0=col[0], x1=col[0] + 240.0, y0=176.0, column=col, line=3),
                _unit("Stub without colon marker", x0=col[0], x1=col[0] + 240.0, y0=192.0, column=col, line=4),
                _unit("FieldThree: Sample value gamma", x0=col[0], x1=col[0] + 240.0, y0=208.0, column=col, line=5),
                _unit("FieldFour: Sample value delta", x0=col[0], x1=col[0] + 240.0, y0=224.0, column=col, line=6),
            ]
            stats, collector = _run_indent(units, {"first_line_indent_inches": expected})
            excerpts = " ".join(
                (loc.get("excerpt") or "")
                for issue in collector.result()
                for loc in issue.get("locations") or []
            ).lower()
            self.assertNotIn("fieldone", excerpts)
            self.assertNotIn("fieldtwo", excerpts)
            share = _undetermined_share(stats)
            self.assertLessEqual(share, 0.5, f"undetermined share {share:.2f} @ {expected}")

    def test_alignment_left_and_justify_two_columns(self):
        geometries = [
            {"col": (72.0, 540.0), "size": 12.0},
            {"col": (48.0, 420.0), "size": 10.0},
        ]
        for geo in geometries:
            col = geo["col"]
            size = geo["size"]
            left_lines = [
                _unit(
                    "Left ragged body line one with enough words for alignment evidence across pages.",
                    x0=col[0],
                    y0=120.0,
                    column=col,
                    size=size,
                    line=0,
                    spacing="left",
                ),
                _unit(
                    "Left ragged body line two ends earlier.",
                    x0=col[0],
                    y0=138.0,
                    column=col,
                    size=size,
                    line=1,
                    spacing="left",
                ),
                _unit(
                    "Shorter still.",
                    x0=col[0],
                    y0=156.0,
                    column=col,
                    size=size,
                    line=2,
                    spacing="left",
                ),
                _unit(
                    "End.",
                    x0=col[0],
                    y0=174.0,
                    column=col,
                    size=size,
                    line=3,
                    spacing="left",
                ),
            ]
            self.assertEqual(_classify_block_alignment(left_lines[:-1]), "left", msg=geo)
            stats = CategoryStats()
            collector = IssueCollector()
            _check_alignment(left_lines, {"alignment": "left"}, stats, collector)
            self.assertEqual(collector.result(), [])
            self.assertEqual(stats.failed, 0)

            just_lines = [
                _unit(
                    "Justify body line one stretches to the column right edge for evidence.",
                    x0=col[0],
                    x1=col[1],
                    y0=120.0,
                    column=col,
                    size=size,
                    line=0,
                    spacing="justify",
                ),
                _unit(
                    "Justify body line two also meets the column right edge with slight jitter.",
                    x0=col[0],
                    x1=col[1] - 2.0,
                    y0=138.0,
                    column=col,
                    size=size,
                    line=1,
                    spacing="justify",
                ),
                _unit(
                    "Justify body line three remains near the right margin for the block.",
                    x0=col[0],
                    x1=col[1] - 1.0,
                    y0=156.0,
                    column=col,
                    size=size,
                    line=2,
                    spacing="justify",
                ),
                _unit(
                    "End.",
                    x0=col[0],
                    y0=174.0,
                    column=col,
                    size=size,
                    line=3,
                    spacing="left",
                ),
            ]
            self.assertEqual(_classify_block_alignment(just_lines[:-1]), "justify", msg=geo)
            stats_j = CategoryStats()
            collector_j = IssueCollector()
            _check_alignment(just_lines, {"alignment": "justify"}, stats_j, collector_j)
            self.assertEqual(collector_j.result(), [])
            self.assertEqual(stats_j.failed, 0)

    def test_reverse_real_indented_title_case_body_still_flagged(self):
        col = (72.0, 540.0)
        units = [
            _unit(
                "Students Examine How Formatting Rules Affect Manuscript Quality Over Time Periods.",
                x0=col[0],
                x1=col[1] - 20.0,
                y0=120.0,
                column=col,
            ),
            _unit(
                "Continuation of that body paragraph stays flush left without a required indent.",
                x0=col[0],
                x1=col[1] - 10.0,
                y0=136.0,
                column=col,
                line=1,
            ),
        ]
        stats, collector = _run_indent(units, {"first_line_indent_inches": 0.5})
        self.assertGreaterEqual(stats.failed, 1)
        self.assertIn("first_line_indent", {issue["issue_type"] for issue in collector.result()})

    def test_reverse_note_prose_colon_still_checked(self):
        col = (72.0, 540.0)
        units = [
            _unit(
                "Note: The following results show a clear difference across the measured cohorts.",
                x0=col[0],
                x1=col[1] - 30.0,
                y0=120.0,
                column=col,
            ),
            _unit(
                "Continuation of that body paragraph stays flush left without a required indent.",
                x0=col[0],
                x1=col[1] - 10.0,
                y0=136.0,
                column=col,
                line=1,
            ),
        ]
        stats, collector = _run_indent(units, {"first_line_indent_inches": 0.5})
        self.assertGreaterEqual(stats.failed, 1)
        self.assertIn("first_line_indent", {issue["issue_type"] for issue in collector.result()})


class UndeterminedInvariantTests(unittest.TestCase):
    def test_scoring_invariants_with_undetermined_units(self):
        stats = {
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
        stats["Alignment"].applicable = True
        stats["Alignment"].observe(True)
        stats["Alignment"].observe(True)
        stats["Alignment"].observe(False)
        stats["Alignment"].observe_undetermined(4)
        stats["Indentation"].applicable = True
        stats["Indentation"].observe(True)
        stats["Indentation"].observe_undetermined(2)

        # One issue occurrence for the single failed alignment unit.
        issues = [
            {
                "issue_type": "alignment",
                "severity": "moderate",
                "category": "Alignment",
                "count": 1,
                "locations": [{"section": "Alignment"}],
            }
        ]
        payload = build_scoring_payload(stats, issues)
        scoring = payload["scoring"]
        consistency = validate_scoring(scoring)
        self.assertTrue(consistency["ok"], consistency["errors"])

        units = scoring["units"]
        self.assertEqual(units["checked"], units["passed"] + units["failed"])
        self.assertEqual(units["undetermined"], 6)
        # Undetermined outside checked/pass/fail.
        self.assertEqual(units["checked"], 4)  # 3 align + 1 indent
        self.assertEqual(units["failed"], 1)
        self.assertEqual(units["passed"], 3)

        align = next(item for item in scoring["categories"] if item["category"] == "Alignment")
        self.assertEqual(align["units_checked"], align["units_passed"] + align["units_failed"])
        self.assertEqual(align["units_undetermined"], 4)
        self.assertEqual(align["units_checked"], 3)
        # Issue occurrences track the failed unit count for this synthetic case.
        self.assertEqual(align["issue_occurrences"], 1)
        self.assertEqual(align["units_failed"], 1)

        indent = next(item for item in scoring["categories"] if item["category"] == "Indentation")
        self.assertEqual(indent["units_undetermined"], 2)
        self.assertEqual(indent["units_checked"], indent["units_passed"] + indent["units_failed"])

    def test_thin_alignment_undetermined_outside_checked(self):
        column = (72.0, 540.0)
        lines = [
            _unit(
                "Only two visual lines make confidence too thin for alignment.",
                line=0,
                x0=72.0,
                x1=500.0,
                y0=120.0,
                column=column,
            ),
            _unit("Short end.", line=1, x0=72.0, x1=180.0, y0=138.0, column=column),
        ]
        stats = CategoryStats()
        collector = IssueCollector()
        _check_alignment(lines, {"alignment": "justify"}, stats, collector)
        self.assertEqual(collector.result(), [])
        self.assertEqual(stats.checked, 0)
        self.assertEqual(stats.failed, 0)
        self.assertGreaterEqual(stats.undetermined, 1)
        self.assertEqual(stats.checked, stats.failed + (stats.checked - stats.failed))


class UndeterminedShareReportTests(unittest.TestCase):
    """Collect undetermined shares for the follow-up fixtures (flag if unusually high)."""

    def test_report_shares_across_fixtures(self):
        report = []

        def record(label, stats):
            share = _undetermined_share(stats)
            report.append((label, stats.checked, getattr(stats, "undetermined", 0), share))
            # Unusually high: more undetermined than checked when anything was eligible.
            if stats.checked > 0:
                self.assertLessEqual(share, 0.5, f"{label}: undetermined share {share:.2f}")

        col = (72.0, 540.0)
        short_left = [
            _unit("Short left body opening without the required indent on this page.", x0=72, x1=380, y0=120, column=col),
            _unit("Continuation stays flush left so first-line indent can be measured here.", x0=72, x1=500, y0=138, column=col, line=1),
        ]
        s, _ = _run_indent(short_left, {"first_line_indent_inches": 0.5})
        record("short_left_indent", s)

        thin = [
            _unit("Only two visual lines make confidence too thin for alignment.", x0=72, x1=500, y0=120, column=col),
            _unit("Short end.", x0=72, x1=180, y0=138, column=col, line=1),
        ]
        st = CategoryStats()
        _check_alignment(thin, {"alignment": "justify"}, st, IssueCollector())
        record("thin_align", st)
        # Thin case may be 100% undetermined with 0 checked — that is expected, not over-skip of body.
        self.assertEqual(st.checked, 0)

        # Print for the finish report (unittest captures stdout).
        print("UNDETERMINED_SHARE_REPORT", report)


if __name__ == "__main__":
    unittest.main()

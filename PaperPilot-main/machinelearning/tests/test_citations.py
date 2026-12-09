"""Unit tests for deterministic citation marker checks."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.compliance import (
    IssueCollector,
    _check_citations,
    _citation_marker_families,
    _expected_citation_families,
)


def _unit(text: str, page_index: int = 0, line_index: int = 0, role: str = "body") -> dict:
    return {
        "text": text,
        "page_index": page_index,
        "line_index": line_index,
        "role": role,
        "source": "body",
    }


def _run(units: list[dict], style: str | None) -> list[dict]:
    collector = IssueCollector()
    text = "\n".join(unit["text"] for unit in units)
    rules = {"citation_style": style} if style else {}
    with patch("app.citation_ml.classify_citation", return_value=None):
        _check_citations(units, text, rules, collector)
    return collector.result()


class CitationFamilyHelpersTests(unittest.TestCase):
    def test_expected_families(self):
        self.assertEqual(_expected_citation_families("APA"), {"apa"})
        self.assertEqual(_expected_citation_families("MLA"), {"mla"})
        self.assertEqual(_expected_citation_families("IEEE"), {"numeric"})
        self.assertEqual(_expected_citation_families("VANCOUVER"), {"numeric"})
        self.assertEqual(_expected_citation_families(""), set())

    def test_marker_families(self):
        self.assertEqual(_citation_marker_families("See (Smith, 2020)."), {"apa"})
        self.assertEqual(_citation_marker_families("See (Smith 45)."), {"mla"})
        self.assertEqual(_citation_marker_families("See [1] and [2-3]."), {"numeric"})
        self.assertEqual(
            _citation_marker_families("Mix (Smith, 2020) and [1]."),
            {"apa", "numeric"},
        )


class CitationCheckTests(unittest.TestCase):
    def test_skips_when_style_unset(self):
        units = [
            _unit("Mostly fine (Smith, 2020)."),
            _unit("But also wrong [1].", line_index=1),
        ]
        issues = _run(units, None)
        self.assertEqual(issues, [])

    def test_clean_apa_stays_clean(self):
        units = [
            _unit("Prior work shows gains (Smith, 2020)."),
            _unit("Others agree (Lee & Park, 2019).", line_index=1),
            _unit("Recent surveys are clear (Ng et al., 2021).", line_index=2),
        ]
        issues = _run(units, "APA")
        self.assertEqual(issues, [])

    def test_minority_ieee_in_apa_doc_flags(self):
        units = [
            _unit("Prior work shows gains (Smith, 2020)."),
            _unit("Others agree (Lee & Park, 2019).", line_index=1),
            _unit("One line uses brackets [1].", line_index=2),
        ]
        issues = _run(units, "APA")
        citation = [item for item in issues if item["issue_type"] == "citation_format"]
        self.assertEqual(len(citation), 1)
        self.assertEqual(citation[0]["count"], 1)
        self.assertEqual(citation[0]["locations"][0]["line"], 3)

    def test_mla_only_vs_apa_flags(self):
        units = [
            _unit("Shakespeare noted this early (Smith 45)."),
            _unit("Later critics disagree (Lee 12).", line_index=1),
        ]
        issues = _run(units, "APA")
        citation = [item for item in issues if item["issue_type"] == "citation_format"]
        self.assertEqual(len(citation), 1)
        self.assertEqual(citation[0]["count"], 2)

    def test_apa_markers_in_mla_doc_flags(self):
        units = [
            _unit("Correct MLA appears here (Smith 45)."),
            _unit("Wrong APA slips in (Lee, 2019).", line_index=1),
        ]
        issues = _run(units, "MLA")
        citation = [item for item in issues if item["issue_type"] == "citation_format"]
        self.assertEqual(len(citation), 1)
        self.assertEqual(citation[0]["count"], 1)
        self.assertEqual(citation[0]["locations"][0]["line"], 2)

    def test_apa_markers_in_ieee_doc_flags(self):
        units = [
            _unit("Numeric markers are expected [1]."),
            _unit("Author year is wrong here (Smith, 2020).", line_index=1),
        ]
        issues = _run(units, "IEEE")
        citation = [item for item in issues if item["issue_type"] == "citation_format"]
        self.assertEqual(len(citation), 1)
        self.assertEqual(citation[0]["count"], 1)

    def test_clean_ieee_stays_clean(self):
        units = [
            _unit("Earlier results appear in [1]."),
            _unit("Follow-on work is in [2-4].", line_index=1),
        ]
        issues = _run(units, "IEEE")
        self.assertEqual(issues, [])

    def test_reference_list_not_checked_under_mla(self):
        """Bibliography / References entries are ignored; only body in-text markers count."""
        units = [
            _unit("Body prose stays MLA (Smith 45)."),
            _unit("References", line_index=1, role="heading1"),
            _unit(
                "Smith, A. (2020). An APA-shaped bibliography entry that must not be scored.",
                line_index=2,
            ),
            _unit(
                "Lee, B. (2019). Another APA-shaped list entry under a References heading.",
                line_index=3,
            ),
        ]
        issues = _run(units, "MLA")
        self.assertEqual(issues, [])

    def test_reference_list_numeric_markers_ignored_under_apa(self):
        """IEEE-style [n] numbering inside References must not flag an APA body."""
        units = [
            _unit("Prior work shows gains (Smith, 2020)."),
            _unit("References", line_index=1, role="heading1"),
            _unit("[1] Smith, A., Title of the paper, Journal Name, 2020.", line_index=2),
            _unit("[2] Lee, B., Another listed work, Conf. Proc., 2019.", line_index=3),
        ]
        issues = _run(units, "APA")
        self.assertEqual(issues, [])

    def test_body_wrong_marker_still_flags_with_references_present(self):
        """Skipping the list must not hide a real wrong in-text marker in the body."""
        units = [
            _unit("Body wrongly uses brackets [1]."),
            _unit("References", line_index=1, role="heading1"),
            _unit("Smith, A. (2020). Bibliography entry ignored by citation checks.", line_index=2),
        ]
        issues = _run(units, "APA")
        citation = [item for item in issues if item["issue_type"] == "citation_format"]
        self.assertEqual(len(citation), 1)
        self.assertEqual(citation[0]["count"], 1)
        self.assertEqual(citation[0]["locations"][0]["line"], 1)

    def test_references_only_document_not_scored(self):
        """A References section with no body in-text markers leaves Citations inactive."""
        from app.compliance import CategoryStats

        units = [
            _unit("References", role="heading1"),
            _unit("Smith, A. (2020). Only a bibliography entry appears here.", line_index=1),
        ]
        collector = IssueCollector()
        stats = CategoryStats()
        with patch("app.citation_ml.classify_citation", return_value=None):
            _check_citations(
                units,
                "\n".join(u["text"] for u in units),
                {"citation_style": "APA"},
                collector,
                stats,
            )
        self.assertEqual(collector.result(), [])
        self.assertFalse(stats.applicable)


if __name__ == "__main__":
    unittest.main()

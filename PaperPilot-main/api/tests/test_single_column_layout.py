"""Reject multi-column page layouts for Format Mechanics and Manuscript uploads."""

from __future__ import annotations

import io
import unittest

import fitz
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.documents import (
    MULTI_COLUMN_MESSAGE,
    DocumentError,
    assert_single_column_document,
    parse_document,
    probe_document,
)


def _single_column_pdf() -> bytes:
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    y = 72
    for index in range(14):
        page.insert_text((72, y), f"Single column body line number {index + 1} continues here.")
        y += 18
    data = document.tobytes()
    document.close()
    return data


def _indented_single_column_pdf() -> bytes:
    """Body with first-line indents — must stay accepted as single column."""
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    y = 72.0
    for index in range(12):
        x = 108.0 if index % 4 == 0 else 72.0  # ~0.5" indent on paragraph starts
        page.insert_text((x, y), f"Indented manuscript body line {index + 1} with prose text.")
        y += 16
    data = document.tobytes()
    document.close()
    return data


def _two_column_pdf() -> bytes:
    """Journal-style side-by-side body columns with a clear gutter."""
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    left = fitz.Rect(48, 72, 280, 720)
    right = fitz.Rect(312, 72, 564, 720)
    left_text = "\n".join(
        f"Left column sentence {index + 1} fills this narrow column of text."
        for index in range(14)
    )
    right_text = "\n".join(
        f"Right column sentence {index + 1} fills this narrow column of text."
        for index in range(14)
    )
    page.insert_textbox(left, left_text, fontsize=10, fontname="helv")
    page.insert_textbox(right, right_text, fontsize=10, fontname="helv")
    data = document.tobytes()
    document.close()
    return data


def _short_two_cluster_pdf() -> bytes:
    """Two x-clusters but too few lines — should NOT count as multi-column body layout."""
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    page.insert_text((54, 72), "TOC entry left A")
    page.insert_text((54, 90), "TOC entry left B")
    page.insert_text((320, 72), "..... 12")
    page.insert_text((320, 90), "..... 14")
    data = document.tobytes()
    document.close()
    return data


def _side_callout_pdf() -> bytes:
    """Full-width body plus a small side note — must stay accepted."""
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    body = fitz.Rect(72, 72, 420, 720)
    note = fitz.Rect(440, 120, 560, 220)
    body_text = "\n".join(
        f"Full width manuscript paragraph line {index + 1} stays single column."
        for index in range(16)
    )
    page.insert_textbox(body, body_text, fontsize=11, fontname="helv")
    page.insert_textbox(note, "Side note A\nSide note B\nSide note C", fontsize=8, fontname="helv")
    data = document.tobytes()
    document.close()
    return data


def _two_column_table_pdf() -> bytes:
    """Row-aligned two-column table — tables must stay accepted."""
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    y = 72.0
    for row in range(20):
        page.insert_text((54, y), f"Left table cell content row {row + 1} value")
        page.insert_text((320, y), f"Right table cell content row {row + 1} value")
        y += 18
    data = document.tobytes()
    document.close()
    return data


def _mechanics_field_value_pdf() -> bytes:
    """Format-mechanics style field/value rows — must stay accepted."""
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    y = 72.0
    page.insert_text((72, y), "FORMAT MECHANICS")
    y += 28
    for index in range(16):
        page.insert_text((72, y), f"Field {index + 1} left label name")
        page.insert_text((340, y), f"Value {index + 1} right side data")
        y += 20
    data = document.tobytes()
    document.close()
    return data


def _blockquote_short_lines_pdf() -> bytes:
    """Body + deeper short quote lines — must stay accepted as single column."""
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    y = 72.0
    for index in range(24):
        x = 72.0 if index % 3 == 0 else 180.0
        page.insert_text((x, y), f"Line number {index} with some words")
        y += 16
    data = document.tobytes()
    document.close()
    return data


def _journal_two_column_with_title_pdf() -> bytes:
    """True two-column journal page with a spanning title — must still reject."""
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    page.insert_text((72, 60), "Journal Article Title That Spans The Full Width Of The Page Area")
    left = fitz.Rect(48, 100, 280, 720)
    right = fitz.Rect(312, 100, 564, 720)
    left_text = "\n".join(
        f"Left column sentence {index + 1} fills this narrow column of text."
        for index in range(14)
    )
    right_text = "\n".join(
        f"Right column sentence {index + 1} fills this narrow column of text."
        for index in range(14)
    )
    page.insert_textbox(left, left_text, fontsize=10, fontname="helv")
    page.insert_textbox(right, right_text, fontsize=10, fontname="helv")
    data = document.tobytes()
    document.close()
    return data


def _acm_like_first_page_pdf() -> bytes:
    """ACM-style first page: full-width title/authors/abstract, then two body columns.

    Must be rejected — spanning chrome above the columns must not hide the layout.
    """
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    y = 54.0
    page.insert_text((72, y), "A LONG FULL WIDTH TITLE FOR AN ACM STYLE ARTICLE ABOUT SYSTEMS")
    y += 28.0
    for index in range(3):
        page.insert_text(
            (72, y),
            f"Author Name {index + 1}, Affiliation Line Details University Campus",
        )
        y += 14.0
    y += 10.0
    abstract = fitz.Rect(72, y, 540, y + 120)
    page.insert_textbox(
        abstract,
        "\n".join(
            f"Abstract sentence number {index + 1} continuing with enough words."
            for index in range(8)
        ),
        fontsize=9,
        fontname="helv",
    )
    y = abstract.y1 + 20.0
    left = fitz.Rect(54, y, 286, 760)
    right = fitz.Rect(312, y, 558, 760)
    page.insert_textbox(
        left,
        "\n".join(
            f"Left body column line {index + 1} with journal prose content here."
            for index in range(18)
        ),
        fontsize=9,
        fontname="helv",
    )
    page.insert_textbox(
        right,
        "\n".join(
            f"Right body column line {index + 1} with journal prose content here."
            for index in range(18)
        ),
        fontsize=9,
        fontname="helv",
    )
    data = document.tobytes()
    document.close()
    return data


def _docx_bytes(*, columns: int = 1, explicit_col_children: bool = True) -> bytes:
    document = Document()
    document.add_paragraph("Format mechanics sample body text for column layout tests.")
    if columns > 1:
        sect_pr = document.sections[0]._sectPr
        cols = sect_pr.find(qn("w:cols"))
        if cols is None:
            cols = OxmlElement("w:cols")
            sect_pr.append(cols)
        cols.set(qn("w:num"), str(columns))
        # Clear any prior col children, then optionally add explicit definitions.
        for child in list(cols.findall(qn("w:col"))):
            cols.remove(child)
        if explicit_col_children:
            for _ in range(columns):
                col = OxmlElement("w:col")
                col.set(qn("w:w"), "4500")
                col.set(qn("w:space"), "360")
                cols.append(col)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class SingleColumnLayoutTests(unittest.TestCase):
    def test_single_column_pdf_is_accepted(self):
        data = _single_column_pdf()
        assert_single_column_document(data, "pdf")
        parsed = parse_document(data, "pdf")
        self.assertTrue(parsed.get("pages"))
        probed = probe_document(data, "pdf")
        self.assertIn("Single column", probed.get("text") or "")

    def test_indented_single_column_pdf_is_accepted(self):
        data = _indented_single_column_pdf()
        assert_single_column_document(data, "pdf")
        parse_document(data, "pdf")
        probe_document(data, "pdf")

    def test_side_callout_is_not_rejected(self):
        data = _side_callout_pdf()
        assert_single_column_document(data, "pdf")
        parse_document(data, "pdf")

    def test_two_column_table_is_not_rejected(self):
        data = _two_column_table_pdf()
        assert_single_column_document(data, "pdf")
        parse_document(data, "pdf")
        probe_document(data, "pdf")

    def test_mechanics_field_value_rows_are_not_rejected(self):
        data = _mechanics_field_value_pdf()
        assert_single_column_document(data, "pdf")
        parse_document(data, "pdf")

    def test_blockquote_short_lines_are_not_rejected(self):
        data = _blockquote_short_lines_pdf()
        assert_single_column_document(data, "pdf")
        parse_document(data, "pdf")

    def test_two_column_pdf_is_rejected_on_parse_and_probe(self):
        data = _two_column_pdf()
        with self.assertRaises(DocumentError) as raised:
            assert_single_column_document(data, "pdf")
        self.assertIn("Multi-column", str(raised.exception))

        with self.assertRaises(DocumentError) as raised_parse:
            parse_document(data, "pdf")
        self.assertEqual(str(raised_parse.exception), MULTI_COLUMN_MESSAGE)

        with self.assertRaises(DocumentError) as raised_probe:
            probe_document(data, "pdf")
        self.assertEqual(str(raised_probe.exception), MULTI_COLUMN_MESSAGE)

    def test_journal_two_column_with_title_is_rejected(self):
        data = _journal_two_column_with_title_pdf()
        with self.assertRaises(DocumentError) as raised:
            assert_single_column_document(data, "pdf")
        self.assertEqual(str(raised.exception), MULTI_COLUMN_MESSAGE)

    def test_acm_like_first_page_with_abstract_is_rejected(self):
        data = _acm_like_first_page_pdf()
        with self.assertRaises(DocumentError) as raised:
            assert_single_column_document(data, "pdf")
        self.assertEqual(str(raised.exception), MULTI_COLUMN_MESSAGE)
        with self.assertRaises(DocumentError) as raised_probe:
            probe_document(data, "pdf")
        self.assertEqual(str(raised_probe.exception), MULTI_COLUMN_MESSAGE)

    def test_short_side_clusters_are_not_rejected(self):
        data = _short_two_cluster_pdf()
        assert_single_column_document(data, "pdf")
        parse_document(data, "pdf")
        probe_document(data, "pdf")

    def test_single_column_docx_is_accepted(self):
        data = _docx_bytes(columns=1)
        assert_single_column_document(data, "docx")
        parse_document(data, "docx")
        probe_document(data, "docx")

    def test_two_column_docx_is_rejected(self):
        data = _docx_bytes(columns=2)
        with self.assertRaises(DocumentError) as raised:
            assert_single_column_document(data, "docx")
        self.assertEqual(str(raised.exception), MULTI_COLUMN_MESSAGE)

        with self.assertRaises(DocumentError):
            parse_document(data, "docx")
        with self.assertRaises(DocumentError):
            probe_document(data, "docx")

    def test_docx_num_only_columns_without_col_children_is_rejected(self):
        """ACM-style templates often set w:num without nested w:col children.

        DocumentError subclasses ValueError — the old except ValueError swallowed
        the reject when only w:num was present (pubform.docx / SIG templates).
        """
        data = _docx_bytes(columns=2, explicit_col_children=False)
        with self.assertRaises(DocumentError) as raised:
            assert_single_column_document(data, "docx")
        self.assertEqual(str(raised.exception), MULTI_COLUMN_MESSAGE)
        with self.assertRaises(DocumentError):
            probe_document(data, "docx")
        with self.assertRaises(DocumentError):
            parse_document(data, "docx")


if __name__ == "__main__":
    unittest.main()

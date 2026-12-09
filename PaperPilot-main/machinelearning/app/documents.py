from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from pathlib import Path

import fitz
from docx import Document
from docx.document import Document as DocxDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.shared import Inches, Length, Pt, RGBColor
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from app.mechanics_options import (
    FONT_SIZE_KEYS,
    MAX_HEADING_LEVELS,
    CHAPTER_FIRST_HIDDEN,
    PAGE_NO_NUMBERS,
    PRELIM_ROMAN,
    TITLE_HIDDEN_COUNTED,
    WORD_SPACING_TWO,
    canonical_body_numbering,
    canonical_chapter_first_page,
    canonical_chapter_markers,
    canonical_landscape_pages,
    canonical_page_position,
    canonical_preliminary_style,
    canonical_title_page,
    canonical_word_spacing,
    heading_style_from_text,
    normalize_heading_styles,
    normalize_pagination_rules,
    page_number_only,
    page_position_parts,
    pagination_omits_all_numbers,
    alignment_page_overrides_for_storage,
    parse_alignment_page_overrides,
    rule_unset,
)


class DocumentError(ValueError):
    pass


MULTI_COLUMN_MESSAGE = (
    "Multi-column layouts are not supported. Upload a single-column document."
)
# Horizontal gap (pt) between body column left edges — above deep block quotes (~1").
_COLUMN_SEPARATION_PT = 90.0
# Minimum prose lines in each flowing column (avoids short TOC/callout/table stubs).
_COLUMN_MIN_LINES = 8
# Absolute and relative vertical overlap required between the two column clusters.
_COLUMN_Y_OVERLAP_PT = 100.0
_COLUMN_Y_OVERLAP_PAGE_SHARE = 0.18
# Journal body columns sit in a mid-width band; labels/forms are narrower, full prose wider.
_COLUMN_MIN_WIDTH_PAGE_SHARE = 0.26
_COLUMN_MAX_WIDTH_PAGE_SHARE = 0.52
# Require a visible gutter between the two column x-ranges (pt).
_COLUMN_MIN_GUTTER_PT = 14.0
# Ignore header/footer bands when clustering (pt from page edges).
_COLUMN_EDGE_BAND_PT = 56.0
# Ignore tiny labels (page numbers, lone markers) when clustering.
_COLUMN_MIN_LINE_WIDTH_PT = 36.0
# Column line-count balance: neither side may be a tiny satellite next to body text.
_COLUMN_COUNT_RATIO_MAX = 3.5
# Median column widths should be similar for true dual body columns.
_COLUMN_WIDTH_RATIO_MAX = 1.7
# Each column must cover a real vertical run of the page (not a short inset).
_COLUMN_MIN_SPAN_PAGE_SHARE = 0.28
# Most body lines on the page should belong to the two column clusters.
_COLUMN_MIN_PARTICIPATION = 0.55
# Row-aligned left/right partners are usually tables/forms/callouts, not flowing columns.
_COLUMN_ROW_PAIR_MAX = 0.82
# When baselines do align, a wide empty middle still means table/form — not journal columns.
# Journal gutters stay tight; Word/PDF dual columns may share leading across both sides.
_COLUMN_TABLE_GUTTER_PT = 55.0
_COLUMN_TABLE_GUTTER_PAGE_SHARE = 0.09
# Left-edge membership band around a column mode (pt).
_COLUMN_ASSIGN_TOL_PT = 40.0
# Probe may skip deep pages; still scan enough body to catch journal layouts.
_COLUMN_PROBE_MAX_PAGES = 8


def validate_document(filename: str, data: bytes, max_bytes: int) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix not in {".pdf", ".docx"}:
        raise DocumentError("Only .pdf and .docx files are supported.")
    if not data:
        raise DocumentError("The uploaded file is empty.")
    if len(data) > max_bytes:
        mb = max_bytes / (1024 * 1024)
        label = f"{int(mb)}" if float(mb).is_integer() else f"{mb:g}"
        raise DocumentError(f"The uploaded file exceeds the {label} MB limit for your plan.")
    if suffix == ".pdf":
        if not data[:1024].lstrip().startswith(b"%PDF-"):
            raise DocumentError("The file extension is .pdf but its signature is not a PDF.")
        return "pdf"
    if not data.startswith(b"PK\x03\x04"):
        raise DocumentError("The file extension is .docx but its signature is not a ZIP container.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            names = set(package.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise DocumentError("The uploaded ZIP container is not a valid DOCX document.")
    except zipfile.BadZipFile as exc:
        raise DocumentError("The uploaded DOCX container is corrupt.") from exc
    return "docx"


def parse_document(data: bytes, file_type: str, on_progress=None) -> dict:
    try:
        # PDF: column guard runs inside _parse_pdf on the same get_text pass
        # (avoids a second full-document walk on large Pro manuscripts).
        if file_type == "pdf":
            return _parse_pdf(data, on_progress=on_progress, check_columns=True)
        assert_single_column_document(data, file_type)
        if on_progress:
            on_progress(0, 1)
        parsed = _parse_docx(data)
        if on_progress:
            on_progress(1, 1)
        return parsed
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("The document could not be parsed.") from exc


def is_deferred_parse(parsed: dict | None) -> bool:
    """True when create stored a probe stub instead of a full layout tree."""
    if not isinstance(parsed, dict):
        return True
    meta = parsed.get("metadata") if isinstance(parsed.get("metadata"), dict) else {}
    if str(meta.get("parse_status") or "").strip().lower() == "deferred":
        return True
    # Full PDF / DOCX parses always carry pages or paragraphs.
    return not (parsed.get("pages") or parsed.get("paragraphs"))


def assert_single_column_document(
    data: bytes,
    file_type: str,
    *,
    max_pages: int | None = None,
) -> None:
    """Reject side-by-side body columns (journal / newspaper layout).

    Tables with multiple cells are allowed; only true multi-column page layout
    is blocked for Format Mechanics and Manuscript uploads.
    """
    kind = (file_type or "").strip().lower()
    if kind == "pdf":
        _assert_pdf_single_column(data, max_pages=max_pages)
        return
    if kind == "docx":
        _assert_docx_single_column(data)
        return


def _assert_docx_single_column(data: bytes) -> None:
    document = Document(io.BytesIO(data))
    for section in document.sections:
        cols = section._sectPr.find(qn("w:cols"))
        if cols is None:
            continue
        num_raw = cols.get(qn("w:num"))
        if num_raw is not None:
            # Parse width only here — DocumentError subclasses ValueError, so a
            # broad except ValueError would swallow the multi-column reject.
            try:
                num = int(num_raw)
            except (TypeError, ValueError):
                num = None
            if num is not None and num > 1:
                raise DocumentError(MULTI_COLUMN_MESSAGE)
        # Explicit per-column definitions (Word sometimes omits w:num).
        if len(cols.findall(qn("w:col"))) > 1:
            raise DocumentError(MULTI_COLUMN_MESSAGE)


def _assert_pdf_single_column(data: bytes, *, max_pages: int | None = None) -> None:
    with fitz.open(stream=data, filetype="pdf") as document:
        if document.needs_pass:
            raise DocumentError("Password-protected PDFs are not supported.")
        page_count = int(document.page_count or 0)
        if page_count <= 0:
            return
        if max_pages is None:
            limit = page_count
        else:
            limit = min(page_count, max(1, int(max_pages)))
        for page_index in range(limit):
            page = document.load_page(page_index)
            page_width = float(page.rect.width or 0) or 612.0
            page_height = float(page.rect.height or 0) or 792.0
            boxes = _pdf_page_line_boxes(page, page_width=page_width, page_height=page_height)
            if _page_has_side_by_side_columns(boxes, page_width=page_width, page_height=page_height):
                raise DocumentError(MULTI_COLUMN_MESSAGE)


def _pdf_page_line_boxes(
    page,
    *,
    page_width: float | None = None,
    page_height: float | None = None,
    raw: dict | None = None,
) -> list[list[float]]:
    """Collect body text line bboxes from a PyMuPDF page (skip header/footer crumbs).

    Pass ``raw`` from an existing ``page.get_text("dict")`` to avoid a second extract.
    """
    width = float(page_width if page_width is not None else (page.rect.width or 612.0)) or 612.0
    height = float(page_height if page_height is not None else (page.rect.height or 792.0)) or 792.0
    top_cut = _COLUMN_EDGE_BAND_PT
    bottom_cut = max(0.0, height - _COLUMN_EDGE_BAND_PT)
    boxes: list[list[float]] = []
    if raw is None:
        raw = page.get_text("dict", sort=True) or {}
    for block in raw.get("blocks") or []:
        if block.get("type") != 0:
            continue
        for source_line in block.get("lines") or []:
            spans = source_line.get("spans") or []
            text = "".join(str(span.get("text") or "") for span in spans).strip()
            if not text:
                continue
            bbox = source_line.get("bbox") or []
            if len(bbox) < 4:
                continue
            x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
            # Skip header/footer bands and tiny markers (page numbers, lone dots).
            if y1 <= top_cut or y0 >= bottom_cut:
                continue
            if (x1 - x0) < _COLUMN_MIN_LINE_WIDTH_PT:
                continue
            # Full-bleed titles rarely participate in column clustering.
            if (x1 - x0) > 0.85 * width:
                continue
            boxes.append([x0, y0, x1, y1])
    return boxes


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return float((ordered[mid - 1] + ordered[mid]) / 2.0)


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    clamped = min(1.0, max(0.0, float(fraction)))
    index = int(round((len(ordered) - 1) * clamped))
    return float(ordered[index])


def _column_boxes_for_mode(
    boxes: list[list[float]],
    mode: float,
    *,
    tol: float,
    min_width: float,
    max_width: float,
) -> list[list[float]]:
    """Lines whose left edge sits on a column mode and whose width looks like body measure."""
    matched: list[list[float]] = []
    for box in boxes:
        if abs(float(box[0]) - mode) > tol:
            continue
        width = max(0.0, float(box[2]) - float(box[0]))
        if width < min_width or width > max_width:
            continue
        matched.append(box)
    return matched


def _modes_form_flowing_columns(
    boxes: list[list[float]],
    left_mode: float,
    right_mode: float,
    *,
    page_width: float,
    page_height: float,
) -> bool:
    """True when two left-edge modes behave like independent journal body columns."""
    width = float(page_width or 612.0) or 612.0
    height = float(page_height or 792.0) or 792.0
    separation = right_mode - left_mode
    if separation < _COLUMN_SEPARATION_PT:
        return False

    tol = min(_COLUMN_ASSIGN_TOL_PT, separation * 0.30)
    min_width = _COLUMN_MIN_WIDTH_PAGE_SHARE * width
    max_width = _COLUMN_MAX_WIDTH_PAGE_SHARE * width
    left_boxes = _column_boxes_for_mode(
        boxes, left_mode, tol=tol, min_width=min_width, max_width=max_width
    )
    right_boxes = _column_boxes_for_mode(
        boxes, right_mode, tol=tol, min_width=min_width, max_width=max_width
    )
    # Drop spanning title/abstract/author lines that cross the gutter into the
    # other column — those destroy gutter math on ACM-style first pages.
    gutter_cut = max(_COLUMN_MIN_GUTTER_PT * 0.5, 8.0)
    left_boxes = [box for box in left_boxes if float(box[2]) <= right_mode - gutter_cut]
    right_boxes = [box for box in right_boxes if float(box[0]) >= left_mode + gutter_cut]
    if len(left_boxes) < _COLUMN_MIN_LINES or len(right_boxes) < _COLUMN_MIN_LINES:
        return False

    # Balance: a skinny sidebar next to body text is not a two-column page.
    ratio = max(len(left_boxes), len(right_boxes)) / max(
        1.0, float(min(len(left_boxes), len(right_boxes)))
    )
    if ratio > _COLUMN_COUNT_RATIO_MAX:
        return False

    left_widths = [max(0.0, box[2] - box[0]) for box in left_boxes]
    right_widths = [max(0.0, box[2] - box[0]) for box in right_boxes]
    median_left = _median(left_widths)
    median_right = _median(right_widths)
    width_ratio = max(median_left, median_right) / max(1.0, min(median_left, median_right))
    if width_ratio > _COLUMN_WIDTH_RATIO_MAX:
        return False

    # Percentile gutter ignores rare outliers that still passed the width band.
    left_right_edge = _percentile([box[2] for box in left_boxes], 0.90)
    right_left_edge = _percentile([box[0] for box in right_boxes], 0.10)
    if (right_left_edge - left_right_edge) < _COLUMN_MIN_GUTTER_PT:
        return False

    ys0 = [box[1] for box in left_boxes]
    ys1 = [box[1] for box in right_boxes]
    span_left = max(ys0) - min(ys0)
    span_right = max(ys1) - min(ys1)
    min_span = _COLUMN_MIN_SPAN_PAGE_SHARE * height
    if span_left < min_span or span_right < min_span:
        return False

    overlap = min(max(ys0), max(ys1)) - max(min(ys0), min(ys1))
    min_overlap = max(_COLUMN_Y_OVERLAP_PT, _COLUMN_Y_OVERLAP_PAGE_SHARE * height)
    if overlap <= min_overlap:
        return False

    # Tables/forms/callouts keep left/right partners on the same baseline.
    # Flowing journal columns usually wrap independently (lower same-y pairing).
    # Some generators keep equal leading across both columns, so high pairing alone
    # is not enough — only treat as table/form when the empty middle is wide.
    paired = 0
    for left_box in left_boxes:
        left_y = float(left_box[1])
        if any(abs(left_y - float(right_box[1])) <= 2.5 for right_box in right_boxes):
            paired += 1
    if (paired / float(len(left_boxes))) >= _COLUMN_ROW_PAIR_MAX:
        gutter = right_left_edge - left_right_edge
        table_gutter = max(_COLUMN_TABLE_GUTTER_PT, _COLUMN_TABLE_GUTTER_PAGE_SHARE * width)
        if gutter > table_gutter:
            return False

    # Score participation only inside the column overlap band so full-width
    # title/abstract chrome above the columns cannot hide a real dual layout.
    band_lo = max(min(ys0), min(ys1)) - 6.0
    band_hi = min(max(ys0), max(ys1)) + 6.0
    region = [box for box in boxes if band_lo <= float(box[1]) <= band_hi]
    if len(region) < _COLUMN_MIN_LINES * 2:
        return False
    participation = (len(left_boxes) + len(right_boxes)) / float(len(region))
    return participation >= _COLUMN_MIN_PARTICIPATION


def _page_has_side_by_side_columns(
    boxes: list[list[float]],
    *,
    page_width: float = 612.0,
    page_height: float = 792.0,
) -> bool:
    """True for journal-style side-by-side body columns.

    Single-column manuscripts must stay accepted, including:
    - first-line / block-quote indents
    - short TOC rows and side callouts
    - two-column tables, field/value forms, and row-aligned comparison boxes
    """
    width = float(page_width or 612.0) or 612.0
    height = float(page_height or 792.0) or 792.0
    if len(boxes) < _COLUMN_MIN_LINES * 2:
        return False

    lefts = [round(box[0] / 4) * 4 for box in boxes]
    mode_counts = Counter(lefts)
    # Need enough repeats to be a real column edge; try several frequent modes.
    min_mode_count = max(4, _COLUMN_MIN_LINES // 2)
    modes = [edge for edge, count in mode_counts.most_common(8) if count >= min_mode_count]
    if len(modes) < 2:
        return False

    for index, first in enumerate(modes):
        for second in modes[index + 1 :]:
            left_mode, right_mode = sorted((first, second))
            if _modes_form_flowing_columns(
                boxes,
                left_mode,
                right_mode,
                page_width=width,
                page_height=height,
            ):
                return True
    return False


def probe_document(data: bytes, file_type: str, *, max_probe_pages: int = 2) -> dict:
    """Fast create-time check: password, page count, extractable text sample.

    Does **not** build the compliance layout tree. Analyse / ML still run
    ``parse_document`` when scoring.
    """
    try:
        if file_type == "pdf":
            return _probe_pdf(data, max_probe_pages=max_probe_pages)
        return _probe_docx(data)
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("The document could not be read.") from exc


def _probe_pdf(data: bytes, max_probe_pages: int = 2) -> dict:
    with fitz.open(stream=data, filetype="pdf") as document:
        if document.needs_pass:
            raise DocumentError("Password-protected PDFs are not supported.")
        page_count = int(document.page_count or 0)
        # Column check covers more pages than the text sample (cheap bbox scan).
        column_limit = min(page_count, max(_COLUMN_PROBE_MAX_PAGES, int(max_probe_pages or 2)))
        for page_index in range(column_limit):
            page = document.load_page(page_index)
            page_width = float(page.rect.width or 0) or 612.0
            page_height = float(page.rect.height or 0) or 792.0
            boxes = _pdf_page_line_boxes(page, page_width=page_width, page_height=page_height)
            if _page_has_side_by_side_columns(
                boxes, page_width=page_width, page_height=page_height
            ):
                raise DocumentError(MULTI_COLUMN_MESSAGE)
        sample_parts: list[str] = []
        limit = min(page_count, max(1, int(max_probe_pages or 2)))
        for page_index in range(limit):
            text = (document.load_page(page_index).get_text("text") or "").strip()
            if text:
                sample_parts.append(text)
            # Enough evidence the PDF has extractable text.
            if sum(len(part) for part in sample_parts) >= 400:
                break
        sample = "\n\n".join(sample_parts).strip()
    return {
        "text": sample,
        "metadata": {
            "format": "pdf",
            "page_count": page_count,
            "parse_status": "deferred",
        },
        "pages": [],
    }


def _probe_docx(data: bytes) -> dict:
    _assert_docx_single_column(data)
    document = Document(io.BytesIO(data))
    parts: list[str] = []
    for paragraph in document.paragraphs[:50]:
        text = (paragraph.text or "").strip()
        if text:
            parts.append(text)
        if sum(len(part) for part in parts) >= 2000:
            break
    if sum(len(part) for part in parts) < 200:
        for table in document.tables[:5]:
            for row in table.rows[:10]:
                for cell in row.cells:
                    text = (cell.text or "").strip()
                    if text:
                        parts.append(text)
                    if sum(len(part) for part in parts) >= 2000:
                        break
                if sum(len(part) for part in parts) >= 2000:
                    break
            if sum(len(part) for part in parts) >= 2000:
                break
    sample = "\n".join(parts).strip()
    return {
        "text": sample,
        "metadata": {
            "format": "docx",
            "page_count": 0,
            "parse_status": "deferred",
        },
        "paragraphs": [],
        "pages": [],
    }


def _pdf_vector_drawing_bboxes(page) -> tuple[list[dict], list[list[float]]]:
    """Collect vector cell/frame rects and thin horizontal strokes from PDF drawings.

    Raster images alone are not enough — real manuscripts usually draw table grids
    with path strokes. Indent / role checks need those rects as ``has_drawing`` units
    so cell text is not treated as body paragraphs. Horizontal strokes also feed
    underline detection for captions.
    """
    page_w = float(page.rect.width)
    page_h = float(page.rect.height)
    page_area = max(1.0, page_w * page_h)
    rects: list[list[float]] = []
    strokes_h: list[list[float]] = []
    strokes_v: list[list[float]] = []
    for drawing in page.get_drawings() or []:
        raw = drawing.get("rect")
        if raw is None:
            continue
        x0, y0, x1, y1 = float(raw.x0), float(raw.y0), float(raw.x1), float(raw.y1)
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        width = x1 - x0
        height = y1 - y0
        if width < 1.5 and height < 1.5:
            continue
        box = [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]
        # Closed / filled cell or frame.
        if width >= 14.0 and height >= 14.0:
            area = width * height
            if area >= 0.55 * page_area or width >= 0.92 * page_w:
                continue
            rects.append(box)
            continue
        # Thin rules — used later to rebuild a grid union when cells are line-drawn.
        # Keep short horizontal strokes too: figure/table title underlines are often
        # narrower than a full grid rule (title-only underline under "Figure N Title").
        if height <= 3.0 and width >= 12.0:
            strokes_h.append(box)
        elif width <= 3.0 and height >= 40.0:
            strokes_v.append(box)

    # Grid rebuild needs longer rules; short title underlines stay in strokes_h for
    # caption detection only and must not invent a fake table frame.
    grid_h = [b for b in strokes_h if (b[2] - b[0]) >= 40.0]
    if len(grid_h) >= 2 and len(strokes_v) >= 2:
        xs0 = [b[0] for b in grid_h + strokes_v]
        ys0 = [b[1] for b in grid_h + strokes_v]
        xs1 = [b[2] for b in grid_h + strokes_v]
        ys1 = [b[3] for b in grid_h + strokes_v]
        union = [min(xs0), min(ys0), max(xs1), max(ys1)]
        union_w = union[2] - union[0]
        union_h = union[3] - union[1]
        union_area = max(0.0, union_w * union_h)
        if (
            union_w >= 40.0
            and union_h >= 40.0
            and union_w < 0.92 * page_w
            and union_area < 0.55 * page_area
        ):
            rects.append([round(value, 2) for value in union])

    # Deduplicate near-identical rects (stroke redraws, overlapping cell paths).
    unique: list[list[float]] = []
    for box in rects:
        if any(
            abs(box[0] - other[0]) <= 1.5
            and abs(box[1] - other[1]) <= 1.5
            and abs(box[2] - other[2]) <= 1.5
            and abs(box[3] - other[3]) <= 1.5
            for other in unique
        ):
            continue
        unique.append(box)
    return [{"bbox": box} for box in unique], strokes_h


def _pdf_stroke_underlines_box(
    box: list[float],
    strokes_h: list[list[float]],
    *,
    y_pad: float = 4.0,
    min_frac: float = 0.45,
) -> bool:
    """True when a thin horizontal stroke sits under ``box`` (line or span bbox)."""
    if len(box) < 4:
        return False
    bottom = float(box[3])
    width = max(1.0, float(box[2]) - float(box[0]))
    for stroke in strokes_h:
        # Word→PDF underlines often sit slightly *inside* the glyph bbox (1–3pt
        # above the bottom), not only below it — a 1pt window missed real titles.
        if not (bottom - y_pad <= float(stroke[1]) <= bottom + 5.0):
            continue
        overlap = min(float(stroke[2]), float(box[2])) - max(float(stroke[0]), float(box[0]))
        if overlap >= min_frac * width:
            return True
    return False


def _annotate_pdf_line_underlines(lines: list[dict], strokes_h: list[list[float]]) -> None:
    """Mark spans underlined when a thin horizontal stroke sits under that span.

    Figure/table rules often underline only the title (not ``Figure N`` / ``Table N``).
    Matching against the full line width falsely missed those title-only strokes;
    per-span overlap keeps the label plain and the title marked.
    """
    for line in lines:
        bbox = line.get("bbox") or []
        spans = line.get("spans") or []
        if not spans:
            continue
        line_hit = _pdf_stroke_underlines_box(bbox, strokes_h) if len(bbox) >= 4 else False
        for span in spans:
            span_box = span.get("bbox") or []
            if len(span_box) >= 4:
                hit = _pdf_stroke_underlines_box(span_box, strokes_h)
            else:
                hit = line_hit
            span["underline"] = bool(span.get("underline")) or hit


# Figure/Table caption labels keep their dict spans — word-splitting drops spaces and
# breaks caption title/number style matching in compliance checks.
_PDF_CAPTION_LINE_RE = re.compile(r"^\s*(?:table|figure|fig\.?)\s+\d+", re.I)


def _pdf_attach_word_spans(page, lines: list[dict]) -> None:
    """Replace whole-line spans with word boxes when dict extract lacked word gaps.

    PyMuPDF ``get_text("dict")`` often emits one span per visual line. Alignment
    justify detection needs inter-word gaps from this page's own
    ``get_text("words")`` geometry (Rule #1: document-derived, no sample literals).
    Lines that already have 2+ spans keep their dict extract unchanged.
    Caption label lines are left alone so Captions style checks still see spaces.
    """
    if not lines:
        return
    try:
        words = page.get_text("words") or []
    except Exception:
        return
    if not words:
        return
    for line in lines:
        bbox = line.get("bbox") or []
        if len(bbox) < 4:
            continue
        spans = line.get("spans") or []
        if len(spans) >= 2:
            continue
        text = (line.get("text") or "").strip()
        if len(text.split()) < 2:
            continue
        # Keep caption spans intact for title/number style + placement checks.
        if _PDF_CAPTION_LINE_RE.match(text):
            continue
        y0, y1 = float(bbox[1]), float(bbox[3])
        x0, x1 = float(bbox[0]), float(bbox[2])
        matched: list = []
        for word in words:
            if len(word) < 5:
                continue
            wx0, wy0, wx1, wy1 = float(word[0]), float(word[1]), float(word[2]), float(word[3])
            wtext = str(word[4] or "").strip()
            if not wtext:
                continue
            cy = 0.5 * (wy0 + wy1)
            if cy < y0 - 1.0 or cy > y1 + 1.0:
                continue
            if wx1 < x0 - 2.0 or wx0 > x1 + 2.0:
                continue
            matched.append(word)
        if len(matched) < 2:
            continue
        matched.sort(key=lambda item: float(item[0]))
        base = spans[0] if spans else {}
        size = base.get("size")
        line["spans"] = [
            {
                "text": str(word[4]),
                "font": base.get("font"),
                "size": size if size else round(max(1.0, float(word[3]) - float(word[1])), 2),
                "bold": bool(base.get("bold")),
                "italic": bool(base.get("italic")),
                "color": base.get("color"),
                "bbox": [
                    round(float(word[0]), 2),
                    round(float(word[1]), 2),
                    round(float(word[2]), 2),
                    round(float(word[3]), 2),
                ],
            }
            for word in matched
        ]


def _parse_pdf(data: bytes, on_progress=None, *, check_columns: bool = False) -> dict:
    pages: list[dict] = []
    all_text: list[str] = []
    with fitz.open(stream=data, filetype="pdf") as document:
        if document.needs_pass:
            raise DocumentError("Password-protected PDFs are not supported.")
        total_pages = max(document.page_count, 1)
        for page_index in range(document.page_count):
            if on_progress:
                on_progress(page_index + 1, total_pages)
            page = document.load_page(page_index)
            page_width = float(page.rect.width or 0) or 612.0
            page_height = float(page.rect.height or 0) or 792.0
            raw = page.get_text("dict", sort=True)
            if check_columns:
                boxes = _pdf_page_line_boxes(
                    page,
                    page_width=page_width,
                    page_height=page_height,
                    raw=raw,
                )
                if _page_has_side_by_side_columns(
                    boxes, page_width=page_width, page_height=page_height
                ):
                    raise DocumentError(MULTI_COLUMN_MESSAGE)
            lines: list[dict] = []
            line_index = 0
            image_count = 0
            images: list[dict] = []
            for block in raw.get("blocks", []):
                if block.get("type") == 1:
                    image_count += 1
                    bbox = block.get("bbox")
                    if bbox and len(bbox) >= 4:
                        images.append({"bbox": [round(float(value), 2) for value in bbox]})
                if block.get("type") != 0:
                    continue
                for source_line in block.get("lines", []):
                    spans = [
                        {
                            "text": span.get("text", ""),
                            "font": span.get("font"),
                            "size": round(float(span.get("size", 0)), 2),
                            "bold": bool(int(span.get("flags", 0)) & 16)
                            or bool(re.search(r"bold|black|heavy", str(span.get("font") or ""), re.I)),
                            "italic": bool(int(span.get("flags", 0)) & 2)
                            or bool(re.search(r"italic|oblique", str(span.get("font") or ""), re.I)),
                            "color": span.get("color"),
                            "bbox": [round(float(value), 2) for value in span.get("bbox", [])],
                        }
                        for span in source_line.get("spans", [])
                        if span.get("text")
                    ]
                    text = "".join(span["text"] for span in spans).strip()
                    if not text:
                        continue
                    lines.append(
                        {
                            "page_index": page_index,
                            "line_index": line_index,
                            "text": text,
                            "spans": spans,
                            "bbox": [
                                round(float(value), 2) for value in source_line.get("bbox", [])
                            ],
                        }
                    )
                    line_index += 1
            lines = _merge_pdf_rows(lines, page_index)
            _pdf_attach_word_spans(page, lines)
            drawings, underline_strokes = _pdf_vector_drawing_bboxes(page)
            _annotate_pdf_line_underlines(lines, underline_strokes)
            page_text = "\n".join(line["text"] for line in lines)
            all_text.append(page_text)
            pages.append(
                {
                    "page_index": page_index,
                    "width_points": round(float(page.rect.width), 2),
                    "height_points": round(float(page.rect.height), 2),
                    "rotation": page.rotation,
                    "image_count": image_count,
                    "images": images,
                    "drawings": drawings,
                    "lines": lines,
                }
            )
    return {
        "text": "\n\n".join(all_text).strip(),
        "metadata": {
            "format": "pdf",
            "pagination_fidelity": "fixed_source_pages",
            "page_count": len(pages),
            "indexing": "page_index and line_index are fixed zero-based source indexes",
            "includes": "every PDF page, including headers, footers, and table text",
        },
        "pages": pages,
    }


PAGE_FIELD_RE = re.compile(r"(?<![A-Z])PAGE(?![A-Z])")


def _has_page_field(element) -> bool:
    # Word sometimes splits "PAGE" across adjacent instrText runs ("P"+"AGE").
    joined = "".join(instr.text or "" for instr in element.iter(qn("w:instrText")))
    if PAGE_FIELD_RE.search(joined):
        return True
    for instr in element.iter(qn("w:instrText")):
        if PAGE_FIELD_RE.search(instr.text or ""):
            return True
    return any(PAGE_FIELD_RE.search(fld.get(qn("w:instr")) or "") for fld in element.iter(qn("w:fldSimple")))


def _page_field_alignment(paragraph_el) -> str:
    ppr = paragraph_el.find(qn("w:pPr"))
    jc = ppr.find(qn("w:jc")) if ppr is not None else None
    value = jc.get(qn("w:val")) if jc is not None else None
    if value in ("right", "end"):
        return "right"
    if value == "center":
        return "center"
    # Header/Footer styles place text with tab stops: one tab reaches the centre, two reach the right.
    tabs = 0
    for node in paragraph_el.iter():
        if node.tag == qn("w:tab") and node.getparent() is not None and node.getparent().tag == qn("w:r"):
            tabs += 1
        if node.tag in (qn("w:instrText"), qn("w:fldSimple")):
            break
    return "right" if tabs >= 2 else "center" if tabs == 1 else "left"


EMU_PER_INCH = 914400


def _anchor_alignment(field_el, section) -> str | None:
    """Page numbers often sit in a floating text box; use where that box is pinned on the page."""
    anchor = next((node for node in field_el.iterancestors() if node.tag == qn("wp:anchor")), None)
    position = anchor.find(qn("wp:positionH")) if anchor is not None else None
    if position is None:
        return None
    align = position.find(qn("wp:align"))
    if align is not None and align.text:
        return {"right": "right", "outside": "right", "center": "center"}.get(align.text.strip(), "left")
    offset = position.find(qn("wp:posOffset"))
    if offset is None or not (offset.text or "").strip().lstrip("-").isdigit():
        return None
    try:
        page_width = section.page_width.inches
        left_margin = section.left_margin.inches
    except Exception:
        page_width, left_margin = 8.5, 1.0
    x = int(offset.text) / EMU_PER_INCH
    if position.get("relativeFrom") in ("margin", "column", "leftMargin"):
        x += left_margin if position.get("relativeFrom") != "leftMargin" else 0.0
    extent = anchor.find(qn("wp:extent"))
    box = int(extent.get("cx") or 0) / EMU_PER_INCH if extent is not None else 0.0
    centre = (x + box / 2) / max(1.0, page_width)
    return "right" if centre >= 0.6 else "center" if centre >= 0.4 else "left"


def _page_field_elements(element):
    joined = "".join(instr.text or "" for instr in element.iter(qn("w:instrText")))
    if PAGE_FIELD_RE.search(joined):
        # Prefer the first instrText that looks like part of PAGE, else the first run.
        for instr in element.iter(qn("w:instrText")):
            if PAGE_FIELD_RE.search(instr.text or "") or "PAGE" in (instr.text or "").upper():
                yield instr
                break
        else:
            first = next(element.iter(qn("w:instrText")), None)
            if first is not None:
                yield first
    else:
        for instr in element.iter(qn("w:instrText")):
            if PAGE_FIELD_RE.search(instr.text or ""):
                yield instr
    for fld in element.iter(qn("w:fldSimple")):
        if PAGE_FIELD_RE.search(fld.get(qn("w:instr")) or ""):
            yield fld


PAGE_NUMBER_FORMATS = {"decimal": "arabic", "lowerRoman": "roman_lower", "upperRoman": "roman_upper"}


def _page_field_placement(header, footer, section) -> dict | None:
    """{'where': 'header'|'footer', 'align': 'left'|'center'|'right'} for the first PAGE field found."""
    for where, part in (("header", header), ("footer", footer)):
        try:
            element = part._element
        except Exception:
            continue
        for field_el in _page_field_elements(element):
            paragraph_el = next((node for node in field_el.iterancestors() if node.tag == qn("w:p")), None)
            if paragraph_el is None:
                continue
            align = _anchor_alignment(field_el, section) or _page_field_alignment(paragraph_el)
            return {"where": where, "align": align}
    return None


def _section_header_footer_parts(section) -> list[tuple]:
    """Default, first-page, and even-page header/footer pairs when Word exposes them."""
    parts = [(section.header, section.footer)]
    try:
        if section.different_first_page_header_footer:
            parts.append((section.first_page_header, section.first_page_footer))
    except Exception:
        pass
    try:
        # Odd/even page numbering often puts PAGE only on the even-page story.
        parts.append((section.even_page_header, section.even_page_footer))
    except Exception:
        pass
    return parts


def _page_number_setup(section) -> dict | None:
    """Where and how Word prints the page number for this section (header/footer PAGE field)."""
    placement = None
    for header, footer in _section_header_footer_parts(section):
        placement = _page_field_placement(header, footer, section)
        if placement is not None:
            break
    try:
        different_first = bool(section.different_first_page_header_footer)
    except Exception:
        different_first = False
    first_page = placement
    if different_first:
        try:
            first_page = _page_field_placement(section.first_page_header, section.first_page_footer, section)
        except Exception:
            first_page = None
    number_type = section._sectPr.find(qn("w:pgNumType"))
    if placement is None and first_page is None and number_type is None:
        return None
    fmt = number_type.get(qn("w:fmt")) if number_type is not None else None
    start = number_type.get(qn("w:start")) if number_type is not None else None
    setup = dict(placement or {"where": None, "align": None})
    setup.update(
        {
            "shown": placement is not None,
            "first_page_hidden": different_first and first_page is None,
            "different_first_page": different_first,
            "first_page": first_page,
            "format": PAGE_NUMBER_FORMATS.get(fmt or "decimal", "other"),
            "start": int(start) if start and start.lstrip("-").isdigit() else None,
        }
    )
    return setup


def _section_start_type(section) -> str:
    """'new_page' (also odd/even page) or 'continuous' / 'new_column'."""
    try:
        name = section.start_type.name.lower()
    except Exception:
        return "new_page"
    return name if name in {"continuous", "new_column"} else "new_page"


def _xml_paragraph_height(paragraph_el) -> float:
    """Inches one header/footer paragraph occupies in the flow (floating shapes don't count)."""
    sizes = [
        int(node.get(qn("w:val")) or 0) / 2
        for node in paragraph_el.iter(qn("w:sz"))
        if (node.get(qn("w:val")) or "").isdigit()
    ]
    height = max(sizes or [11.0]) * LINE_HEIGHT_FACTOR / 72
    for inline in paragraph_el.iter(qn("wp:inline")):
        extent = inline.find(qn("wp:extent"))
        if extent is not None and (extent.get("cy") or "").isdigit():
            height = max(height, int(extent.get("cy")) / EMU_PER_INCH)
    ppr = paragraph_el.find(qn("w:pPr"))
    spacing = ppr.find(qn("w:spacing")) if ppr is not None else None
    if spacing is not None:
        for key in ("w:before", "w:after"):
            value = spacing.get(qn(key)) or ""
            if value.isdigit():
                height += int(value) / TWIPS_PER_INCH
    return height


def _xml_blocks_height(container) -> float:
    total = 0.0
    for child in container.iterchildren():
        if child.tag == qn("w:p"):
            total += _xml_paragraph_height(child)
        elif child.tag == qn("w:tbl"):
            for row in child.iter(qn("w:tr")):
                total += max((_xml_blocks_height(cell) for cell in row.iter(qn("w:tc"))), default=0.0)
        elif child.tag == qn("w:sdt"):
            content = child.find(qn("w:sdtContent"))
            if content is not None:
                total += _xml_blocks_height(content)
    return total


def _body_edges(sections) -> list[tuple[float | None, float | None]]:
    """Where body text really starts/ends: Word pushes it past a header/footer taller than the margin."""
    edges = []
    inherited = [0.0, 0.0]
    for section in sections:
        pair: list[float | None] = []
        for slot, (margin, distance, part) in enumerate(
            (
                (section.top_margin, section.header_distance, section.header),
                (section.bottom_margin, section.footer_distance, section.footer),
            )
        ):
            try:
                if not part.is_linked_to_previous:
                    inherited[slot] = _xml_blocks_height(part._element)
            except Exception:
                pass
            base = _length_inches(margin)
            content = inherited[slot]
            reach = (_length_inches(distance) or 0.0) + content if content else 0.0
            pair.append(round(max(base or 0.0, reach), 3) if base is not None else None)
        edges.append((pair[0], pair[1]))
    return edges


def _merge_pdf_rows(lines: list[dict], page_index: int) -> list[dict]:
    """Join fragments on one printed row (justified text is emitted word by word)."""
    rows: list[list[dict]] = []
    for line in sorted(lines, key=lambda item: ((item["bbox"] or [0, 0])[1], (item["bbox"] or [0])[0])):
        bbox = line.get("bbox") or []
        if len(bbox) < 4:
            rows.append([line])
            continue
        height = max(1.0, bbox[3] - bbox[1])
        middle = (bbox[1] + bbox[3]) / 2
        placed = False
        for row in reversed(rows[-3:]):
            ref = row[0].get("bbox") or []
            if len(ref) < 4:
                continue
            ref_height = max(1.0, ref[3] - ref[1])
            overlap = min(bbox[3], ref[3]) - max(bbox[1], ref[1])
            if overlap >= 0.6 * min(height, ref_height) and abs(middle - (ref[1] + ref[3]) / 2) <= 0.35 * max(height, ref_height):
                row.append(line)
                placed = True
                break
        if not placed:
            rows.append([line])

    merged: list[dict] = []
    for row in rows:
        row.sort(key=lambda item: (item.get("bbox") or [0])[0])
        boxes = [item["bbox"] for item in row if len(item.get("bbox") or []) >= 4]
        sizes = [span["size"] for item in row for span in item["spans"] if span.get("size")]
        em = max(6.0, sorted(sizes)[len(sizes) // 2]) if sizes else 11.0
        # Word gaps in justified text stay under ~1 em; wider gaps separate table cells.
        cell_gaps = sum(1 for prev, nxt in zip(boxes, boxes[1:]) if nxt[0] - prev[2] > 1.6 * em)
        merged.append(
            {
                "page_index": page_index,
                "line_index": len(merged),
                "text": " ".join(item["text"] for item in row),
                "spans": [span for item in row for span in item["spans"]],
                "table_row": cell_gaps >= 1,
                "bbox": [
                    min(box[0] for box in boxes),
                    min(box[1] for box in boxes),
                    max(box[2] for box in boxes),
                    max(box[3] for box in boxes),
                ]
                if boxes
                else row[0].get("bbox"),
            }
        )
    return merged


def _length_inches(value) -> float | None:
    return round(value.inches, 3) if value is not None else None


LINE_HEIGHT_FACTOR = 1.15  # single-spaced line height as a multiple of the font size
TWIPS_PER_INCH = 1440
_DOC_DEFAULTS: dict[int, dict] = {}


def _paragraph_formats(paragraph) -> list:
    """Direct paragraph formatting first, then each style it inherits from."""
    formats = [paragraph.paragraph_format]
    try:
        style = paragraph.style
    except Exception:
        style = None
    depth = 0
    while style is not None and depth < 12:
        try:
            formats.append(style.paragraph_format)
            style = style.base_style
        except Exception:
            break
        depth += 1
    return formats


def _first_set(formats: list, attr: str):
    for fmt in formats:
        try:
            value = getattr(fmt, attr)
        except Exception:
            continue
        if value is not None:
            return value
    return None


def _docx_defaults(paragraph) -> dict:
    """Paragraph defaults from styles.xml (w:docDefaults), used when nothing else sets a value."""
    try:
        styles_el = paragraph.part.package.main_document_part.styles.element
    except Exception:
        return {}
    key = id(styles_el)
    if key in _DOC_DEFAULTS:
        return _DOC_DEFAULTS[key]
    defaults: dict = {}
    ppr = styles_el.find(f"{qn('w:docDefaults')}/{qn('w:pPrDefault')}/{qn('w:pPr')}")
    if ppr is not None:
        spacing = ppr.find(qn("w:spacing"))
        if spacing is not None and spacing.get(qn("w:line")):
            defaults["line"] = int(spacing.get(qn("w:line")))
            defaults["line_rule"] = spacing.get(qn("w:lineRule")) or "auto"
        ind = ppr.find(qn("w:ind"))
        if ind is not None:
            def twips(*names):
                for name in names:
                    raw = ind.get(qn(f"w:{name}"))
                    if raw not in (None, ""):
                        return int(raw) / TWIPS_PER_INCH
                return None

            first = twips("firstLine")
            hanging = twips("hanging")
            defaults["first_line"] = -hanging if hanging else first
            defaults["left"] = twips("left", "start")
            defaults["right"] = twips("right", "end")
        jc = ppr.find(qn("w:jc"))
        if jc is not None:
            defaults["jc"] = jc.get(qn("w:val"))
    _DOC_DEFAULTS[key] = defaults
    return defaults


def _docx_alignment(paragraph, formats: list | None = None) -> str:
    align = _first_set(formats or _paragraph_formats(paragraph), "alignment")
    mapping = {
        WD_ALIGN_PARAGRAPH.LEFT: "left",
        WD_ALIGN_PARAGRAPH.CENTER: "center",
        WD_ALIGN_PARAGRAPH.RIGHT: "right",
        WD_ALIGN_PARAGRAPH.JUSTIFY: "justify",
    }
    if align in mapping:
        return mapping[align]
    jc = _docx_defaults(paragraph).get("jc")
    return {"center": "center", "right": "right", "end": "right", "both": "justify"}.get(jc or "", "left")


def _docx_line_spacing(paragraph, formats: list | None = None, font_pt: float | None = None) -> float:
    """Line spacing as a multiple of single spacing (1.0, 1.5, 2.0, ...)."""
    size = max(6.0, float(font_pt or 12.0))
    for fmt in formats or _paragraph_formats(paragraph):
        try:
            value = fmt.line_spacing
            rule = fmt.line_spacing_rule
        except Exception:
            continue
        if value is None:
            continue
        if rule == WD_LINE_SPACING.ONE_POINT_FIVE:
            return 1.5
        if rule == WD_LINE_SPACING.DOUBLE:
            return 2.0
        if rule == WD_LINE_SPACING.SINGLE:
            return 1.0
        if isinstance(value, Length):
            return round(value.pt / (size * LINE_HEIGHT_FACTOR), 3)
        return round(float(value), 3)
    defaults = _docx_defaults(paragraph)
    if defaults.get("line"):
        if defaults.get("line_rule") in ("exact", "atLeast"):
            return round((defaults["line"] / 20) / (size * LINE_HEIGHT_FACTOR), 3)
        return round(defaults["line"] / 240, 3)
    return 1.0


def _docx_indents(paragraph, formats: list | None = None) -> tuple[float, float, float]:
    """(first-line, left, right) indents in inches, following styles and document defaults."""
    formats = formats or _paragraph_formats(paragraph)
    defaults = _docx_defaults(paragraph)

    def pick(attr: str, fallback_key: str) -> float:
        value = _first_set(formats, attr)
        if value is not None:
            return round(value.inches, 3)
        return round(float(defaults.get(fallback_key) or 0.0), 3)

    return pick("first_line_indent", "first_line"), pick("left_indent", "left"), pick("right_indent", "right")


def _iter_block_element(element, container):
    for child in element.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, container)
        elif isinstance(child, CT_Tbl):
            yield Table(child, container)
        elif child.tag == qn("w:sdt"):
            content = child.find(qn("w:sdtContent"))
            if content is not None:
                yield from _iter_block_element(content, container)
        elif child.tag in {qn("w:sdtContent"), qn("w:customXml")}:
            yield from _iter_block_element(child, container)


def _iter_docx_block_items(parent):
    if isinstance(parent, DocxDocument):
        element = parent.element.body
        container = parent
    elif hasattr(parent, "_tc"):
        element = parent._tc
        container = parent
    else:
        element = parent._element
        container = parent
    yield from _iter_block_element(element, container)


def _run_inside_excluded(run_el, stop_el) -> bool:
    parent = run_el.getparent()
    skip = {qn("w:drawing"), qn("w:txbxContent"), qn("w:pict"), qn("w:del")}
    while parent is not None and parent is not stop_el:
        if parent.tag in skip:
            return True
        parent = parent.getparent()
    return False


def _docx_run_elements(paragraph):
    for run_el in paragraph._element.iter(qn("w:r")):
        if not _run_inside_excluded(run_el, paragraph._element):
            yield run_el


def _related_parts(document, needle: str):
    rels = getattr(document.part, "rels", None)
    if not rels:
        return
    for rel in rels.values():
        reltype = str(getattr(rel, "reltype", "") or "")
        if needle not in reltype:
            continue
        try:
            yield rel.target_part
        except Exception:
            continue


def _docx_run_font_name(run, paragraph) -> str | None:
    name = run.font.name
    if name:
        return name
    try:
        rpr = run._element.rPr
        if rpr is not None:
            rfonts = rpr.rFonts
            if rfonts is not None:
                for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
                    value = rfonts.get(qn(f"w:{attr}"))
                    if value and not _is_docx_decorative_font(value):
                        return value
                for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
                    value = rfonts.get(qn(f"w:{attr}"))
                    if value:
                        return value
    except Exception:
        pass
    try:
        style = paragraph.style
        while style is not None:
            if style.font and style.font.name:
                return style.font.name
            style = style.base_style
    except Exception:
        pass
    return None


def _is_docx_decorative_font(name: str | None) -> bool:
    return bool(name and re.search(
        r"(emoji|symbol|wingdings|webdings|marlett|dingbat|barra?code|icon)",
        str(name),
        re.I,
    ))


def _docx_run_font_size(run, paragraph) -> float | None:
    if run.font.size:
        return round(run.font.size.pt, 2)
    try:
        rpr = run._element.rPr
        if rpr is not None and rpr.sz is not None and rpr.sz.val is not None:
            return round(float(rpr.sz.val) / 2.0, 2)
    except Exception:
        pass
    try:
        style = paragraph.style
        while style is not None:
            if style.font and style.font.size:
                return round(style.font.size.pt, 2)
            style = style.base_style
    except Exception:
        pass
    return None


def _docx_underline_is_on(value) -> bool | None:
    """Map python-docx underline (bool / WD_UNDERLINE / None) to True/False/inherit."""
    if value is None:
        return None
    if value is False:
        return False
    if value is True:
        return True
    try:
        from docx.enum.text import WD_UNDERLINE

        if value == WD_UNDERLINE.NONE:
            return False
        if value == WD_UNDERLINE.INHERITED:
            return None
    except Exception:
        pass
    # Any other underline style (single, thick, words, wavy, …) counts as on.
    return True


def _docx_run_flag(run, paragraph, attr: str) -> bool | None:
    """bold / italic / all_caps / underline as Word shows it: run, then char style, then paragraph style."""
    if attr == "underline":
        try:
            value = _docx_underline_is_on(run.font.underline)
        except Exception:
            value = None
        if value is not None:
            return value
        styles = []
        try:
            if run._element.rPr is not None and run._element.rPr.find(qn("w:rStyle")) is not None:
                styles.append(run.style)
        except Exception:
            pass
        try:
            styles.append(paragraph.style)
        except Exception:
            pass
        for style in styles:
            depth = 0
            while style is not None and depth < 12:
                try:
                    value = _docx_underline_is_on(style.font.underline)
                except Exception:
                    value = None
                if value is not None:
                    return value
                style = getattr(style, "base_style", None)
                depth += 1
        return None
    try:
        value = getattr(run.font, attr)
    except Exception:
        value = None
    if value is not None:
        return value
    styles = []
    try:
        if run._element.rPr is not None and run._element.rPr.find(qn("w:rStyle")) is not None:
            styles.append(run.style)
    except Exception:
        pass
    try:
        styles.append(paragraph.style)
    except Exception:
        pass
    for style in styles:
        depth = 0
        while style is not None and depth < 12:
            try:
                value = getattr(style.font, attr)
            except Exception:
                value = None
            if value is not None:
                return value
            style = getattr(style, "base_style", None)
            depth += 1
    return None


def _docx_has_drawing(paragraph) -> bool:
    element = paragraph._element
    return any(True for _ in element.iter(qn("w:drawing"))) or any(True for _ in element.iter(qn("w:pict")))


def _docx_paragraph_record(paragraph, paragraph_index: int, line_index: int, source: str):
    runs: list[dict] = []
    page_break_total = 0
    for run_index, run_el in enumerate(_docx_run_elements(paragraph)):
        run = Run(run_el, paragraph)
        page_break_count = 0
        line_break_count = 0
        for br in run._element.iter(qn("w:br")):
            break_type = br.get(qn("w:type"))
            if break_type == "page":
                page_break_count += 1
            else:
                line_break_count += 1
        rendered_page_breaks = len(list(run._element.iter(qn("w:lastRenderedPageBreak"))))
        page_break_total += page_break_count + rendered_page_breaks
        rgb = None
        try:
            if run.font.color and run.font.color.rgb:
                rgb = str(run.font.color.rgb)
        except Exception:
            rgb = None
        runs.append(
            {
                "text": run.text,
                "font": _docx_run_font_name(run, paragraph),
                "size": _docx_run_font_size(run, paragraph),
                "bold": _docx_run_flag(run, paragraph, "bold"),
                "italic": _docx_run_flag(run, paragraph, "italic"),
                "underline": _docx_run_flag(run, paragraph, "underline"),
                "caps": _docx_run_flag(run, paragraph, "all_caps"),
                "color": rgb,
                "style": run.style.name if run.style else None,
                "page_breaks": page_break_count,
                "rendered_page_breaks": rendered_page_breaks,
                "line_breaks": line_break_count,
                "run_index": run_index,
            }
        )
    source_lines = paragraph.text.splitlines() or [""]
    lines = []
    collected = []
    for text in source_lines:
        lines.append({"line_index": line_index, "text": text})
        collected.append(text)
        line_index += 1
    formatting = paragraph.paragraph_format
    formats = _paragraph_formats(paragraph)
    run_sizes = [run["size"] for run in runs if run.get("size") and str(run.get("text") or "").strip()]
    first_line, left_indent, right_indent = _docx_indents(paragraph, formats)
    list_item = False
    try:
        p_pr = paragraph._p.pPr
        list_item = bool(p_pr is not None and p_pr.numPr is not None)
    except Exception:
        list_item = False
    record = {
        "paragraph_index": paragraph_index,
        "source": source,
        "style": paragraph.style.name if paragraph.style else None,
        "text": paragraph.text,
        "lines": lines,
        "runs": runs,
        "has_drawing": _docx_has_drawing(paragraph),
        "list_item": list_item,
        "formatting": {
            "line_spacing": _docx_line_spacing(paragraph, formats, run_sizes[0] if run_sizes else None),
            "alignment": _docx_alignment(paragraph, formats),
            "space_before_points": (
                round(formatting.space_before.pt, 2) if formatting.space_before else None
            ),
            "space_after_points": (
                round(formatting.space_after.pt, 2) if formatting.space_after else None
            ),
            "first_line_indent_inches": first_line,
            "left_indent_inches": left_indent,
            "right_indent_inches": right_indent,
            "page_break_before": formatting.page_break_before,
        },
    }
    return record, line_index, page_break_total, collected


def _append_docx_paragraph(paragraphs, all_lines, breaks, paragraph, paragraph_index, line_index, source):
    record, line_index, page_breaks, collected = _docx_paragraph_record(
        paragraph, paragraph_index, line_index, source
    )
    paragraphs.append(record)
    all_lines.extend(collected)
    if page_breaks:
        breaks.append({"paragraph_index": paragraph_index, "source": source, "count": page_breaks})
    return line_index


def _parse_docx(data: bytes) -> dict:
    document = Document(io.BytesIO(data))
    paragraphs: list[dict] = []
    all_lines: list[str] = []
    explicit_page_breaks: list[dict] = []
    line_index = 0
    paragraph_index = 0
    seen_cells: set = set()
    seen_paragraphs: set = set()
    section_index = 0

    def consume_paragraph(paragraph, source: str) -> None:
        nonlocal line_index, paragraph_index, section_index
        element = paragraph._element
        if element in seen_paragraphs:
            return
        seen_paragraphs.add(element)
        line_index = _append_docx_paragraph(
            paragraphs, all_lines, explicit_page_breaks, paragraph, paragraph_index, line_index, source
        )
        paragraph_index += 1
        if source in {"body", "table"}:
            paragraphs[-1]["section_index"] = section_index
            ppr = element.find(qn("w:pPr"))
            # A paragraph carrying w:sectPr is the last one of its section.
            if ppr is not None and ppr.find(qn("w:sectPr")) is not None:
                section_index += 1

    def consume_table(table, source: str) -> None:
        for row in table.rows:
            for cell in row.cells:
                cell_el = cell._tc
                if cell_el in seen_cells:
                    continue
                seen_cells.add(cell_el)
                consume_parent(cell, source)

    def consume_parent(parent, source: str) -> None:
        for block in _iter_docx_block_items(parent):
            if isinstance(block, Paragraph):
                consume_paragraph(block, source)
            else:
                consume_table(block, "table" if source == "body" else source)

    def consume_textboxes(root, container, source: str) -> None:
        for txbx in root.iter(qn("w:txbxContent")):
            for block in _iter_block_element(txbx, container):
                if isinstance(block, Paragraph):
                    consume_paragraph(block, source)
                else:
                    consume_table(block, source)

    consume_parent(document, "body")
    consume_textboxes(document.element, document, "textbox")

    body_edges = _body_edges(document.sections)
    for section in document.sections:
        for source, part in (("header", section.header), ("footer", section.footer)):
            try:
                consume_parent(part, source)
                consume_textboxes(part._element, part, source)
            except Exception:
                continue

    for needle, source in (("footnotes", "footnote"), ("endnotes", "endnote")):
        for part in _related_parts(document, needle):
            try:
                root = part.element
            except Exception:
                continue
            for note in root.iterchildren():
                note_type = note.get(qn("w:type"))
                if note_type in {"separator", "continuationSeparator"}:
                    continue
                for block in _iter_block_element(note, document):
                    if isinstance(block, Paragraph):
                        consume_paragraph(block, source)
                    else:
                        consume_table(block, source)

    sections = [
        {
            "section_index": index,
            "page_width_inches": _length_inches(section.page_width),
            "page_height_inches": _length_inches(section.page_height),
            "top_margin_inches": _length_inches(section.top_margin),
            "bottom_margin_inches": _length_inches(section.bottom_margin),
            "left_margin_inches": _length_inches(section.left_margin),
            "right_margin_inches": _length_inches(section.right_margin),
            # Word Layout → Header / Footer distance from the page edge.
            "header_margin_inches": _length_inches(section.header_distance),
            "footer_margin_inches": _length_inches(section.footer_distance),
            "body_top_inches": body_edges[index][0],
            "body_bottom_inches": body_edges[index][1],
            "page_number": _page_number_setup(section),
            "start_type": _section_start_type(section),
        }
        for index, section in enumerate(document.sections)
    ]
    return {
        "text": "\n".join(all_lines).strip(),
        "metadata": {
            "format": "docx",
            "pagination_fidelity": "word_rendered_breaks_when_present_else_estimated",
            "explicit_page_break_count": len(explicit_page_breaks),
            "paragraph_count": len(paragraphs),
            "line_indexing": "line_index is document-flow based and zero-based",
            "includes": "body, tables, headers, footers, text boxes, footnotes, and endnotes",
            "rendered_page_break_count": sum(
                int(run.get("rendered_page_breaks") or 0)
                for paragraph in paragraphs
                for run in (paragraph.get("runs") or [])
            ),
        },
        "paragraphs": paragraphs,
        "sections": sections,
        "explicit_page_breaks": explicit_page_breaks,
    }


def _flatten_mechanics_text(text: str) -> str:
    """Collapse PDF/DOCX layout noise so label:value patterns can be matched."""
    cleaned = (text or "").replace("\r", "\n")
    cleaned = cleaned.replace("\u00a0", " ").replace("\u200b", "")
    # Join hyphenated line-breaks: "Times New-\nRoman" -> "Times NewRoman" then fix later
    cleaned = re.sub(r"-\s*\n\s*", "", cleaned)
    # Treat newlines / bullets as spaces so "Size\n:\n8.5 x 11" becomes searchable.
    cleaned = re.sub(r"[\n\t|•●▪◦]+", " ", cleaned)
    cleaned = re.sub(r"\s*([:：])\s*", r" : ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def _stop_pattern(stop_words: tuple[str, ...]) -> str:
    """Outline markers like 'h.' must not require a word-boundary after the period."""
    parts: list[str] = []
    for word in stop_words:
        esc = re.escape(word)
        if word.endswith("."):
            parts.append(esc)
        else:
            parts.append(rf"{esc}\b")
    return "|".join(parts)


def _clip_value(value: str, stop_words: tuple[str, ...]) -> str:
    text = (value or "").strip(" \t-:;,.|/\\")
    if not text:
        return ""
    # Stop at the next outline/label boundary when the capture ran long.
    pattern = rf"(?i)\s+(?:{_stop_pattern(stop_words)})"
    parts = re.split(pattern, text, maxsplit=1)
    text = parts[0].strip(" \t-:;,.|/\\")
    # Numbered sentence guides: "…period. 6. Case Styles" / "…chapter. 13. Tables"
    parts = re.split(r"\s+\d{1,2}\.\s+(?=[A-Z])", text, maxsplit=1)
    return parts[0].strip(" \t-:;,.|/\\")[:300]


def _looks_like_layout_rule(value: str) -> bool:
    """True when text is about table/figure captions or titles - not incidental mentions."""
    text = value or ""
    low = " ".join(text.lower().split())
    # Manuscript packaging ("all sections / tables in one document") is not a caption rule.
    if re.search(
        r"(?i)\b(?:one|single|same)\s+document\b|"
        r"\b(?:tables?|figures?|sections?)\b.{0,40}\b(?:included|contain(?:ed|s)?)\b|"
        r"\bcontain(?:ed|s)?\b.{0,40}\b(?:one|single|same)\s+document\b",
        low,
    ) and not re.search(
        r"(?i)\b(?:caption|table\s+title|figure\s+title|above|below|under|beneath|"
        r"bold|italic|underline|title\s+case|all[\s-]?caps)\b",
        low,
    ):
        return False
    # Prefer captions/tables/figures. Bare "heading" alone is not a caption layout rule.
    if re.search(r"(?i)\b(?:captions?|tables?|figures?|fig\.?)\b", text):
        return True
    if re.search(r"(?i)\bheading\s*[1-6]?\b", text) and not re.search(
        r"(?i)\b(?:caption|table|figure)\b", text
    ):
        return False
    # Bare "title case" / "title page" without a table/figure object is not a caption rule.
    if re.search(r"(?i)\btitle\s+(?:case|page)\b", text) and not re.search(
        r"(?i)\b(?:caption|table|figure|fig\.?)\b", text
    ):
        return False
    return bool(
        re.search(
            r"(?i)\b(?:label|number(?:ed|ing)?|above|below|under|"
            r"left[\s-]?align|right[\s-]?align|cent(?:er|re)|italic|bold|consecutive)\b",
            text,
        )
    )


def _simplify_caption_layout_rule(value: str, *, kind: str = "table") -> str:
    """Keep Layout for Tables/Figures short and checkable (Rule #1: only explicit caption rules).

    Long title-page prose or "one document" notes are dropped. Template-style lines are kept.
    """
    text = " ".join(str(value or "").split()).strip()
    if not text or not _looks_like_layout_rule(text):
        return ""
    label = "Table" if kind == "table" else "Figure"
    low = text.lower()
    # Already a compact template / embodied structure line — keep as-is (trimmed).
    if re.search(rf"(?i)\b{label}\s*<number", text) or re.search(
        rf"(?i)\b{label}\s+number\b.{{0,40}}\b(?:one line|next line)\b", text
    ):
        return text[:220]
    # Strip title-page Title Case clauses that rode along with a real caption sentence.
    clauses = [
        bit.strip(" \t-:|")
        for bit in re.split(r"(?<=[.!?])\s+|\s*;\s*", text)
        if bit and bit.strip(" \t-:|")
    ]
    kept: list[str] = []
    for clause in clauses or [text]:
        clause_low = clause.lower()
        if re.search(
            r"\b(?:title\s+page|cover\s+page|manuscript\s+title|heading\s*[1-6]?)\b",
            clause_low,
        ) and not re.search(r"\b(?:captions?|table\s+title|figure\s+title)\b", clause_low):
            continue
        if not _looks_like_layout_rule(clause):
            continue
        kept.append(clause)
    if not kept:
        return ""
    simplified = " ".join(kept)
    # Compress to a short structure phrase only when prose states layout alone
    # (keep bold/italic/Title Case/placement wording the checker must read).
    has_style_or_placement = bool(
        re.search(
            r"(?i)\b(?:bold|italic|underline|title\s+case|all[\s-]?caps|uppercase|"
            r"above|below|under|beneath)\b",
            simplified,
        )
    )
    if not has_style_or_placement:
        if re.search(r"(?i)\bon(?:e)?\s+line\b", simplified) and not re.search(
            r"(?i)\bnext\s+line\b", simplified
        ):
            return f"{label} number and title on one line"
        if re.search(r"(?i)\b(?:next|second)\s+line\b", simplified) and re.search(
            r"(?i)\b(?:number|label).{0,40}\b(?:title|caption)|(?:title|caption).{0,40}\b(?:number|label)",
            simplified,
        ):
            if re.search(r"(?i)\btitle.{0,30}(?:then|followed).{0,20}(?:number|label)", simplified):
                return f"Title on one line, {label} number on the next line"
            return f"{label} number on one line, title on the next line"
    return simplified[:220]


def _prose_layout_sentence(flat: str, kind: str) -> str:
    """Pull a caption/title sentence for tables or figures from prose guides."""
    word = "tables?" if kind == "table" else "figures?"
    match = re.search(
        rf"(?i)((?:{word})\b[^.!?\n]{{0,40}}(?:caption|title|heading|number)[^.!?\n]{{5,200}}"
        rf"|(?:(?:caption|title)\b[^.!?\n]{{0,80}}{word})[^.!?\n]{{0,120}})[.!?]?",
        flat,
    )
    if not match:
        return ""
    value = _clip_value(match.group(1), (
        "Size", "Orientation", "Spacing", "Margins", "Font", "Pagination", "Citation",
        "Heading", "Alignment", "Layout for Tables", "Layout for Figures",
        "a.", "b.", "c.", "d.", "e.", "f.", "g.", "h.", "i.", "j.",
    ))
    return value if _looks_like_layout_rule(value) else ""


def _value_after_label(flat: str, labels: tuple[str, ...], stop_words: tuple[str, ...]) -> str:
    label_alt = "|".join(re.escape(label) for label in labels)
    stop_alt = _stop_pattern(stop_words)
    match = re.search(
        rf"(?i)\b(?:{label_alt})\b(?:\s*[)\].-]*)?\s*"
        rf"(?:[:：=\-\u2013]|is|are|of|should be|must be)?\s*"
        rf"(.+?)(?=\s{{2,}}|\s+(?:{stop_alt})|$)",
        flat,
    )
    if not match:
        # Looser window: label then value within ~60 chars.
        match = re.search(
            rf"(?i)\b(?:{label_alt})\b.{{0,12}}?([A-Za-z0-9][A-Za-z0-9 .\"″'/\-]{{0,80}})",
            flat,
        )
    if not match:
        return ""
    return _clip_value(match.group(1), stop_words)


def _line_value(text: str, labels: tuple[str, ...]) -> str:
    """'Label: value' on one line (or the label alone with the value on the next line), so values may
    contain words like 'page' or 'bottom' that stop the flattened label search."""
    lines = [line.strip(" \t•●▪◦*-") for line in (text or "").replace("\r", "\n").split("\n")]
    label_alt = "|".join(re.escape(label) for label in labels)
    pattern = re.compile(rf"^(?:{label_alt})\s*(?:[:：=\u2013]|\t)\s*(.*)$", re.I)
    alone = re.compile(rf"^(?:{label_alt})\s*[:：]?$", re.I)
    for index, line in enumerate(lines):
        match = pattern.match(line)
        if match and match.group(1).strip(" :："):
            return match.group(1).strip(" :：")[:200]
        if match or alone.match(line):
            following = next((item for item in lines[index + 1 :] if item.strip(" :：")), "").strip(" :：")
            # Next outline heading is not this label's value.
            if not following or alone.match(following) or re.match(r"^[a-k]\.\s", following, re.I):
                return ""
            # Layout / caption rules are often a full sentence; other label values stay short.
            max_len = 300 if re.search(r"layout|caption|naming|title convention", line, re.I) else 120
            if len(following) <= max_len:
                return following
    return ""


def _parse_paper_size(value: str) -> dict:
    text = (value or "").strip()
    if not text:
        return {}
    # "8 1/2 x 11" / "8½ x 11" - normalize before digit×digit matching (avoids "2 x 11").
    text = re.sub(
        r"\b(\d+)\s+(\d+)\s*/\s*(\d+)\b",
        lambda match: str(int(match.group(1)) + int(match.group(2)) / int(match.group(3))),
        text,
    )
    text = re.sub(r"\b(\d+)\s*½\b", lambda match: str(int(match.group(1)) + 0.5), text)
    upper = text.upper()
    out: dict = {}
    # Require a dimension pair (8.5 x 14) - bare "14." from outline numbering is not Legal size.
    if re.search(r"\bLEGAL\b", upper) or re.search(
        r"8\.5\s*(?:inches?|in|[\"″])?\s*[x×by]\s*14\b", upper
    ):
        out["name"] = "LEGAL"
        out["label"] = "8.5 x 14"
        out["width_inches"] = 8.5
        out["height_inches"] = 14.0
    elif re.search(r"\bA4\b", upper) or re.search(r"8\.27|210\s*[x×]\s*297", upper):
        out["name"] = "A4"
        out["label"] = "8.27 x 11.69"
        out["width_inches"] = 8.27
        out["height_inches"] = 11.69
    elif (
        re.search(r"\bLETTER\b", upper)
        or re.search(r"\bSHORT\s*BOND\b", upper)
        or re.search(r"8\.5\s*(?:inches?|in|[\"″])?\s*[x×by]\s*11\b", upper)
        or (re.search(r"8\.5", upper) and re.search(r"\b11\b", upper)
            and not re.search(r"8\.5\s*(?:inches?|in|[\"″])?\s*[x×by]\s*14\b", upper))
    ):
        out["name"] = "LETTER"
        out["label"] = "8.5 x 11"
        out["width_inches"] = 8.5
        out["height_inches"] = 11.0
    dims = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:inches?|in|″|\")?\s*[x×by]\s*(\d+(?:\.\d+)?)\s*(?:inches?|in|″|\")?",
        text,
        re.I,
    )
    if dims and "width_inches" not in out:
        width = float(dims.group(1))
        height = float(dims.group(2))
        # Ignore scrap matches like "2 x 11" from a broken fraction parse.
        if width >= 5 and height >= 5:
            out["width_inches"] = width
            out["height_inches"] = height
            out.setdefault("label", f"{dims.group(1)} x {dims.group(2)}")
    elif out.get("label"):
        pass
    elif re.search(r"\b(?:A[3-5]|folio|executive|tabloid|bond)\b", text, re.I):
        out["label"] = text[:80]
    return out


UNICODE_FRACTIONS = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3, "⅛": 0.125, "⅜": 0.375, "⅝": 0.625}
WORD_NUMBERS = {"half": 0.5, "one": 1.0, "two": 2.0, "three": 3.0}
UNIT_TO_INCHES = {"cm": 1 / 2.54, "mm": 1 / 25.4, "pt": 1 / 72, "point": 1 / 72, "points": 1 / 72}
# PDF extractors often emit curly quotes / primes instead of ASCII " for inches.
_INCH_MARK_CHARS = "\"“”″〞′’'"
_INCH_OR_LENGTH_UNIT = rf"(?:inches|inch|in|cm|mm|pt|points?|[{re.escape(_INCH_MARK_CHARS)}]+)"
# A measurement as written in a guide: "1.5", "1 ½", "1/2", "2.54 cm", "25mm", '1"'.
MEASURE_PATTERN = (
    r"(?:\d+\s+\d+\s*/\s*\d+|\d*\s*[½¼¾⅓⅔⅛⅜⅝]|\d+\s*/\s*\d+|\d+(?:[.,]\d+)?)"
    rf"\s*(?:{_INCH_OR_LENGTH_UNIT})?"
)


def _normalize_inch_marks(text: str) -> str:
    """Turn PDF curly quotes / primes after a number into ASCII inch marks."""
    if not text:
        return text
    # 1.00” / 1.00 '' / 1″ → 1.00"
    return re.sub(
        rf"(\d)\s*([{_INCH_MARK_CHARS}]{{1,2}})",
        r'\1"',
        str(text),
    )


def parse_length_inches(value) -> float | None:
    """'1.5', '1 ½ inches', '1/2"', '2.54 cm', '25 mm', 'one inch', 'one tab' -> inches."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        return number if 0 <= number <= 5 else None
    text = str(value or "").strip().lower().replace(",", ".")
    if not text:
        return None
    # "1 tab" / "one tab" — the leading digit is a tab count, not inches.
    if re.search(r"\btabs?\b", text):
        from app.indent_check import _parse_indent_inches

        return _parse_indent_inches(text)
    amount = None
    unit_text = text
    mixed = re.search(r"(\d+)\s+(\d+)\s*/\s*(\d+)", text)
    fraction = re.search(r"(\d+)\s*/\s*(\d+)", text)
    glyph = re.search(r"(\d+)?\s*([½¼¾⅓⅔⅛⅜⅝])", text)
    decimal = re.search(r"\d+(?:\.\d+)?", text)
    if mixed and int(mixed.group(3)):
        amount = int(mixed.group(1)) + int(mixed.group(2)) / int(mixed.group(3))
        unit_text = text[mixed.end():]
    elif glyph:
        amount = float(glyph.group(1) or 0) + UNICODE_FRACTIONS[glyph.group(2)]
        unit_text = text[glyph.end():]
    elif fraction and int(fraction.group(2)):
        amount = int(fraction.group(1)) / int(fraction.group(2))
        unit_text = text[fraction.end():]
    elif decimal:
        amount = float(decimal.group(0))
        unit_text = text[decimal.end():]
    else:
        words = re.search(r"\b(half|one|two|three)(?:\s+and\s+a\s+half)?\b", text)
        if words:
            amount = WORD_NUMBERS[words.group(1)] + (0.5 if "and a half" in words.group(0) else 0.0)
            unit_text = text[words.end():]
    if amount is None:
        return None
    unit = re.match(r"\s*(cm|mm|points?|pt)\b", unit_text)
    if unit:
        amount *= UNIT_TO_INCHES[unit.group(1)]
    amount = round(amount, 4)
    return amount if 0 <= amount <= 5 else None


def parse_line_spacing(value) -> float | None:
    """'Double', 'single', '1.5 lines', 'one and a half', '1.15' -> a line-spacing multiple."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        return number if 0.8 <= number <= 3.0 else None
    text = str(value or "").strip().lower().replace(",", ".")
    if not text:
        return None
    if re.search(r"\bdouble\b", text):
        return 2.0
    if re.search(r"\bsingle\b", text):
        return 1.0
    if re.search(r"one[\s-]+and[\s-]+a[\s-]+half|1\s*½", text):
        return 1.5
    if re.search(r"\d\s*(?:pt|points?)\b", text):
        return None
    number = re.search(r"\d+(?:\.\d+)?", text)
    if not number:
        return None
    spacing = float(number.group(0))
    return spacing if 0.8 <= spacing <= 3.0 else None


def parse_alignment(value) -> str | None:
    text = str(value or "").strip().lower()
    if not text:
        return None
    if re.search(r"justif|\bfull\b|\bboth\b", text):
        return "justify"
    if re.search(r"cent(?:er|re)", text):
        return "center"
    if re.search(r"\bright\b", text):
        return "right"
    if re.search(r"\bleft\b", text):
        return "left"
    return None


# Explicit citation-style naming only — venue strings like "IEEE 802.11" must not fill this.
_CITATION_STYLE_EXPLICIT_RE = re.compile(
    r"(?i)(?:\b(?:citation|reference|referencing|bibliography)\s+(?:style|format|system)\b"
    r"|\bcite\s+(?:using|in|with)\b|\bin\s+(?:APA|MLA|IEEE)\s+(?:style|format)\b)"
    r".{0,40}\b(APA|MLA|IEEE)\b"
    r"|\b(APA|MLA|IEEE)\b\s*(?:7th|6th)?\s*(?:edition\s+)?(?:style|format|citation|referencing)\b"
)

_BODY_STYLE_NAMES = frozenset(
    {
        "para",
        "normal",
        "body text",
        "bodytext",
        "paracontinue",
        "postheadpara",
        "body",
        "manuscript",
        "text body",
        "plaintext",
    }
)

# Word built-in "Heading 1" plus publisher template styles ("Head1", "H1", "heading1").
_HEADING_STYLE_RE = re.compile(r"^(?:heading\s*|head\s*|h)([1-9])\b", re.I)
_WORD_BUILTIN_HEADING_RE = re.compile(r"^heading\s*[1-9]\b", re.I)
_CAPTION_STYLE_RE = re.compile(
    r"(?i)\b(?:caption|table\s*caption|figure\s*caption|table\s*title|figure\s*title)\b"
)
# Labeled school guides often use built-in Heading styles for their own outline
# ("1. Page Setup") — those must not become manuscript heading-size rules.
_LABELED_MECHANICS_GUIDE_RE = re.compile(
    r"(?i)(?:font\s*type\s*:|top\s*margin\s*:|line\s*spacing\s*:|first(?:-|\s*)line\s*indent|"
    r"\borientation\s*:|\bindention\s*:|font\s*size\s*:|paper\s*size\s*:)",
)
_TABLE_CAPTION_LINE_RE = re.compile(
    r"^\s*table\s+(\d+(?:\.\d+)*)\b\s*[:.\-\u2013]?\s*(.*)$", re.I
)
_FIGURE_CAPTION_LINE_RE = re.compile(
    r"^\s*(figure|fig\.?)\s+(\d+(?:\.\d+)*)\b\s*[:.\-\u2013]?\s*(.*)$", re.I
)


def citation_style_explicitly_named(text: str | None) -> str | None:
    """Return APA/MLA/IEEE only when the guide explicitly names a citation style."""
    flat = _flatten_mechanics_text(text or "")
    if not flat:
        return None
    match = _CITATION_STYLE_EXPLICIT_RE.search(flat)
    if not match:
        return None
    style = next((g for g in match.groups() if g), None)
    return style.upper() if style else None


def _is_body_style_name(style: str | None) -> bool:
    name = str(style or "").strip().lower()
    return name in _BODY_STYLE_NAMES or name.startswith("para") or name.startswith("postheadpara")


def _looks_like_labeled_mechanics_guide(text: str | None) -> bool:
    """True for outline/label guides (Font type:, Top margin:) vs submission templates."""
    hits = _LABELED_MECHANICS_GUIDE_RE.findall(text or "")
    return len(hits) >= 3


def _majority_value(counts: dict, *, min_n: int = 1, min_share: float = 0.5):
    """Return the majority key when it is common enough; else None."""
    if not counts:
        return None
    winner, n = max(counts.items(), key=lambda item: (item[1], str(item[0])))
    total = sum(counts.values())
    if n < min_n or (total > 0 and n / total < min_share):
        return None
    return winner


def embodied_body_alignment_from_paragraphs(paragraphs: list | None) -> str | None:
    """Majority body-paragraph alignment from DOCX styles (e.g. Para jc=both → justify)."""
    from collections import Counter

    counts: Counter[str] = Counter()
    for para in paragraphs or []:
        if not isinstance(para, dict):
            continue
        if not _is_body_style_name(para.get("style")):
            continue
        formatting = para.get("formatting") if isinstance(para.get("formatting"), dict) else {}
        align = str(formatting.get("alignment") or "").strip().lower()
        if align in {"left", "right", "center", "justify"}:
            counts[align] += 1
    if not counts:
        return None
    total = sum(counts.values())
    # Prefer embodied justify when it is a real body signal (template-as-guide DOCX).
    if counts.get("justify", 0) >= max(3, total // 3):
        return "justify"
    winner, n = counts.most_common(1)[0]
    if n >= 3 and n * 2 >= total:
        return winner
    return None


def _embodied_caption_line_structure(paragraphs: list | None, kind: str) -> str | None:
    """Detect one-line / label-then-title / title-then-label from real caption paragraphs."""
    from collections import Counter

    pattern = _TABLE_CAPTION_LINE_RE if kind == "table" else _FIGURE_CAPTION_LINE_RE
    other = _FIGURE_CAPTION_LINE_RE if kind == "table" else _TABLE_CAPTION_LINE_RE
    label = "Table" if kind == "table" else "Figure"
    paras = [p for p in (paragraphs or []) if isinstance(p, dict)]
    structures: Counter[str] = Counter()
    for index, para in enumerate(paras):
        source = str(para.get("source") or "body")
        if source in {"header", "footer", "table", "footnote", "endnote"}:
            continue
        style = str(para.get("style") or "")
        text = " ".join(str(para.get("text") or "").split()).strip()
        if not text:
            continue
        match = pattern.match(text)
        if not match:
            continue
        # Prefer caption-styled lines; still accept clear Table/Figure labels in body.
        title = (match.group(2) if kind == "table" else match.group(3) or "").strip()
        if title:
            structures["one_line"] += 1
            continue
        prev_text = (
            " ".join(str(paras[index - 1].get("text") or "").split()).strip() if index > 0 else ""
        )
        next_text = (
            " ".join(str(paras[index + 1].get("text") or "").split()).strip()
            if index + 1 < len(paras)
            else ""
        )
        if (
            prev_text
            and not pattern.match(prev_text)
            and not other.match(prev_text)
            and len(prev_text) <= 180
        ):
            structures["title_then_label"] += 1
        elif (
            next_text
            and not pattern.match(next_text)
            and not other.match(next_text)
            and len(next_text) <= 180
        ):
            structures["label_then_title"] += 1
        elif _CAPTION_STYLE_RE.search(style):
            structures["one_line"] += 1
    winner = _majority_value(structures, min_n=1, min_share=0.5)
    if winner == "one_line":
        return f"{label} number and title on one line"
    if winner == "label_then_title":
        return f"{label} number on one line, title on the next line"
    if winner == "title_then_label":
        return f"Title on one line, {label} number on the next line"
    return None


def embodied_rules_from_document(
    paragraphs: list | None,
    sections: list | None = None,
    existing: dict | None = None,
    text: str | None = None,
) -> tuple[dict, dict[str, str]]:
    """Fill Format Fields only from measurable template styles/layout.

    Unknown fields stay unset. Returns (partial_rules, field_sources).
    Never invents publisher-specific defaults; only majority signals from the file.
    """
    from collections import Counter, defaultdict

    existing = existing if isinstance(existing, dict) else {}
    partial: dict = {}
    sources: dict[str, str] = {}
    paras = [p for p in (paragraphs or []) if isinstance(p, dict)]
    guide_text = text or " ".join(
        str(para.get("text") or "") for para in paras[:120] if isinstance(para, dict)
    )
    skip_builtin_headings = _looks_like_labeled_mechanics_guide(guide_text)

    body_spacing: Counter[float] = Counter()
    body_align: Counter[str] = Counter()
    body_indent: Counter[float] = Counter()
    body_fonts: Counter[str] = Counter()
    body_sizes: Counter[float] = Counter()
    heading_sizes: dict[int, Counter[float]] = defaultdict(Counter)
    heading_bold: dict[int, Counter[bool]] = defaultdict(Counter)
    heading_align: dict[int, Counter[str]] = defaultdict(Counter)

    for para in paras:
        source = str(para.get("source") or "body")
        if source not in {"body", "textbox"}:
            continue
        para_text = " ".join(str(para.get("text") or "").split()).strip()
        if not para_text:
            continue
        style = str(para.get("style") or "")
        formatting = para.get("formatting") if isinstance(para.get("formatting"), dict) else {}
        heading_match = _HEADING_STYLE_RE.match(style.strip())
        runs = [r for r in (para.get("runs") or []) if isinstance(r, dict) and str(r.get("text") or "").strip()]

        if heading_match:
            # Built-in "Heading N" on a labeled mechanics DOCX is the guide's outline,
            # not the manuscript rule — still use publisher styles like Head1/H1.
            if skip_builtin_headings and _WORD_BUILTIN_HEADING_RE.match(style.strip()):
                continue
            level = int(heading_match.group(1))
            sizes = [float(r["size"]) for r in runs if r.get("size")]
            if sizes:
                heading_sizes[level][round(sizes[0], 1)] += 1
            bold_votes = [bool(r.get("bold")) for r in runs if r.get("bold") is not None]
            if bold_votes:
                heading_bold[level][bold_votes[0]] += 1
            align = str(formatting.get("alignment") or "").strip().lower()
            if align in {"left", "right", "center", "justify"}:
                heading_align[level][align] += 1
            continue

        if not _is_body_style_name(style):
            continue
        spacing = formatting.get("line_spacing")
        try:
            if spacing is not None:
                body_spacing[round(float(spacing), 3)] += 1
        except (TypeError, ValueError):
            pass
        align = str(formatting.get("alignment") or "").strip().lower()
        if align in {"left", "right", "center", "justify"}:
            body_align[align] += 1
        try:
            indent = formatting.get("first_line_indent_inches")
            if indent is not None:
                body_indent[round(float(indent), 3)] += 1
        except (TypeError, ValueError):
            pass
        for run in runs:
            font = str(run.get("font") or "").strip()
            if font:
                body_fonts[font] += 1
            try:
                if run.get("size") is not None:
                    body_sizes[round(float(run["size"]), 1)] += 1
            except (TypeError, ValueError):
                pass

    def _unset(path: str) -> bool:
        cur: object = existing
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return True
            cur = cur[part]
        return rule_unset(cur)

    spacing_val = _majority_value(body_spacing, min_n=2, min_share=0.5)
    if spacing_val is not None and _unset("line_spacing") and _unset("spacing"):
        # Snap near Word presets so Format Fields show Single/1.5/Double, not "1.304 (custom)".
        snapped = float(spacing_val)
        for preset in (1.0, 1.15, 1.5, 2.0):
            if abs(snapped - preset) < 0.05:
                snapped = preset
                break
        partial["line_spacing"] = snapped
        partial["spacing"] = f"{snapped:g}"
        sources["line_spacing"] = f"Embodied body style line spacing {snapped:g}"

    align_val = embodied_body_alignment_from_paragraphs(paras)
    if align_val and _unset("alignment"):
        partial["alignment"] = align_val
        sources["alignment"] = f"Embodied body style alignment {align_val}"

    indent_val = _majority_value(body_indent, min_n=2, min_share=0.5)
    if indent_val is not None and float(indent_val) > 0.05 and _unset("first_line_indent_inches") and _unset("indention"):
        partial["first_line_indent_inches"] = float(indent_val)
        partial["indention"] = f"{float(indent_val):g} inch"
        sources["first_line_indent_inches"] = f"Embodied body first-line indent {float(indent_val):g} in"

    font_name = _majority_value(body_fonts, min_n=2, min_share=0.45)
    font_size = _majority_value(body_sizes, min_n=2, min_share=0.45)
    font_out: dict = {}
    if font_name and _unset("font.type") and _unset("font.families"):
        font_out["type"] = str(font_name)
        font_out["families"] = [str(font_name)]
        sources["font.type"] = f"Embodied body font {font_name}"
    if font_size is not None and _unset("font.body_size") and _unset("font.sizes_points"):
        font_out["body_size"] = float(font_size)
        font_out["sizes_points"] = [float(font_size)]
        sources["font.body_size"] = f"Embodied body size {float(font_size):g} pt"

    heading_styles: dict = {}
    for level, size_counts in heading_sizes.items():
        size = _majority_value(size_counts, min_n=1, min_share=0.5)
        key = f"heading{level}_size"
        if size is not None and _unset(f"font.{key}"):
            font_out[key] = float(size)
            sources[f"font.{key}"] = f"Embodied Heading {level} size {float(size):g} pt"
        style_bits: dict = {}
        bold = _majority_value(heading_bold.get(level) or {}, min_n=1, min_share=0.5)
        if bold is True:
            style_bits["bold"] = True
        align = _majority_value(heading_align.get(level) or {}, min_n=1, min_share=0.5)
        if align:
            style_bits["alignment"] = align
        if style_bits and _unset(f"font.heading_styles.heading{level}"):
            heading_styles[f"heading{level}"] = style_bits
            sources[f"font.heading_styles.heading{level}"] = f"Embodied Heading {level} style"
    if heading_styles:
        font_out["heading_styles"] = heading_styles
    if font_out:
        partial["font"] = font_out

    # Section page setup (margins / paper) when prose did not set them.
    sects = [s for s in (sections or []) if isinstance(s, dict)]
    if sects:
        first = sects[0]
        margins: dict[str, float] = {}
        for side, key in (
            ("top", "top_margin_inches"),
            ("bottom", "bottom_margin_inches"),
            ("left", "left_margin_inches"),
            ("right", "right_margin_inches"),
        ):
            try:
                value = first.get(key)
                if value is not None:
                    margins[side] = round(float(value), 3)
            except (TypeError, ValueError):
                pass
        if margins and _unset("margins_inches"):
            # Only fill when at least one side is unset in existing nested dict.
            existing_margins = existing.get("margins_inches") if isinstance(existing.get("margins_inches"), dict) else {}
            fill = {
                side: inches
                for side, inches in margins.items()
                if rule_unset(existing_margins.get(side))
            }
            if fill and len(fill) >= 2:
                partial["margins_inches"] = {**existing_margins, **fill} if existing_margins else fill
                sources["margins_inches"] = "Embodied section margins from template page setup"
        try:
            width = float(first.get("page_width_inches"))
            height = float(first.get("page_height_inches"))
        except (TypeError, ValueError):
            width = height = 0.0
        if width > 0 and height > 0 and _unset("paper_size") and _unset("paper.size"):
            orientation = "Landscape" if width > height else "Portrait"
            paper = {"orientation": orientation}
            # Named sizes only when dimensions clearly match; else store raw size label.
            named = None
            dims = (round(width, 2), round(height, 2))
            if dims in {(8.5, 11.0), (11.0, 8.5)}:
                named = "LETTER"
            elif dims in {(8.5, 14.0), (14.0, 8.5)}:
                named = "LEGAL"
            elif dims in {(8.27, 11.69), (11.69, 8.27)}:
                named = "A4"
            if named:
                partial["paper_size"] = {
                    "name": named,
                    "width_inches": width,
                    "height_inches": height,
                }
                paper["size"] = named.title() if named != "A4" else "A4"
            else:
                partial["paper_size"] = {"width_inches": width, "height_inches": height}
                paper["size"] = f"{width:g} x {height:g}"
            if _unset("paper") or _unset("paper.orientation"):
                existing_paper = existing.get("paper") if isinstance(existing.get("paper"), dict) else {}
                partial["paper"] = {**existing_paper, **paper}
            sources["paper_size"] = f"Embodied page size {width:g} x {height:g} in"

        # Page-number header/footer setup from the template section (publisher-agnostic).
        page_number = first.get("page_number") if isinstance(first.get("page_number"), dict) else None
        if page_number and _unset("pagination") and _unset("pagination.position"):
            pagination_out: dict = {}
            shown = page_number.get("shown")
            where = str(page_number.get("where") or "").strip().lower()
            align = str(page_number.get("align") or "").strip().lower()
            if shown is False:
                pagination_out["position"] = PAGE_NO_NUMBERS
            elif where in {"header", "footer"} and align in {"left", "right", "center", "centre"}:
                vertical = "Top" if where == "header" else "Bottom"
                horizontal = "center" if align in {"center", "centre"} else align
                pagination_out["position"] = canonical_page_position(f"{vertical} {horizontal}")[:120]
            if pagination_out.get("position"):
                if page_number.get("first_page_hidden"):
                    pagination_out["title_page"] = canonical_title_page("No page number shown")
                partial["pagination"] = pagination_out
                sources["pagination"] = "Embodied section page-number setup from template"

    def _layout_should_prefer_embodied(value) -> bool:
        """True when narrative layout text should yield to measured caption structure."""
        text_value = ""
        if isinstance(value, list) and value:
            # Multiple entries already look like a duplicate fill — prefer one structure rule.
            if len([item for item in value if str(item or "").strip()]) > 1:
                return True
            text_value = str(value[0] or "")
        else:
            text_value = str(value or "")
        cleaned = text_value.strip()
        if not cleaned:
            return True
        # Narrative clips like: figure caption, apply the style “FigureCaption
        quote_chars = cleaned.count('"') + cleaned.count("“") + cleaned.count("”")
        if quote_chars % 2 == 1:
            return True
        if cleaned.endswith(("(", "[", "{", "-", "—", "–", ",", ";", ":", "“", '"')):
            return True
        if re.search(r"(?i)\bstyle\s+[“\"][A-Za-z0-9_-]+$", cleaned):
            return True
        # Long “must have … style applied” prose duplicates the real caption structure rule.
        if len(cleaned) > 80 and re.search(
            r"(?i)\b(?:style|applied|must have|gallery|template)\b", cleaned
        ):
            return True
        return len(cleaned) < 24

    if _unset("table_layout_requirements") and _unset("table_layout"):
        table_layout = _embodied_caption_line_structure(paras, "table")
        if table_layout:
            partial["table_layout_requirements"] = [table_layout]
            sources["table_layout_requirements"] = f"Embodied from template captions: {table_layout}"
    elif _layout_should_prefer_embodied(
        existing.get("table_layout_requirements") or existing.get("table_layout")
    ):
        table_layout = _embodied_caption_line_structure(paras, "table")
        if table_layout:
            partial["table_layout_requirements"] = [table_layout]
            sources["table_layout_requirements"] = f"Embodied from template captions: {table_layout}"

    if _unset("figure_layout_requirements") and _unset("figure_layout"):
        figure_layout = _embodied_caption_line_structure(paras, "figure")
        if figure_layout:
            partial["figure_layout_requirements"] = [figure_layout]
            sources["figure_layout_requirements"] = f"Embodied from template captions: {figure_layout}"
    elif _layout_should_prefer_embodied(
        existing.get("figure_layout_requirements") or existing.get("figure_layout")
    ):
        figure_layout = _embodied_caption_line_structure(paras, "figure")
        if figure_layout:
            partial["figure_layout_requirements"] = [figure_layout]
            sources["figure_layout_requirements"] = f"Embodied from template captions: {figure_layout}"

    return partial, sources


def _deep_fill_unset(base: dict, fill: dict) -> dict:
    """Merge fill into base only where base keys are missing or IGNORE."""
    out = dict(base or {})
    for key, value in (fill or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_fill_unset(out[key], value)
        elif key not in out or rule_unset(out.get(key)):
            out[key] = value
        elif isinstance(value, dict) and not isinstance(out.get(key), dict):
            out[key] = value
    return out


def apply_template_extract_guards(
    rules: dict | None,
    text: str | None = None,
    paragraphs: list | None = None,
    sections: list | None = None,
) -> dict:
    """Publisher-agnostic guards for template-as-guide extracts.

    - Leave citation_style blank unless the guide explicitly names APA/MLA/IEEE
      (do not keep venue inferences like IEEE 802.11).
    - Fill unset Format Fields from embodied DOCX/PDF styles and section layout.
    - When DOCX body styles embody justify, prefer that over a narrative \"left\" guess.
    """
    out = dict(rules or {})
    explicit = citation_style_explicitly_named(text)
    if explicit:
        out["citation_style"] = explicit
    else:
        out.pop("citation_style", None)

    embodied = embodied_body_alignment_from_paragraphs(paragraphs)
    current = str(out.get("alignment") or "").strip().lower() or None
    if embodied == "justify" and current in {None, "left"}:
        # Conflict or empty: embodied Para/body justify wins over a narrative left guess.
        out["alignment"] = "justify"
    elif embodied and current is None:
        out["alignment"] = embodied

    partial, sources = embodied_rules_from_document(paragraphs, sections, out, text=text)
    if partial:
        # Truncated narrative layouts should yield to embodied caption structure.
        for key in ("table_layout_requirements", "figure_layout_requirements"):
            if key in partial:
                out.pop(key, None)
                out.pop(key.replace("_requirements", ""), None)
        out = _deep_fill_unset(out, partial)
    if sources:
        field_sources = dict(out.get("field_sources") or {})
        for key, note in sources.items():
            if key in {
                "table_layout_requirements",
                "figure_layout_requirements",
            } and key in (partial or {}):
                field_sources[key] = note
            else:
                field_sources.setdefault(key, note)
        out["field_sources"] = field_sources
    return out


def _parse_spacing(value: str) -> float | None:
    return parse_line_spacing(value)


def _parse_inches(value: str) -> float | None:
    return parse_length_inches(value)


MARGIN_SIDES = ("top", "bottom", "left", "right", "gutter", "header", "footer")
_MARGIN_SIDE_ALT = "|".join(MARGIN_SIDES)
# "1.5 inch" / '1"' / '1.00”' - unit required so "page 1 on the left" is not a margin.
_MEASURE_WITH_UNIT = (
    r"(?:\d+\s+\d+\s*/\s*\d+|\d*\s*[½¼¾⅓⅔⅛⅜⅝]|\d+\s*/\s*\d+|\d+(?:[.,]\d+)?)"
    rf"(?:\s*|-)(?:{_INCH_OR_LENGTH_UNIT})"
)
# After a clear "Top, Right and Bottom:" label, PDFs sometimes drop the inch mark entirely.
_MEASURE_AFTER_SIDE_LIST = (
    rf"(?:{_MEASURE_WITH_UNIT}|"
    r"(?:\d+(?:[.,]\d+)?)"
    r"(?=\s*(?:$|[.;,)\]}]|to\b|for\b|and\b|left\b|right\b|top\b|bottom\b|gutter\b|header\b|footer\b)))"
)


def _sides_from_margin_phrase(phrase: str, already: dict[str, float]) -> list[str]:
    """'the right, top and bottom' / 'all other sides' -> side names."""
    text = (phrase or "").lower()
    if re.search(r"\b(?:other|remaining|rest)\b", text):
        return [side for side in ("top", "bottom", "left", "right") if side not in already]
    if re.search(r"\b(?:all|every|each)\s+(?:sides?|margins?)\b", text):
        return ["top", "bottom", "left", "right"]
    return [side for side in MARGIN_SIDES if re.search(rf"\b{side}\b", text)]


def _simple_margin_amount(value: str) -> float | None:
    """Accept '1' or '1.5 inch', not '1 inch on the right' assigned to the wrong side."""
    amount = parse_length_inches(value)
    if amount is None:
        return None
    if re.search(rf"\b(?:{_MARGIN_SIDE_ALT})\b", value or "", re.I):
        return None
    return amount


_CORE_MARGIN_SIDES = ("top", "bottom", "left", "right")


def iter_uniform_margin_mentions(text: str) -> list[tuple[int, float]]:
    """Document-ordered (start, inches) for side-less / all-sides margin phrases.

    Used for all-sides fill and later-wins conflict detection. Side-specific
    phrases ("1.5 inch on the left") are intentionally excluded.
    """
    flat = _normalize_inch_marks(str(text or ""))
    if not flat.strip():
        return []
    measure = _MEASURE_WITH_UNIT
    patterns = (
        rf"\ball\s+(?:four\s+|the\s+)?(?:page\s+)?margins?\b[^.]{{0,80}}?({measure})",
        rf"\bmargins?\s+on\s+(?:all|every|each)\s+sides?\b[^.]{{0,40}}?({measure})",
        rf"({measure})\s+margins?\s+on\s+(?:all|every|each)\s+sides?\b",
        rf"({measure})\s+on\s+(?:all|every|each)\s+sides?\b",
        rf"\bset\s+margins?\s+to\s+({measure})",
        rf"\bmargins?\s+(?:should\s+be|must\s+be|shall\s+be|are|is)\s+({measure})"
        rf"(?:\s+on\s+(?:all|every|each)\s+sides?)?",
        # "Margins 1 inch" / "Margins: 1 inch" / "margins of 1\"" (of/:/= optional).
        rf"\bmargins?\s*(?:of|:|=)?\s*({MEASURE_PATTERN})(?:\s+on\s+(?:all|every|each)\s+sides?)?",
        rf"({measure})\s+(?:on\s+all\s+sides\s+)?margins?\b",
    )
    found: list[tuple[int, float]] = []
    seen: set[tuple[int, float]] = set()
    for pattern in patterns:
        for match in re.finditer(pattern, flat, re.I):
            raw = next((group for group in match.groups() if group), None)
            amount = parse_length_inches(raw) if raw else None
            if amount is None:
                continue
            # Skip when this match is clearly tied to a named side only
            # (e.g. "left margins: 1 inch") — those are handled elsewhere.
            span = flat[max(0, match.start() - 24) : match.end() + 8]
            if re.search(
                rf"(?i)\b(?:{_MARGIN_SIDE_ALT})\s+margins?\b",
                span,
            ) and not re.search(r"(?i)\b(?:all|every|each|other|remaining)\b", span):
                continue
            key = (match.start(), round(float(amount), 4))
            if key in seen:
                continue
            seen.add(key)
            found.append((match.start(), float(amount)))
    found.sort(key=lambda item: item[0])
    return found


def _extract_margins(flat: str, stop_words: tuple[str, ...]) -> dict[str, float]:
    """Labeled 'Top: 1' and prose '1.5 inch on the left, 1 inch on the right, top and bottom'."""
    margins: dict[str, float] = {}
    flat = _normalize_inch_marks(flat)
    window_match = re.search(r"\bmargins?\b.{0,500}", flat, re.I)
    window = window_match.group(0) if window_match else flat
    # Sides may be listed just before the word "margins" ("Top and bottom margins: 1 inch").
    lead_match = re.search(r".{0,120}\bmargins?\b.{0,500}", flat, re.I)
    lead_window = lead_match.group(0) if lead_match else flat

    # "All margins should be 1 inch" / "Margins on all sides: 1 inch".
    all_sides = re.search(
        rf"\ball\s+(?:four\s+|the\s+)?(?:page\s+)?margins?\b[^.]{{0,80}}?({_MEASURE_WITH_UNIT})"
        rf"|\bmargins?\s+on\s+(?:all|every|each)\s+sides?\b[^.]{{0,40}}?({_MEASURE_WITH_UNIT})"
        rf"|({_MEASURE_WITH_UNIT})\s+margins?\s+on\s+(?:all|every|each)\s+sides?\b",
        lead_window,
        re.I,
    )
    if all_sides:
        amount = parse_length_inches(next(group for group in all_sides.groups() if group))
        if amount is not None:
            for side in _CORE_MARGIN_SIDES:
                margins[side] = amount

    # "Top, Right and Bottom: 1.00\"" / "(left, right, top and bottom) should be 1.5 inches".
    # Also "Top, Right and Bottom: 1.00" when the PDF dropped the inch mark.
    side_list = rf"(?:{_MARGIN_SIDE_ALT})(?:\s*(?:,|and|&|/)\s*(?:the\s+)?(?:{_MARGIN_SIDE_ALT}))+"
    listed = re.compile(
        rf"\b({side_list})\b\s*\)?\s*(?:margins?\s*)?"
        rf"(?::|=|-|\u2013|\u2014|should\s+be|must\s+be|shall\s+be|are|is|of|at)?\s*"
        rf"(?:set\s+(?:to|at)\s+)?({_MEASURE_AFTER_SIDE_LIST})",
        re.I,
    )
    for match in listed.finditer(lead_window):
        amount = parse_length_inches(match.group(2))
        if amount is None:
            continue
        for side in re.findall(rf"\b(?:{_MARGIN_SIDE_ALT})\b", match.group(1), re.I):
            margins[side.lower()] = amount

    prose = re.compile(
        rf"({_MEASURE_WITH_UNIT})\s*(?:on|for|at)\s+(?:the\s+)?(.*?)(?=(?:{_MEASURE_WITH_UNIT})\s*(?:on|for|at)\b|$)",
        re.I,
    )
    for match in prose.finditer(window):
        amount = parse_length_inches(match.group(1))
        if amount is None:
            continue
        phrase = match.group(2)
        if not re.search(rf"\b(?:{_MARGIN_SIDE_ALT}|sides?|margins?)\b", phrase, re.I):
            continue
        for side in _sides_from_margin_phrase(phrase, margins):
            margins[side] = amount

    before_side = re.compile(
        rf"({_MEASURE_WITH_UNIT})\s+(?:on\s+(?:the\s+)?)?({_MARGIN_SIDE_ALT})\s+margins?\b",
        re.I,
    )
    for match in before_side.finditer(window):
        amount = parse_length_inches(match.group(1))
        if amount is not None:
            margins[match.group(2).lower()] = amount

    for side in MARGIN_SIDES:
        if side in margins:
            continue
        # Prefer "Top: 1" labels - incidental "Top" in intro prose must not win.
        colon = re.search(rf"\b{side}\s*:\s*({MEASURE_PATTERN})", flat, re.I)
        amount = parse_length_inches(colon.group(1)) if colon else None
        if amount is None:
            side_raw = _value_after_label(
                flat,
                (f"{side.capitalize()} margin", f"{side} margin", side.capitalize(), side),
                stop_words,
            )
            amount = _simple_margin_amount(side_raw) if side_raw else None
        if amount is None:
            match = re.search(
                rf"\b{side}\s+margins?\s*(?:of|:|=|should be|must be)?\s*({MEASURE_PATTERN})",
                flat,
                re.I,
            )
            if match:
                amount = parse_length_inches(match.group(1))
        if amount is not None:
            margins[side] = amount

    # "... and all other margins 1 inch" fills only the sides not named yet.
    others = re.search(
        rf"\b(?:other|remaining)\s+(?:sides?|margins?)\b[^.]{{0,40}}?({_MEASURE_WITH_UNIT})",
        lead_window,
        re.I,
    )
    if others and margins:
        amount = parse_length_inches(others.group(1))
        if amount is not None:
            for side in _CORE_MARGIN_SIDES:
                margins.setdefault(side, amount)

    # Side-less / uniform phrases ("Margins should be 1 inch", "Set margins to 1.25 inches").
    # When several uniform amounts appear, the later mention wins.
    mentions = iter_uniform_margin_mentions(flat)
    if mentions:
        later = mentions[-1][1]
        core_present = [side for side in _CORE_MARGIN_SIDES if side in margins]
        if not core_present:
            for side in _CORE_MARGIN_SIDES:
                margins[side] = later
        else:
            core_values = {margins[side] for side in core_present}
            # Uniform block already filled all four equally — prefer later conflicting amount.
            if (
                len(core_present) == 4
                and len(core_values) == 1
                and len({round(amount, 4) for _, amount in mentions}) > 1
            ):
                for side in _CORE_MARGIN_SIDES:
                    margins[side] = later
    return margins


KNOWN_FONTS = (
    "Times New Roman",
    "Arial Black",
    "Arial Narrow",
    "Arial",
    "Book Antiqua",
    "Bookman Old Style",
    "Calibri",
    "Cambria",
    "Candara",
    "Century Gothic",
    "Century Schoolbook",
    "Century",
    "Comic Sans MS",
    "Consolas",
    "Constantia",
    "Corbel",
    "Courier New",
    "Franklin Gothic Medium",
    "Garamond",
    "Georgia",
    "Helvetica",
    "Impact",
    "Lucida Console",
    "Lucida Sans Unicode",
    "Microsoft Sans Serif",
    "Palatino Linotype",
    "Rockwell",
    "Segoe UI",
    "Tahoma",
    "Trebuchet MS",
    "Verdana",
)


def _font_families_in(text: str) -> list[str]:
    """Font families named in the text, in the order they appear ('Times' means Times New Roman)."""
    found: dict[str, int] = {}
    for family in KNOWN_FONTS:
        match = re.search(rf"\b{re.escape(family)}\b", text or "", re.I)
        if match:
            found[family] = match.start()
    if "Times New Roman" not in found:
        # Capitalized "Times" next to a font word or point size, so "three times" is ignored.
        for match in re.finditer(r"\bTimes\b(?!\s+New\b)(?:\s+Roman\b)?", text or ""):
            nearby = (text or "")[max(0, match.start() - 50) : match.end() + 50]
            if re.search(r"\b(?:font|typeface|pt|points?)\b", nearby, re.I):
                found["Times New Roman"] = match.start()
                break
    return sorted(found, key=found.get)


MECHANICS_GUIDE_SIGNAL_RE = re.compile(
    r"\b(?:"
    r"margin(?:s)?|font\s*size|line\s*spacing|heading\s*[1-9]|page\s*number|"
    r"paper\s*size|typeface|format\s*mechanics|indent(?:ion|ation)?|"
    r"citation\s*style|times\s*new\s*roman|body\s*(?:text|font)\s*size|"
    r"layout\s+for\s+(?:tables|figures)|pagination|"
    # Template-as-guide vocabulary (publisher-agnostic; not ACM-specific).
    r"submission\s+template|manuscript\s+template|author\s+guidelines?|"
    r"camera[\s-]?ready|figure\s+caption|table\s+caption|alt[\s-]?text|"
    r"figure\s+description|styles?\s+gallery|document\s+styles?|"
    r"formatting\s+(?:requirements?|guidelines?|instructions?)|"
    r"prepare\s+your\s+(?:manuscript|submission)|word\s+styles?"
    r")\b",
    re.I,
)
MANUSCRIPT_SIGNAL_RE = re.compile(
    r"\b(?:"
    r"acknowledgements?|chapter\s+(?:\d+|[ivxlcdm]+)|table\s+of\s+contents|"
    r"review\s+of\s+(?:related\s+)?literature|statement\s+of\s+the\s+problem|"
    r"methodology|findings\s+and\s+discussion|scope\s+and\s+delimitation|"
    r"significance\s+of\s+the\s+study|definition\s+of\s+terms|"
    r"references|bibliography|appendi(?:x|ces)"
    r")\b",
    re.I,
)


def _mechanics_rule_count(rules: dict | None) -> int:
    """How many concrete format fields were extracted (not nested containers alone)."""
    if not isinstance(rules, dict):
        return 0
    count = 0
    for key, value in rules.items():
        if key == "font" and isinstance(value, dict):
            count += sum(1 for item in value.values() if item not in (None, "", [], {}))
        elif isinstance(value, dict):
            count += sum(1 for item in value.values() if item not in (None, "", [], {}))
        elif isinstance(value, list):
            count += sum(1 for item in value if str(item).strip())
        elif value not in (None, "", [], {}):
            count += 1
    return count


def _looks_like_font_color(value: str) -> bool:
    """True when text looks like a named/hex font color, not figure-accessibility prose."""
    text = str(value or "").strip()
    if not text or len(text) > 48:
        return False
    if re.search(r"(?i)\b(?:vision|figures?|grayscale|chart|graph|pattern|indicated)\b", text):
        return False
    if re.fullmatch(r"#?[0-9A-Fa-f]{3,8}", text):
        return True
    if re.fullmatch(r"(?i)rgb\s*\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*\)", text):
        return True
    return bool(
        re.fullmatch(
            r"(?i)(?:black(?:\s*/\s*automatic)?|automatic|white|red|blue|green|navy|"
            r"gray|grey|dark\s+blue|dark\s+gray|dark\s+grey)",
            text,
        )
    )


def assert_mechanics_guide(text: str, rules: dict | None = None) -> None:
    """Reject manuscript uploads in the format-mechanics extractor.

    Raises DocumentError when the document looks like a thesis/paper rather than
    an institutional format guide. School guides often omit our sample schema
    titles (e.g. \"Margins (in inches)\"); scraped rules + format vocabulary are
    enough to accept. Schema gaps are surfaced later via validation issues.
    """
    body = str(text or "")
    words = len(body.split())
    guide_hits = len(MECHANICS_GUIDE_SIGNAL_RE.findall(body[:20_000]))
    manuscript_hits = len(MANUSCRIPT_SIGNAL_RE.findall(body[:12_000]))
    rule_count = _mechanics_rule_count(rules)

    # Schema categories (Margins, Paper, Font, …) present as labeled sections.
    # Skip the full schema walk when we already have enough concrete rules — it was
    # adding noticeable latency on large templates during /mechanics/extract.
    if rule_count >= 5:
        categories_present = 3
    else:
        try:
            from app.mechanics_validate import validate_mechanics_document

            schema = validate_mechanics_document(body, rules=None)
            missing_categories = sum(
                1 for issue in schema.get("issues") or [] if issue.get("code") == "missing_category"
            )
        except Exception:
            missing_categories = 9
        categories_present = 9 - missing_categories
    manuscript_msg = (
        "This file looks like a manuscript, not a format mechanics guide. "
        "Upload your institution’s formatting guidelines (margins, fonts, headings, pagination), "
        "then upload the manuscript in Step 3 - Upload & Analyze."
    )
    sparse_msg = (
        "No format mechanics rules were found in this document. "
        "Upload a format guide that lists requirements such as margins, font, spacing, "
        "or heading sizes - not the manuscript itself."
    )

    # Sample / school guides that already match our labeled schema.
    if categories_present >= 3:
        return

    # Typical institutional outlines (Capstone, PLSU, Mapúa, …): extractable
    # margin/font/spacing rules plus format vocabulary, even without our titles.
    if rule_count >= 3 and guide_hits >= 2:
        return

    # Embodied template styles (Head1/Para/margins from the DOCX) are strong
    # evidence the upload is a submission template used as a format guide.
    field_sources = rules.get("field_sources") if isinstance(rules, dict) else None
    embodied = isinstance(field_sources, dict) and len(field_sources) >= 2
    if embodied and rule_count >= 3:
        return
    if rule_count >= 6 and guide_hits >= 1:
        return

    # Template-as-guide docs: long Word/PDF templates with instruction + style
    # vocabulary (figure captions, submission template, document styles, …).
    # Accept when format signals are strong even if manuscript section words appear
    # in example content — still reject sparse manuscript-only uploads below.
    template_as_guide = (
        (guide_hits >= 3 and rule_count >= 2)
        or (guide_hits >= 4 and (rule_count >= 1 or categories_present >= 1))
        or (embodied and guide_hits >= 2)
    )
    if template_as_guide and guide_hits >= manuscript_hits:
        return
    if template_as_guide and words >= 400 and (guide_hits >= 5 or rule_count >= 4):
        return
    # Example manuscript sections inside a template should not veto strong format fills.
    if template_as_guide and rule_count >= 4 and guide_hits >= 3:
        return

    # Long thesis/paper bodies - deny unless the guide signals are strong.
    if manuscript_hits >= 2 and words >= 400 and (guide_hits < 2 or rule_count < 3):
        raise DocumentError(manuscript_msg)
    if words >= 1200 and manuscript_hits >= 1 and guide_hits < 3 and not template_as_guide:
        raise DocumentError(manuscript_msg)

    if guide_hits < 2 and rule_count < 2:
        raise DocumentError(sparse_msg)

    # Short outline-style guides with some format content.
    if words < 800 and (guide_hits >= 2 or rule_count >= 2):
        return

    raise DocumentError(manuscript_msg)


def derive_mechanics_rules(text: str) -> dict:
    """Extract editable format rules from a mechanics guide's plain text.

    Handles Capstone-style outlines where PDF extraction splits labels and values
    onto separate lines (e.g. \"Size\\n:\\n8.5 x 11\").
    """
    flat = _flatten_mechanics_text(text)
    rules: dict = {}
    needs_review: list[dict] = []
    field_sources: dict[str, str] = {}
    if not flat:
        return rules

    # Do not use bare "Table"/"Figure"/"Page" here - they chop mid-sentence
    # ("above the table", "Do page break only…"). Prefer section titles + outline letters.
    stop = (
        "Size", "Orientation", "Substance", "Spacing", "Indention", "Indentation",
        "Margins", "Margin", "Font", "Type", "Color", "Pagination", "Citation",
        "Heading", "Top", "Bottom", "Left", "Right",
        "Gutter", "Header", "Footer", "Paper", "Alignment", "Justification",
        "Layout for Tables", "Layout for Figures", "Table layout", "Figure layout",
        "a.", "b.", "c.", "d.", "e.", "f.", "g.", "h.", "i.", "j.", "k.",
        "i.", "ii.", "iii.", "iv.", "v.", "vi.",
    )

    paper: dict = {}
    size_raw = _value_after_label(flat, ("Size", "Paper size", "Page size"), stop)
    size_info = _parse_paper_size(size_raw) if size_raw else {}
    if not size_info:
        # Global fallbacks when the guide never uses an explicit Size label.
        size_info = _parse_paper_size(flat)
    if size_info.get("label"):
        paper["size"] = size_info["label"]
    paper_size: dict = {}
    if size_info.get("name"):
        paper_size["name"] = size_info["name"]
    if size_info.get("width_inches") and size_info.get("height_inches"):
        paper_size["width_inches"] = size_info["width_inches"]
        paper_size["height_inches"] = size_info["height_inches"]
    if paper_size:
        rules["paper_size"] = paper_size

    orientation = _value_after_label(flat, ("Orientation", "Page orientation"), stop)
    if orientation:
        if re.search(r"landscape", orientation, re.I):
            paper["orientation"] = "Landscape"
        elif re.search(r"portrait", orientation, re.I):
            paper["orientation"] = "Portrait"
    elif re.search(r"\blandscape\b(?!\s+(?:pages?|orientation\s*:))", flat, re.I):
        paper["orientation"] = "Landscape"
    elif re.search(r"\bportrait\b", flat, re.I):
        paper["orientation"] = "Portrait"
    # Never invent Portrait when the guide does not state orientation.

    substance = _value_after_label(
        flat, ("Substance", "Paper substance", "Paper weight", "Basis weight", "gsm"), stop
    )
    if substance:
        number = re.search(r"(\d+(?:\.\d+)?)", substance)
        paper["substance"] = number.group(1) if number else substance[:40]

    if paper:
        rules["paper"] = paper

    spacing_raw = _value_after_label(
        flat, ("Spacing", "Line spacing", "Line space", "Lines spacing"), stop
    )
    spacing_val = _parse_spacing(spacing_raw) if spacing_raw else None
    spacing_matches = re.findall(
        r"\b(single|double|one(?:[\s-]and[\s-]a[\s-]half)|1(?:\.0)?|1\.5|2(?:\.0)?)"
        r"(?:[\s-]+line)?[\s-]+spac(?:e|ed|ing)\b",
        flat,
        re.I,
    )
    spacing_options: list[float] = []
    for token in spacing_matches:
        parsed = _parse_spacing(token)
        if parsed is not None and parsed not in spacing_options:
            spacing_options.append(parsed)
    if spacing_val is None and spacing_options:
        spacing_val = spacing_options[0]
    if spacing_val is not None and spacing_val not in spacing_options:
        spacing_options.insert(0, spacing_val)
    if spacing_val is not None:
        rules["line_spacing"] = spacing_val
        rules["spacing"] = str(spacing_val).rstrip("0").rstrip(".") if isinstance(spacing_val, float) else str(spacing_val)
        if rules["spacing"] == "1":
            rules["spacing"] = "1"
        elif spacing_val == 1.5:
            rules["spacing"] = "1.5"
        elif spacing_val == 2.0:
            rules["spacing"] = "2"
    if len(spacing_options) > 1:
        rules["line_spacings"] = spacing_options

    indent_raw = _value_after_label(
        flat,
        (
            "Indention",
            "Indentation",
            "First-line indent",
            "First line indent",
            "First line inset",
            "First-line inset",
            "Paragraph indent",
        ),
        stop,
    )
    # Indentation only: never invent a default (bare "tab" / unclear → omit → IGNORE).
    from app.indent_check import _parse_indent_inches as _parse_indent_rule_inches

    indent_val = _parse_indent_rule_inches(indent_raw) if indent_raw else None
    if indent_val is None:
        # Label then measure: "first-line indent: 0.5 inch" / "first line inset: 1.27 cm"
        indent_match = re.search(
            r"\b(?:first(?:[\s-]line)?|paragraph)\s+(?:indent(?:ation|ion)?|inset)\s*"
            rf"(?:of|:|=|should be|must be)?\s*({MEASURE_PATTERN})",
            flat,
            re.I,
        )
        if indent_match:
            indent_val = _parse_indent_rule_inches(indent_match.group(1))
        if indent_val is None:
            # "Indent the first line … by 0.5 inch"
            by_measure = re.search(
                rf"(?i)\bindent(?:ation|ion)?\b.{{0,80}}?\b(?:first[\s-]?line|paragraph)\b.{{0,40}}?\b(?:by|of|:|=)\s*"
                rf"({MEASURE_PATTERN})",
                flat,
            )
            if by_measure:
                indent_val = _parse_indent_rule_inches(by_measure.group(1))
        if indent_val is None:
            # Measure then label: "0.5 inch first-line indent" / "half-inch first-line indent"
            measure_then = re.search(
                rf"(?i)({MEASURE_PATTERN}|half[\s-]?inch|1\s*/\s*2\s*(?:inch(?:es)?)?)\s+"
                r"(?:(?:first[\s-]?line|paragraph)\s+)?(?:indent(?:ation|ion)?|inset)\b",
                flat,
            )
            if measure_then:
                token = measure_then.group(1)
                if re.search(r"(?i)half|1\s*/\s*2", token):
                    indent_val = 0.5
                else:
                    indent_val = _parse_indent_rule_inches(token)
        # "0.5 inch TAB" / "TAB = 0.5 inch" — only when a measure is stated beside the
        # whole word TAB (never match "Table" / "TableCaption" from template style lists).
        if indent_val is None:
            tab_with_measure = re.search(
                rf"(?i)(?:({MEASURE_PATTERN})\s*\bTAB\b)"
                rf"|\bTAB\b[^.]{{0,40}}?({MEASURE_PATTERN})"
                rf"|\b(?:regular\s+)?paragraph\s+indent(?:ation|ion)?[^.]{{0,40}}?({MEASURE_PATTERN})",
                flat,
            )
            if tab_with_measure:
                for group in tab_with_measure.groups():
                    if group:
                        indent_val = _parse_indent_rule_inches(group)
                        if indent_val is not None:
                            break
        # Bare "one tab" / "indent of one tab" with no equivalent → leave unset (IGNORE).
    # Reject absurd first-line values (template noise / unit-less digits).
    if indent_val is not None and not (0 < float(indent_val) <= 1.5):
        indent_val = None
    if indent_val is not None:
        rules["first_line_indent_inches"] = indent_val
        rules["indention"] = f"{indent_val} inch" if indent_val != 1 else "1 inch"
    if re.search(r"(?i)\bhanging\s+indent", flat):
        rules["indent_type"] = "hanging"
    elif re.search(r"(?i)\bright\s+indent", flat):
        rules["indent_type"] = "right"
    elif re.search(r"(?i)\bleft\s+indent\b", flat) and not re.search(r"(?i)first[\s-]?line", flat):
        rules["indent_type"] = "left"

    margins = _extract_margins(flat, stop)
    if margins:
        rules["margins_inches"] = margins

    alignment = parse_alignment(
        _value_after_label(
            flat, ("Text alignment", "Paragraph alignment", "Alignment", "Justification", "Align"), stop
        )
    )
    # Prefer the manuscript body rule ("generally … Justified format") over alignment
    # examples listed earlier in the same guide (Flush left / Center / Flush right).
    if re.search(
        r"(?i)(?:generally|manuscript|body\s+text|encoded)\b[^.]{0,80}\bjustified\b"
        r"|\bjustified\s+format\b",
        flat,
    ):
        alignment = "justify"
    elif alignment is None:
        # Body alignment only. Submission templates often say "flush left" for
        # display formulas / style tables — those must not become body alignment.
        phrase = re.search(
            r"(?i)(?:body\s+text|main\s+text|running\s+text|manuscript\s+text)"
            r"\b[^.]{0,60}\b(?:(?:fully\s+|full[\s-])?justified|flush[\s-]left|"
            r"left[\s-](?:aligned|justified)|ragged[\s-]right)\b"
            r"|\b(?:text|paragraph)\s+alignment\b[^.]{0,40}\b(?:justified|left|right|center)\b"
            r"|\bjustified\s+(?:format|alignment)\b",
            flat,
        )
        if phrase and not re.search(
            r"(?i)\b(?:display\s*formula|equation|caption\s+style)\b", phrase.group(0)
        ):
            alignment = "justify" if re.search(r"justified", phrase.group(0), re.I) and not re.search(
                r"left", phrase.group(0), re.I
            ) else "left"
    if alignment:
        rules["alignment"] = alignment

    override_blob = _value_after_label(
        flat,
        (
            "Alignment page overrides",
            "Page alignment overrides",
            "Alignment exceptions",
            "Per-page alignment",
        ),
        stop,
    )
    if not override_blob:
        # Free-standing "Page N = center" lines anywhere in the guide.
        found_lines = re.findall(
            r"(?i)\bpage\s*\d+\s*[=:]\s*(?:left|right|center|centre|centered|centred|justify|justified|"
            r"flush\s+left|flush\s+right)\b",
            text,
        )
        override_blob = "\n".join(found_lines)
    alignment_overrides = parse_alignment_page_overrides(override_blob)
    if alignment_overrides:
        rules["alignment_page_overrides"] = alignment_page_overrides_for_storage(alignment_overrides)

    fonts = _font_families_in(flat)
    font_type = _value_after_label(flat, ("Font type", "Font", "Typeface", "Type"), stop)
    if font_type:
        mentioned = _font_families_in(font_type)
        for family in reversed(mentioned):
            if family in fonts:
                fonts.remove(family)
            fonts.insert(0, family)
    # Point sizes that appear only inside an "A or B" / "A–B" range are not a rule.
    ambiguous_pts: set[float] = set()
    for match in re.finditer(
        r"(?i)\b(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\s*(?:or|/|–|-|to)\s*(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b",
        flat,
    ):
        left, right = float(match.group(1)), float(match.group(2))
        if 6 <= left <= 72:
            ambiguous_pts.add(left)
        if 6 <= right <= 72:
            ambiguous_pts.add(right)
        needs_review.append(
            {
                "fields": ["font.heading_or_body_size"],
                "reason": "ambiguous_or_contradictory",
                "source": match.group(0).strip()[:240],
            }
        )
    sizes = sorted(
        {
            float(value)
            for value in re.findall(r"\b(\d{1,2}(?:\.\d+)?)\s*(?:pt|point)s?\b", flat, re.I)
            if 6 <= float(value) <= 72 and float(value) not in ambiguous_pts
        }
    )
    def _heading_labels(level: int) -> tuple[str, ...]:
        # "H4"-style short labels are too ambiguous past level 3.
        short = (f"H{level}",) if level <= 3 else ()
        return (f"Heading {level}", f"Heading{level}", *short)

    # Body / Contents labels (Capstone outlines often use bare "Content: 11").
    # Longer phrases first; bare Content/Contents handled via a dedicated regex so
    # "Table of Contents" is not mistaken for body size.
    body_labels = (
        "Body text size",
        "Body font size",
        "Body content size",
        "Body size",
        "Contents Size",
        "Contents size",
        "Content Size",
        "Content size",
        "Text size",
        "Point size for running text",
        "Running text size",
        "Running text",
        "Main body",
        "Main text",
        "Body content",
        "Body text",
    )
    # Stop heading values from swallowing the following Content/Contents line.
    stop_with_content = stop + (
        "Content",
        "Contents",
        "Body text size",
        "Body size",
        "Body content",
        "Body text",
    )

    # "Heading 3 and contents: 11" - one sentence assigns the SAME pt to Heading 3
    # and body/contents; they remain separate rules that share the value.
    combined_heading_body = re.finditer(
        r"(?i)\bheading\s*(\d)\s+and\s+(?:contents?|body)(?:\s*(?:text|content))?(?:\s*size)?\s*[:：=]?\s*"
        r"(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b",
        flat,
    )
    combined_sizes: dict[str, float] = {}
    for match in combined_heading_body:
        level = int(match.group(1))
        number = float(match.group(2))
        if 1 <= level <= MAX_HEADING_LEVELS and 6 <= number <= 72:
            combined_sizes[f"heading{level}_size"] = number
            combined_sizes["body_size"] = number

    # Same sentence, DIFFERENT values: "Heading 1 size: 16 pt and body size: 11 pt"
    # (each label keeps its own field - do not let one capture swallow the other).
    paired_heading_body = re.finditer(
        r"(?i)\bheading\s*(\d)(?:\s*size)?\s*[:：=]?\s*(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b"
        r".{0,40}?\b(?:and|&|,)?\s*"
        r"(?:body(?:\s*(?:text|content))?|contents?)(?:\s*size)?\s*[:：=]?\s*"
        r"(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b",
        flat,
    )
    for match in paired_heading_body:
        level = int(match.group(1))
        heading_pt = float(match.group(2))
        body_pt = float(match.group(3))
        if 1 <= level <= MAX_HEADING_LEVELS and 6 <= heading_pt <= 72:
            combined_sizes.setdefault(f"heading{level}_size", heading_pt)
        if 6 <= body_pt <= 72:
            combined_sizes.setdefault("body_size", body_pt)
    paired_body_heading = re.finditer(
        r"(?i)\b(?:body(?:\s*(?:text|content))?|contents?)(?:\s*size)?\s*[:：=]?\s*"
        r"(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b"
        r".{0,40}?\b(?:and|&|,)?\s*"
        r"heading\s*(\d)(?:\s*size)?\s*[:：=]?\s*(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b",
        flat,
    )
    for match in paired_body_heading:
        body_pt = float(match.group(1))
        level = int(match.group(2))
        heading_pt = float(match.group(3))
        if 6 <= body_pt <= 72:
            combined_sizes.setdefault("body_size", body_pt)
        if 1 <= level <= MAX_HEADING_LEVELS and 6 <= heading_pt <= 72:
            combined_sizes.setdefault(f"heading{level}_size", heading_pt)

    # Heading sizes only when the guide ties Heading N to a size/pt - never from a
    # bare mention of "Heading 1" next to unrelated numbers (margins, word counts).
    size_sources: list[tuple[str, str, tuple[str, ...]]] = []
    for level in range(1, MAX_HEADING_LEVELS + 1):
        labels = _heading_labels(level)
        label_alt = "|".join(re.escape(label) for label in labels)
        if not re.search(
            # "Heading 1: 16" / "Heading 1 size …" / "… 16 pt … Heading 1"
            rf"(?i)\b(?:{label_alt})\b\s*[:：=]\s*\d{{1,2}}"
            rf"|\b(?:{label_alt})\b.{{0,80}}?(?:size|pt|points?)\b"
            rf"|\b(?:size|pt|points?)\b.{{0,60}}?\b(?:{label_alt})\b",
            flat,
        ):
            continue
        size_sources.append(
            (
                _value_after_label(flat, labels, stop_with_content),
                f"heading{level}_size",
                labels,
            )
        )
    body_raw = _value_after_label(flat, body_labels, stop)
    size_sources.append((body_raw, "body_size", body_labels))

    def _explicit_pt(raw: str | None) -> float | None:
        """Point size only when the guide states pt/points, or the value is bare like '16'.

        Never treat '40 mm', '30 words', or '40 characters' as a font size - that invented
        phantom heading1_size values (30.0 / 40.0) from unrelated guide numbers.
        """
        text = str(raw or "").strip()
        if not text:
            return None
        # "16 pt", "16pt", "16-point", "16 points"
        with_unit = re.search(r"(?i)(\d{1,2}(?:\.\d+)?)\s*-?\s*(?:pt|points?)\b", text)
        if with_unit:
            number = float(with_unit.group(1))
            return number if 6 <= number <= 72 else None
        # "size: 12" / "size 12" (label already consumed; value still says size)
        size_labeled = re.search(r"(?i)\bsize\b\s*[:：=]?\s*(\d{1,2}(?:\.\d+)?)\b", text)
        if size_labeled:
            number = float(size_labeled.group(1))
            return number if 6 <= number <= 72 else None
        # "Heading 1: 16" / "16" - number alone, no other words/units.
        if re.fullmatch(r"\d{1,2}(?:\.\d+)?", text):
            number = float(text)
            return number if 6 <= number <= 72 else None
        # Clipped value may still start with the point size ("12 Font type…").
        leading = re.match(r"^(\d{1,2}(?:\.\d+)?)\b(?!\s*(?:mm|cm|inch|inches|words?|characters?|%))", text, re.I)
        if leading:
            number = float(leading.group(1))
            return number if 6 <= number <= 72 else None
        return None

    def _nearby_pt(labels: tuple[str, ...]) -> float | None:
        """'Heading N … 16 pt' or 'Heading N: 16' / 'Heading N size: 16' (bare digits OK)."""
        label_alt = "|".join(re.escape(label) for label in labels)
        match = re.search(
            rf"(?i)\b(?:{label_alt})\b.{{0,48}}?(\d{{1,2}}(?:\.\d+)?)\s*-?\s*(?:pt|points?)\b",
            flat,
        )
        if not match:
            match = re.search(
                rf"(?i)\b(?:{label_alt})\b(?:\s*size)?\s*[:：=]\s*(\d{{1,2}}(?:\.\d+)?)\b",
                flat,
            )
        if not match:
            return None
        number = float(match.group(1))
        return number if 6 <= number <= 72 else None

    def _contents_body_pt() -> float | None:
        """Bare Content/Contents: 11 - not 'Table of Contents'."""
        match = re.search(
            r"(?i)(?<!of )\bcontents?\b(?:\s*size)?\s*[:：=]\s*(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b",
            flat,
        )
        if not match:
            # Label alone on one outline line, value on the next token.
            match = re.search(
                r"(?i)(?<!of )\bcontents?\b(?:\s*size)?\s+(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b",
                flat,
            )
        if not match:
            # Prose in a multi-rule sentence: "body content uses 12 pt" / "body text is 11 pt".
            match = re.search(
                r"(?i)\b(?:body(?:\s*(?:text|content))?|(?<!of )contents?)\b(?:\s*size)?\s*"
                r"(?:uses?|is|of|:|=|should\s+be|must\s+be|at)?\s*"
                r"(\d{1,2}(?:\.\d+)?)\s*-?\s*(?:pt|points?)\b",
                flat,
            )
        if not match:
            return None
        number = float(match.group(1))
        return number if 6 <= number <= 72 else None

    font: dict = {}
    if fonts:
        font["families"] = fonts
        font["type"] = fonts[0]
    if sizes:
        font["sizes_points"] = sizes
    for raw, key, labels in size_sources:
        # Ambiguous alternatives ("14 or 16", "14–16") → needs review, never invent.
        if raw and re.search(
            r"(?i)\b\d{1,2}(?:\.\d+)?\s*(?:pt|points?)?\s*(?:or|/|–|-|to)\s*\d{1,2}(?:\.\d+)?\s*(?:pt|points?)?\b",
            str(raw),
        ):
            needs_review.append(
                {
                    "fields": [key],
                    "reason": "ambiguous_or_contradictory",
                    "source": str(raw).strip()[:240],
                }
            )
            continue
        value = _explicit_pt(raw)
        if value is None:
            value = _nearby_pt(labels)
        if value is not None:
            font[key] = value
            field_sources[f"font.{key}"] = str(raw or "").strip()[:240]
            # sizes_points is body fallback only - do not dump headingN sizes into it.
            if key in {"body_size", "heading3_content_size"}:
                sizes = sorted(set([*sizes, value]))
                font["sizes_points"] = sizes
    # Shared "Heading N and contents: 11" - apply both rules (same value, separate fields).
    # Do not overwrite a different explicit body size; conflict → needs review.
    blocked_font_keys: set[str] = set()
    for key, value in combined_sizes.items():
        existing = font.get(key)
        if existing is not None and abs(float(existing) - float(value)) > 0.01:
            needs_review.append(
                {
                    "fields": [key],
                    "reason": "ambiguous_or_contradictory",
                    "source": f"combined heading/contents {value:g} pt vs explicit {float(existing):g} pt",
                }
            )
            font.pop(key, None)
            field_sources.pop(f"font.{key}", None)
            blocked_font_keys.add(key)
            if key == "body_size":
                font.pop("heading3_content_size", None)
                field_sources.pop("font.heading3_content_size", None)
                blocked_font_keys.add("heading3_content_size")
            continue
        font[key] = value
        field_sources[f"font.{key}"] = f"Heading N and contents/body = {value:g} pt"
        if key == "body_size":
            sizes = sorted(set([*sizes, value]))
            font["sizes_points"] = sizes
    if "body_size" not in font and "body_size" not in blocked_font_keys:
        contents_pt = _contents_body_pt()
        if contents_pt is not None:
            font["body_size"] = contents_pt
            sizes = sorted(set([*sizes, contents_pt]))
            font["sizes_points"] = sizes
    if "body_size" not in font and "body_size" not in blocked_font_keys:
        # Many guides state a manuscript-wide typeface size and later a different
        # title/cover size. Collect candidates and prefer body/typeface wording
        # over title-only "Font size N" so any school guide works — not one template.
        candidates: list[tuple[int, int, float]] = []  # (score, -start, pt)

        def _local_context(start: int, end: int) -> tuple[str, str]:
            # Prefer what the size is describing (before). After stays in-clause only
            # so a later title/cover rule cannot poison an earlier body size.
            before = flat[max(0, start - 120) : start]
            rest = flat[end : min(len(flat), end + 80)]
            stop = re.search(r"[.;\n]", rest)
            after = rest[: stop.start()] if stop else rest[:40]
            return before, after

        def _is_title_or_heading_exception(before: str, after: str) -> bool:
            # Reject sizes that clearly describe title/cover text only.
            clause = f"{before[-90:]}{after}"
            return bool(
                re.search(
                    r"(?i)\b(?:"
                    r"title\s+page|cover\s+page|chapter\s+title|section\s+title|"
                    r"thesis\s+title|dissertation\s+title|"
                    r"uppercase\s+letters|all\s+caps|"
                    r"bold\s+style|boldface"
                    r")\b",
                    clause,
                )
            )

        def _add_candidate(start: int, end: int, value: float | None, base: int) -> None:
            if value is None or not (6 <= float(value) <= 72):
                return
            if float(value) in ambiguous_pts:
                return
            before, after = _local_context(start, end)
            if _is_title_or_heading_exception(before, after):
                return
            # "14 or 16" / range wording near this match → skip inventing a size.
            window = flat[max(0, start - 30) : min(len(flat), end + 30)]
            if re.search(
                r"(?i)\b\d{1,2}(?:\.\d+)?\s*(?:pt|points?)?\s*(?:or|/|–|-|to)\s*\d{1,2}",
                window,
            ):
                return
            window = f"{before}{after}"
            score = base
            if re.search(
                r"(?i)\b(?:throughout|entire\s+manuscript|whole\s+manuscript|must\s+be\s+used)\b",
                window,
            ):
                score += 4
            if re.search(
                r"(?i)\b(?:typeface|font\s*(?:family|type)|body(?:\s*text)?|main\s+text|manuscript\s+text)\b",
                window,
            ):
                score += 3
            if re.search(
                r"(?i)\b(?:times\s+new\s+roman|arial|calibri|garamond|georgia|helvetica)\b",
                window,
            ):
                score += 2
            # Earlier manuscript rules beat later exceptions when scores tie.
            candidates.append((score, -start, float(value)))

        for match in re.finditer(
            r"\b(?:typeface|font(?:\s*(?:family|type))?|type)\b(.{0,40}?)\bsize\s*(?:=|:|,)?\s*(\d{1,2}(?:\.\d+)?)\b",
            flat,
            re.I,
        ):
            if re.search(r"(?i)\bheading\b", match.group(1) or ""):
                continue
            _add_candidate(match.start(), match.end(), float(match.group(2)), base=5)

        for match in re.finditer(
            r"\bfont\s*(?:type\s*)?(?:and|&|/)\s*size\b\s*:?\s*[^.\d]{0,60}?(\d{1,2}(?:\.\d+)?)\s*(?:pt|points?)?\b"
            r"|\b(?:typeface|font\s*(?:family|type)|type)\s+size\b\s*(?:=|:)?\s*(\d{1,2}(?:\.\d+)?)\b",
            flat,
            re.I,
        ):
            value = next((float(group) for group in match.groups() if group), None)
            _add_candidate(match.start(), match.end(), value, base=4)

        for match in re.finditer(
            r"\bfont\s+size\b\s*(?::|=|of|is|should\s+be|must\s+be)?\s*(\d{1,2}(?:\.\d+)?)\b",
            flat,
            re.I,
        ):
            _add_candidate(match.start(), match.end(), float(match.group(1)), base=1)

        for match in re.finditer(
            r"(?i)(?:times\s+new\s+roman|arial|calibri|garamond|georgia|helvetica|"
            r"font\s*style|typeface)\b[^.]{0,80}?\bfont\s+(\d{1,2})\b"
            r"|\bfont\s+style\b[^.]{0,100}?\b(\d{1,2})\b(?!\s*(?:inch|mm|cm|heading))",
            flat,
        ):
            if re.search(
                r"(?i)\bheading\b.{0,30}\bfont\s+\d",
                flat[max(0, match.start() - 40) : match.end() + 10],
            ):
                continue
            value = next((float(group) for group in match.groups() if group), None)
            _add_candidate(match.start(), match.end(), value, base=3)

        # "Calibri, size 12" / "main text … size 12" without the word "font" before size.
        for match in re.finditer(
            r"(?i)(?:times\s+new\s+roman|arial|calibri|garamond|georgia|helvetica)\b"
            r".{0,40}?\bsize\s*(?:=|:|,)?\s*(\d{1,2}(?:\.\d+)?)\b"
            r"|\b(?:main\s+text|body(?:\s*text)?|manuscript(?:\s*text)?)\b"
            r".{0,80}?\bsize\s*(?:=|:|,)?\s*(\d{1,2}(?:\.\d+)?)\b",
            flat,
        ):
            if re.search(r"(?i)\bheading\b", match.group(0) or ""):
                continue
            value = next((float(group) for group in match.groups() if group), None)
            _add_candidate(match.start(), match.end(), value, base=4)

        if candidates:
            candidates.sort(reverse=True)
            number = candidates[0][2]
            font["body_size"] = number
            sizes = sorted(set([*sizes, number]))
            font["sizes_points"] = sizes
    if "body_size" in font and "heading3_content_size" not in blocked_font_keys:
        font["heading3_content_size"] = font["body_size"]
        # Keep sizes_points body-only - never leave heading pt values in the bag.
        font["sizes_points"] = [float(font["body_size"])]
    elif "body_size" not in font and "body_size" in blocked_font_keys:
        font.pop("sizes_points", None)
    # Prefer explicit font/text color labels. Bare "Color" matches prose like
    # "color vision differences" in figure-accessibility instructions.
    font_color = _value_after_label(flat, ("Font color", "Text color", "Font colour", "Text colour"), stop)
    if not font_color:
        labeled = re.search(
            r"(?i)\b(?:font|text)\s+colou?r\s*(?::|=)\s*([A-Za-z][A-Za-z /\-]{1,40})",
            flat,
        )
        font_color = labeled.group(1).strip() if labeled else ""
    # Only store color when the guide names a real color token - never invent Black/Automatic.
    if font_color and _looks_like_font_color(font_color):
        if re.search(r"black|automatic", font_color, re.I):
            font["color"] = "Black/Automatic"
        else:
            font["color"] = font_color[:40]
    if font:
        rules["font"] = font

    pagination: dict = {}
    position = _line_value(text, ("Page number position", "Pagination position", "Page numbers", "Page number"))
    # Prefer the Position line; only infer from whole-guide phrasing that clearly means
    # the manuscript has no numbers at all (not "no page number on the title page").
    if pagination_omits_all_numbers(position) or re.search(
        r"(?i)\b(?:page\s+numbers?\s+not\s+required|"
        r"do\s+not\s+(?:use|include|put|require)\s+page\s+numbers?|"
        r"unnumbered\s+(?:manuscript|document|paper|thesis)|"
        r"entire\s+(?:manuscript|document|paper).{0,40}no\s+page\s+numbers?|"
        r"no\s+page\s+numbers?\s+(?:throughout|anywhere|at\s+all))\b",
        flat,
    ):
        position = PAGE_NO_NUMBERS
    elif not all(page_position_parts(position)):
        found = re.search(r"\b(?:top|bottom|upper|lower)[\s-]+(?:left|right|cent(?:er|re))\b", flat, re.I)
        position = found.group(0) if found else position
    if position.strip():
        pagination["position"] = canonical_page_position(position)[:120]
        if not pagination_omits_all_numbers(pagination["position"]) and (
            page_number_only(position)
            or page_number_only(_line_value(text, ("Pagination", "Page numbering", "Page numbers")))
        ):
            pagination["number_only"] = True
    first_page = _line_value(text, ("First page of each chapter", "First page of a chapter", "Chapter first page"))
    if not first_page and re.search(
        r"no\s+page\s+(?:number|shown|displayed|printed).*(?:chapter|first\s+page)"
        r"|first\s+page.*(?:no|without|hide|hidden)\s+page"
        r"|(?:chapter|every\s+chapter).*no\s+page",
        flat,
        re.I,
    ):
        first_page = CHAPTER_FIRST_HIDDEN
    if first_page:
        pagination["first_page_of_chapter"] = canonical_chapter_first_page(first_page)[:160]
    title_page = canonical_title_page(
        _line_value(text, ("Title page", "First page of the document", "Document first page"))
    )
    if not title_page and re.search(
        r"(?i)\btitle\s+page\b.{0,60}(?:no|without|hide|hidden|omit)\s+page"
        r"|(?:no|without|hide|hidden)\s+page\s+number.{0,40}\btitle\s+page\b",
        flat,
    ):
        title_page = TITLE_HIDDEN_COUNTED
    if title_page:
        pagination["title_page"] = title_page
    # Only set preliminary / body numbering when those lines exist in the guide  - 
    # do not infer them from unrelated wording (avoids false pagination style checks).
    preliminary_raw = _line_value(text, ("Preliminary pages", "Preliminary page numbers", "Front matter"))
    if not preliminary_raw:
        prelim_sent = re.search(
            r"(?i)((?:preliminary|front\s+matter)\s+pages?\b[^.!?\n]{0,100}"
            r"(?:roman|arabic)[^.!?\n]{0,40})",
            flat,
        )
        preliminary_raw = prelim_sent.group(1) if prelim_sent else ""
    preliminary = canonical_preliminary_style(preliminary_raw)
    if not preliminary and re.search(
        r"(?i)\bpreliminary\b.{0,80}\b(?:lowercase\s+)?roman\b"
        r"|\bromann?\s+numeral.{0,40}\bpreliminary\b",
        flat,
    ):
        preliminary = PRELIM_ROMAN
    if preliminary:
        pagination["preliminary_style"] = preliminary
    # Body numbering + Chapter starts removed from Format Fields / extraction.
    if pagination:
        rules["pagination"] = pagination
        rules["pagination_requirements"] = [
            value for key, value in pagination.items() if key in {"position", "first_page_of_chapter"}
        ]

    heading_styles = {}
    for number in range(1, MAX_HEADING_LEVELS + 1):
        style = heading_style_from_text(
            _line_value(text, (f"Heading {number} style", f"Heading {number} format", f"Level {number} heading"))
        )
        if style:
            heading_styles[f"heading{number}"] = style
    # Prose guides (no "Heading 1 style:" labels): Chapter Number/Title + side headings
    # are still separate rules even when they share bold/center values.
    if "heading1" not in heading_styles and re.search(
        r"(?i)\bchapter\s+(?:number|title)\b.{0,40}\b(?:written|title\s*case|uppercase|bold)",
        flat,
    ):
        h1: dict = {}
        if re.search(r"(?i)\bchapter\s+title\b.{0,60}\b(?:upper\s*case|uppercase|all\s*caps)\b", flat):
            h1["case"] = "upper"
        elif re.search(r"(?i)\bchapter\s+number\b.{0,60}\btitle\s*case\b", flat):
            h1["case"] = "title"
        if re.search(r"(?i)\b(?:both|chapter)\b[^.]{0,100}\bbold(?:face)?\b", flat):
            h1["bold"] = True
        if re.search(r"(?i)\b(?:both|chapter)\b[^.]{0,120}\bcent(?:er|re)(?:ed|ed)?\b", flat):
            h1["alignment"] = "center"
        if h1:
            heading_styles["heading1"] = h1
    if "heading2" not in heading_styles and re.search(
        r"(?i)\bside\s+headings?\b[^.]{0,80}\b(?:flush|left)\b",
        flat,
    ):
        heading_styles["heading2"] = {"alignment": "left"}
    if heading_styles:
        rules.setdefault("font", {})["heading_styles"] = heading_styles
    font_rules = rules.get("font") or {}
    defined_levels = [
        number
        for number in range(1, MAX_HEADING_LEVELS + 1)
        if f"heading{number}_size" in font_rules or f"heading{number}" in heading_styles
    ]
    if defined_levels:
        font_rules["heading_levels"] = max(defined_levels)

    word_raw = _line_value(
        text, ("Word spacing", "Spacing between words", "Spaces after periods", "Space after period")
    ) or _value_after_label(
        flat, ("Word spacing", "Word Spacing", "Spacing between words", "Spaces after periods"), stop
    )
    word_spacing = canonical_word_spacing(word_raw)
    if not word_spacing and re.search(
        r"(?i)\b(?:two|2)\s*(?:\(\s*2\s*\))?\s+spaces?\s+after\s+(?:each\s+|a\s+|an\s+)?"
        r"(?:period|sentence|full\s+stop)",
        flat,
    ):
        word_spacing = WORD_SPACING_TWO
    elif not word_spacing and re.search(
        r"(?i)\b(?:one|1)\s*(?:\(\s*1\s*\))?\s+space\s+after\s+(?:each\s+|a\s+|an\s+)?"
        r"(?:period|sentence|full\s+stop)",
        flat,
    ):
        word_spacing = canonical_word_spacing("one space after period")
    if word_spacing:
        rules["word_spacing"] = word_spacing

    landscape = canonical_landscape_pages(_line_value(text, ("Landscape pages", "Landscape orientation")))
    if landscape:
        rules.setdefault("paper", {})["landscape_pages"] = landscape

    page_breaks = _line_value(text, ("Page breaks", "Page break rules")) or _clip_value(
        _value_after_label(flat, ("Page breaks", "Page break rules", "Page break"), stop), stop
    )
    # Reject truncated scraps like "Do" from "Do not …" cut by a stop word.
    if page_breaks and (len(page_breaks) < 12 or len(page_breaks.split()) < 3):
        page_breaks = ""
    if not page_breaks:
        sentence = re.search(
            r"(?i)((?:insert\s+a\s+)?page\s+breaks?[^.!?\n]{10,220}[.!?]?"
            r"|(?:do\s+not|only|never|always)[^.!?\n]{0,40}page\s+break[^.!?\n]{5,180}[.!?]?)",
            flat,
        )
        if sentence:
            page_breaks = _clip_value(sentence.group(1), stop)
            if page_breaks and (len(page_breaks) < 12 or len(page_breaks.split()) < 3):
                page_breaks = ""
    if page_breaks:
        rules["page_break_requirements"] = [page_breaks[:300]]
    elif re.search(r"page break.*(?:new chapter|chapter)|(?:new chapter|chapter).*page break", flat, re.I):
        rules["page_break_requirements"] = ["Only when starting a new chapter"]

    def _section_value(long_labels: tuple[str, ...], word: str) -> str:
        # Prefer explicit layout labels; never treat "including tables, figures" as a rule.
        value = _line_value(text, long_labels) or _value_after_label(flat, long_labels, stop)
        if value and not _looks_like_layout_rule(value):
            value = ""
        if not value:
            colon = re.search(
                rf"(?i)\b{word}s?\s*:\s*(.+?)(?=\s+(?:{_stop_pattern(stop)})|\s+\d{{1,2}}\.\s+[A-Za-z]|$)",
                flat,
            )
            if colon:
                value = _clip_value(colon.group(1), stop)
                if value and not _looks_like_layout_rule(value):
                    value = ""
        if not value:
            value = _prose_layout_sentence(flat, word.lower())
        return value

    # Guides often say "Layout for Tables" / "h. Layout for Tables" rather than "Table layout".
    table_layout = _section_value(
        (
            "Layout for Tables",
            "Layout for Table",
            "Table layout",
            "Table naming",
            "Tables layout",
            "Table caption",
            "Table title",
        ),
        "Table",
    )
    if table_layout and len(table_layout) > 3:
        simplified_table = _simplify_caption_layout_rule(table_layout, kind="table")
        if simplified_table:
            rules["table_layout_requirements"] = [simplified_table]

    figure_layout = _section_value(
        (
            "Layout for Figures",
            "Layout for Figure",
            "Figure layout",
            "Figure naming",
            "Figures layout",
            "Figure caption",
            "Figure title",
        ),
        "Figure",
    )
    if figure_layout and len(figure_layout) > 3:
        simplified_figure = _simplify_caption_layout_rule(figure_layout, kind="figure")
        if simplified_figure:
            rules["figure_layout_requirements"] = [simplified_figure]

    # Require citation/style language near APA/MLA/IEEE. Bare org / venue names
    # (IEEE 802.11, IEEE Transactions, sample bibliography lines) must not fill this.
    explicit_citation = citation_style_explicitly_named(flat)
    if explicit_citation:
        rules["citation_style"] = explicit_citation
    else:
        citation_raw = _value_after_label(
            flat, ("Citation format", "Citation style", "Citation", "Reference style"), stop
        )
        if citation_raw and not re.search(
            r"(?i)\b(?:doi\.org|proceedings of|in proceedings|retrieved from|"
            r"ieee\s+\d|ieee\s+transactions|ieee\s+802)\b",
            citation_raw,
        ):
            style = re.search(r"\b(APA|MLA|IEEE)\b", citation_raw, re.I)
            if style and re.search(
                r"(?i)\b(?:style|format|citation|referencing|apa|mla)\b", citation_raw
            ):
                rules["citation_style"] = style.group(1).upper()

    if field_sources:
        rules["field_sources"] = field_sources
    if needs_review:
        # De-dupe identical review rows while preserving order.
        seen: set[str] = set()
        unique: list[dict] = []
        for item in needs_review:
            key = f"{item.get('fields')}|{item.get('source')}"
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        rules["needs_review"] = unique

    from app.mechanics_ml import enrich_mechanics_rules

    return enrich_mechanics_rules(text, rules)


def normalize_mechanics_rules(raw: dict | None) -> dict:
    """Sanitize client-edited rules into the shape used by compliance checks."""
    if not isinstance(raw, dict):
        return {}
    rules: dict = {}

    font = raw.get("font") if isinstance(raw.get("font"), dict) else {}
    families = font.get("families") or raw.get("font_families") or []
    if isinstance(families, str):
        families = [part.strip() for part in families.split(",") if part.strip()]
    font_type = str(font.get("type") or raw.get("font_type") or "").strip()
    if font_type and font_type not in families:
        families = [font_type, *list(families)]
    sizes = font.get("sizes_points") or raw.get("font_sizes") or []
    if isinstance(sizes, (int, float, str)) and str(sizes).strip():
        try:
            sizes = [float(sizes)]
        except ValueError:
            sizes = []
    font_out: dict = {}
    if families:
        font_out["families"] = [str(f).strip() for f in families if str(f).strip()][:8]
    if font_type:
        font_out["type"] = font_type
    color = str(font.get("color") or raw.get("font_color") or "").strip()
    if color and not rule_unset(color):
        font_out["color"] = color[:80]
    heading_styles = normalize_heading_styles(font.get("heading_styles") or raw.get("heading_styles"))
    if heading_styles:
        font_out["heading_styles"] = heading_styles
    for key in FONT_SIZE_KEYS:
        value = font.get(key, raw.get(key))
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if 6 <= number <= 72:
            font_out[key] = number
            # sizes_points is a body-size fallback only - do not merge headingN_size into it,
            # or Heading 1 can be judged against Heading 2/3 sizes the user never set for H1.
            if key in {"body_size", "heading3_content_size"}:
                if isinstance(sizes, list):
                    sizes = [*list(sizes), number]
                else:
                    sizes = [number]
    if "body_size" in font_out:
        # Analysis services that predate body_size read the combined key.
        font_out["heading3_content_size"] = font_out["body_size"]
    elif "heading3_content_size" in font_out:
        # Drop a stale combined value that only echoes a heading level size (H1→body leak).
        # Keep distinct values - legacy payloads still use this key as the body size.
        combined = font_out["heading3_content_size"]
        level_sizes = {
            font_out[key]
            for key in font_out
            if re.fullmatch(r"heading\d+_size", key)
        }
        if combined in level_sizes:
            font_out.pop("heading3_content_size", None)
    try:
        levels = int(font.get("heading_levels") or 0)
    except (TypeError, ValueError):
        levels = 0
    if 1 <= levels <= MAX_HEADING_LEVELS:
        font_out["heading_levels"] = levels
    heading_size_values = {
        float(font_out[key])
        for key in font_out
        if re.fullmatch(r"heading\d+_size", key)
    }
    if "body_size" in font_out:
        # Body fallback list must not include heading sizes from older clients.
        font_out["sizes_points"] = [float(font_out["body_size"])]
    elif sizes:
        cleaned = []
        for value in sizes:
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if 6 <= number <= 72:
                cleaned.append(number)
        if cleaned:
            seen: set[float] = set()
            unique = []
            for number in cleaned:
                if number not in seen:
                    seen.add(number)
                    unique.append(number)
            # Drop values that only exist as headingN_size - those are not body rules.
            body_fallback = [number for number in unique if number not in heading_size_values]
            if body_fallback:
                font_out["sizes_points"] = body_fallback[:8]
            elif not heading_size_values:
                font_out["sizes_points"] = unique[:8]
    if font_out:
        rules["font"] = font_out

    paper_in = raw.get("paper") if isinstance(raw.get("paper"), dict) else {}
    paper_out: dict = {}
    for key in ("size", "orientation", "substance"):
        value = str(paper_in.get(key) or raw.get(f"paper_{key}") or "").strip()
        if value and not rule_unset(value):
            paper_out[key] = value[:120]
    landscape = canonical_landscape_pages(paper_in.get("landscape_pages") or raw.get("landscape_pages"))
    if landscape:
        paper_out["landscape_pages"] = landscape
    if paper_out:
        rules["paper"] = paper_out

    paper = raw.get("paper_size") if isinstance(raw.get("paper_size"), dict) else {}
    paper_name = str(paper.get("name") or raw.get("paper_size_name") or "").strip().upper()
    size_label = str(paper_out.get("size") or "").upper()
    if not paper_name and size_label:
        if "14" in size_label and "8.5" in size_label:
            paper_name = "LEGAL"
        elif "8.5" in size_label and "11" in size_label:
            paper_name = "LETTER"
        elif "A4" in size_label or "8.27" in size_label:
            paper_name = "A4"
    paper_size_out: dict = {}
    if paper_name in {"A4", "LETTER", "LEGAL"}:
        paper_size_out["name"] = paper_name
    try:
        width = float(paper.get("width_inches"))
        height = float(paper.get("height_inches"))
        if width > 0 and height > 0:
            paper_size_out["width_inches"] = width
            paper_size_out["height_inches"] = height
    except (TypeError, ValueError):
        dims = re.search(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)", size_label, re.I)
        if dims:
            paper_size_out["width_inches"] = float(dims.group(1))
            paper_size_out["height_inches"] = float(dims.group(2))
    if paper_size_out:
        rules["paper_size"] = paper_size_out

    # The text the user typed ("Double", "1/2 inch", "1.27 cm") is the source of truth over a pre-parsed number.
    # Blank / NA fields are dropped - unset mechanics must not become enforceable rules.
    spacing_text = str(raw.get("spacing") or "").strip()
    if rule_unset(spacing_text):
        spacing_text = ""
    spacing = parse_line_spacing(spacing_text) if spacing_text else None
    if spacing is None:
        spacing = parse_line_spacing(raw.get("line_spacing"))
    # Keep whatever multiple the user set. Only tidy exact presets (1.50 → 1.5);
    # never snap a nearby custom value onto a Word preset.
    if spacing is not None:
        tidy = round(float(spacing), 3)
        for preset in (1.0, 1.15, 1.5, 2.0):
            if tidy == preset:
                spacing = preset
                break
        else:
            spacing = tidy
    named_spacing = bool(re.search(r"(?i)\b(?:single|double|one[\s-]+and[\s-]+a[\s-]+half)\b", spacing_text))
    if spacing_text and named_spacing:
        rules["spacing"] = spacing_text[:80]
    elif spacing is not None:
        rules["spacing"] = f"{spacing:g}"
        rules["line_spacing"] = spacing
    elif spacing_text:
        rules["spacing"] = spacing_text[:80]
    if spacing is not None:
        rules["line_spacing"] = spacing
        rules.setdefault("spacing", f"{spacing:g}")
    spacing_options: list[float] = []
    for raw_spacing in list(raw.get("line_spacings") or []) + ([spacing] if spacing is not None else []):
        parsed = parse_line_spacing(raw_spacing)
        if parsed is not None and parsed not in spacing_options:
            spacing_options.append(parsed)
    if len(spacing_options) > 1:
        rules["line_spacings"] = spacing_options

    indention = str(raw.get("indention") or "").strip()
    if rule_unset(indention):
        indention = ""
    if indention:
        rules["indention"] = indention[:120]
    # "1 tab" / "one tab" → 0.5 in; never treat the tab count digit as inches.
    from app.indent_check import _parse_indent_inches as _parse_indent_rule_inches

    indent = _parse_indent_rule_inches(indention) if indention else None
    if indent is None and not rule_unset(raw.get("first_line_indent_inches")):
        indent = _parse_indent_rule_inches(raw.get("first_line_indent_inches"))
    if indent is not None and indent <= 2:
        rules["first_line_indent_inches"] = indent
    indent_type = str(raw.get("indent_type") or raw.get("indentation_type") or "").strip().lower()
    if indent_type in {"first_line", "hanging", "left", "right", "none"}:
        rules["indent_type"] = indent_type
    if not rule_unset(raw.get("indent_tolerance_inches")):
        tol = _parse_indent_rule_inches(raw.get("indent_tolerance_inches"))
        if tol is not None:
            rules["indent_tolerance_inches"] = tol

    alignment_raw = raw.get("alignment") or raw.get("text_alignment")
    alignment = None if rule_unset(alignment_raw) else parse_alignment(alignment_raw)
    if alignment:
        rules["alignment"] = alignment

    alignment_overrides = parse_alignment_page_overrides(
        raw.get("alignment_page_overrides")
        or raw.get("alignmentPageOverrides")
        or raw.get("alignment_page_exceptions")
    )
    if alignment_overrides:
        # Store page_N keys so Firebase RTDB does not coerce {1:…} into an array.
        rules["alignment_page_overrides"] = alignment_page_overrides_for_storage(alignment_overrides)

    margins_in = raw.get("margins_inches") if isinstance(raw.get("margins_inches"), dict) else {}
    margins: dict[str, float] = {}
    for side in ("top", "bottom", "left", "right", "gutter", "header", "footer"):
        number = parse_length_inches(margins_in.get(side, raw.get(f"margin_{side}")))
        if number is not None:
            margins[side] = number
    if margins:
        rules["margins_inches"] = margins

    citation = str(raw.get("citation_style") or "").strip().upper()
    if citation in {"APA", "MLA", "IEEE"}:
        rules["citation_style"] = citation

    pagination_in = raw.get("pagination") if isinstance(raw.get("pagination"), dict) else {}
    pagination_out = normalize_pagination_rules(pagination_in, raw)
    if pagination_out:
        rules["pagination"] = pagination_out

    word_spacing = canonical_word_spacing(raw.get("word_spacing"))
    if word_spacing:
        rules["word_spacing"] = word_spacing

    def _lines(value) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip()[:500] for item in value if str(item).strip()][:12]
        if isinstance(value, str) and value.strip():
            return [part.strip()[:500] for part in re.split(r"[\n;]+", value) if part.strip()][:12]
        return []

    def _layout_lines(value) -> list[str]:
        """One caption-structure rule may contain real line breaks — only ';' splits rules."""
        if isinstance(value, list):
            items = [str(item).strip()[:500] for item in value if str(item).strip()]
        elif isinstance(value, str) and value.strip():
            items = [part.strip()[:500] for part in value.split(";") if part.strip()]
        else:
            items = []
        # Dedupe near-identical fills so Format Fields / scans don't show twice.
        unique: list[str] = []
        seen: set[str] = set()
        for item in items:
            key = re.sub(r"\s+", " ", item).strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return unique[:12]

    for key in (
        "heading_requirements",
        "pagination_requirements",
        "page_break_requirements",
    ):
        lines = _lines(raw.get(key))
        if lines:
            rules[key] = lines

    for key in ("table_layout_requirements", "figure_layout_requirements"):
        lines = _layout_lines(raw.get(key))
        cleaned: list[str] = []
        seen_layout: set[str] = set()
        for item in lines:
            # Keep user-edited caption arrangement (newlines = title on next line,
            # bold/underline scopes, above/below). Extraction still uses
            # _simplify_caption_layout_rule; re-simplifying here collapsed
            # "Table <n>\\nTITLE" into one line and flipped label_then_title → one_line.
            text = str(item or "").strip()
            if not text or not _looks_like_layout_rule(text):
                continue
            preserved = "\n".join(line.rstrip() for line in text.splitlines()).strip()
            if not preserved:
                continue
            if len(preserved) > 500:
                preserved = preserved[:500]
            norm = re.sub(r"\s+", " ", preserved).strip().lower()
            if not norm or norm in seen_layout:
                continue
            seen_layout.add(norm)
            cleaned.append(preserved)
        if cleaned:
            rules[key] = cleaned

    if pagination_out and "pagination_requirements" not in rules:
        rules["pagination_requirements"] = [value for value in pagination_out.values() if isinstance(value, str)]

    return rules


_SAMPLE_FONT_NAME = "Times New Roman"
_SAMPLE_FONT_SIZE = Pt(12)
_SAMPLE_FONT_COLOR = RGBColor(0, 0, 0)


def _apply_sample_run_font(run, *, bold: bool = False) -> None:
    """Body text only: black, 12 pt. No heading styles or theme colors."""
    run.bold = bold
    run.italic = False
    run.font.name = _SAMPLE_FONT_NAME
    run.font.size = _SAMPLE_FONT_SIZE
    run.font.color.rgb = _SAMPLE_FONT_COLOR
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.get_or_add_rFonts()
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        r_fonts.set(qn(attr), _SAMPLE_FONT_NAME)


_SAMPLE_VALUE_TAB = Inches(2.5)

# APA 7th edition student-paper rules, with every Format Field filled.
# Each section heading must be a word the extractor stops on (Paper, Margins, Font,
# Pagination, Page, Table, Figure, Citation) so it never leaks into the value above it.
# Free-text sections use their heading as the label and put the value on the next line.
# Values must avoid stop words (Left, Right, Top, Page, Table, Figure, ...) except as
# their first word, and Margins must come before "Alignment: Left" so the first "Left"
# in the text is the left margin.
_SAMPLE_SECTIONS = (
    (
        "Margins (in inches)",
        (
            ("Top", "1"),
            ("Left", "1"),
            ("Bottom", "1"),
            ("Right", "1"),
            ("Gutter", "0"),
            ("Header", "0.5"),
            ("Footer", "0.5"),
        ),
    ),
    (
        "Paper",
        (
            ("Size", "8.5 x 11"),
            ("Orientation", "Portrait"),
            ("Spacing", "Double"),
            ("Word spacing", "One space between words and after periods"),
            ("Indention", "0.5 inch"),
            ("Alignment", "Left"),
            ("Landscape pages", "Allowed for tables and figures"),
        ),
    ),
    (
        "Font",
        (
            ("Heading 1 size", "12 pt"),
            ("Heading 2 size", "12 pt"),
            ("Body text size", "12 pt"),
            ("Font type", "Times New Roman"),
            ("Font color", "Black"),
        ),
    ),
    (
        "Heading Styles",
        (
            ("Heading 1 style", "Bold, Title Case, centered"),
            ("Heading 2 style", "Bold, Title Case, flush left"),
        ),
    ),
    (
        "Pagination",
        (
            ("Page number position", "Top right"),
            ("Title page", "Number shown"),
            ("First page of each chapter", "Same position as other pages"),
        ),
    ),
    (
        "Table Layout",
        "Table number in bold, with the title in italic title case on the next line, both placed above it",
    ),
    (
        "Figure Layout",
        "Figure number in bold, with the title in italic title case on the next line, both placed above the image",
    ),
    ("Citation Format", (("Citation style", "APA 7th edition"),)),
)


def _add_sample_paragraph(doc, *, space_before: float = 0, space_after: float = 0, align=None):
    paragraph = doc.add_paragraph()
    paragraph.style = doc.styles["Normal"]
    fmt = paragraph.paragraph_format
    fmt.space_before = Pt(space_before)
    fmt.space_after = Pt(space_after)
    fmt.line_spacing = 1.15
    fmt.first_line_indent = Inches(0)
    fmt.left_indent = Inches(0)
    if align is not None:
        paragraph.alignment = align
    return paragraph


def build_sample_mechanics_docx() -> bytes:
    """Downloadable guide whose text fills every Format Field, in black 12 pt type."""
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = _SAMPLE_FONT_NAME
    normal.font.size = _SAMPLE_FONT_SIZE
    normal.font.color.rgb = _SAMPLE_FONT_COLOR
    normal.font.bold = False

    title = _add_sample_paragraph(doc, space_after=4, align=WD_ALIGN_PARAGRAPH.CENTER)
    _apply_sample_run_font(title.add_run("Sample Format Mechanics"), bold=True)
    intro = _add_sample_paragraph(doc, space_after=6, align=WD_ALIGN_PARAGRAPH.CENTER)
    _apply_sample_run_font(
        intro.add_run(
            "Keep every section and field label (for example Margins and Top). "
            "Put a real value next to each label, or type IGNORE to skip that check - "
            "do not use N/A and do not delete labels. Upload this guide, review Format Fields, then save."
        )
    )

    for heading, body in _SAMPLE_SECTIONS:
        head = _add_sample_paragraph(doc, space_before=12, space_after=4)
        head.paragraph_format.keep_with_next = True
        _apply_sample_run_font(head.add_run(heading), bold=True)
        if isinstance(body, str):
            _apply_sample_run_font(_add_sample_paragraph(doc, space_after=2).add_run(body))
            continue
        for label, value in body:
            row = _add_sample_paragraph(doc, space_after=2)
            row.paragraph_format.tab_stops.add_tab_stop(_SAMPLE_VALUE_TAB)
            _apply_sample_run_font(row.add_run(f"{label}:\t{value}"))

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


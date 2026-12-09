"""PDF-only first-line / hanging / left / right indentation checker.

 deliberately does not use ``_starts_paragraph``, ``_prose_paragraphs``, or
``_pdf_text_columns`` so Spacing, Alignment, and Margins stay identical.
"""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from typing import Any

from app.mechanics_options import rule_unset

logger = logging.getLogger(__name__)

PT_PER_INCH = 72.0

# --- Configurable thresholds (not derived from the user's rule) ---
# Default tolerance when the mechanics file does not state one (PDF render noise).
INDENT_DEFAULT_TOLERANCE_IN = 0.08
# Extra margin beyond tolerance before a reading becomes a Fail (not Uncertain).
INDENT_SAFETY_MARGIN_IN = 0.02
# Minimum eligible paragraphs used by tests / diagnostics (no fail-share suppress).
INDENT_RELIABILITY_MIN_ELIGIBLE = 8
# If this share of eligible paragraphs share one indent, treat others as outliers.
INDENT_MODE_SHARE = 0.55
# Vertical gap factor (× median line pitch) that suggests a paragraph break
# when the next line is indented.
INDENT_PARA_GAP_FACTOR = 1.35
# Flush-left paragraph break only when the gap is clearly larger than ordinary
# leading (never on a small pitch bump alone).
INDENT_FLUSH_PARA_GAP_FACTOR = 2.8
# Minimum left offset from block baseline (pt) to count as visibly indented.
INDENT_MIN_INDENT_PT = 14.0
# Right gap (pt) below which a line counts as full-width within its column.
INDENT_FULL_WIDTH_RIGHT_GAP_PT = 18.0
# Right gap (pt) above which the previous line counts as a short last line.
INDENT_SHORT_LINE_RIGHT_GAP_PT = 36.0
# Horizontal gap (pt) that separates multi-column blocks. Must stay above the
# largest typical first-line indent (~0.85") so indent clusters are not columns.
INDENT_COLUMN_SEPARATION_PT = 72.0
# Span/cell gap (em multiples) that marks a borderless table row.
INDENT_TABLE_CELL_GAP_EM = 1.6
# Narrow line width share of page that can belong to a table column.
INDENT_TABLE_NARROW_PAGE_SHARE = 0.55
# Header / footer edge bands (pt) used only as geometry — no text matching.
INDENT_EDGE_BAND_PT = 56.0
# Maximum first-line words stored on an issue for naming / bbox verification.
INDENT_FIRST_WORDS = 8
# Never flag the first body line of a page (often a prior-page continuation).
INDENT_SKIP_PAGE_CONTINUE = True

LIST_ITEM_RE = re.compile(
    r"^(?:"
    r"\(\d+(?:\.\d+)*\)\s+"
    r"|\([A-Za-z]\)\s+"
    r"|(?:\d+(?:\.\d+)*|[A-Za-z]|[ivxlcdm]+)[.)]\s+"
    r"|[-•●▪◦○]\s+"
    r"|(?:Q(?:uestion)?|Question)\s*\d+(?:\s*[.:)]\s*|\s+)"
    r")",
    re.I,
)
CAPTION_RE = re.compile(r"^(?:figure|fig\.?|table|tbl\.?|plate|map|photo|image)\s*[\d.]+\b", re.I)
LABEL_VALUE_RE = re.compile(r"^[A-Za-z][^:]{0,40}:\s+\S+")


def geometry_hardening_enabled() -> bool:
    """Feature flag for center/title/label/alignment-hardening gates (default on).

    Env ``PAPERPILOT_GEOMETRY_HARDENING`` overrides settings when set (0/false/off/no → off).
    """
    import os

    raw = os.environ.get("PAPERPILOT_GEOMETRY_HARDENING")
    if raw is not None and str(raw).strip() != "":
        return str(raw).strip().lower() not in {"0", "false", "off", "no"}
    try:
        from app.config import settings

        return bool(getattr(settings, "paperpilot_geometry_hardening", True))
    except Exception:
        return True


def _unit_geom_tol(unit: dict) -> tuple[float, float, float, float]:
    """Return (left_gap, right_gap, span, tol) from this line's own column and font.

    ``tol`` is ``_alignment_geom_tol(dominant_size, column_span)`` — document-relative
    only (no fixed inches / share constants in the hardening gates).
    """
    from app.compliance import _alignment_geom_tol, _column_gaps, _dominant_size

    left_gap, right_gap, span = _column_gaps(unit)
    tol = float(_alignment_geom_tol(_dominant_size(unit), span))
    return float(left_gap), float(right_gap), float(span), tol


def _is_prose_colon_override(lines: list[dict]) -> bool:
    """Hard override: sentence-like or full-measure ``Label: …`` openings stay body prose.

    Wins over every Label: value skip path (including majority field blocks).
    Full-measure = right gap within this line's own geom tol (not a fixed length).
    """
    if not lines:
        return False
    first = lines[0]
    text = _text(first)
    if not text or not LABEL_VALUE_RE.match(text):
        return False
    # Sentence punctuation → body prose, not a form field.
    if re.search(r'[.?!]"?$', text):
        return True
    # Opening fills its column (not short) → prose paragraph, not a field stub.
    if _has_box(first) and not _line_is_short_for_column(first):
        return True
    return False


def _line_is_short_for_column(unit: dict) -> bool:
    """True when the line does not meet its column right edge within geom tol.

    Tol comes from this line's font size and column width via ``_alignment_geom_tol``.
    """
    if not _has_box(unit):
        return False
    _left_gap, right_gap, _span, tol = _unit_geom_tol(unit)
    return right_gap > tol


def _block_has_soft_wrap(lines: list[dict]) -> bool:
    """True when a non-label line continues a previous label (wrapped field value)."""
    if len(lines) < 2:
        return False
    for previous, current in zip(lines, lines[1:]):
        prev_text = _text(previous)
        cur_text = _text(current)
        if not prev_text or not cur_text:
            continue
        if LABEL_VALUE_RE.match(prev_text) and not LABEL_VALUE_RE.match(cur_text):
            # Continuation of a wrapped value (not a new Label: line).
            if cur_text[:1].islower() or not _line_is_short_for_column(current):
                return True
    return False


def _is_label_value_field_block(lines: list[dict]) -> bool:
    """True for form/CV ``Label: value`` field blocks (not body prose).

    RULE #1: structural colon-label shape only — no sample field names, people,
    or manuscript literals.

    When geometry hardening is on: skip short, non-wrapping lines where a
    strict majority of *this block* match Label: value. Clean all-match
    blocks still skip. Prose-colon openings always win (never skip).
    """
    if _is_prose_colon_override(lines):
        return False
    texts = [_text(line) for line in lines if _text(line)]
    if not texts:
        return False
    matches = sum(1 for text in texts if LABEL_VALUE_RE.match(text))
    if matches == len(texts):
        return True
    if not geometry_hardening_enabled():
        return False
    # Majority path: more than half this block's lines match; all are short vs
    # their own column tol; no wrapped value continuation.
    if matches <= len(texts) / 2:
        return False
    if any(not _line_is_short_for_column(line) for line in lines if _text(line)):
        return False
    if _block_has_soft_wrap(lines):
        return False
    return True


def _title_case_display_line(text: str) -> bool:
    """Title Case display line (not a full prose sentence) — structure only."""
    value = (text or "").strip()
    if not value:
        return False
    words = [token for token in re.findall(r"[A-Za-z][A-Za-z'-]*", value)]
    # Need at least two words for Title Case; no upper bound (length gated by geometry).
    if len(words) < 2:
        return False
    if re.search(r'[.?!]"?$', value):
        return False
    return all(word[:1].isupper() for word in words)


def _first_line_align_signals(unit: dict) -> dict:
    """Geometry signals for center/right vs real first-line indent on one line."""
    from app.compliance import _dominant_size, _pdf_alignment

    if not _has_box(unit):
        return {"align": None, "left_gap": 0.0, "right_gap": 0.0, "tol": 0.0, "short": False}
    left_gap, right_gap, span, tol = _unit_geom_tol(unit)
    size = _dominant_size(unit)
    align = _pdf_alignment(unit.get("bbox"), unit.get("column"), font_size=size)
    return {
        "align": align,
        "left_gap": left_gap,
        "right_gap": right_gap,
        "tol": tol,
        "span": span,
        "short": _line_is_short_for_column(unit),
        "title_case": _title_case_display_line(_text(unit)),
    }


def _non_body_first_line_gate(paragraph: dict, rule: dict) -> str | None:
    """Return skip/undetermined reason for centered/right/display-title first lines.

    Primary signal = ``_pdf_alignment`` center/right (shared geom classifier).
    Secondary = short vs this line's geom tol, or Title Case on a short/centered line.
    Flush-left / classic first-line indent body → None (always check).
    """
    del rule  # mechanics unused here; measurement uses the rule separately
    if not geometry_hardening_enabled():
        return None
    lines = paragraph.get("lines") or []
    if not lines:
        return None
    first = lines[0]
    signals = _first_line_align_signals(first)
    left_gap = float(signals["left_gap"])
    right_gap = float(signals["right_gap"])
    tol = float(signals["tol"])
    align = signals["align"]

    # Flush-left body (including ordinary short openings) stays eligible.
    if align == "left" or left_gap <= tol:
        return None
    # Classic first-line indent: inset left, flush right — always eligible.
    if left_gap > tol and right_gap <= tol:
        return None

    # Primary: reuse shared PDF alignment classifier (center / right only).
    primary = align in {"center", "right"}
    if not primary:
        return None

    secondary_short = bool(signals["short"])
    secondary_title = bool(signals["title_case"]) and (len(lines) == 1 or secondary_short)
    secondary = secondary_short or secondary_title

    if secondary:
        return "display_title" if signals["title_case"] else "non_body_align"
    # Center/right geometry without a confirming short/title signal → undetermined.
    return "undetermined_align"


def _measured_beyond_rule_centered(measured_in: float, rule: dict, first: dict) -> bool:
    """True when measured indent is far past the user's rule and the line is right-inset.

    Distance band = mechanics ``value_in`` + ``tolerance_in`` (no fixed inches cap).
    Right-inset = right gap exceeds this line's own ``_alignment_geom_tol``.
    """
    if not geometry_hardening_enabled():
        return False
    expected = float(rule.get("value_in") or 0.0)
    tolerance = float(rule.get("tolerance_in") or INDENT_DEFAULT_TOLERANCE_IN)
    # Far beyond the user's own pass band (expected ± tolerance).
    band = abs(expected) + abs(tolerance)
    if band <= 0:
        band = abs(tolerance) if tolerance else INDENT_DEFAULT_TOLERANCE_IN
    if abs(float(measured_in) - expected) <= band:
        return False
    signals = _first_line_align_signals(first)
    # Prefer shared classifier; else right gap beyond this line's geom tol.
    if signals["align"] in {"center", "right"}:
        return True
    return float(signals["right_gap"]) > float(signals["tol"])
REFERENCE_LIKE_RE = re.compile(r"^\(\d{4}[a-z]?\)|,\s*\d{4}\.?$")
REFERENCE_HEADER_RE = re.compile(
    r"^(?:list\s+of\s+)?(?:references|bibliography|works cited|literature cited)\b",
    re.I,
)
BACK_MATTER_LEAVE_RE = re.compile(
    r"^(?:appendix|appendices|glossary|index|vita|about the author)\b",
    re.I,
)
HEADING_ROLE_PREFIX = "heading"
# Roles that are never body paragraphs for first-line / hanging indent rules.
NON_BODY_INDENT_ROLES = frozenset({
    "title_page",
    "toc",
    "caption",
    "pagination",
    "table",
    "figure",
    "header",
    "footer",
})
# Standalone date / calendar lines (any locale-ish numeric or month form) — not body prose.
DATE_LINE_RE = re.compile(
    r"^(?:"
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan\.?|feb\.?|mar\.?|apr\.?|jun\.?|jul\.?|aug\.?|sep(?:t)?\.?|oct\.?|nov\.?|dec\.?)"
    r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+"
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan\.?|feb\.?|mar\.?|apr\.?|jun\.?|jul\.?|aug\.?|sep(?:t)?\.?|oct\.?|nov\.?|dec\.?)"
    r"(?:,?\s+\d{4})?"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}"
    r"|\d{4}[/-]\d{1,2}[/-]\d{1,2}"
    r"|\d{4}"
    r")\.?$",
    re.I,
)
# Short byline / affiliation / metadata stubs that are not indented body paragraphs.
METADATA_LINE_RE = re.compile(
    r"^(?:"
    r"(?:by|prepared\s+by|submitted\s+by|authored?\s+by)\b.+"
    r"|(?:dr|mr|mrs|ms|prof)\.?\s+[A-Z][\w'.-]+(?:\s+[A-Z][\w'.-]+){0,4}"
    r"|[\w.&' -]{2,60}\s+university\b"
    r"|[\w.&' -]{2,60}\s+college\b"
    r")$",
    re.I,
)


def _has_box(unit: dict) -> bool:
    return len(unit.get("bbox") or []) >= 4


def _is_pdf_units(units: list[dict]) -> bool:
    return any(_has_box(unit) for unit in units if (unit.get("text") or "").strip())


def _text(unit: dict) -> str:
    return " ".join(str(unit.get("text") or "").split()).strip()


def _first_words(text: str, n: int = INDENT_FIRST_WORDS) -> str:
    words = text.split()
    return " ".join(words[:n])


def resolve_indent_rule(rules: dict | None) -> dict | None:
    """Build a structured indent rule from mechanics, or None → IGNORE.

    Never invents a default inches value. Bare \"tab\" without a stated equivalent
    yields IGNORE.
    """
    rules = rules if isinstance(rules, dict) else {}
    raw_indent = rules.get("indention")
    raw_inches = rules.get("first_line_indent_inches")
    raw_type = str(rules.get("indent_type") or rules.get("indentation_type") or "").strip().lower()
    tolerance_raw = rules.get("indent_tolerance_inches")
    start_page = rules.get("indent_start_page") or rules.get("body_start_page")

    if rule_unset(raw_indent) and rule_unset(raw_inches) and not raw_type:
        return None
    if isinstance(raw_indent, str) and rule_unset(raw_indent) and rule_unset(raw_inches):
        return None

    # Explicit disabled / none rule with no numeric target.
    type_hint = raw_type
    blob = f"{raw_indent or ''} {raw_type or ''}".lower()
    if re.search(r"\bhanging\b", blob):
        type_hint = type_hint or "hanging"
    elif re.search(r"\bright\s+indent\b", blob):
        type_hint = type_hint or "right"
    elif re.search(r"\bleft\s+indent\b", blob) and "first" not in blob:
        type_hint = type_hint or "left"
    elif re.search(r"\b(no|none|without)\s+indent", blob) or blob.strip() in {"none", "0", "0 inch", "0 inches"}:
        type_hint = type_hint or "none"

    value = _parse_indent_inches(raw_indent)
    if value is None and not rule_unset(raw_inches):
        try:
            value = float(raw_inches)
        except (TypeError, ValueError):
            value = None

    if type_hint in {"none", "no", "disabled"}:
        value = 0.0 if value is None else value
        type_hint = "none"

    if value is None and type_hint not in {"none"}:
        # Unreadable / tab without equivalent / contradictory → IGNORE
        logger.info("indent rule IGNORE: no usable inches (raw_indent=%r raw_inches=%r)", raw_indent, raw_inches)
        return None

    if not type_hint:
        type_hint = "first_line"

    tolerance = INDENT_DEFAULT_TOLERANCE_IN
    if not rule_unset(tolerance_raw):
        try:
            tolerance = float(tolerance_raw)
        except (TypeError, ValueError):
            tolerance = INDENT_DEFAULT_TOLERANCE_IN

    start = None
    if not rule_unset(start_page):
        try:
            start = int(start_page)
        except (TypeError, ValueError):
            start = None

    applies_to = str(rules.get("indent_applies_to") or "body_paragraphs").strip() or "body_paragraphs"
    format_name = str(rules.get("format_mechanics_name") or rules.get("mechanics_name") or "").strip()

    return {
        "indent_type": type_hint,
        "value_in": float(value if value is not None else 0.0),
        "tolerance_in": float(tolerance),
        "start_page": start,
        "applies_to": applies_to,
        "format_mechanics_name": format_name,
        "snapshot": {
            "indention": raw_indent,
            "first_line_indent_inches": raw_inches,
            "indent_type": type_hint,
            "indent_tolerance_inches": tolerance,
            "indent_start_page": start,
            "indent_applies_to": applies_to,
            "format_mechanics_name": format_name,
        },
    }


def _parse_indent_inches(value) -> float | None:
    """Parse an indent length. Bare 'tab' / 'one tab' without a measure → None."""
    if value is None or rule_unset(value):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        return number if 0 <= number <= 2 else None
    text = str(value).strip().lower().replace(",", ".")
    if not text:
        return None
    # Tabs: the digit in "1 tab" is a tab count, never inches.
    # Prefer an explicit length when the guide states one ("0.5 inch (one tab)").
    if re.search(r"\btabs?\b", text):
        from app.documents import parse_length_inches

        measure = re.search(
            r"(\d+(?:\.\d+)?\s*(?:in(?:ch(?:es)?)?|\"|″|cm|mm|pt)\b"
            r"|\d+\s*/\s*\d+\s*(?:in(?:ch(?:es)?)?|\"|″)?"
            r"|half[\s-]?inch)",
            text,
            re.I,
        )
        if measure:
            return parse_length_inches(measure.group(1))
        # "1 tab" / "one tab" → 0.5 in (standard first-line tab). Do not read "1" as 1 inch.
        count_match = re.search(r"(?i)\b(one|two|\d+)\s*tabs?\b", text)
        if count_match:
            token = count_match.group(1).lower()
            count = {"one": 1, "two": 2}.get(token)
            if count is None:
                count = int(token)
            if count >= 1:
                return round(0.5 * count, 4)
        if re.search(r"(?i)\btab\b", text):
            return 0.5
        return None
    from app.documents import parse_length_inches

    return parse_length_inches(text)


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _is_edge_band_unit(unit: dict) -> bool:
    """True when the line sits in the page header/footer band (geometry only)."""
    if not _has_box(unit):
        return False
    bbox = unit["bbox"]
    height = float(unit.get("page_height") or 0.0)
    if height <= 0:
        return False
    return bbox[1] <= INDENT_EDGE_BAND_PT or bbox[3] >= height - INDENT_EDGE_BAND_PT


def _is_non_body_chrome(unit: dict) -> bool:
    """Header, footer, page-number chrome — structural roles / bands, never text."""
    source = unit.get("source") or "body"
    if source in {"header", "footer", "footnote", "endnote", "textbox"}:
        return True
    role = unit.get("role") or ""
    if role in {"pagination", "header", "footer"}:
        return True
    return _is_edge_band_unit(unit)


def _span_cell_gaps(unit: dict) -> int:
    """Count wide horizontal gaps between span clusters on one printed row."""
    spans = [
        span
        for span in (unit.get("spans") or [])
        if span.get("text") and len(span.get("bbox") or []) >= 4
    ]
    if len(spans) < 2:
        return 0
    spans = sorted(spans, key=lambda span: span["bbox"][0])
    sizes = [float(span.get("size") or 0) for span in spans if span.get("size")]
    em = max(6.0, _median(sizes) or 11.0)
    gaps = 0
    for previous, current in zip(spans, spans[1:]):
        if current["bbox"][0] - previous["bbox"][2] > INDENT_TABLE_CELL_GAP_EM * em:
            gaps += 1
    return gaps


def _looks_like_table_row(unit: dict) -> bool:
    if unit.get("table_row") or unit.get("source") == "table" or unit.get("role") == "table":
        return True
    if _span_cell_gaps(unit) >= 1:
        return True
    text = unit.get("text") or ""
    if "\t" in text or text.count("  ") >= 3:
        return True
    return False


def _table_column_left_edges(anchors: list[dict]) -> list[float]:
    """Left edges of table columns, including interior span clusters on a merged row.

    WHY: merged role|description rows expose bbox[0] of the left cell only. Wrapped
    description lines sit on the right span's x0 and never matched ±10pt growth, so
    they scored as body first-line indent (~0\").
    """
    edges: set[float] = set()
    for unit in anchors:
        if not _has_box(unit):
            continue
        edges.add(round(float(unit["bbox"][0]) / 4.0) * 4.0)
        for span in unit.get("spans") or []:
            box = span.get("bbox") or []
            if len(box) < 4 or not str(span.get("text") or "").strip():
                continue
            edges.add(round(float(box[0]) / 4.0) * 4.0)
    return sorted(edges)


def _mark_indent_table_units(units: list[dict]) -> set[int]:
    """Identify table text via row geometry, side-by-side narrow blocks, and drawings.

    Returns indexes into ``units`` that must be skipped (no unit, no issue).
    """
    table_ids: set[int] = set()
    by_page: dict[int, list[tuple[int, dict]]] = defaultdict(list)
    drawings_by_page: dict[int, list[dict]] = defaultdict(list)

    for index, unit in enumerate(units):
        page = int(unit.get("page_index") or 0)
        if unit.get("has_drawing") and _has_box(unit) and not _text(unit):
            drawings_by_page[page].append(unit)
            continue
        if not _has_box(unit) or not _text(unit):
            continue
        by_page[page].append((index, unit))

    for page, items in by_page.items():
        # Seed from explicit / span-gap table rows.
        for index, unit in items:
            if _looks_like_table_row(unit):
                table_ids.add(index)

        # Borderless layout: several narrow blocks side by side at the same height.
        # Units are usually pre-merged; still catch unmerged peers by y-band.
        bands: dict[int, list[tuple[int, dict]]] = defaultdict(list)
        for index, unit in items:
            y_key = int(round(unit["bbox"][1] / 4.0) * 4)
            bands[y_key].append((index, unit))
        for peers in bands.values():
            if len(peers) < 2:
                continue
            page_w = float(peers[0][1].get("page_width") or 612.0)
            narrow = [
                (index, unit)
                for index, unit in peers
                if (unit["bbox"][2] - unit["bbox"][0]) <= INDENT_TABLE_NARROW_PAGE_SHARE * page_w
            ]
            if len(narrow) < 2:
                continue
            ordered = sorted(narrow, key=lambda item: item[1]["bbox"][0])
            side_by_side = 0
            for previous, current in zip(ordered, ordered[1:]):
                if current[1]["bbox"][0] >= previous[1]["bbox"][2] - 2:
                    side_by_side += 1
            if side_by_side >= 1:
                for index, _unit in ordered:
                    table_ids.add(index)

        # Text inside or hugging a drawn rectangle / image is table-or-figure chrome.
        # Ignore page-sized frames (they engulf body prose). Accept a single cell
        # when the rectangle is clearly cell-sized — closes merged/single-cell gaps.
        page_w_for_draw = float((items[0][1].get("page_width") if items else 612.0) or 612.0)
        page_h_for_draw = float((items[0][1].get("page_height") if items else 792.0) or 792.0)
        page_area = max(1.0, page_w_for_draw * page_h_for_draw)
        for drawing in drawings_by_page.get(page, []):
            db = drawing["bbox"]
            draw_w = float(db[2]) - float(db[0])
            draw_h = float(db[3]) - float(db[1])
            draw_area = max(0.0, draw_w * draw_h)
            if draw_area >= 0.55 * page_area or draw_w >= 0.92 * page_w_for_draw:
                continue
            pad = 6.0
            region = [db[0] - pad, db[1] - pad, db[2] + pad, db[3] + pad]
            inside = []
            for index, unit in items:
                box = unit["bbox"]
                if box[0] >= region[0] and box[2] <= region[2] and box[1] >= region[1] and box[3] <= region[3]:
                    inside.append(index)
            if len(inside) >= 2:
                table_ids.update(inside)
            elif len(inside) == 1 and draw_area < 0.35 * page_area and draw_w < 0.7 * page_w_for_draw:
                table_ids.update(inside)

        # Grow seeded table columns: absorb nearby narrow column-aligned lines.
        # Anchors must stay on this page — otherwise TOC/table left edges on page N
        # contaminate body lines on later pages that share similar y / x0.
        # Vertical band uses the full seeded table extent so wrapped multi-line
        # cells join even when farther than one line from the header seed.
        page_w_default = float((items[0][1].get("page_width") if items else 612.0) or 612.0)
        page_table_ids = {index for index, _unit in items if index in table_ids}
        for _ in range(8):
            anchors = [
                units[i]
                for i in page_table_ids
                if i < len(units) and _has_box(units[i])
            ]
            if not anchors:
                break
            lefts = _table_column_left_edges(anchors)
            band_top = min(float(unit["bbox"][1]) for unit in anchors) - 8.0
            band_bottom = max(float(unit["bbox"][3]) for unit in anchors) + 8.0
            changed = False
            for index, unit in items:
                if index in page_table_ids:
                    continue
                bbox = unit["bbox"]
                width = float(bbox[2]) - float(bbox[0])
                page_w = float(unit.get("page_width") or page_w_default)
                if width >= 0.85 * page_w:
                    continue
                left = float(bbox[0])
                if not any(abs(left - edge) <= 10.0 for edge in lefts):
                    continue
                # Keep growth inside the seeded band (+ one-line pad). The old
                # 40pt "near any anchor" path cascaded into body text under tables.
                wrap_pad = 14.0
                in_band = bbox[3] >= band_top - wrap_pad and bbox[1] <= band_bottom + wrap_pad
                if not in_band:
                    continue
                # In-band sentence-like cell wraps must join. Only skip narrative
                # "Table/Figure N presents…" that a padded band might still touch.
                try:
                    from app.compliance import _is_caption_prose_reference

                    if _is_caption_prose_reference(_text(unit)):
                        continue
                except Exception:
                    text = _text(unit)
                    if re.match(
                        r"(?i)^\s*(?:tables?|figures?|fig\.?)\s+\d+",
                        text,
                    ) and re.search(
                        r"(?i)\b(?:presents?|shows?|illustrates?|describes?|provides?)\b",
                        text,
                    ):
                        continue
                page_table_ids.add(index)
                table_ids.add(index)
                changed = True
            if not changed:
                break

    return table_ids


def _body_lines(units: list[dict]) -> list[dict]:
    table_ids = _mark_indent_table_units(units)
    lines = []
    for index, unit in enumerate(units):
        if index in table_ids:
            continue
        if not _text(unit):
            continue
        if _is_non_body_chrome(unit):
            continue
        if unit.get("has_drawing") and not _text(unit):
            continue
        if not _has_box(unit):
            continue
        if _looks_like_table_row(unit):
            continue
        lines.append(unit)
    return lines


def _first_body_line_ids(units: list[dict]) -> set[int]:
    """Identity of the first non-chrome body line on each page (by object id)."""
    by_page: dict[int, list[dict]] = defaultdict(list)
    table_ids = _mark_indent_table_units(units)
    for index, unit in enumerate(units):
        if index in table_ids or not _text(unit) or not _has_box(unit):
            continue
        if _is_non_body_chrome(unit):
            continue
        if unit.get("has_drawing") and not _text(unit):
            continue
        if _looks_like_table_row(unit):
            continue
        by_page[int(unit.get("page_index") or 0)].append(unit)
    first_ids: set[int] = set()
    for page, page_lines in by_page.items():
        if page <= 0 or not page_lines:
            continue
        ordered = sorted(page_lines, key=lambda u: (u["bbox"][1], u["bbox"][0], u.get("line_index") or 0))
        first_ids.add(id(ordered[0]))
    return first_ids


def _group_column_blocks(lines: list[dict]) -> list[list[dict]]:
    """Group lines into column blocks by page.

    Multi-column only when two left-edge modes are far apart *and* lines from
    those modes share vertical bands (true side-by-side columns). A first-line
    indent cluster must not become its own column.
    """
    by_page: dict[int, list[dict]] = defaultdict(list)
    for line in lines:
        by_page[int(line.get("page_index") or 0)].append(line)

    blocks: list[list[dict]] = []
    for page in sorted(by_page):
        page_lines = sorted(by_page[page], key=lambda u: (u["bbox"][1], u["bbox"][0]))
        if not page_lines:
            continue
        lefts = [round(u["bbox"][0] / 4) * 4 for u in page_lines]
        modes = [edge for edge, _count in Counter(lefts).most_common(4)]
        split = False
        if len(modes) >= 2 and abs(modes[0] - modes[1]) >= INDENT_COLUMN_SEPARATION_PT:
            # Require overlapping y-ranges between the two mode groups (side-by-side).
            groups = {modes[0]: [], modes[1]: []}
            for unit in page_lines:
                anchor = min(modes[:2], key=lambda edge: abs(edge - unit["bbox"][0]))
                if anchor in groups:
                    groups[anchor].append(unit)
            ys0 = [u["bbox"][1] for u in groups[modes[0]]]
            ys1 = [u["bbox"][1] for u in groups[modes[1]]]
            if ys0 and ys1:
                overlap = min(max(ys0), max(ys1)) - max(min(ys0), min(ys1))
                split = overlap > 20
        if split:
            clusters: dict[float, list[dict]] = defaultdict(list)
            for unit in page_lines:
                x0 = unit["bbox"][0]
                anchor = min(modes[:2], key=lambda edge: abs(edge - x0))
                clusters[anchor].append(unit)
            for anchor in sorted(clusters):
                blocks.append(sorted(clusters[anchor], key=lambda u: (u["bbox"][1], u["bbox"][0])))
        else:
            blocks.append(page_lines)
    return blocks


def _block_baseline_x0(block: list[dict]) -> float:
    """Most common left edge among lines in the block (not the page margin).

    When a first-line indent cluster dominates the histogram, still prefer the
    leftmost edge in the typical indent band so the body edge remains baseline.
    """
    lefts = [round(unit["bbox"][0]) for unit in block]
    if not lefts:
        return 0.0
    common = Counter(lefts).most_common()
    primary = float(common[0][0])
    candidates = [primary]
    for edge in {float(value) for value in lefts}:
        gap = abs(edge - primary)
        if 0.28 * PT_PER_INCH <= gap <= 0.85 * PT_PER_INCH:
            candidates.append(edge)
    # Ties for most-common: prefer leftmost.
    top_count = common[0][1]
    tied = [float(edge) for edge, count in common if count == top_count]
    candidates.extend(tied)
    return float(min(candidates))


def _line_pitch(block: list[dict]) -> float:
    """Ordinary line leading — ignore paragraph blanks that inflate the median."""
    gaps = []
    for previous, current in zip(block, block[1:]):
        gap = current["bbox"][1] - previous["bbox"][1]
        if gap > 0:
            gaps.append(gap)
    if not gaps:
        return 16.0
    # Keep gaps near the smallest positive spacing (soft-wrap leading).
    floor = min(gaps)
    tight = [gap for gap in gaps if gap <= 1.6 * floor + 1.0]
    return _median(tight) or _median(gaps) or 16.0


def _is_full_width(unit: dict, baseline: float, block_right: float) -> bool:
    """True when the line reaches the block's right edge (regardless of left indent)."""
    del baseline  # right-edge fullness does not depend on left baseline
    right_gap = block_right - unit["bbox"][2]
    return right_gap <= INDENT_FULL_WIDTH_RIGHT_GAP_PT


def _is_short_last(unit: dict, block_right: float) -> bool:
    return (block_right - unit["bbox"][2]) >= INDENT_SHORT_LINE_RIGHT_GAP_PT


_STRUCTURAL_HEADING_ROLE_RE = re.compile(r"^heading\d+$", re.I)


def _is_heading_unit(unit: dict) -> bool:
    """True for structural headings that must break body paragraphs.

    WHY: weak roles like ``heading_other`` / ``heading_uncertain`` are often
    Title-Case soft wraps mid-sentence. Treating them as heading breaks dropped
    the wrap and started a new flush paragraph (0\" indent FP + mid-word highlight).

    With geometry hardening: short Title Case lines that are inset on both left
    and right are display titles (not body), even without a heading role.

    Larger point size alone is not a heading break — clause-length body at 13pt+
    was dropped from the stream so the next soft wrap became a false 0\" opener.
    """
    role = str(unit.get("role") or "")
    if _STRUCTURAL_HEADING_ROLE_RE.match(role):
        return True
    # Weak heading labels are not paragraph boundaries for indent.
    if role.startswith(HEADING_ROLE_PREFIX):
        return False
    text = _text(unit)
    if not text or len(text) > 80:
        return False
    words = text.split()
    if unit.get("dominant_size") and float(unit["dominant_size"]) >= 13:
        # Short title-like lines only (not mid-paragraph prose clauses).
        if len(words) <= 6 and (
            text.isupper()
            or _title_case_display_line(text)
            or (len(words) == 1 and words[0][:1].isupper() and words[0].isalpha())
        ):
            return True
    if text.isupper() and len(words) <= 10:
        return True
    if geometry_hardening_enabled() and _has_box(unit) and _title_case_display_line(text):
        signals = _first_line_align_signals(unit)
        # Display title: shared classifier says center, or both gaps exceed this line's tol.
        if signals["align"] == "center":
            return True
        tol = float(signals["tol"])
        if float(signals["left_gap"]) > tol and float(signals["right_gap"]) > tol:
            return True
    return False


def _is_list_line(unit: dict) -> bool:
    if unit.get("list_item"):
        return True
    return bool(LIST_ITEM_RE.match(_text(unit)))


def _visibly_indented(unit: dict, baseline: float) -> bool:
    return (unit["bbox"][0] - baseline) >= INDENT_MIN_INDENT_PT


_SENTENCE_END_RE = re.compile(r"""[.!?…]["'”’)\]]*$""")


def _previous_line_ends_sentence(unit: dict) -> bool:
    """True when the line ends with sentence-final punctuation (optional closing quotes/brackets)."""
    text = _text(unit)
    if not text:
        return True
    return bool(_SENTENCE_END_RE.search(text))


def _looks_like_mid_sentence_continuation(unit: dict, previous: dict | None = None) -> bool:
    """True when the line clearly continues a sentence (soft wrap), not a new paragraph.

    Lowercase starts are always soft wraps. Capitalized wraps (common in MLA PDFs)
    stay continuations when the previous line did not end a sentence — otherwise they
    become false new paragraphs measured at 0" indent.
    """
    text = _text(unit)
    if not text:
        return False
    first = text[0]
    if first.islower():
        return True
    if first in {"\"", "'", "(", "[", "“", "‘"} and len(text) > 1 and text[1].islower():
        return True
    if previous is None or _previous_line_ends_sentence(previous):
        return False
    if _is_heading_unit(unit) or _is_list_line(unit):
        return False
    if CAPTION_RE.match(text) or LABEL_VALUE_RE.match(text):
        return False
    return True


def indent_prose_paragraphs(units: list[dict]) -> list[dict]:
    """Forked paragraph detection for indentation only.

    A line starts a new paragraph only if it is indented relative to its block
    baseline AND follows a short last line, a paragraph gap, or a heading.
    A flush-left line after a full-width line is always a continuation.
    """
    lines = _body_lines(units)
    blocks = _group_column_blocks(lines)
    paragraphs: list[dict] = []
    para_serial = 0

    for block in blocks:
        if not block:
            continue
        baseline = _block_baseline_x0(block)
        pitch = _line_pitch(block)
        block_right = max(unit["bbox"][2] for unit in block)
        current: list[dict] = []

        def close():
            nonlocal para_serial, current
            if not current:
                return
            para_serial += 1
            paragraphs.append(
                {
                    "paragraph_id": f"p{current[0].get('page_index', 0)}-{para_serial}",
                    "lines": current,
                    "baseline_x0": baseline,
                    "block_right": block_right,
                }
            )
            current = []

        for index, unit in enumerate(block):
            if unit.get("table_row") or unit.get("source") == "table" or _looks_like_table_row(unit):
                close()
                continue
            if _is_heading_unit(unit):
                close()
                continue
            if not current:
                current = [unit]
                continue
            previous = current[-1]
            gap = unit["bbox"][1] - previous["bbox"][1]
            large_gap = gap > INDENT_PARA_GAP_FACTOR * pitch
            flush_para_gap = gap > INDENT_FLUSH_PARA_GAP_FACTOR * pitch
            # When a block holds only first-line openers, mode baseline sits on the
            # indent edge. Prefer the column body edge so those openers still look
            # indented and do not glue into a fake 0" left-indent unit.
            body_edge = baseline
            column = unit.get("column") or previous.get("column")
            if isinstance(column, (list, tuple)) and len(column) >= 1:
                col_left = float(column[0])
                if (baseline - col_left) >= 0.28 * PT_PER_INCH:
                    body_edge = col_left
            indented = _visibly_indented(unit, body_edge)
            prev_full = _is_full_width(previous, body_edge, block_right)
            prev_short = _is_short_last(previous, block_right)
            prev_heading = _is_heading_unit(previous)
            prev_indented = _visibly_indented(previous, body_edge)

            # Flush-left after a full-width (or mid-length) line stays a
            # continuation unless the previous line is clearly short or the gap
            # is much larger than normal pitch — never on a small gap bump alone.
            if not indented and not prev_short and not flush_para_gap:
                current.append(unit)
                continue
            # Soft wraps (lowercase / unfinished previous) stay in the same
            # paragraph even when PDF wrap jitter looks like a shallow indent —
            # same gate as the flush branch so both paths share one rule.
            if _looks_like_mid_sentence_continuation(unit, previous):
                current.append(unit)
                continue
            # Object-label openers (Table/Figure N…) always start a new paragraph
            # once the prior line is not a soft wrap — never glue two openers.
            if CAPTION_RE.match(_text(unit)):
                close()
                current = [unit]
                continue
            # Two consecutive visibly-indented openers (common one-line body
            # paragraphs) must not merge: follow ink at the opener collapses
            # first-line indent to ~0".
            if indented and prev_indented:
                close()
                current = [unit]
                continue
            # New paragraph: indented after a short last line, gap, heading, or
            # full-width line (classic first-line indent with no extra spacing).
            if indented and (prev_short or large_gap or prev_heading or prev_full):
                close()
                current = [unit]
                continue
            # Flush paragraph style: only after a clearly short last line or a
            # much-larger-than-pitch blank (keeps consistently unindented docs
            # as real multi-paragraph fails when blanks/shorts are present).
            # List wraps after a short marker line are NOT new body paragraphs.
            if not indented and (prev_short or flush_para_gap):
                if _is_list_line(previous) or (current and _is_list_line(current[0])):
                    current.append(unit)
                    continue
                # Keep Label: value field rows in one block (CV/form) so majority
                # skip can see them; each short field must not mint a new paragraph.
                if geometry_hardening_enabled():
                    prev_label = bool(LABEL_VALUE_RE.match(_text(previous)))
                    cur_label = bool(LABEL_VALUE_RE.match(_text(unit)))
                    block_has_label = any(LABEL_VALUE_RE.match(_text(line)) for line in current)
                    cur_short = _line_is_short_for_column(unit)
                    if (prev_label or block_has_label) and (cur_label or cur_short):
                        # Stop at a full-width body line; keep short stubs with fields.
                        current.append(unit)
                        continue
                close()
                current = [unit]
                continue
            # Same page continuation or soft wrap.
            current.append(unit)
        close()
    return paragraphs


def _line_ink_x0(unit: dict) -> float:
    """Left edge of visible text ink on the line (first glyph), else line bbox[0].

    Some PDF writers keep the line box near the column edge while the first
    glyph sits at the real first-line indent. Indent must follow ink, not the
    padded line box — same ink the highlight anchor already uses.
    """
    if not _has_box(unit):
        return 0.0
    lefts: list[float] = []
    for span in unit.get("spans") or unit.get("line_runs") or []:
        if not str(span.get("text") or "").strip():
            continue
        box = span.get("bbox") or []
        if len(box) < 4:
            continue
        lefts.append(float(box[0]))
    if lefts:
        return min(lefts)
    return float(unit["bbox"][0])


def _mode_x0(lines: list[dict]) -> float | None:
    if not lines:
        return None
    lefts = [round(_line_ink_x0(unit)) for unit in lines]
    return float(Counter(lefts).most_common(1)[0][0])


def _snap_follow_to_body(follow_x0: float, baseline: float, first: dict) -> float:
    """Snap a jittered following-line edge to the block/column body edge."""
    column = first.get("column")
    if isinstance(column, (list, tuple)) and len(column) >= 1:
        col_left = float(column[0])
        # Wrap jitter sits near the true body edge, not near the first-line indent.
        if abs(follow_x0 - col_left) <= 0.28 * PT_PER_INCH:
            return col_left
    if abs(follow_x0 - baseline) < INDENT_MIN_INDENT_PT:
        return baseline
    return follow_x0


def _opener_box_toward_body(first: dict, first_x0: float) -> float | None:
    """Line-box left when the box sits toward the body while glyph ink is inset.

    Classic first-line PDF shape: padded line box near the column, first glyph at
    the indent. Returning that box left recovers the body edge when follow ink is
    contaminated near the opener.
    """
    if not _has_box(first):
        return None
    box_left = float(first["bbox"][0])
    if (first_x0 - box_left) >= INDENT_MIN_INDENT_PT:
        return box_left
    return None


def _follow_boxes_share_opener_inset(
    following: list[dict],
    first_x0: float,
    body_left: float,
) -> bool:
    """True when follow *line boxes* sit with the opener inset (whole left indent).

    Contaminated wraps often keep the line box near the body while glyph ink is
    pulled toward the opener. Shared inset boxes mean a real left indent block.
    """
    boxed = [line for line in following if _has_box(line)]
    if not boxed:
        return False
    inset_hits = 0
    body_hits = 0
    for line in boxed:
        box_left = float(line["bbox"][0])
        if abs(box_left - body_left) <= 0.28 * PT_PER_INCH:
            body_hits += 1
            continue
        if (
            abs(box_left - first_x0) <= INDENT_MIN_INDENT_PT
            and (box_left - body_left) >= 0.28 * PT_PER_INCH
        ):
            inset_hits += 1
    if body_hits:
        return False
    return inset_hits >= max(1, (len(boxed) + 1) // 2)


def _resolve_body_follow_x0(
    follow_x0: float,
    baseline: float,
    first: dict,
    first_x0: float,
    following: list[dict] | None = None,
) -> float:
    """Body edge for first-line indent: prefer follow, rescue when follow is contaminated.

    A follow edge that sits near the opener (instead of the flush body) collapses a
    real ~0.5\" indent to ~0\". When the opener is clearly inset from the block /
    column body edge, use that body edge instead. Whole-paragraph left indent
    (follow line boxes share the opener inset) is not rescued.
    """
    following = following or []
    follow_x0 = _snap_follow_to_body(follow_x0, baseline, first)
    clear_vs_baseline = (first_x0 - baseline) >= 0.28 * PT_PER_INCH
    follow_near_first = abs(follow_x0 - first_x0) <= abs(follow_x0 - baseline)
    if clear_vs_baseline and follow_near_first:
        return baseline

    column = first.get("column")
    col_left = (
        float(column[0])
        if isinstance(column, (list, tuple)) and len(column) >= 1
        else None
    )
    box_body = _opener_box_toward_body(first, first_x0)

    # No usable column: still rescue when the opener box reveals the body edge.
    if col_left is None:
        if (
            box_body is not None
            and abs(follow_x0 - first_x0) < INDENT_MIN_INDENT_PT
            and not _follow_boxes_share_opener_inset(following, first_x0, box_body)
        ):
            return box_body
        return follow_x0

    clear_vs_col = (first_x0 - col_left) >= 0.28 * PT_PER_INCH
    if not clear_vs_col or abs(follow_x0 - first_x0) >= INDENT_MIN_INDENT_PT:
        return follow_x0
    # Whole-paragraph left indent: follow boxes sit on the opener inset.
    # Exception: follow lines that are themselves new openers (not soft wraps)
    # were glued into this paragraph — rescue to the column body edge.
    if _follow_boxes_share_opener_inset(following, first_x0, col_left):
        glued_openers = bool(following) and all(
            (not _text(line)) or (not _looks_like_mid_sentence_continuation(line, first))
            for line in following
        )
        if glued_openers:
            return col_left
        return follow_x0
    # Contaminated follow near opener — prefer column, or opener box toward body.
    if box_body is not None and abs(box_body - col_left) <= 0.28 * PT_PER_INCH:
        return col_left
    if col_left < first_x0 - INDENT_MIN_INDENT_PT:
        return col_left
    if box_body is not None:
        return box_body
    return follow_x0


def measure_paragraph_indent(paragraph: dict, indent_type: str) -> dict | None:
    """Measure indent in inches from the paragraph's own lines (not the page margin)."""
    lines = paragraph.get("lines") or []
    if not lines or not _has_box(lines[0]):
        return None
    first = lines[0]
    following = [line for line in lines[1:] if _has_box(line)]
    first_x0 = _line_ink_x0(first)
    follow_x0 = _mode_x0(following)
    baseline = float(paragraph.get("baseline_x0") or follow_x0 or first_x0)

    if indent_type in {"first_line", "none"}:
        if follow_x0 is None:
            # Single-line: cannot measure first-line indent confidently.
            return None
        follow_x0 = _resolve_body_follow_x0(
            follow_x0, baseline, first, first_x0, following
        )
        measured = (first_x0 - follow_x0) / PT_PER_INCH
        return {
            "measured_in": round(measured, 3),
            "measured_x0": first_x0,
            "baseline_x0": follow_x0,
        }
    if indent_type == "hanging":
        if follow_x0 is None:
            return None
        follow_x0 = _resolve_body_follow_x0(
            follow_x0, baseline, first, first_x0, following
        )
        measured = (follow_x0 - first_x0) / PT_PER_INCH
        return {
            "measured_in": round(measured, 3),
            "measured_x0": first_x0,
            "baseline_x0": follow_x0,
        }
    if indent_type == "left":
        # How far the paragraph's left edge sits from the block baseline.
        block_base = float(paragraph.get("baseline_x0") or first_x0)
        measured = (min(_line_ink_x0(unit) for unit in lines) - block_base) / PT_PER_INCH
        return {
            "measured_in": round(measured, 3),
            "measured_x0": first_x0,
            "baseline_x0": block_base,
        }
    if indent_type == "right":
        rights = [unit["bbox"][2] for unit in lines]
        page_w = float(first.get("page_width") or 612)
        measured = (page_w - max(rights)) / PT_PER_INCH
        return {
            "measured_in": round(measured, 3),
            "measured_x0": first_x0,
            "baseline_x0": float(paragraph.get("baseline_x0") or first_x0),
        }
    return None


def _overlaps_image(unit: dict, units: list[dict]) -> bool:
    """True when text sits beside/inside a figure — not merely below it.

    Body paragraphs under a picture must still be checked for indentation;
    only true vertical overlap with the drawing box is treated as beside-image.
    """
    if not _has_box(unit):
        return False
    box = unit["bbox"]
    page = unit.get("page_index")
    for other in units:
        if other is unit or other.get("page_index") != page:
            continue
        if not (other.get("has_drawing") or other.get("source") == "figure"):
            continue
        if not _has_box(other):
            continue
        ob = other["bbox"]
        horizontally = box[2] >= ob[0] - 8 and box[0] <= ob[2] + 8
        # Require real vertical overlap with the image ink (no pad-below leak).
        vertically = box[3] > ob[1] and box[1] < ob[3]
        if horizontally and vertically:
            return True
    return False


def _object_or_table_above_on_page(
    unit: dict,
    units: list[dict],
    *,
    table_ids: set[int] | None = None,
) -> bool:
    """True when a table/figure/caption sits above this line on the same page.

    WHY: ``page_top_body`` exists to skip soft wraps across a page break. The first
    body line under a continued Table/Figure is a real paragraph start and must
    still receive first-line indent checks (same as mid-page body under an object).
    """
    if not _has_box(unit):
        return False
    page = int(unit.get("page_index") or 0)
    top = float(unit["bbox"][1])
    left = float(unit["bbox"][0])
    right = float(unit["bbox"][2])
    marked = table_ids if table_ids is not None else _mark_indent_table_units(units)
    for index, other in enumerate(units):
        if other is unit or int(other.get("page_index") or 0) != page:
            continue
        if not _has_box(other):
            continue
        ob = other["bbox"]
        # Must sit fully above this line (not beside / overlapping).
        if float(ob[3]) > top - 0.5:
            continue
        # Same column band — ignore far sidebars.
        if float(ob[2]) <= left - 24.0 or float(ob[0]) >= right + 24.0:
            continue
        role = str(other.get("role") or "").lower()
        source = str(other.get("source") or "").lower()
        if (
            other.get("has_drawing")
            or source in {"table", "figure"}
            or role in {"table", "figure", "caption"}
            or other.get("table_row")
            or index in marked
            or _looks_like_table_row(other)
            or CAPTION_RE.match(_text(other))
        ):
            return True
    return False


def _is_list_paragraph(lines: list[dict]) -> bool:
    if not lines:
        return False
    if lines[0].get("list_item"):
        return True
    text = _text(lines[0])
    if LIST_ITEM_RE.match(text):
        return True
    # Continuation of a list: previous structural cue — consistent extra offset
    # with a marker on a nearby prior line is handled by skip when the opening
    # line matched; orphan wraps still look list-like when short and offset.
    return False


def _reference_section_line_ids(units: list[dict]) -> set[int]:
    """Lines inside References / Bibliography / Works Cited — not body paragraphs."""
    ids: set[int] = set()
    in_refs = False
    for unit in units:
        text = _text(unit)
        if not text:
            continue
        if REFERENCE_HEADER_RE.match(text):
            in_refs = True
            ids.add(id(unit))
            continue
        if in_refs and _is_heading_unit(unit):
            # Leave only for a real following back-matter section, not subheads.
            if BACK_MATTER_LEAVE_RE.match(text) and not REFERENCE_HEADER_RE.match(text):
                in_refs = False
                continue
            if REFERENCE_HEADER_RE.match(text):
                ids.add(id(unit))
                continue
            # Other headings (Chapter, etc.) end the reference block.
            role = str(unit.get("role") or "")
            if role.startswith(HEADING_ROLE_PREFIX) and not BACK_MATTER_LEAVE_RE.match(text):
                # Keep appendix-style exits above; chapter-like titles also exit.
                if re.match(r"^(?:chapter|ch\.?)\s+", text, re.I):
                    in_refs = False
                    continue
        if in_refs:
            ids.add(id(unit))
    return ids


def _non_body_role(unit: dict) -> str | None:
    """Return a skip reason when the unit role is not a body paragraph target."""
    role = str(unit.get("role") or "body").strip().lower()
    # Only numbered heading1..N skip indent. Weak heading_other wraps must stay
    # inside the body paragraph so eligibility is not wiped for the whole block.
    if _STRUCTURAL_HEADING_ROLE_RE.match(role):
        return "heading"
    if role in NON_BODY_INDENT_ROLES:
        return role
    source = str(unit.get("source") or "").strip().lower()
    if source in {"header", "footer", "chrome", "toc"}:
        return source or "chrome"
    return None


def _looks_like_non_body_metadata(text: str, *, single_line: bool) -> str | None:
    """Structural / pattern gates for dates and bylines — not sample-specific text."""
    value = (text or "").strip()
    if not value:
        return "empty"
    if DATE_LINE_RE.match(value):
        return "date"
    if single_line and METADATA_LINE_RE.match(value):
        return "metadata"
    return None


def eligibility(
    paragraph: dict,
    units: list[dict],
    rule: dict,
    *,
    first_body_ids: set[int] | None = None,
    reference_ids: set[int] | None = None,
    table_ids: set[int] | None = None,
) -> tuple[bool, str | None]:
    """Return (eligible, skip_reason). Skipped items are not units."""
    lines = paragraph.get("lines") or []
    if not lines:
        return False, "empty"
    first = lines[0]
    text = _text(first)
    if not text:
        return False, "empty"

    applies = str(rule.get("applies_to") or "body_paragraphs")
    if applies not in {"body_paragraphs", "body", "paragraphs", ""}:
        # Unknown applies_to → be conservative.
        pass

    start_page = rule.get("start_page")
    page = int(first.get("page_index") or 0)
    if start_page is not None and (page + 1) < int(start_page):
        return False, "before_start_page"

    role_skip = _non_body_role(first)
    if role_skip:
        return False, role_skip
    # Dates / bylines before nested-role checks so a merged front-matter block
    # still reports the primary non-body reason for the opening line.
    meta_skip = _looks_like_non_body_metadata(text, single_line=True)
    if meta_skip:
        return False, meta_skip
    # Any non-body role inside the paragraph (merged caption/title wrappers).
    for line in lines[1:]:
        nested = _non_body_role(line)
        if nested:
            return False, nested
        nested_meta = _looks_like_non_body_metadata(_text(line), single_line=True)
        if nested_meta:
            return False, nested_meta

    # Unmarked cover/title page (no body structure) — never first-line indent targets.
    # WHY: without pagination.title_page, roles stayed "body" and decorative cover
    # lines raised false 0" indent findings on PaperPilot / school title pages.
    if page == 0 and max((int(u.get("page_index") or 0) for u in units), default=0) >= 1:
        from app.compliance import _is_title_or_cover_page

        if _is_title_or_cover_page(units, 0):
            return False, "title_page"

    if first.get("table_row") or first.get("source") == "table" or _looks_like_table_row(first):
        return False, "table"
    # Soft-wrap orphans (lowercase openers) are never body paragraph starts.
    opener = text[:1]
    if opener.islower() or (
        opener in {"\"", "'", "(", "[", "“", "‘"} and len(text) > 1 and text[1].islower()
    ):
        return False, "soft_wrap_opener"
    # Text inside a drawn table/figure region is cell chrome, not a body opener.
    # Under-object narrative ("Table N presents…") stays eligible via refuse-growth.
    if _has_box(first):
        try:
            from app.compliance import (
                _refuse_table_growth_for_prose,
                _spacing_boundary_objects,
                _text_inside_spacing_object,
            )

            objects = _spacing_boundary_objects(units, page)
            if objects and _text_inside_spacing_object(first, objects):
                if not _refuse_table_growth_for_prose(first):
                    return False, "table"
        except Exception:
            pass
    # Far-right column / table cell (not body text).
    page_w = float(first.get("page_width") or 612)
    baseline = float(paragraph.get("baseline_x0") or first["bbox"][0])
    if baseline > max(2.0 * PT_PER_INCH, 0.35 * page_w):
        return False, "far_right_column"
    if _is_heading_unit(first):
        return False, "heading"
    # Centered / right / display-title first lines — skip or undetermined (flag on).
    align_gate = _non_body_first_line_gate(paragraph, rule)
    if align_gate:
        return False, align_gate
    if CAPTION_RE.match(text):
        # "Table 11 presents…" is body narrative under an object — still indent-check.
        try:
            from app.compliance import _is_caption_prose_reference

            if _is_caption_prose_reference(text):
                pass
            else:
                return False, "caption"
        except Exception:
            return False, "caption"
    # Form / CV / biodata "Label: value" lines are not body paragraphs.
    # WHY: the old single-line-only gate missed multi-line field blocks (Name /
    # Address / Contact merged into one flush paragraph) and raised 0" indent FPs.
    # Structural pattern only — never sample field names or manuscript literals.
    if _is_label_value_field_block(lines):
        return False, "label_value"
    if _is_list_paragraph(lines):
        return False, "list"
    if _overlaps_image(first, units):
        return False, "beside_image"
    # Reference-list entries are not body paragraphs — never require first-line indent.
    if reference_ids and any(id(line) in reference_ids for line in lines):
        return False, "reference"
    if REFERENCE_LIKE_RE.search(text) and len(text) < 120:
        return False, "reference"
    if INDENT_SKIP_PAGE_CONTINUE and first_body_ids and id(first) in first_body_ids:
        # Soft wraps across a page break stay skipped. Body that opens under a
        # Table/Figure on this page is a real paragraph start — still check it.
        if not _object_or_table_above_on_page(first, units, table_ids=table_ids):
            return False, "page_top_body"
    return True, None


def _printed_page_labels(units: list[dict]) -> dict[int, str]:
    """Map page_index → printed label from detected edge tokens when available."""
    from app.compliance import _format_page_value, _pdf_page_marks

    page_count = max((int(u.get("page_index") or 0) for u in units), default=-1) + 1
    if page_count <= 0:
        return {}
    marks = _pdf_page_marks({"metadata": {"format": "pdf"}}, units, page_count)
    labels: dict[int, str] = {}
    for mark in marks:
        page = int(mark.get("page") or 0)
        if mark.get("shown") and mark.get("value") is not None:
            labels[page] = _format_page_value(int(mark["value"]), mark.get("style") or "arabic")
        else:
            labels[page] = str(page + 1)
    return labels


def _bbox_matches_words(unit: dict, words: str) -> bool:
    text = _text(unit).lower()
    needle = " ".join(words.lower().split()[:3])
    if not needle:
        return False
    return needle in text or text.startswith(needle[: max(3, len(needle) // 2)])


def _indent_anchor_bbox(unit: dict, opening: str) -> list[float]:
    """First-word ink box on the first line when possible; else the line bbox.

    WHY: shipping the full first-line box invited client rematches onto continuation
    lines. The indent violation lives at the paragraph start / first word.
    """
    line_box = list(unit.get("bbox") or [])
    if len(line_box) < 4:
        return line_box
    token = (opening or "").split()[:1]
    if not token:
        return list(line_box[:4])
    word = token[0]
    text = str(unit.get("text") or "")
    start = text.find(word)
    if start < 0:
        start = text.lower().find(word.lower())
    if start < 0:
        return list(line_box[:4])
    end = start + len(word)
    cursor = 0
    best: list[float] | None = None
    for span in unit.get("spans") or unit.get("line_runs") or []:
        span_text = str(span.get("text") or "")
        span_box = span.get("bbox")
        span_start = cursor
        span_end = cursor + len(span_text)
        cursor = span_end
        if not span_box or len(span_box) < 4:
            continue
        if span_end <= start or span_start >= end:
            continue
        overlap_start = max(start, span_start)
        overlap_end = min(end, span_end)
        local_n = max(1, len(span_text))
        x0, y0, x1, y1 = (float(span_box[0]), float(span_box[1]), float(span_box[2]), float(span_box[3]))
        # Prefer the whole span when it is (almost) the first word — avoids thin
        # proportional slices on variable-width fonts for a single token.
        if span_start <= start and span_end >= end and abs(len(span_text.strip()) - len(word)) <= 1:
            box = [x0, y0, x1, y1]
        else:
            left = x0 + (x1 - x0) * ((overlap_start - span_start) / local_n)
            right = x0 + (x1 - x0) * ((overlap_end - span_start) / local_n)
            box = [left, y0, right, y1]
        if best is None:
            best = box
        else:
            best = [
                min(best[0], box[0]),
                min(best[1], box[1]),
                max(best[2], box[2]),
                max(best[3], box[3]),
            ]
    if best is None:
        # No spans: keep the first-line box (still paragraph-start, not a rematch).
        return list(line_box[:4])
    pad = max(0.75, (best[2] - best[0]) * 0.04)
    return [
        round(best[0] - pad, 2),
        round(best[1], 2),
        round(best[2] + pad, 2),
        round(best[3], 2),
    ]


def _classify(measured: float, expected: float, tolerance: float) -> str:
    delta = abs(measured - expected)
    if delta <= tolerance:
        return "pass"
    if delta <= tolerance + INDENT_SAFETY_MARGIN_IN:
        return "uncertain"
    return "fail"


def check_pdf_indentation(
    units: list[dict],
    rules: dict,
    stats: Any,
    collector: Any,
    *,
    unit_location_fn,
) -> dict:
    """Run the PDF indentation check. Mutates stats/collector. Returns meta."""
    rule = resolve_indent_rule(rules)
    meta = {"status": "ignore", "eligible": 0, "failed": 0, "uncertain": 0, "skipped": [], "notice": None}
    if rule is None:
        # IGNORE: measure nothing, 0 units, 0 issues, leave applicable False.
        logger.info("indentation category IGNORE (no usable enabled rule)")
        return meta

    # Text layer required.
    if not any(_text(u) for u in units):
        stats.applicable = True
        stats.unreliable = True
        stats.notice = "Could not check reliably: PDF has no extractable text layer."
        meta.update(status="unreliable", notice=stats.notice)
        logger.info("indentation unreliable: no text layer")
        return meta

    stats.applicable = True
    paragraphs = indent_prose_paragraphs(units)
    labels = _printed_page_labels(units)
    first_body_ids = _first_body_line_ids(units)
    reference_ids = _reference_section_line_ids(units)
    table_ids = _mark_indent_table_units(units)
    indent_type = rule["indent_type"]
    expected = float(rule["value_in"])
    tolerance = float(rule["tolerance_in"])

    evaluated: list[dict] = []
    prev_was_list = False
    for paragraph in paragraphs:
        lines = paragraph.get("lines") or []
        is_list = _is_list_paragraph(lines)
        # Orphan wrap after a list item is not a body paragraph.
        if prev_was_list and not is_list and lines and not _text(lines[0])[:1].isupper():
            meta["skipped"].append({"paragraph_id": paragraph["paragraph_id"], "reason": "list_continuation"})
            prev_was_list = True
            continue
        ok, skip_reason = eligibility(
            paragraph,
            units,
            rule,
            first_body_ids=first_body_ids,
            reference_ids=reference_ids,
            table_ids=table_ids,
        )
        if not ok:
            meta["skipped"].append({"paragraph_id": paragraph["paragraph_id"], "reason": skip_reason})
            if skip_reason == "undetermined_align" and geometry_hardening_enabled():
                meta["uncertain"] += 1
                if hasattr(stats, "observe_undetermined"):
                    stats.observe_undetermined(1)
            prev_was_list = is_list or skip_reason == "list"
            continue
        measured = measure_paragraph_indent(paragraph, indent_type)
        first = paragraph["lines"][0]
        opening = _first_words(_text(first))
        if measured is None:
            # No following line → cannot measure first-line indent. Not a center/right
            # conflict, so do not mark undetermined; keep prior pass-through behavior.
            meta["uncertain"] += 1
            stats.observe(True)
            meta.setdefault("needs_review", []).append(
                {
                    "paragraph_id": paragraph["paragraph_id"],
                    "measured": None,
                    "expected": expected,
                    "opening": opening,
                    "reason": "no_following_line",
                }
            )
            prev_was_list = False
            continue
        # Centered-looking measurement far past the user's rule → not a first-line indent unit.
        if _measured_beyond_rule_centered(measured["measured_in"], rule, first):
            meta["skipped"].append(
                {"paragraph_id": paragraph["paragraph_id"], "reason": "beyond_rule_centered"}
            )
            prev_was_list = False
            continue
        outcome = _classify(measured["measured_in"], expected, tolerance)
        evaluated.append(
            {
                "paragraph": paragraph,
                "first": first,
                "opening": opening,
                "measured": measured,
                "outcome": outcome,
            }
        )
        prev_was_list = False

    meta["eligible"] = len(evaluated)
    if not evaluated:
        meta["status"] = "checked"
        return meta

    # Score against the user's resolved rule only (never invent inches).
    # A high fail share is a real manuscript problem vs that rule — emit issues.
    # Do not abandon the category as "unreliable" just because many paragraphs fail.
    measured_values = [round(item["measured"]["measured_in"], 2) for item in evaluated]
    mode_value, mode_count = Counter(measured_values).most_common(1)[0]
    mode_share = mode_count / len(evaluated)

    failed_items = []
    uncertain_items = []
    for item in evaluated:
        outcome = item["outcome"]
        # Outlier mode: when a clear mode matches the rule, only flag clear outliers.
        if (
            mode_share >= INDENT_MODE_SHARE
            and abs(mode_value - expected) <= tolerance
            and abs(item["measured"]["measured_in"] - mode_value) <= tolerance
        ):
            outcome = "pass"
        if outcome == "pass":
            stats.observe(True)
        elif outcome == "uncertain":
            meta["uncertain"] += 1
            uncertain_items.append(item)
            # Uncertain never lowers the score and is not a unit failure.
            stats.observe(True)
        else:
            failed_items.append(item)

    for item in failed_items:
        first = item["first"]
        measured = item["measured"]
        opening = item["opening"]
        if not _bbox_matches_words(first, opening):
            logger.info("drop indent issue: bbox/text mismatch paragraph=%s", item["paragraph"]["paragraph_id"])
            stats.observe(True)
            continue
        stats.observe(False)
        page_index = int(first.get("page_index") or 0)
        printed = labels.get(page_index)
        loc = unit_location_fn(first, "Indentation")
        loc.update(
            {
                "paragraph_id": item["paragraph"]["paragraph_id"],
                "page_index": page_index,
                "printed_page_label": printed,
                "excerpt": opening,
                # First-word box when spans exist; never a continuation-line rematch target.
                "bbox": _indent_anchor_bbox(first, opening),
                "measured_x0": measured["measured_x0"],
                "baseline_x0": measured["baseline_x0"],
                "measured_indent_in": measured["measured_in"],
                "expected_indent_in": expected,
                "indent_type": indent_type,
                "rule_snapshot": rule["snapshot"],
                "highlight_from": "stored_bbox",
            }
        )
        # Display line comes from the same unit list that created the issue.
        if first.get("line_index") is not None:
            loc["line"] = int(first["line_index"]) + 1
            loc["line_index"] = int(first["line_index"])
        why = (
            f"Paragraph “{opening}” uses a {measured['measured_in']:g}-inch "
            f"{indent_type.replace('_', '-')} indent; the format rule requires "
            f"{expected:g} inches"
            f"{f' ({rule['snapshot'].get('indention')})' if rule['snapshot'].get('indention') else ''}."
        )
        collector.add(
            "first_line_indent",
            "minor",
            "First-line indentation differs",
            "Paragraph indentation does not match the mechanics.",
            why,
            "Set the paragraph indent to the mechanics-specified measurement.",
            loc,
        )

    meta["failed"] = stats.failed
    meta["status"] = "checked"
    review = list(meta.get("needs_review") or [])
    review.extend(
        {
            "paragraph_id": item["paragraph"]["paragraph_id"],
            "measured": item["measured"]["measured_in"],
            "expected": expected,
            "opening": item["opening"],
        }
        for item in uncertain_items
    )
    meta["needs_review"] = review
    return meta

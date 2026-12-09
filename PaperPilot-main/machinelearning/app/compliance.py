from __future__ import annotations

import re
from collections import Counter, defaultdict

from app.documents import parse_alignment

try:
    from app.gemini_client import enrich_compliance_issues
except ImportError:  # machinelearning package uses enrichment.py instead
    from app.enrichment import enrich_compliance_issues

from app.mechanics_options import (
    BODY_CONTINUOUS,
    BODY_RESTART,
    DEFAULT_CHAPTER_MARKERS,
    HEADING_LEVELS,
    LANDSCAPE_ANY,
    LANDSCAPE_TABLES_FIGURES,
    PRELIM_ARABIC,
    PRELIM_ROMAN,
    WORD_SPACING_SINGLE,
    WORD_SPACING_TWO,
    canonical_body_numbering,
    canonical_chapter_markers,
    canonical_landscape_pages,
    canonical_preliminary_style,
    canonical_word_spacing,
    chapter_first_page_rule,
    page_number_only,
    page_position_parts,
    pagination_omits_all_numbers,
    parse_alignment_page_overrides,
    rule_is_set,
    rule_unset,
    title_page_rule,
)
from app.scoring import BREAKDOWN_ORDER, build_scoring_payload, build_sections

SEVERITY_ORDER = {"critical": 0, "moderate": 1, "minor": 2}
NAMED_PAPER = {"A4": (8.27, 11.69), "LETTER": (8.5, 11.0), "LEGAL": (8.5, 14.0)}
MAX_LOCATIONS = 20000
PT_PER_INCH = 72.0
CHROME_SOURCES = {"header", "footer"}
NON_PROSE_SOURCES = {"table", "header", "footer", "footnote", "endnote", "textbox"}


def _font_key(value: str) -> str:
    value = value.split("+")[-1]
    return re.sub(r"[^a-z0-9]", "", value.lower()).replace("psmt", "").replace("mt", "")


# Longer names first so "Arial Black" wins over "Arial" when matching PostScript names.
_COMMON_FONT_NAMES = (
    "Times New Roman",
    "Arial Narrow",
    "Arial Black",
    "Courier New",
    "Trebuchet MS",
    "Palatino Linotype",
    "Book Antiqua",
    "Century Gothic",
    "Arial",
    "Calibri",
    "Cambria",
    "Georgia",
    "Garamond",
    "Helvetica",
    "Verdana",
    "Tahoma",
)


def _font_display_name(value: str | None) -> str:
    """Readable family for XAI: ArialMT → Arial, TimesNewRomanPSMT → Times New Roman."""
    if not value:
        return ""
    raw = str(value).split("+")[-1].strip()
    key = _font_key(raw)
    for name in _COMMON_FONT_NAMES:
        name_key = _font_key(name)
        if key == name_key or (len(name_key) >= 4 and key.startswith(name_key)):
            return name
    stem = re.sub(r"(?i)(psmt|mt|regular|bold|italic|oblique|medium|light|black)$", "", raw)
    stem = re.sub(r"(?i)(psmt|mt)$", "", stem)
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", stem)
    return re.sub(r"\s+", " ", spaced).strip() or raw


DECORATIVE_FONT_RE = re.compile(
    r"(emoji|symbol|wingdings|webdings|marlett|dingbat|barra?code|icon|mt\s*extra|ms\s*outlook)",
    re.I,
)


def _is_decorative_font(name: str | None) -> bool:
    return bool(name and DECORATIVE_FONT_RE.search(str(name)))


def _is_prose_font_text(text: str) -> bool:
    """True when the run has real letters/digits - not only emoji/symbols/spaces."""
    return any(ch.isalnum() for ch in text)


def _line_font_samples(unit: dict) -> list[tuple[str, float | None, int]]:
    """(font, size, weight) for prose text only; uses this line’s runs when available."""
    samples: list[tuple[str, float | None, int]] = []
    for span in unit.get("spans") or []:
        text = str(span.get("text") or "")
        if not text.strip() or not _is_prose_font_text(text):
            continue
        font = span.get("font")
        if not font or _is_decorative_font(font):
            continue
        size = span.get("size")
        samples.append((str(font), float(size) if size is not None else None, len(text.strip())))
    runs = unit.get("line_runs")
    if runs is None:
        runs = []
    # Soft-wrapped rows sometimes omit line_runs; fall back to the paragraph runs so
    # acknowledgment / body lines are still checked for family mismatches.
    if not runs:
        runs = unit.get("runs") or []
    for run in runs:
        text = str(run.get("text") or "")
        if not text.strip() or not _is_prose_font_text(text):
            continue
        font = run.get("font")
        if font and _is_decorative_font(font):
            continue
        size = run.get("size")
        # Allow missing font name (inherited) but still measure size from this line’s text.
        samples.append(
            (
                str(font) if font else "inherited",
                float(size) if size is not None else None,
                len(text.strip()),
            )
        )
    return samples


def _dominant_font_sample(unit: dict) -> tuple[str | None, float | None]:
    samples = _line_font_samples(unit)
    if not samples:
        return None, None
    font_weights: dict[str, list] = defaultdict(lambda: [0, None])
    size_weights: dict[float, int] = defaultdict(int)
    for font, size, weight in samples:
        font_weights[font][0] += weight
        if size is not None:
            font_weights[font][1] = size
            size_weights[round(float(size), 2)] += weight
    font, payload = max(font_weights.items(), key=lambda item: item[1][0])
    shown_font = None if font == "inherited" else font
    shown_size = max(size_weights.items(), key=lambda item: item[1])[0] if size_weights else payload[1]
    return shown_font, shown_size


# Letters/digits (and simple hyphen/apostrophe compounds). Symbols-only tokens are skipped.
_FONT_WORD_RE = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)


def _pieces_to_char_stream(pieces: list[dict]) -> list[tuple[str, dict | None]]:
    stream: list[tuple[str, dict | None]] = []
    for piece in pieces:
        for ch in str(piece.get("text") or ""):
            stream.append((ch, piece))
    return stream


def _align_font_stream_to_line(
    line_text: str, piece_chars: list[tuple[str, dict | None]]
) -> list[tuple[str, dict | None]]:
    """Map run/span fonts onto the visual line.

    Soft-wrap keeps spaces on the line text but often drops inter-word spaces from
    run slices, so exact string equality fails. Align non-space characters in order.
    When pieces come from a longer paragraph, locate this line's letter window first.
    """
    joined = "".join(ch for ch, _ in piece_chars)
    if not line_text:
        return piece_chars
    if joined == line_text:
        return piece_chars
    idx = joined.find(line_text)
    if idx >= 0:
        return piece_chars[idx : idx + len(line_text)]

    line_ns = [ch for ch in line_text if not ch.isspace()]
    piece_ns = [(ch, piece) for ch, piece in piece_chars if not ch.isspace()]
    nonspace: list[tuple[str, dict | None]]
    if line_ns and piece_ns:
        start = None
        width = len(line_ns)
        for index in range(0, len(piece_ns) - width + 1):
            if [ch for ch, _ in piece_ns[index : index + width]] == line_ns:
                start = index
                break
        if start is None and len(piece_ns) == width:
            start = 0
        if start is None:
            # Ambiguous window — do not invent fonts for the wrong letters.
            return [(ch, None) for ch in line_text]
        nonspace = piece_ns[start : start + width]
    else:
        nonspace = []

    stream: list[tuple[str, dict | None]] = []
    cursor = 0
    for ch in line_text:
        if ch.isspace():
            stream.append((ch, None))
            continue
        if cursor < len(nonspace):
            stream.append((ch, nonspace[cursor][1]))
            cursor += 1
        else:
            stream.append((ch, None))
    return stream


def _line_font_char_stream(unit: dict) -> list[tuple[str, dict | None]]:
    """(char, piece) for this visual line only; piece holds font/size/color when known."""
    line_text = str(unit.get("text") or "")
    pieces = list(unit.get("spans") or []) or list(unit.get("line_runs") or [])
    if not pieces:
        pieces = list(unit.get("runs") or [])
        if not pieces:
            return [(ch, None) for ch in line_text]
        stream = _pieces_to_char_stream(pieces)
        return _align_font_stream_to_line(line_text, stream)
    return _align_font_stream_to_line(line_text, _pieces_to_char_stream(pieces))


def _iter_font_words(unit: dict) -> list[tuple[str, list[dict], int, int]]:
    """Prose words on this line with pieces and [start, end) offsets in line text."""
    stream = _line_font_char_stream(unit)
    text = "".join(ch for ch, _ in stream)
    if not text.strip():
        return []
    words: list[tuple[str, list[dict], int, int]] = []
    for match in _FONT_WORD_RE.finditer(text):
        word = match.group()
        if not _is_prose_font_text(word):
            continue
        pieces: list[dict] = []
        for index in range(match.start(), match.end()):
            ch, piece = stream[index]
            if piece is None:
                continue
            # Only letters/digits inside the token decide compliance (ignore punctuation glue).
            if not ch.isalnum():
                continue
            pieces.append(piece)
        words.append((word, pieces, match.start(), match.end()))
    return words


def _estimate_word_bbox(unit: dict, start: int, end: int) -> list[float] | None:
    """Ink box for characters [start:end) — union of real span boxes for the whole word.

    WHY: proportional character slicing on variable-width fonts painted only part of
    the token. Prefer the full span when it is (essentially) the word; otherwise
    union every overlapping span box, and only then fall back to a line slice.
    """
    text = str(unit.get("text") or "")
    if not text or end <= start or start < 0 or end > len(text):
        return None
    word = text[start:end]
    word_core = word.strip().strip(".,;:!?\"'()[]")
    line_bbox = unit.get("bbox")
    best: list[float] | None = None
    cursor = 0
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
        x0, y0, x1, y1 = (float(span_box[0]), float(span_box[1]), float(span_box[2]), float(span_box[3]))
        span_core = span_text.strip().strip(".,;:!?\"'()[]")
        # Dedicated (or padded) span for this token → use the real ink box, not a slice.
        if span_core and word_core and span_core == word_core:
            box = [x0, y0, x1, y1]
        elif span_start >= start and span_end <= end:
            # Span is entirely inside the word (e.g. per-glyph runs) → keep full span.
            box = [x0, y0, x1, y1]
        else:
            # Word is a substring of a longer run — proportional is the only option.
            overlap_start = max(start, span_start)
            overlap_end = min(end, span_end)
            local_n = max(1, len(span_text))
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
    if best is None and line_bbox and len(line_bbox) >= 4:
        x0, y0, x1, y1 = (float(line_bbox[0]), float(line_bbox[1]), float(line_bbox[2]), float(line_bbox[3]))
        n = max(1, len(text))
        best = [
            x0 + (x1 - x0) * (start / n),
            y0,
            x0 + (x1 - x0) * (end / n),
            y1,
        ]
    if not best:
        return None
    pad = max(1.0, (best[2] - best[0]) * 0.06)
    return [
        round(best[0] - pad, 2),
        round(best[1], 2),
        round(best[2] + pad, 2),
        round(best[3], 2),
    ]


def _font_family_ok(font: str | None, allowed_fonts: set[str]) -> bool:
    """Unknown, inherited, and decorative fonts do not fail family checks."""
    if not allowed_fonts or not font or font == "inherited" or _is_decorative_font(font):
        return True
    key = _font_key(font)
    return any(allowed in key or key in allowed for allowed in allowed_fonts)


class IssueCollector:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}

    def add(
        self,
        issue_type: str,
        severity: str,
        title: str,
        summary: str,
        explanation: str,
        recommendation: str,
        location: dict,
    ) -> None:
        item = self.items.setdefault(
            issue_type,
            {
                "severity": severity,
                "issue_type": issue_type,
                "title": title,
                "summary": summary,
                "explanation": explanation,
                "recommendation": recommendation,
                "locations": [],
                "_seen": set(),
                "_extra": 0,
            },
        )
        # Keep why/fix text on the location so each page card stays accurate when
        # one issue type spans many pages (shared issue-level text is only a fallback).
        loc = dict(location or {})
        # Always store this occurrence's own measured text on the location (never inherit
        # another line's "Measured 14 pt" onto an 11 pt line).
        loc["summary"] = summary
        loc["explanation"] = explanation
        loc["recommendation"] = recommendation
        # Same violation once. Prefer paragraph_id when present (indentation).
        excerpt_key = " ".join(str(loc.get("excerpt") or "").split())[:80].lower()
        paragraph_id = loc.get("paragraph_id")
        # Include expected/measured so bold + underline misses on the same caption
        # both surface (same technique for table and figure caption styles).
        expected_key = str(
            loc.get("expected_value") or loc.get("expected") or ""
        ).strip().lower()
        measured_key = str(
            loc.get("measured_value") or loc.get("measured") or ""
        ).strip().lower()[:40]
        # word_index keeps repeated same-text words on one line from collapsing.
        word_index = loc.get("word_index")
        key = (
            ("paragraph", paragraph_id, loc.get("section"), expected_key, measured_key, word_index)
            if paragraph_id
            else (
                loc.get("page"),
                loc.get("line"),
                loc.get("section"),
                excerpt_key,
                expected_key,
                measured_key,
                word_index,
            )
        )
        if key in item["_seen"]:
            return
        item["_seen"].add(key)
        item.setdefault("category", loc.get("section"))
        # An issue type groups many occurrences; its severity is the worst one observed,
        # so the result does not depend on which page happened to be checked first.
        if SEVERITY_ORDER[severity] < SEVERITY_ORDER[item["severity"]]:
            item["severity"] = severity
        if len(item["locations"]) < MAX_LOCATIONS:
            item["locations"].append(loc)
        else:
            item["_extra"] += 1

    def result(self) -> list[dict]:
        issues = []
        for issue in self.items.values():
            extra = issue.pop("_extra", 0)
            issue.pop("_seen", None)
            issue["count"] = len(issue["locations"]) + extra
            issue["rule_severity"] = issue["severity"]
            issue["severity_source"] = "rule"
            issues.append(issue)
        return sorted(issues, key=lambda issue: (SEVERITY_ORDER[issue["severity"]], issue["issue_type"]))


class CategoryStats:
    def __init__(self) -> None:
        self.checked = 0
        self.failed = 0
        # Weak-evidence lines: neither compliant nor non-compliant (not in totals).
        self.undetermined = 0
        # Structural / non-body paragraphs noted but not scored (alignment coverage).
        self.excluded = 0
        self.exclusion_reasons: dict[str, int] = {}
        # False until a check finds a rule for this category in the mechanics file.
        # Blank / IGNORE / missing rules leave applicable False / checked 0 (not scored).
        self.applicable = False
        # Set by indentation when the PDF cannot be checked reliably.
        self.unreliable = False
        self.notice: str | None = None

    def observe(self, ok: bool) -> None:
        self.checked += 1
        if not ok:
            self.failed += 1

    def observe_undetermined(self, count: int = 1) -> None:
        """Record lines that were candidates but not evaluated (weak evidence)."""
        self.undetermined += max(0, int(count))

    def observe_excluded(self, reason: str, count: int = 1) -> None:
        """Record intentional non-body skips without treating them as checked units."""
        n = max(0, int(count))
        if not n:
            return
        self.excluded += n
        key = str(reason or "excluded")
        self.exclusion_reasons[key] = int(self.exclusion_reasons.get(key, 0) or 0) + n


def _pass_all(stats: CategoryStats, count: int) -> None:
    """Mark every eligible unit passed (used when a real rule requires all-pass, e.g. no page numbers)."""
    stats.applicable = True
    for _ in range(max(0, int(count))):
        stats.observe(True)


def _location(page: int | None, line: int | None, category: str) -> dict:
    """1-based page/line for the UI.

    Omit page when unknown (do not invent page 1). Omit line when the finding is
    page-level (not a body line).
    """
    loc = {"section": category}
    if page is not None:
        loc["page"] = max(1, page + 1)
    if line is not None:
        loc["line"] = max(1, line + 1)
    return loc


def _unit_location(
    unit: dict,
    category: str,
    *,
    measured=None,
    expected=None,
    element: str | None = None,
    rule_id: str | None = None,
    rule_source: str | None = None,
    paragraph_type: str | None = None,
) -> dict:
    """Build a findings location. Extra kwargs are optional evidence fields.

    Callers may pass measured=/expected= (Stable V4+) or only (unit, category).
    """
    loc = _location(unit.get("page_index"), unit.get("line_index"), category)
    excerpt = " ".join(str(unit.get("text") or "").split())[:100]
    if excerpt:
        loc["excerpt"] = excerpt
    bbox = unit.get("bbox")
    if bbox and len(bbox) >= 4:
        loc["bbox"] = list(bbox[:4])
        loc["page_index"] = unit.get("page_index")
        loc["line_index"] = unit.get("line_index")
    if unit.get("page_width"):
        loc["page_width"] = unit.get("page_width")
    page_height = unit.get("page_height") or unit.get("page_height_points")
    if page_height:
        loc["page_height"] = page_height
    if unit.get("paragraph_index") is not None:
        loc["paragraph_index"] = unit.get("paragraph_index")
    role = element or unit.get("role")
    if role:
        loc["element"] = str(role)
    ptype = paragraph_type or unit.get("paragraph_type") or role
    if ptype:
        loc["paragraph_type"] = str(ptype)
    if measured is not None and measured != "":
        loc["measured_value"] = measured
    if expected is not None and expected != "":
        loc["expected_value"] = expected
    if rule_id:
        loc["rule_id"] = rule_id
    if rule_source:
        loc["rule_source"] = rule_source
    return loc


def _paper_inches(parsed: dict, rules: dict) -> tuple[float, float]:
    """The document's own page size (layout estimates must not depend on the rules)."""
    if parsed.get("metadata", {}).get("format") == "pdf":
        pages = parsed.get("pages") or []
        if pages:
            return pages[0]["width_points"] / PT_PER_INCH, pages[0]["height_points"] / PT_PER_INCH
    sections = parsed.get("sections") or []
    if sections and sections[0].get("page_width_inches") and sections[0].get("page_height_inches"):
        return float(sections[0]["page_width_inches"]), float(sections[0]["page_height_inches"])
    rule = rules.get("paper_size") or {}
    if rule.get("width_inches") and rule.get("height_inches"):
        return float(rule["width_inches"]), float(rule["height_inches"])
    if rule.get("name") in NAMED_PAPER:
        return NAMED_PAPER[rule["name"]]
    return 8.5, 11.0


def _lines_per_page(parsed: dict, rules: dict) -> int:
    width, height = _paper_inches(parsed, rules)
    del width
    margins = rules.get("margins_inches") or {}
    sections = parsed.get("sections") or [{}]
    section = sections[0] if sections else {}
    top = float(section.get("body_top_inches") or section.get("top_margin_inches") or margins.get("top") or 1.0)
    bottom = float(
        section.get("body_bottom_inches") or section.get("bottom_margin_inches") or margins.get("bottom") or 1.0
    )
    font_pt = _docx_body_pt(parsed, rules)
    spacing = _docx_body_spacing(parsed) or float(rules.get("line_spacing") or 1.5)
    usable = max(1.0, height - top - bottom)
    line_height = max(0.12, (font_pt * spacing) / PT_PER_INCH)
    return max(20, int(usable / line_height))


def _docx_body_pt(parsed: dict, rules: dict) -> float:
    """Most-used run font size in the body, weighted by text length."""
    weights: dict[float, int] = defaultdict(int)
    for paragraph in parsed.get("paragraphs") or []:
        if (paragraph.get("source") or "body") in CHROME_SOURCES:
            continue
        for run in paragraph.get("runs") or []:
            size = run.get("size")
            text = str(run.get("text") or "").strip()
            if size and text:
                weights[round(float(size) * 2) / 2] += len(text)
    if weights:
        return max(weights.items(), key=lambda item: item[1])[0]
    font = rules.get("font") or {}
    sizes = font.get("sizes_points") or []
    return float(_body_size(font) or (min(sizes) if sizes else 12.0))


def _docx_body_spacing(parsed: dict) -> float | None:
    """The document's own dominant line spacing, weighted by text length."""
    weights: dict[float, int] = defaultdict(int)
    for paragraph in parsed.get("paragraphs") or []:
        if (paragraph.get("source") or "body") in CHROME_SOURCES:
            continue
        spacing = (paragraph.get("formatting") or {}).get("line_spacing")
        text = str(paragraph.get("text") or "").strip()
        if spacing and text:
            weights[round(float(spacing) * 4) / 4] += len(text)
    if not weights:
        return None
    return max(weights.items(), key=lambda item: item[1])[0]


def _docx_body_spacing(parsed: dict) -> float | None:
    """The document's own dominant line spacing, weighted by text length."""
    weights: dict[float, int] = defaultdict(int)
    for paragraph in parsed.get("paragraphs") or []:
        if (paragraph.get("source") or "body") in CHROME_SOURCES:
            continue
        spacing = (paragraph.get("formatting") or {}).get("line_spacing")
        text = str(paragraph.get("text") or "").strip()
        if spacing and text:
            weights[round(float(spacing) * 4) / 4] += len(text)
    if not weights:
        return None
    return max(weights.items(), key=lambda item: item[1])[0]


def _docx_page_capacity(parsed: dict, rules: dict) -> tuple[int, int]:
    """(estimated lines per page, most lines a real page can physically hold)."""
    _width, height = _paper_inches(parsed, rules)
    margins = rules.get("margins_inches") or {}
    sections = parsed.get("sections") or [{}]
    section = sections[0] if sections else {}
    top = float(section.get("body_top_inches") or section.get("top_margin_inches") or margins.get("top") or 1.0)
    bottom = float(
        section.get("body_bottom_inches") or section.get("bottom_margin_inches") or margins.get("bottom") or 1.0
    )
    usable_pt = max(72.0, (height - top - bottom) * PT_PER_INCH)
    ceiling = max(20, int(usable_pt / (max(8.0, _docx_body_pt(parsed, rules)) * 1.15)))
    return min(_lines_per_page(parsed, rules), ceiling), ceiling


def _rebalance_docx_pages(units: list[dict], estimate: int, ceiling: int) -> None:
    """Split pages that ran past what one page can hold (missing Word page breaks)."""
    if not units:
        return
    groups: list[list[dict]] = []
    for unit in units:
        if groups and groups[-1][0]["page_index"] == unit["page_index"]:
            groups[-1].append(unit)
        else:
            groups.append([unit])
    normal = sorted(len(group) for group in groups[:-1] if len(group) <= ceiling)
    typical = normal[len(normal) // 2] if normal else estimate
    fill = max(1, min(ceiling, max(estimate, typical)))
    shift = 0
    for group in groups:
        base = group[0]["page_index"] + shift
        size = fill if len(group) > ceiling else len(group)
        for offset, unit in enumerate(group):
            unit["page_index"] = base + offset // size
            unit["line_index"] = offset % size
        shift += (len(group) - 1) // size


CHAR_WIDTH_EM = (
    ("times", 0.41),
    ("garamond", 0.40),
    ("georgia", 0.47),
    ("cambria", 0.45),
    ("calibri", 0.44),
    ("arial", 0.47),
    ("helvetica", 0.47),
    ("verdana", 0.54),
)


def _docx_char_em(parsed: dict) -> float:
    """Average character width (as a fraction of the font size) for the body font."""
    weights: Counter = Counter()
    for paragraph in parsed.get("paragraphs") or []:
        if (paragraph.get("source") or "body") in CHROME_SOURCES:
            continue
        for run in paragraph.get("runs") or []:
            text = str(run.get("text") or "").strip()
            if run.get("font") and text:
                weights[str(run["font"]).lower()] += len(text)
    family = weights.most_common(1)[0][0] if weights else ""
    for key, em in CHAR_WIDTH_EM:
        if key in family:
            return em
    return 0.46


def _visual_chars_per_line(
    parsed: dict,
    rules: dict,
    source: str = "body",
    formatting: dict | None = None,
    font_pt: float | None = None,
    char_em: float = 0.5,
) -> int:
    """How many characters fit on one typeable line for this page width."""
    width, _height = _paper_inches(parsed, rules)
    margins = rules.get("margins_inches") or {}
    sections = parsed.get("sections") or [{}]
    section = sections[0] if sections else {}
    left = float(section.get("left_margin_inches") or margins.get("left") or 1.0)
    right = float(section.get("right_margin_inches") or margins.get("right") or 1.0)
    indents = 0.0
    if formatting:
        indents = max(0.0, float(formatting.get("left_indent_inches") or 0.0)) + max(
            0.0, float(formatting.get("right_indent_inches") or 0.0)
        )
    usable = max(1.0, width - left - right - indents)
    if font_pt is None:
        font = rules.get("font") or {}
        sizes = font.get("sizes_points") or []
        body = _body_size(font)
        font_pt = float(body or (min(sizes) if sizes else 11.0))
    avg_char_inches = max(0.03, (float(font_pt) * char_em) / PT_PER_INCH)
    chars = max(20, int(usable / avg_char_inches))
    if source in {"table", "textbox", "footnote", "endnote"}:
        return max(12, chars // 2)
    return chars


def _soft_wrap_visual_lines(text: str | None, chars_per_line: int) -> list[str]:
    return [text for text, _runs in _soft_wrap_visual_lines_with_runs(text, [], chars_per_line)]


def _soft_wrap_visual_lines_with_runs(
    text: str | None,
    runs: list[dict],
    chars_per_line: int,
) -> list[tuple[str, list[dict]]]:
    """
    Typeable visual lines with the runs that actually appear on each line.
    Empty paragraph → one blank typeable line (no font measurement later).
    """
    width = max(8, int(chars_per_line))
    stream: list[tuple[str, dict | None]] = []
    if runs:
        for run in runs:
            for ch in str(run.get("text") or ""):
                stream.append((ch, run))
    else:
        for ch in ("" if text is None else str(text)):
            stream.append((ch, None))

    if not stream:
        return [("", list(runs or []))]

    def flush_hard(segment: list[tuple[str, dict | None]]) -> list[tuple[str, list[dict]]]:
        if not segment:
            return [("", [])]
        raw = "".join(ch for ch, _run in segment)
        if raw == "":
            return [("", [])]
        # Soft-wrap words while tracking which runs contributed.
        lines: list[tuple[str, list[dict]]] = []
        word_buf: list[tuple[str, dict | None]] = []
        current: list[tuple[str, dict | None]] = []

        def commit_line(chars: list[tuple[str, dict | None]]) -> None:
            line_text = "".join(ch for ch, _r in chars)
            line_runs: list[dict] = []
            # Rebuild run slices in visual order so interstitial spaces (owned by
            # no run) stay in the piece text — otherwise "CHAPTER 1" becomes "CHAPTER1"
            # and highlight excerpts / rematch needles drift.
            buf_run = None
            buf_chars: list[str] = []

            def flush_run() -> None:
                nonlocal buf_run, buf_chars
                if buf_run is not None and buf_chars:
                    line_runs.append({**buf_run, "text": "".join(buf_chars)})
                buf_run = None
                buf_chars = []

            for ch, run in chars:
                if run is None:
                    if buf_run is not None:
                        buf_chars.append(ch)
                    elif line_runs:
                        prev = line_runs[-1]
                        line_runs[-1] = {**prev, "text": str(prev.get("text") or "") + ch}
                    else:
                        buf_chars.append(ch)
                    continue
                if buf_run is None:
                    buf_run = run
                    buf_chars.append(ch)
                elif run is buf_run:
                    buf_chars.append(ch)
                else:
                    flush_run()
                    buf_run = run
                    buf_chars = [ch]
            flush_run()
            lines.append((line_text, line_runs))

        def emit_word(chars: list[tuple[str, dict | None]]) -> None:
            nonlocal current
            if not chars:
                return
            word_text = "".join(ch for ch, _r in chars)
            cur_text = "".join(ch for ch, _r in current)
            candidate = word_text if not cur_text else f"{cur_text} {word_text}"
            if len(candidate) <= width:
                if current and word_text:
                    # space between words belongs to no run
                    current = [*current, (" ", None), *chars]
                else:
                    current = [*current, *chars]
                return
            if current:
                commit_line(current)
                current = []
            if len(word_text) <= width:
                current = list(chars)
                return
            # Hard-break overlong token.
            start = 0
            while start < len(chars):
                chunk = chars[start : start + width]
                if len(chars) - start > width:
                    commit_line(chunk)
                else:
                    current = list(chunk)
                start += width

        for ch, run in segment:
            if ch == " ":
                emit_word(word_buf)
                word_buf = []
                continue
            if ch == "\t":
                emit_word(word_buf)
                word_buf = []
                # tabs act like spaces for wrapping width
                if current:
                    current.append((" ", None))
                continue
            word_buf.append((ch, run))
        emit_word(word_buf)
        if current or not lines:
            commit_line(current)
        return lines

    # Split on hard Enter first.
    hard_segments: list[list[tuple[str, dict | None]]] = [[]]
    for ch, run in stream:
        if ch == "\n":
            hard_segments.append([])
        elif ch == "\r":
            continue
        else:
            hard_segments[-1].append((ch, run))

    out: list[tuple[str, list[dict]]] = []
    for segment in hard_segments:
        out.extend(flush_hard(segment))
    return out if out else [("", list(runs or []))]


def _spacing_blank_lines(formatting: dict, font_pt: float, line_spacing: float) -> tuple[int, int]:
    """Convert Word space-before/after into blank typeable lines (visual gaps)."""
    line_h = max(1.0, float(font_pt) * float(line_spacing or 1.5))
    before = float(formatting.get("space_before_points") or 0.0)
    after = float(formatting.get("space_after_points") or 0.0)
    # Count full line-heights of gap the reader sees as empty lines.
    before_lines = int(before / line_h + 0.35) if before > 2 else 0
    after_lines = int(after / line_h + 0.35) if after > 2 else 0
    return before_lines, after_lines


def _docx_text_chunks(paragraph: dict) -> list[tuple[int, str, list[dict]]]:
    """(page_advances_before, text, runs_in_chunk)."""
    runs = paragraph.get("runs") or []
    if not runs:
        return [(0, paragraph.get("text") or "", [])]
    chunks: list[tuple[int, str, list[dict]]] = []
    pending_advance = 0
    buffer_runs: list[dict] = []
    for run in runs:
        advance = int(run.get("page_breaks") or 0) + int(run.get("rendered_page_breaks") or 0)
        if advance:
            if buffer_runs:
                text = "".join(str(item.get("text") or "") for item in buffer_runs)
                chunks.append((pending_advance, text, buffer_runs))
                buffer_runs = []
                pending_advance = 0
            pending_advance += advance
        buffer_runs.append(run)
    text = "".join(str(item.get("text") or "") for item in buffer_runs)
    if buffer_runs or not chunks:
        chunks.append((pending_advance, text if text else (paragraph.get("text") or ""), buffer_runs))
    return chunks


def _document_units(parsed: dict, rules: dict) -> list[dict]:
    if (parsed.get("metadata") or {}).get("format") == "pdf":
        units = []
        columns = _pdf_text_columns(parsed, rules)
        for page in parsed.get("pages") or []:
            column = columns.get(page.get("page_index", 0))
            page_index = page.get("page_index", 0)
            page_items: list[dict] = []
            for line in page.get("lines") or []:
                is_table = bool(line.get("table_row"))
                page_items.append(
                    {
                        "page_index": page_index,
                        "text": line.get("text") or "",
                        "spans": line.get("spans") or [],
                        "bbox": line.get("bbox"),
                        "page_width": page.get("width_points"),
                        "page_height": page.get("height_points"),
                        "formatting": {},
                        "style": None,
                        "source": "table" if is_table else "body",
                        "table_row": is_table,
                        "alignment": _pdf_alignment(line.get("bbox"), column),
                        "column": column,
                        "has_drawing": False,
                        "_sort": (
                            (line.get("bbox") or [0, 0, 0, 0])[1],
                            (line.get("bbox") or [0, 0, 0, 0])[0],
                            line.get("line_index", 0),
                        ),
                    }
                )
            for image_index, image in enumerate(page.get("images") or []):
                bbox = image.get("bbox") or [0, 0, 0, 0]
                page_items.append(
                    {
                        "page_index": page_index,
                        "text": "",
                        "spans": [],
                        "bbox": bbox,
                        "page_width": page.get("width_points"),
                        "page_height": page.get("height_points"),
                        "formatting": {},
                        "style": None,
                        "source": "figure",
                        "alignment": None,
                        "column": column,
                        "has_drawing": True,
                        "_sort": (bbox[1] if len(bbox) > 1 else 0, bbox[0] if bbox else 0, 10_000 + image_index),
                    }
                )
            # Vector table borders / cell frames (from page.get_drawings).
            drawing_offset = 20_000
            for drawing_index, drawing in enumerate(page.get("drawings") or []):
                bbox = drawing.get("bbox") or [0, 0, 0, 0]
                page_items.append(
                    {
                        "page_index": page_index,
                        "text": "",
                        "spans": [],
                        "bbox": bbox,
                        "page_width": page.get("width_points"),
                        "page_height": page.get("height_points"),
                        "formatting": {},
                        "style": None,
                        "source": "figure",
                        "alignment": None,
                        "column": column,
                        "has_drawing": True,
                        "_sort": (
                            bbox[1] if len(bbox) > 1 else 0,
                            bbox[0] if bbox else 0,
                            drawing_offset + drawing_index,
                        ),
                    }
                )
            page_items.sort(key=lambda item: item["_sort"])
            for line_index, item in enumerate(page_items):
                item["line_index"] = line_index
                item.pop("_sort", None)
                units.append(item)
        _promote_pdf_table_cells(units)
        return units

    paragraphs = parsed.get("paragraphs") or []
    rendered_breaks = sum(
        int(run.get("rendered_page_breaks") or 0)
        for paragraph in paragraphs
        for run in (paragraph.get("runs") or [])
    )
    use_rendered = rendered_breaks > 0
    estimate, ceiling = _docx_page_capacity(parsed, rules)
    per_page = 10_000 if use_rendered else estimate
    char_em = _docx_char_em(parsed)
    page_index = 0
    line_on_page = 0
    units: list[dict] = []
    chrome: list[dict] = []
    body_pt = _docx_body_pt(parsed, rules)
    body_spacing = _docx_body_spacing(parsed) or float(rules.get("line_spacing") or 1.5)

    def append_unit(
        paragraph: dict,
        page: int,
        line: int,
        text: str,
        line_runs: list[dict],
        *,
        soft_wrap_continuation: bool = False,
    ) -> None:
        nonlocal line_on_page
        formatting = paragraph.get("formatting") or {}
        units.append(
            {
                "page_index": page,
                "line_index": line,
                "text": text,
                "spans": [],
                "runs": paragraph.get("runs") or [],
                "line_runs": line_runs,
                "bbox": None,
                "page_width": None,
                "page_height": None,
                "formatting": formatting,
                "style": paragraph.get("style"),
                "source": paragraph.get("source") or "body",
                "alignment": formatting.get("alignment"),
                "paragraph_index": paragraph.get("paragraph_index"),
                "section_index": paragraph.get("section_index"),
                "has_drawing": bool(paragraph.get("has_drawing")),
                "list_item": bool(paragraph.get("list_item")),
                # Soft-wrapped rows after the first are never heading candidates.
                "soft_wrap_continuation": bool(soft_wrap_continuation),
            }
        )

    def emit_blank(paragraph: dict, count: int) -> None:
        nonlocal page_index, line_on_page
        for _ in range(max(0, count)):
            if not use_rendered and line_on_page >= per_page:
                page_index += 1
                line_on_page = 0
            append_unit(paragraph, page_index, line_on_page, "", [])
            line_on_page += 1

    sections = parsed.get("sections") or []
    previous_section = None
    for paragraph in paragraphs:
        source = paragraph.get("source") or "body"
        if source in CHROME_SOURCES:
            chrome.append(paragraph)
            continue
        formatting = paragraph.get("formatting") or {}
        section_index = paragraph.get("section_index")
        new_section = previous_section is not None and section_index is not None and section_index != previous_section
        if section_index is not None:
            previous_section = section_index
        chunks = _docx_text_chunks(paragraph)
        starts_new_page = new_section and section_index < len(sections) and (
            sections[section_index].get("start_type") or "new_page"
        ) == "new_page"
        # Word may already have saved a rendered break at the top of the new section; don't count it twice.
        if (formatting.get("page_break_before") or (starts_new_page and not chunks[0][0])) and (line_on_page or units):
            page_index += 1
            line_on_page = 0
        run_sizes = [float(run["size"]) for run in (paragraph.get("runs") or []) if run.get("size")]
        para_pt = run_sizes[0] if run_sizes else body_pt
        chars = _visual_chars_per_line(parsed, rules, source, formatting, para_pt, char_em)
        before_blanks, after_blanks = _spacing_blank_lines(
            formatting, para_pt, formatting.get("line_spacing") or body_spacing
        )
        emit_blank(paragraph, before_blanks)
        for advance, chunk_text, chunk_runs in chunks:
            if advance and (units or line_on_page):
                page_index += advance
                line_on_page = 0
            visual_rows = _soft_wrap_visual_lines_with_runs(chunk_text, chunk_runs, chars)
            for row_index, (visual, line_runs) in enumerate(visual_rows):
                if not use_rendered and line_on_page >= per_page:
                    page_index += 1
                    line_on_page = 0
                append_unit(
                    paragraph,
                    page_index,
                    line_on_page,
                    visual,
                    line_runs,
                    soft_wrap_continuation=row_index > 0,
                )
                line_on_page += 1
        emit_blank(paragraph, after_blanks)

    _rebalance_docx_pages(units, estimate, ceiling)
    extra_line = 1 + max(
        (unit["line_index"] for unit in units if unit["page_index"] == 0),
        default=-1,
    )
    for paragraph in chrome:
        chars = _visual_chars_per_line(parsed, rules, paragraph.get("source") or "header")
        for row_index, (visual, line_runs) in enumerate(
            _soft_wrap_visual_lines_with_runs(
                paragraph.get("text") or "", paragraph.get("runs") or [], chars
            )
        ):
            append_unit(
                paragraph,
                0,
                extra_line,
                visual,
                line_runs,
                soft_wrap_continuation=row_index > 0,
            )
            extra_line += 1
    return units


def _pagination_meta(parsed: dict, rules: dict) -> dict:
    meta = parsed.get("metadata") or {}
    if meta.get("format") == "pdf":
        return {
            "fidelity": "pdf_source",
            "note": (
                "Line numbers count every visible text line on that page "
                "(line 1 = first line; numbers restart at 1 on every page)."
            ),
        }
    rendered = int(meta.get("rendered_page_break_count") or 0)
    if rendered <= 0:
        rendered = sum(
            int(run.get("rendered_page_breaks") or 0)
            for paragraph in (parsed.get("paragraphs") or [])
            for run in (paragraph.get("runs") or [])
        )
    if rendered > 0:
        return {
            "fidelity": "word_rendered",
            "note": (
                "Line numbers count every typeable visual line on the page "
                "(Enter, wrapped lines, and spacing gaps), restarting at 1 each page. "
                "Font size is measured only from the text on that line. "
                "Pages follow Word’s last saved page breaks."
            ),
        }
    return {
        "fidelity": "estimated",
        "note": (
            "Line numbers count every typeable visual line (Enter, wraps, spacing gaps), "
            f"restarting at 1 each page. Pages estimated (~{_docx_page_capacity(parsed, rules)[0]} lines/page). "
            "Font size is measured only from the text on that line. "
            "Upload a PDF, or open/save the DOCX in Word, for exact page breaks."
        ),
    }


def _wide_text_boxes(lines: list[dict], width: float) -> list[list[float]]:
    return [
        line["bbox"]
        for line in lines
        if len(line.get("bbox") or []) >= 4
        and not line.get("table_row")
        and len((line.get("text") or "").strip()) >= 8
        and (line["bbox"][2] - line["bbox"][0]) >= 0.5 * width
    ]


def _column_from_boxes(boxes: list[list[float]]) -> tuple[float, float] | None:
    """Body column edges from wide lines.

    When first-line indents dominate the left-edge histogram, the indented x must
    not become the column left - that measures a real 0.5" indent as 0.
    """
    if len(boxes) < 3:
        return None
    lefts = [round(box[0]) for box in boxes]
    common = Counter(lefts).most_common(4)
    primary = float(common[0][0])
    # Prefer the leftmost edge in the typical first-line indent band from the
    # dominant cluster. Scan every distinct left (not only the top modes) so a
    # rare wrap-line body edge still wins over a majority indent cluster.
    body_candidates = [primary]
    for edge in {float(value) for value in lefts}:
        gap = abs(edge - primary)
        # Typical first-line indent cluster sits 0.3–0.75" from the body edge.
        if 0.28 * PT_PER_INCH <= gap <= 0.85 * PT_PER_INCH:
            body_candidates.append(edge)
    left = min(body_candidates)
    rights = sorted(box[2] for box in boxes)
    return left, float(rights[int(0.9 * (len(rights) - 1))])


def _pdf_text_columns(parsed: dict, rules: dict) -> dict[int, tuple[float, float]]:
    """Body column edges per page (points).

    Prefer ink-derived edges from wide lines. When the user's mechanics include
    margins and the ink column sits inside those margins, widen to the margin
    column so centered / right-aligned blocks are not measured against a column
    that collapsed onto the ink itself (Rule #1: margins come from the user's
    rules, not sample literals).
    """
    pages = parsed.get("pages") or []
    all_boxes: list[list[float]] = []
    per_page: dict[int, list[list[float]]] = {}
    for page in pages:
        width = float(page.get("width_points") or 0)
        boxes = _wide_text_boxes(page.get("lines") or [], width) if width else []
        per_page[page.get("page_index", 0)] = boxes
        all_boxes.extend(boxes)
    fallback = _column_from_boxes(all_boxes)
    columns: dict[int, tuple[float, float]] = {}
    margins = rules.get("margins_inches") or {}
    has_margin_rule = margins.get("left") is not None or margins.get("right") is not None
    for page in pages:
        index = page.get("page_index", 0)
        width = float(page.get("width_points") or 612)
        column = _column_from_boxes(per_page.get(index) or []) or fallback
        if column is None or has_margin_rule:
            margin_left = float(margins.get("left") if margins.get("left") is not None else 1.0) * PT_PER_INCH
            margin_right = width - float(
                margins.get("right") if margins.get("right") is not None else 1.0
            ) * PT_PER_INCH
            margin_col = (margin_left, margin_right)
            if column is None:
                column = margin_col
            else:
                # Widen to margins when ink sits inside the ruled measure.
                ink_left, ink_right = column
                if ink_left >= margin_left - 2.0 and ink_right <= margin_right + 2.0:
                    column = (
                        min(ink_left, margin_left),
                        max(ink_right, margin_right),
                    )
        columns[index] = column
    return columns


def _alignment_geom_tol(font_size: float | None, column_span: float) -> float:
    """Document-relative edge tolerance (points) from font size and column width."""
    size = float(font_size) if font_size and font_size > 0 else 11.0
    span = max(1.0, float(column_span))
    return max(0.35 * size, 0.015 * span)


def _pdf_alignment(
    bbox,
    column: tuple[float, float] | None,
    *,
    font_size: float | None = None,
) -> str | None:
    """Weak single-line geometry hint for headings / chrome.

    Never returns ``justify`` — flush-both on one line is ambiguous (full left-
    aligned lines look the same). Justify requires multi-line block evidence in
    ``_classify_block_alignment``.
    """
    if not bbox or len(bbox) < 4 or not column:
        return None
    left, right = column
    span = max(1.0, right - left)
    tol = _alignment_geom_tol(font_size, span)
    left_gap = float(bbox[0]) - left
    right_gap = right - float(bbox[2])
    # Center: symmetric gaps, both clearly inset from the column edges.
    if abs(left_gap - right_gap) <= tol and min(left_gap, right_gap) > max(2.0 * tol, 0.08 * span):
        return "center"
    # Right: flush right, visibly inset on the left.
    if right_gap <= tol and left_gap > max(2.0 * tol, 0.08 * span):
        return "right"
    # Left flush (includes full-width lines that might later prove justify in a block).
    if left_gap <= max(tol, 0.28 * span):
        return "left"
    return None


def _span_inter_word_gaps(unit: dict) -> list[float]:
    """Horizontal gaps (points) between consecutive non-empty spans on a line."""
    spans = [
        span
        for span in unit.get("spans") or []
        if str(span.get("text") or "").strip() and len(span.get("bbox") or []) >= 4
    ]
    if len(spans) < 2:
        return []
    spans = sorted(spans, key=lambda item: float(item["bbox"][0]))
    gaps: list[float] = []
    for prev, nxt in zip(spans, spans[1:]):
        gap = float(nxt["bbox"][0]) - float(prev["bbox"][2])
        if gap > 0:
            gaps.append(gap)
    return gaps


def _gap_variance(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    return sum((value - mean) ** 2 for value in values) / len(values)


def _median_float(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return float(ordered[len(ordered) // 2])


def _block_word_space_widths(units: list[dict]) -> tuple[float | None, float | None]:
    """Median word width and inter-word space from this block's own span boxes.

    Word widths come only from single-token spans (multi-word span boxes bake in
    spaces and inflate the median). Gaps are taken between consecutive spans on
    the same line. Returns (None, None) when the block has no measurable geometry.
    """
    word_widths: list[float] = []
    spaces: list[float] = []
    for unit in units:
        spans = [
            span
            for span in unit.get("spans") or []
            if str(span.get("text") or "").strip() and len(span.get("bbox") or []) >= 4
        ]
        if not spans:
            continue
        spans = sorted(spans, key=lambda item: float(item["bbox"][0]))
        for span in spans:
            text = str(span.get("text") or "").strip()
            tokens = text.split()
            # Multi-token span boxes include inter-word space — not a word width.
            if len(tokens) != 1:
                continue
            width = float(span["bbox"][2]) - float(span["bbox"][0])
            if width > 0:
                word_widths.append(width)
        for prev, nxt in zip(spans, spans[1:]):
            gap = float(nxt["bbox"][0]) - float(prev["bbox"][2])
            if gap > 0:
                spaces.append(gap)
    return _median_float(word_widths), _median_float(spaces)


def _block_word_gaps_stretched(
    units: list[dict],
    *,
    floor_units: list[dict] | None = None,
) -> bool | None:
    """Return True when inter-word gaps show line stretching; False when constant; None if unmeasurable.

    Natural space is derived from this block's own gaps (Rule #1): prefer the
    minimum gap across ``floor_units`` (short/ragged peers) when provided, else
    the median of each measure line's minimum gap.

    Stretch evidence:
    - Within a line: gap range exceeds that natural space, or
    - Across lines: mean gaps differ by more than that natural space, or
    - Equal-space justify: a majority of measure-line mean gaps sit clearly
      above the block's own gap floor (mean - floor > half the floor).
    Constant spacing (left-aligned) yields False. Missing gap geometry yields None.
    """
    line_means: list[float] = []
    line_mins: list[float] = []
    line_ranges: list[float] = []
    for unit in units:
        gaps = _span_inter_word_gaps(unit)
        if not gaps:
            continue
        line_means.append(sum(gaps) / len(gaps))
        line_mins.append(min(gaps))
        if len(gaps) >= 2:
            line_ranges.append(max(gaps) - min(gaps))
    floor_mins: list[float] = []
    for unit in floor_units or []:
        gaps = _span_inter_word_gaps(unit)
        if gaps:
            floor_mins.append(min(gaps))
    floor = min(floor_mins) if floor_mins else (min(line_mins) if line_mins else None)
    natural = _median_float(line_mins)
    if natural is None or natural <= 0:
        return None
    if floor is not None and floor > 0 and line_means:
        # Equal-space justification: gaps are uniform within a line but inflated
        # relative to the block's own unstretched floor (often the short last line).
        above = sum(1 for mean in line_means if (mean - floor) > 0.5 * floor)
        if above >= max(1, len(line_means) // 2):
            return True
    if line_ranges:
        stretched_hits = sum(1 for spread in line_ranges if spread > natural)
        measurable_lines = len(line_ranges)
        if stretched_hits >= max(1, measurable_lines // 2):
            return True
        if stretched_hits == 0 and len(line_means) >= 2:
            if max(line_means) - min(line_means) > natural:
                return True
            return False
        if stretched_hits == 0:
            return False
        return None
    if len(line_means) >= 2:
        return (max(line_means) - min(line_means)) > natural
    return None


def _explicit_unit_alignment(unit: dict) -> str | None:
    """DOCX (or other) alignment from paragraph formatting when present."""
    raw = (unit.get("formatting") or {}).get("alignment") or unit.get("alignment")
    if not raw:
        return None
    # Only trust DOCX-style formatting for an explicit per-paragraph value.
    fmt = (unit.get("formatting") or {}).get("alignment")
    if not fmt:
        return None
    token = str(fmt).strip().lower()
    if token in {"left", "right", "center", "justify"}:
        return token
    if token in {"both", "justified"}:
        return "justify"
    if token in {"centre", "centered"}:
        return "center"
    parsed = parse_alignment(fmt)
    return parsed if parsed in {"left", "right", "center", "justify"} else None


def _geometry_hardening_enabled() -> bool:
    try:
        from app.indent_check import geometry_hardening_enabled

        return bool(geometry_hardening_enabled())
    except Exception:
        return True


def _block_edge_consistency_tol(
    med_size: float,
    med_span: float,
    med_word: float | None,
    med_space: float | None,
) -> float:
    """Block-derived band for 'nearly identical' edges / midpoints.

    Uses font/column geometry and inter-word space from this block. Full median
    word width is NOT used — that made modest ragged-right spreads look flush
    once word boxes were available. ``med_word`` is accepted for call compatibility
    but ignored on purpose.
    """
    del med_word  # compatibility only; word width is too wide for an edge band
    tol = _alignment_geom_tol(med_size, med_span)
    parts = [tol]
    if med_space is not None and med_space > 0:
        parts.append(1.5 * med_space)
    return max(parts)


def _paragraph_alignment_evidence_lines(paragraph: list[dict]) -> list[dict]:
    """Every body prose line with a bbox in the paragraph (incl. short + final).

    Role filters still drop chrome/captions/pagination. Short and final lines stay
    so collective geometry can weight them instead of silently ignoring them.
    """
    evidence: list[dict] = []
    for unit in paragraph:
        if not _has_box(unit):
            continue
        text = (unit.get("text") or "").strip()
        if not text:
            continue
        role = unit.get("role") or "body"
        if role in {"pagination", "caption", "table", "figure", "uncertain"}:
            continue
        if role != "body":
            continue
        if not _is_prose_body(unit):
            continue
        evidence.append(unit)
    return evidence


def _paragraph_line_alignment_geometry(
    lines: list[dict],
    *,
    floor_lines: list[dict] | None = None,
) -> list[dict]:
    """Per-line horizontal geometry for collective paragraph classification.

    ``is_final`` marks only a short last visual row of the paragraph floor — not
    merely the last item of a pre-filtered evidence subset (which may already have
    dropped the true short last line). JUSTIFIED majority checks may down-weight
    ``is_final`` rows; RIGHT alignment still includes the final line.
    """
    floor = [unit for unit in (floor_lines or lines) if _has_box(unit)] or [
        unit for unit in lines if _has_box(unit)
    ]
    floor_last = floor[-1] if len(floor) >= 2 else None
    rows: list[dict] = []
    for index, unit in enumerate(lines):
        if not _has_box(unit):
            continue
        col_left, col_right = unit.get("column") or (0.0, float(unit.get("page_width") or 612))
        span = max(1.0, float(col_right) - float(col_left))
        x0 = float(unit["bbox"][0])
        x1 = float(unit["bbox"][2])
        lg, rg, _ = _column_gaps(unit)
        width = max(0.0, x1 - x0)
        is_floor_last = floor_last is not None and id(unit) == id(floor_last)
        # Short ragged last row for JUSTIFIED only — requires both a short measure
        # and a clear right-side gap. Flush-right short lines (true RIGHT finals)
        # must not be treated as justify exceptions.
        is_short_final = bool(
            is_floor_last
            and width < 0.65 * span
            and rg > max(0.08 * span, 2.0)
        )
        rows.append(
            {
                "index": index,
                "unit": unit,
                "x0": x0,
                "x1": x1,
                "mid": 0.5 * (x0 + x1),
                "width": width,
                "left_gap": lg,
                "right_gap": rg,
                "span": span,
                "is_first": index == 0,
                "is_final": is_short_final,
                "size": float(_dominant_size(unit) or 11.0),
            }
        )
    return rows


def _classify_paragraph_block_alignment(
    paragraph: list[dict],
    *,
    qualifying: list[dict] | None = None,
) -> str | None:
    """Paragraph-level alignment from collective line geometry.

    Analyzes every evidence line in the paragraph (short/final included). The
    ``qualifying`` argument is accepted for call compatibility but no longer
    restricts which lines are measured — role-weighted collective geometry does.
    Weak evidence → None (UNCERTAIN).
    """
    del qualifying  # compatibility only; every evidence line is analyzed
    evidence = _paragraph_alignment_evidence_lines(paragraph)
    if len(evidence) < 2:
        return None
    return _classify_block_alignment(evidence, floor_lines=paragraph)


def _block_first_line_indent_signal(
    units: list[dict],
    *,
    edge_tol: float | None = None,
) -> bool:
    """True when line 0 is a first-line indent relative to continuation left edges.

    Indentation and alignment are separate properties. A first-line indent leaves a
    body left-edge cluster on the following lines; true right-align keeps *every*
    line inset on the left without that body cluster.

    Uses this block's own indent depth / font / column geometry (Rule #1). A noisy
    wrap left inside the indent band must not disable the right-align veto.
    """
    boxed = [unit for unit in units if _has_box(unit)]
    if len(boxed) < 2:
        return False
    rest = boxed[1:]
    rest_lefts = [float(unit["bbox"][0]) for unit in rest]
    body_left = min(rest_lefts)
    first_left = float(boxed[0]["bbox"][0])
    probe_unit = rest[0]
    col_left, col_right = probe_unit.get("column") or (
        0.0,
        float(probe_unit.get("page_width") or 612),
    )
    span = max(1.0, float(col_right) - float(col_left))
    probe_tol = float(edge_tol) if edge_tol is not None else _alignment_geom_tol(
        _dominant_size(probe_unit), span
    )
    indent_depth = first_left - body_left
    # Typographic first-line indents are a clear inset — shallow ragged-left
    # variation on right-aligned near-full lines must not count.
    min_indent = max(2.0 * probe_tol, 0.28 * PT_PER_INCH)
    max_indent = max(0.85 * PT_PER_INCH, 0.2 * span)
    if indent_depth < min_indent or indent_depth > max_indent:
        return False
    # Continuations must start left of the opener — a line at/past the opener is
    # ragged-left right-align (short line), not first-line indentation.
    if any(left >= first_left for left in rest_lefts):
        return False
    # Tight core at the shared body edge, plus peers still inside the indent band
    # (extraction jitter between body_left and the opener).
    tight_tol = max(probe_tol, 0.02 * span)
    core = sum(1 for left in rest_lefts if left - body_left <= tight_tol)
    in_band = sum(1 for left in rest_lefts if left - body_left <= indent_depth)
    if len(rest) == 1:
        body_ok = core >= 1
    elif len(rest) == 2:
        # One flush body edge + one noisy peer inside the indent band is enough.
        body_ok = core >= 1 and in_band >= 2
    else:
        need = max(2, (len(rest) + 1) // 2)
        body_ok = core >= need or (core >= 1 and in_band >= need)
    if not body_ok:
        return False
    body_gap = body_left - float(col_left)
    # Body edge flush to the column (true left margin of the measure).
    if body_gap <= max(probe_tol, 0.02 * span):
        return True
    # Wide / too-left column estimate: body sits a first-line-indent distance inside
    # the reported column left while still forming an ink-relative indent signature.
    return min_indent <= body_gap <= max_indent


def _majority_coord_consistent(values: list[float], tol: float) -> bool:
    """True when a strict majority of coordinates share one cluster within ``tol``.

    Uses the largest set of values that fit inside a window of width ``tol``
    (geometric consistency), not a raw median count. Strict majority = floor(n/2)+1.
    Fewer than two samples cannot establish a majority cluster.
    """
    if len(values) < 2:
        return False
    if max(values) - min(values) <= tol:
        return True
    ordered = sorted(values)
    best = 1
    left = 0
    for right in range(len(ordered)):
        while ordered[right] - ordered[left] > tol:
            left += 1
        best = max(best, right - left + 1)
    need = (len(values) // 2) + 1
    return best >= need


def _majority_gaps_flush(gaps: list[float], tol: float) -> bool:
    """True when a strict majority of column-edge gaps sit within ``tol`` of flush."""
    if len(gaps) < 2:
        return False
    need = (len(gaps) // 2) + 1
    return sum(1 for gap in gaps if gap <= tol) >= need


def _classify_block_alignment(
    lines: list[dict],
    *,
    floor_lines: list[dict] | None = None,
) -> str | None:
    """Classify alignment from collective line geometry of one paragraph.

    Primary geometric rules (majority + coordinate tolerance):
    - LEFT: majority left edges aligned; right edges clearly ragged
    - RIGHT: majority right edges aligned (including the final line); lefts
      clearly ragged (soft center signatures must not lock as RIGHT)
    - CENTER: neither edge consistently flush; horizontal centers / symmetric insets
    - JUSTIFIED: majority of non-final lines have both left and right aligned

    First-line indentation is excluded from left-boundary comparisons only; the
    opener's right edge and midpoint remain available. Short final lines are
    excluded from JUSTIFIED right/left majority checks, but not from RIGHT.

    Word-gap stretch is a tie-breaker for near-flush cases only — dual-edge under
    the tight justify flush band wins even when gaps look constant (equal-space
    justify). Near-flush rights without dual-edge never invent LEFT. Weak → None.
    """
    boxed = [unit for unit in lines if _has_box(unit)]
    if len(boxed) < 2:
        return None
    floor_boxed = [unit for unit in (floor_lines or []) if _has_box(unit)] or boxed
    # Prefer the full paragraph floor when callers still pass a filtered subset.
    if len(floor_boxed) > len(boxed):
        boxed = floor_boxed

    indent_pattern = _block_first_line_indent_signal(boxed)
    geom = _paragraph_line_alignment_geometry(boxed, floor_lines=floor_boxed)
    if len(geom) < 2:
        return None

    # Every line was measured above. Role-weighted sets for majority decisions:
    # - left edges: drop indented opener x0 only (keep its right/mid elsewhere)
    # - JUSTIFIED edges: drop short final so a ragged last line cannot veto
    # - RIGHT edges: include every line, including the final line
    # - midpoints: every line
    left_rows = [row for row in geom if not (indent_pattern and row["is_first"])]
    if not left_rows:
        left_rows = geom[1:] or geom
    justify_rows = [row for row in geom if not row["is_final"]] or geom
    justify_left_rows = [
        row for row in justify_rows if not (indent_pattern and row["is_first"])
    ] or justify_rows
    right_rows_all = geom
    mid_rows = geom
    measure = [row["unit"] for row in left_rows] or boxed

    if indent_pattern and len(boxed) == 2 and len(left_rows) < 2:
        # Indent + one continuation only: compare body vs opener — never invent justify.
        body = boxed[1]
        first = boxed[0]
        col_left, col_right = body.get("column") or (0.0, float(body.get("page_width") or 612))
        span = max(1.0, col_right - col_left)
        edge_tol = _alignment_geom_tol(_dominant_size(body), span)
        body_lg, body_rg, _ = _column_gaps(body)
        first_lg, first_rg, _ = _column_gaps(first)
        body_left = float(body["bbox"][0])
        first_left = float(first["bbox"][0])
        if body_lg <= edge_tol and body_rg > edge_tol and (first_left - body_left) > edge_tol:
            return "left"
        if (
            body_rg <= edge_tol
            and body_lg > edge_tol
            and first_rg <= edge_tol
            and abs(float(body["bbox"][2]) - float(first["bbox"][2])) <= edge_tol
        ):
            return "right"
        body_mid = 0.5 * (float(body["bbox"][0]) + float(body["bbox"][2]))
        first_mid = 0.5 * (float(first["bbox"][0]) + float(first["bbox"][2]))
        col_center = 0.5 * (col_left + col_right)
        if (
            abs(body_mid - col_center) <= edge_tol
            and abs(first_mid - col_center) <= edge_tol
            and min(body_lg, body_rg, first_lg, first_rg) > max(2.0 * edge_tol, 0.08 * span)
        ):
            return "center"
        return None

    lefts = [row["x0"] for row in left_rows]
    lefts_justify = [row["x0"] for row in justify_left_rows]
    rights_all = [row["x1"] for row in right_rows_all]
    rights_justify = [row["x1"] for row in justify_rows]
    left_gaps_body = [row["left_gap"] for row in left_rows]
    left_gaps_justify = [row["left_gap"] for row in justify_left_rows]
    right_gaps_all = [row["right_gap"] for row in right_rows_all]
    right_gaps_justify = [row["right_gap"] for row in justify_rows]
    mids = [row["mid"] for row in mid_rows]
    sizes = [row["size"] for row in mid_rows]
    spans = [row["span"] for row in mid_rows]
    col_centers: list[float] = []
    for row in mid_rows:
        col_left, col_right = row["unit"].get("column") or (
            0.0,
            float(row["unit"].get("page_width") or 612),
        )
        col_centers.append(0.5 * (float(col_left) + float(col_right)))
    if len(lefts) < 2:
        return None

    med_span = sorted(spans)[len(spans) // 2]
    med_size = sorted(sizes)[len(sizes) // 2]
    med_word, med_space = _block_word_space_widths(measure)
    edge_tol = _block_edge_consistency_tol(med_size, med_span, med_word, med_space)

    left_consistent = _majority_coord_consistent(lefts, edge_tol)
    left_consistent_justify = _majority_coord_consistent(lefts_justify, edge_tol)
    # Indent: one noisy body left near the opener must not destroy the body cluster.
    if indent_pattern and not left_consistent_justify and len(lefts_justify) >= 2:
        med_left = sorted(lefts_justify)[len(lefts_justify) // 2]
        trimmed = sorted(lefts_justify, key=lambda value: abs(value - med_left))[:-1]
        if trimmed and max(trimmed) - min(trimmed) <= edge_tol:
            left_consistent_justify = True
        elif _majority_coord_consistent(lefts_justify, edge_tol):
            left_consistent_justify = True
    if indent_pattern and not left_consistent and len(lefts) >= 2:
        med_left = sorted(lefts)[len(lefts) // 2]
        trimmed = sorted(lefts, key=lambda value: abs(value - med_left))[:-1]
        if trimmed and max(trimmed) - min(trimmed) <= edge_tol:
            left_consistent = True
    # Strict all-within-tol left spread — used so accidental majority clusters on
    # similar-length RIGHT lines do not veto a true right-edge alignment.
    left_strict = len(lefts) >= 2 and (max(lefts) - min(lefts) <= edge_tol)
    right_consistent_all = _majority_coord_consistent(rights_all, edge_tol)
    right_consistent_justify = _majority_coord_consistent(rights_justify, edge_tol)
    mid_consistent = _majority_coord_consistent(mids, edge_tol)

    # RIGHT/JUSTIFIED must meet the column edge, not merely share a mutual x1 cluster
    # among ragged near-equal short lines. JUSTIFIED uses a tighter flush band so
    # near-full left/center lines (several pt of residual gap) are not dual-edge.
    justify_flush_tol = min(edge_tol, max(1.5, 0.2 * med_size))
    left_at_column = _majority_gaps_flush(left_gaps_body, edge_tol)
    left_at_column_justify = _majority_gaps_flush(left_gaps_justify, justify_flush_tol)
    # Indent with one noisy inset body line: body cluster still flush if any peer is.
    if indent_pattern and not left_at_column_justify and left_gaps_justify:
        left_at_column_justify = min(left_gaps_justify) <= justify_flush_tol
    if indent_pattern and not left_at_column and left_gaps_body:
        left_at_column = min(left_gaps_body) <= edge_tol
    right_at_column_all = _majority_gaps_flush(right_gaps_all, edge_tol)
    right_at_column_justify = _majority_gaps_flush(right_gaps_justify, justify_flush_tol)

    # Final line must participate in the RIGHT cluster (do not drop it).
    if right_consistent_all and len(rights_all) >= 2:
        med_right = sorted(rights_all)[len(rights_all) // 2]
        if abs(rights_all[-1] - med_right) > edge_tol:
            right_consistent_all = False

    col_center = sorted(col_centers)[len(col_centers) // 2]
    mid_need = (len(mids) // 2) + 1
    mids_at_column_center = sum(1 for mid in mids if abs(mid - col_center) <= edge_tol) >= mid_need
    page_widths = [float(row["unit"].get("page_width") or 612) for row in mid_rows]
    page_center = sorted(page_widths)[len(page_widths) // 2] / 2.0
    mids_at_page_center = sum(1 for mid in mids if abs(mid - page_center) <= edge_tol) >= mid_need

    inset_floor = max(2.0 * edge_tol, 0.08 * med_span)
    pair_gaps = [(row["left_gap"], row["right_gap"]) for row in mid_rows]
    clearly_inset = bool(pair_gaps) and all(
        min(left_gap, right_gap) > inset_floor for left_gap, right_gap in pair_gaps
    )
    sym_hits = sum(
        1
        for left_gap, right_gap in pair_gaps
        if abs(left_gap - right_gap) <= edge_tol and min(left_gap, right_gap) > inset_floor
    )
    symmetric_inset_majority = sym_hits >= ((len(pair_gaps) // 2) + 1 if pair_gaps else 1)
    soft_inset = 0.5 * edge_tol
    sym_soft = sum(
        1
        for left_gap, right_gap in pair_gaps
        if abs(left_gap - right_gap) <= edge_tol
        and left_gap > soft_inset
        and right_gap > soft_inset
    )
    soft_need = (len(pair_gaps) // 2) + 1 if pair_gaps else 1

    # Stretch is supporting evidence / tie-breaker for JUSTIFIED — not a hard veto
    # against dual-edge geometry (equal-space justify has near-constant gaps).
    stretch_units = [row["unit"] for row in justify_rows] or measure
    gap_stretch = _block_word_gaps_stretched(stretch_units, floor_units=floor_boxed)

    indent_right_veto = _block_first_line_indent_signal(boxed, edge_tol=edge_tol)

    dual_edge_justify = (
        left_consistent_justify
        and right_consistent_justify
        and left_at_column_justify
        and right_at_column_justify
        and len(justify_rows) >= 2
    )
    # Dual-edge under the tight justify flush band is reliable geometry. Constant
    # gaps must not demote it to LEFT (equal-space justify / near-full ruler lookalike).
    left_strict_justify = (
        len(lefts_justify) >= 2 and max(lefts_justify) - min(lefts_justify) <= edge_tol
    )
    right_strict_justify = (
        len(rights_justify) >= 2 and max(rights_justify) - min(rights_justify) <= edge_tol
    )
    strict_dual_edge = (
        left_strict_justify
        and right_strict_justify
        and left_at_column_justify
        and right_at_column_justify
        and len(justify_rows) >= 2
    )

    # Center signature: non-final lines with matching positive left/right insets.
    # Near-full centered paragraphs can look dual-edge-flush within edge_tol and
    # must not be labeled JUSTIFIED.
    justify_pairs = [(row["left_gap"], row["right_gap"]) for row in justify_rows]
    center_inset_floor = max(1.0, 0.25 * edge_tol)
    center_sym_hits = sum(
        1
        for left_gap, right_gap in justify_pairs
        if abs(left_gap - right_gap) <= edge_tol and min(left_gap, right_gap) > center_inset_floor
    )
    center_sym_need = (len(justify_pairs) // 2) + 1 if justify_pairs else 1
    looks_centered = (
        mid_consistent
        and (mids_at_column_center or mids_at_page_center)
        and center_sym_hits >= center_sym_need
    )

    # JUSTIFIED: dual-edge geometry on non-final lines (center signature vetoes).
    # Stretch is optional here — tight flush-both already separates near-full left.
    if not looks_centered:
        if strict_dual_edge or dual_edge_justify:
            return "justify"

    # Tie-breaker: left at column + near-flush rights + proven stretch → JUSTIFIED.
    if (
        left_consistent_justify
        and left_at_column_justify
        and gap_stretch is True
        and len(right_gaps_justify) >= 2
    ):
        near_tol = max(edge_tol, 2.0 * (med_space or edge_tol))
        if _majority_gaps_flush(right_gaps_justify, near_tol):
            return "justify"

    # RIGHT before LEFT/CENTER: majority rights including final at column; lefts not
    # strictly one edge. Indent never RIGHT. Require left-heavier asymmetry so soft
    # equal insets (center lookalike still inside edge_tol) are not locked as RIGHT.
    asymmetric_right = bool(pair_gaps) and (
        sum(1 for left_gap, right_gap in pair_gaps if left_gap > right_gap + soft_inset)
        >= ((len(pair_gaps) // 2) + 1)
    )
    soft_center_compete = (
        mid_consistent
        and (mids_at_column_center or mids_at_page_center)
        and sym_soft >= soft_need
        and gap_stretch is not True
    )
    if (
        right_consistent_all
        and right_at_column_all
        and not left_strict
        and not indent_pattern
        and not indent_right_veto
        and asymmetric_right
        and not soft_center_compete
    ):
        return "right"

    # CENTER before LEFT so near-full centered lines are not labeled left/justify.
    # Near-full LEFT lines also have midpoints near the column center — require a
    # symmetric-inset signature or clearly ragged lefts, not midpoint alone.
    if mid_consistent:
        if looks_centered:
            return "center"
        if (
            mids_at_column_center
            and not left_at_column
            and not dual_edge_justify
            and not (right_consistent_all and right_at_column_all and asymmetric_right)
        ):
            return "center"
        if (
            (mids_at_page_center or mids_at_column_center)
            and clearly_inset
            and symmetric_inset_majority
            and gap_stretch is not True
        ):
            return "center"
        if (
            (mids_at_column_center or mids_at_page_center)
            and sym_soft >= soft_need
            and gap_stretch is not True
            and min((left_gap for left_gap, _ in pair_gaps), default=0.0) > soft_inset
            and min((right_gap for _, right_gap in pair_gaps), default=0.0) > soft_inset
        ):
            return "center"

    # LEFT: majority lefts at column; rights must be clearly ragged. Near-flush
    # rights (ruler lookalike) are JUSTIFIED when stretch is known/unknown — never
    # invent LEFT from constant gaps alone on a near-full measure.
    near_tol = max(edge_tol, 2.0 * (med_space or edge_tol))
    rights_near_flush = bool(right_gaps_justify) and _majority_gaps_flush(
        right_gaps_justify, near_tol
    )
    if left_consistent and left_at_column and not (
        right_consistent_justify and right_at_column_justify
    ):
        if rights_near_flush:
            # Ambiguous left vs equal-space / extraction-poor justify.
            if gap_stretch is False:
                return None
            return "justify"
        if gap_stretch is False:
            return "left"
        if gap_stretch is None:
            return None
        return "left"

    # Legacy rollback path when geometry hardening is off.
    if not _geometry_hardening_enabled():
        tol = _alignment_geom_tol(med_size, med_span)
        left_gaps = [row["left_gap"] for row in left_rows]
        right_gaps_legacy = [row["right_gap"] for row in justify_rows]
        center_hits = 0
        for left_gap, right_gap in zip(left_gaps, right_gaps_legacy):
            if abs(left_gap - right_gap) <= tol and min(left_gap, right_gap) > max(
                2.0 * tol, 0.08 * med_span
            ):
                center_hits += 1
        if center_hits >= max(2, int(0.75 * max(1, len(left_gaps)))) and not left_strict:
            return "center"
        if (
            right_consistent_all
            and right_at_column_all
            and not left_strict
            and right_gaps_all
            and min(right_gaps_all) <= tol
            and not indent_pattern
            and not indent_right_veto
        ):
            return "right"

    return None


def _line_fonts(unit: dict) -> list[tuple[str | None, float | None]]:
    return [(font, size) for font, size, _weight in _line_font_samples(unit)]


SIZE_TOLERANCE = 0.75
MARGIN_TOLERANCE = 0.15  # inches - Word/PDF rounding and printer offsets
# Geometry-only running-edge band (pt) for role tagging. Matches the former
# default (0.5\") so body lines near a normal top margin are not marked
# pagination. Never derived from expected margins_inches.
PDF_RUNNING_EDGE_BAND_PT = 36.0
# Wider fixed band (pt) used only when stripping chrome for margin measurement.
# Large enough to catch typical header/footer positions; not tied to the rule
# under test (that circular dependency biased XAI measured inches).
PDF_MARGIN_CHROME_BAND_PT = 72.0
PAGE_NUMBER_RE = re.compile(r"^(?:page\s+)?\d{1,4}(?:\s*[/\-]\s*\d{1,4})?$", re.I)
# Same 19xx/20xx band as year-range heading rejection — calendar years are body dates, not folios.
CALENDAR_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
CHAPTER_RE = re.compile(r"^(?:chapter|ch\.?)\s+(?:\d+|[ivxlcdm]+)\b", re.I)
TABLE_CAPTION_RE = re.compile(r"^\s*table\s+\d+\b", re.I)
FIGURE_CAPTION_RE = re.compile(r"^\s*figure\s+\d+\b", re.I)
# "Figure 1 illustrates ..." / "Table 18 presents ..." is prose, not a caption label.
# Lowercase continuation after the number (legacy signal). Allow compound siblings
# ("Table 5 & 5.1 manages…") before the lowercase narrative start.
PROSE_REFERENCE_RE = re.compile(
    r"^\s*(?:[Tt]able|[Ff]igure|TABLE|FIGURE)\s+\d+(?:\.\d+)*"
    r"(?:\s*(?:&|and|/|,|;)\s*\d+(?:\.\d+)*)*"
    r"\s*(?:[:.\-\u2013]\s*)?(?=[a-z])"
)
# Two+ table/figure numbers joined in one opener are body cross-refs, never a caption label.
_CAPTION_COMPOUND_REF_RE = re.compile(
    r"(?i)^\s*(?:tables?|figures?|fig\.?)\s+"
    r"\d+(?:\.\d+)*"
    r"(?:\s*(?:&|and|/|,|;)\s*\d+(?:\.\d+)*)+"
)
# Narrative verbs after Table/Figure N (any casing) → body reference, not a caption.
# Also covers compound refs: "Table 7 & 7.1 presents…", "Tables 7 and 8 show…".
_CAPTION_NARRATIVE_VERB_RE = re.compile(
    r"(?i)^\s*(?:tables?|figures?|fig\.?)\s+"
    r"\d+(?:\.\d+)*"
    r"(?:\s*(?:&|and|/|,|;)\s*\d+(?:\.\d+)*)*"
    r"\s*[:.\-\u2013]?\s*"
    r"(?:"
    r"presents?|shows?|illustrates?|depicts?|displays?|contains?|lists?|"
    r"summarizes?|provides?|describes?|indicates?|demonstrates?|reveals?|"
    r"highlights?|outlines?|compares?|reports?|includes?|gives?|explains?|"
    r"discusses?|examines?|introduces?|represents?|defines?|details?|"
    r"covers?|follows?|appears?|refers?|corresponds?|depicts?"
    r")\b"
)
_CAPTION_LABEL_HEAD_RE = re.compile(
    r"(?i)^\s*(?:table|figure|fig\.?)\s+(\d+(?:\.\d+)*)\b\s*[:.\-\u2013]?\s*(.*)$"
)
_CAPTION_COMPOUND_SIBLING_PREFIX_RE = re.compile(
    r"(?i)^(?:\s*(?:&|and|/|,|;)\s*\d+(?:\.\d+)*)+\s*[:.\-\u2013]?\s*"
)


def _is_caption_prose_reference(text: str) -> bool:
    """True when a Table/Figure line is body narrative, not a caption label.

    Rule #1: parameterized for any manuscript — no document-specific titles,
    page numbers, or fixed wording beyond generic narrative patterns.

    Short lowercase titles (e.g. wrong-case captions) still count as caption
    candidates so case/style rules can flag them; only narrative sentences skip.
    """
    raw = " ".join(str(text or "").split()).strip()
    if not raw:
        return False
    # Caption labels name one object; "Table 5 & 5.1 …" / "Figure 3/3.1 …" are prose.
    if _CAPTION_COMPOUND_REF_RE.match(raw):
        return True
    if _CAPTION_NARRATIVE_VERB_RE.match(raw):
        return True
    match = _CAPTION_LABEL_HEAD_RE.match(raw)
    if not match:
        return False
    remainder = (match.group(2) or "").strip()
    if not remainder:
        return False
    # Measure the narrative body after any compound siblings so "& 5.1" does not
    # consume the sentence-length budget used to separate titles from prose.
    narrative = _CAPTION_COMPOUND_SIBLING_PREFIX_RE.sub("", remainder, count=1).strip() or remainder
    words = narrative.split()
    # Caption titles stay short labels; narrative continues as a full sentence.
    if len(words) >= 12:
        return True
    if len(narrative) >= 80 and ("," in narrative or "." in narrative[8:]):
        return True
    # Legacy lowercase-continuation signal, but only for sentence-length remainders
    # so short titles like "Table 3. sensor readings" remain caption candidates.
    if PROSE_REFERENCE_RE.match(raw) and len(words) >= 6:
        return True
    return False


IN_TEXT_NUMERIC_RE = re.compile(r"\[(?:\d+)(?:\s*[-,]\s*\d+)*\]")
IN_TEXT_APA_RE = re.compile(
    r"\([A-Z][A-Za-z'’-]+(?:\s+(?:et al\.|&\s+[A-Z][A-Za-z'’-]+))?,?\s+\d{4}[a-z]?(?:,\s*p+\.\s*\d+)?\)"
)
# Title-Case author surnames only (not tech labels like "Gen 2" / ALL-CAPS codes).
# Short 3-letter surnames (Lee) still match when the page token has 2+ digits.
IN_TEXT_MLA_RE = re.compile(
    r"\("
    r"(?:"
    r"[A-Z][a-z]{3,}(?:\s+and\s+[A-Z][a-z]{3,})?\s+\d{1,3}"
    r"|"
    r"[A-Z][a-z]{2}\s+\d{2,3}"
    r")"
    r"\)"
)
REFERENCE_HEADER_RE = re.compile(
    r"^(?:list\s+of\s+)?(?:references|bibliography|works cited|literature cited)\b",
    re.I,
)
# Reference-list heuristics when the ML classifier is unavailable or unsure.
APA_REFERENCE_RE = re.compile(r"\([12]\d{3}[a-z]?\)")
MLA_REFERENCE_RE = re.compile(r",\s*[12]\d{3}\.?(?:\s|$)")


def _is_body_line(unit: dict) -> bool:
    text = (unit.get("text") or "").strip()
    return len(text) >= 8


def _dominant_size(unit: dict) -> float | None:
    _, size = _dominant_font_sample(unit)
    if size is not None:
        return size
    sizes = [size for _font, size in _line_fonts(unit) if size]
    return max(sizes) if sizes else None


def _is_bold(unit: dict) -> bool:
    """Mostly bold text; a bold run-in label at the start of a paragraph line does not count."""
    pieces = unit.get("spans") or unit.get("line_runs")
    if pieces is None:
        pieces = unit.get("runs") or []
    total = bold = 0
    for piece in pieces:
        length = len(re.sub(r"\s", "", str(piece.get("text") or "")))
        total += length
        if piece.get("bold"):
            bold += length
    return bool(total) and bold >= 0.6 * total


TOC_LINE_RE = re.compile(r"^\S.{2,}?(?:\s|\.{2,}|…)\s*(?:\d{1,3}|[ivxlc]{1,6})$", re.I)
# "APPENDIX M – Title …… 167" / dotted leaders / trailing folio — never a Heading N.
TOC_ENTRY_TRAIL_RE = re.compile(
    r"(?:\.{2,}|…|\s{2,}|[ \t]+)(?:\d{1,4}|[ivxlcdm]{1,8})\s*$",
    re.I,
)


def _is_toc_entry_line(text: str) -> bool:
    """True for contents/list entries (leaders or a trailing page folio)."""
    value = (text or "").strip()
    if not value or value.endswith("."):
        return False
    # Caption labels ("Table 1", "Figure 2") look like "title + folio" to the
    # trailing-number heuristic — they are captions, never TOC rows.
    if (
        TABLE_LABEL_RE.match(value)
        or FIGURE_LABEL_RE.match(value)
        or TABLE_CAPTION_RE.match(value)
        or FIGURE_CAPTION_RE.match(value)
    ) and not _is_caption_prose_reference(value):
        return False
    # "Chapter I" / "CHAPTER 2" / "APPENDIX A" alone are section openers, not TOC rows.
    # Arabic chapter numbers look like trailing folios, so require dotted leaders for
    # any chapter/prelim/back-matter label before treating the line as a TOC entry.
    section_label = bool(
        CHAPTER_RE.match(value) or BACK_MATTER_RE.match(value) or PRELIM_HEADING_RE.match(value)
    )
    has_leaders = bool(re.search(r"\.{2,}|…", value))
    if section_label and not has_leaders:
        return False
    if TOC_LINE_RE.match(value):
        return True
    if TOC_ENTRY_TRAIL_RE.search(value) and len(value.split()) >= 2:
        return True
    return False


def _mark_toc_lines(units: list[dict]) -> None:
    """Table of contents / list of figures entries are navigation, not body paragraphs."""
    by_page: dict[int, list[dict]] = defaultdict(list)
    for unit in units:
        if (unit.get("text") or "").strip() and unit.get("role") not in {"pagination", "empty", "caption"}:
            by_page[unit["page_index"]].append(unit)
    for page_units in by_page.values():
        matches = [
            unit
            for unit in page_units
            if re.search(r"\btoc\b|table of (contents|figures)", str(unit.get("style") or ""), re.I)
            or _is_toc_entry_line(unit["text"])
        ]
        # Mark clear per-line TOC entries even when the page mix is sparse, and
        # also promote dense TOC pages (legacy threshold).
        for unit in matches:
            if (unit.get("role") or "") == "caption":
                continue
            if _is_toc_entry_line(unit.get("text") or ""):
                unit["role"] = "toc"
        if len(matches) >= 4 and len(matches) >= 0.4 * len(page_units):
            for unit in matches:
                if (unit.get("role") or "") == "caption":
                    continue
                unit["role"] = "toc"

def _is_running_edge(unit: dict, rules: dict | None = None) -> bool:
    """True when a unit sits in the geometric header/footer edge band.

    ``rules`` is accepted for call-site compatibility but never used — banding
    from expected header/footer would make role tagging (and later measurements)
    change when the user only edits format mechanics.
    """
    _ = rules
    bbox = unit.get("bbox")
    height = unit.get("page_height")
    if not bbox or not height or len(bbox) < 4:
        return False
    band = PDF_RUNNING_EDGE_BAND_PT
    return bbox[1] <= band + 10 or bbox[3] >= float(height) - band - 10


def _size_matches(actual: float | None, expected: float | None) -> bool:
    if actual is None or expected is None:
        return True
    return abs(float(actual) - float(expected)) <= SIZE_TOLERANCE


HEADING_ROLE_RE = re.compile(r"^heading(\d)$")
HEADING_STYLE_RE = re.compile(r"heading\s*(\d)")
# Structure-only limits - not compliance rule values.
HEADING_MAX_CHARS = 120
HEADING_MAX_WORDS = 15
# Outline numbers only (1 / 10 / 1.1). Cap first segment at 3 digits so year
# ranges like "2020 - 2022 Senior High …" are never treated as Heading 1.
# Shape alone is not enough: bare amounts ("500 for domain…") also match.
NUMBERED_HEADING_RE = re.compile(r"^\d{1,3}(?:\.\d+){0,5}\s+\S")
YEAR_RANGE_HEADING_RE = re.compile(r"^(?:19|20)\d{2}\s*[-–—]\s*(?:19|20)\d{2}\b")


def _is_numbered_outline_heading(text: str) -> bool:
    """True for outline titles ('1 Intro', '1.1 Background'), not body amounts.

    Live FP: wrap lines like '500 for domain registration…' matched the numbered
    shape, became Heading 1 (font-size cascade on every word), then broke the
    paragraph so the next flush line ('1,500 for web hosting…') scored as a
    0-inch first-line indent — with alignment/spacing fragments following.
    """
    value = (text or "").strip()
    if not value or YEAR_RANGE_HEADING_RE.match(value):
        return False
    if not NUMBERED_HEADING_RE.match(value):
        return False
    number_token = value.split()[0]
    # Dotted outline (1.1 / 2.3.1) is already structural — keep it.
    if "." in number_token:
        return True
    rest = value[len(number_token) :].strip()
    if not rest:
        return False
    # Bare integer + lowercase prose ("500 for…", "12 of…") is body, not a title.
    first = rest.split()[0]
    if first[:1].islower():
        return False
    # Remainder must still look like a short title / section label.
    return _is_short_standalone_title(rest) or _is_section_heading_title(rest)


def _numbered_heading_role(text: str, defined, heading_sizes) -> str | None:
    """Map '1 …' → heading1, '1.1 …' → heading2, clamped to levels that have rules."""
    value = text or ""
    if not _is_numbered_outline_heading(value):
        return None
    prefix = re.sub(r"[^\d.]+$", "", value.split()[0])
    depth = min(6, max(1, prefix.count(".") + 1))
    for level in range(depth, 0, -1):
        role = f"heading{level}"
        if role in defined or role in heading_sizes:
            return role
    return "heading_other"
SENTENCE_END_RE = re.compile(r"[.!?]$")


def _is_heading_role(role) -> bool:
    return bool(HEADING_ROLE_RE.match(str(role or "")))


def _heading_label(role: str) -> str:
    return f"Heading {role[len('heading'):]}"


def _first_line_indent_inches(unit: dict) -> float | None:
    formatting = unit.get("formatting") or {}
    raw = formatting.get("first_line_indent_inches")
    if raw is None:
        raw = formatting.get("first_line_indent")
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _is_structural_heading_text(text: str) -> bool:
    """Chapter / prelim / back-matter titles, or numbered headings.

    Bare ALL-CAPS prose lines are NOT structural - soft-wrapped body lines like
    "THE COMPLETION OF THIS RESEARCH" must stay body, not Heading 1.
    TOC/list entries and in-cell "Chapter I …" prose are never structural.
    """
    value = (text or "").strip()
    if not value:
        return False
    if _is_toc_entry_line(value):
        return False
    if CHAPTER_RE.match(value):
        # Real opener: "CHAPTER I" / "Chapter 2 Method". Reject sentence-like tails.
        rest = re.sub(r"^(?:chapter|ch\.?)\s+(?:\d+|[ivxlcdm]+)\b\s*", "", value, flags=re.I).strip()
        if rest and (len(rest) > 48 or rest[:1].islower() or re.search(r"\bwith\b|\bof\b|\bfor\b", rest, re.I)):
            return False
        return True
    if PRELIM_HEADING_RE.match(value):
        return True
    if BACK_MATTER_RE.match(value):
        # Standalone "APPENDIX A" / "REFERENCES" only — not "APPENDIX M – Title 167".
        rest = re.sub(
            r"^(?:references|bibliography|works\s+cited|literature\s+cited|appendix|appendices)\b\s*",
            "",
            value,
            flags=re.I,
        ).strip()
        rest = re.sub(r"^[A-Z0-9]{1,4}\b\s*", "", rest).strip()  # optional letter/number
        if not rest:
            return True
        if re.search(r"[–—:.-]", rest) or TOC_ENTRY_TRAIL_RE.search(value) or len(rest.split()) > 6:
            return False
        return len(rest) <= 48
    if YEAR_RANGE_HEADING_RE.match(value):
        return False
    if _is_numbered_outline_heading(value) and len(value.split()) <= HEADING_MAX_WORDS:
        return True
    return False


def _is_short_standalone_title(text: str) -> bool:
    """Short title-like line (not ordinary sentence prose) for Heading-styled paragraphs."""
    value = (text or "").strip()
    if not value:
        return False
    words = value.split()
    if not (1 <= len(words) <= HEADING_MAX_WORDS) or len(value) > HEADING_MAX_CHARS:
        return False
    if SENTENCE_END_RE.search(value) or value.endswith(","):
        return False
    letters = [ch for ch in value if ch.isalpha()]
    all_caps = bool(letters) and all(ch.isupper() for ch in letters) and len(letters) >= 3
    # Ordinary sentence openers under a mistaken Heading style stay body.
    # Do NOT apply this to ALL CAPS (re.I would treat "THE TITLE" as prose "The").
    if not all_caps and re.match(
        r"^(?:I|We|The|This|It|There|Special|Finally|Without|May|And|But|For|With)\b",
        value,
    ):
        return False
    if all_caps:
        return True
    # Title Case short labels (e.g. "Related Work") - not full sentences.
    return bool(re.match(r"^[A-Z0-9][\w'’\-]*(?:\s+[A-Z0-9][\w'’\-]*){0,7}$", value))


# Small words allowed inside Title Case section headings (PDF manuscripts often lack Word styles).
_TITLE_CASE_SMALL = frozenset(
    {"a", "an", "the", "and", "or", "of", "for", "to", "in", "on", "at", "by", "vs", "via", "as"}
)


def _is_all_caps_colon_title(text: str) -> bool:
    """Thesis titles like 'PAPERPILOT: AN AI-POWERED…' — not form 'Email: x' chrome."""
    value = (text or "").strip()
    if ":" not in value:
        return False
    letters = [ch for ch in value if ch.isalpha()]
    if len(letters) < 8 or not all(ch.isupper() for ch in letters):
        return False
    _, _, after = value.partition(":")
    return len(after.split()) >= 2


def _looks_like_field_or_chrome_label(text: str) -> bool:
    """Form/CV/table chrome that must never become Heading 2..N (precision over recall)."""
    value = (text or "").strip()
    if not value:
        return True
    if "@" in value or re.search(r"https?://|www\.", value, re.I):
        return True
    if re.search(r"\b\d{3,4}[-.\s]?\d{3}[-.\s]?\d{3,4}\b", value):
        return True
    # "Email Address:", "Civil Status: Single", "Name: Aldrine Bihag"
    # Do NOT treat ALL-CAPS research titles with a subtitle after ":" as chrome —
    # those were falling through to body and getting false body-size findings.
    if not _is_all_caps_colon_title(value) and (
        re.match(r"^[A-Za-z][^:]{0,40}:\s*\S", value)
        or (value.endswith(":") and len(value.split()) <= 6)
    ):
        return True
    # Fragmented table / matrix chrome
    if re.fullmatch(
        r"(?i)(?:table|size|scheme|user|pc|opo|duration|dictionary,?|and|cont'?d\.?)",
        value,
    ):
        return True
    if re.match(r"(?i)^(?:place of birth|civil status|contact number|email address|"
                r"educational background|personal information|religion|status|"
                r"date of|address|education|gov\.?)\b", value):
        return True
    # Resume / team-bio address and school lines.
    if re.search(
        r"(?i)\b(?:high\s+school|elementary|academy|senior\s+high|"
        r"mandaue\s+city|cebu\s+city|city\s+contact|\d{4}\s+cebu)\b",
        value,
    ):
        return True
    if re.search(r",\s*\d{3,4}\s+\w+", value) and re.search(r"(?i)\b(?:ave|street|city)\b", value):
        return True
    return False


def _section_title_confidence(unit: dict, text: str, body_size: float | None) -> float:
    """0–1 confidence that an unstyled line is a real H2+ section title."""
    value = (text or "").strip()
    if not value or _looks_like_field_or_chrome_label(value):
        return 0.0
    score = 0.0
    words = value.split()
    if 2 <= len(words) <= 8:
        score += 0.3
    elif len(words) == 1:
        score += 0.05
    letters = [ch for ch in value if ch.isalpha()]
    all_caps = bool(letters) and all(ch.isupper() for ch in letters) and len(letters) >= 3
    size = unit.get("dominant_size")
    body_sized = (
        body_size is not None
        and size is not None
        and abs(float(size) - float(body_size)) <= 0.35
    )
    if all_caps and len(words) >= 2:
        score += 0.35
    elif all_caps and len(words) == 1 and len(letters) >= 8:
        # Standalone section labels (INTRODUCTION) at larger-than-body size.
        # Body-sized one-word ALL CAPS is usually table/figure chrome.
        score += 0.05 if body_sized else 0.35
    elif _is_section_heading_title(value):
        score += 0.3
    if _is_numbered_outline_heading(value):
        score += 0.35
    if body_size is not None and size is not None and float(size) >= float(body_size) + 0.6:
        score += 0.2
    elif body_sized:
        # Same size as body is common for H2/H3; slight doubt only.
        score -= 0.05
    alignment = str(
        unit.get("alignment") or (unit.get("formatting") or {}).get("alignment") or ""
    ).lower()
    if alignment in {"center", "centre", "centered"}:
        score += 0.1
    return max(0.0, min(1.0, score))


def _is_section_heading_title(text: str) -> bool:
    """Unstyled section title for H2/H3 mapping (does not change Heading 1 style gates)."""
    if _looks_like_field_or_chrome_label(text):
        return False
    if _is_short_standalone_title(text):
        words = (text or "").split()
        # Single-token Title Case is too weak (table chrome). Single ALL-CAPS
        # section labels like INTRODUCTION are allowed when long enough.
        if len(words) < 2:
            letters = [ch for ch in text if ch.isalpha()]
            all_caps = bool(letters) and all(ch.isupper() for ch in letters)
            return all_caps and len(letters) >= 8
        return True
    value = (text or "").strip()
    if not value:
        return False
    words = value.split()
    if not (2 <= len(words) <= HEADING_MAX_WORDS) or len(value) > HEADING_MAX_CHARS:
        return False
    if SENTENCE_END_RE.search(value) or value.endswith(","):
        return False
    if re.match(
        r"^(?:I|We|The|This|It|There|Special|Finally|Without|May|And|But|For|With)\b",
        value,
    ):
        return False
    for index, word in enumerate(words):
        core = re.sub(r"[^\w'’-]", "", word)
        if not core:
            return False
        if index > 0 and core.lower() in _TITLE_CASE_SMALL:
            continue
        if not re.match(r"^[A-Z0-9]", core):
            return False
    return True


def _defined_heading_levels_from(defined, heading_sizes, *, start: int = 2) -> list[int]:
    """Numeric heading levels ≥ start that have size or style rules."""
    return [
        int(level[len("heading") :])
        for level in HEADING_LEVELS
        if int(level[len("heading") :]) >= start
        and (level in defined or level in heading_sizes)
    ]


# Configurable threshold: below this, mark Uncertain and do not flag as Heading N.
SECTION_TITLE_CONFIDENCE_THRESHOLD = 0.32


def _resolve_section_title_pending(units: list[dict], defined, heading_sizes, body_size=None) -> None:
    """Map pending unstyled section titles onto Heading 2..N by document size rank.

    Largest distinct measured size → shallowest defined level (usually H2); next size →
    next level (H3, H4, …). Assignment does NOT require matching the user's headingN_size
    values — those rules are applied later in font/style checks so a changed rule can
    still detect the heading and flag the mismatch. Extra size ranks beyond defined
    levels → heading_uncertain (never dump leftovers onto Heading 3).
    """
    levels = _defined_heading_levels_from(defined, heading_sizes, start=2)
    pending = [unit for unit in units if unit.get("role") == "section_title_pending"]
    if not pending:
        return
    if not levels:
        for unit in pending:
            unit["role"] = "heading_other"
        return

    eligible: list[dict] = []
    for unit in pending:
        text = (unit.get("text") or "").strip()
        confidence = _section_title_confidence(unit, text, body_size)
        unit["heading_confidence"] = confidence
        if confidence < SECTION_TITLE_CONFIDENCE_THRESHOLD:
            unit["role"] = "heading_uncertain"
            continue
        size = unit.get("dominant_size")
        if size is None:
            # Style-only / size-missing lines still join the shallowest H2+ checks.
            unit["role"] = f"heading{levels[0]}"
            continue
        eligible.append(unit)

    if not eligible:
        return

    size_keys: list[float] = []
    for unit in eligible:
        key = round(float(unit["dominant_size"]), 1)
        if key not in size_keys:
            size_keys.append(key)
    size_keys.sort(reverse=True)
    # One document-size rank per defined level — do NOT clamp leftovers onto Heading 3.
    size_to_level = {
        size_keys[index]: levels[index]
        for index in range(min(len(size_keys), len(levels)))
    }
    for unit in eligible:
        key = round(float(unit["dominant_size"]), 1)
        level = size_to_level.get(key)
        if level is None:
            unit["role"] = "heading_uncertain"
            continue
        unit["role"] = f"heading{level}"


def _looks_like_heading_line(unit: dict, text: str) -> bool:
    """Hard gate: prose / wrap continuations must never receive a heading role.

    Heading identity does not use measured point size.
    """
    value = (text or "").strip()
    if not value:
        return False
    if unit.get("soft_wrap_continuation"):
        return False
    if unit.get("table_row") or unit.get("source") == "table" or unit.get("role") == "table":
        return False
    if _is_toc_entry_line(value):
        return False
    words = value.split()
    if len(words) > HEADING_MAX_WORDS or len(value) > HEADING_MAX_CHARS:
        return False
    if SENTENCE_END_RE.search(value) or value.endswith(","):
        return False
    indent = _first_line_indent_inches(unit)
    if indent is not None and indent >= 0.2:
        return False
    alignment = str(
        unit.get("alignment") or (unit.get("formatting") or {}).get("alignment") or ""
    ).lower()
    if alignment in {"both", "justify", "justified"} and len(words) >= 8:
        return False
    return True


def _scalar_pt(value) -> float | None:
    """Single point size from mechanics. Lists/IGNORE/non-numeric → unset (no rule)."""
    if isinstance(value, (list, tuple, set, dict)):
        # A bag of sizes is never one role's expected value (avoids "[11.0]" leaks).
        return None
    if isinstance(value, str) and rule_unset(value):
        return None
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 6 <= number <= 72 else None


def _format_expected_pt(value) -> str | None:
    """Printable point size for issue text - never raw Python/JSON list brackets."""
    if isinstance(value, (int, float)):
        return f"{float(value):g}"
    if isinstance(value, (list, tuple, set)):
        parts = []
        for item in value:
            text = _format_expected_pt(item)
            if text and text not in parts:
                parts.append(text)
        return " or ".join(parts) if parts else None
    scalar = _scalar_pt(value)
    return f"{scalar:g}" if scalar is not None else None


def _body_size(font: dict):
    """Body point size. Uses body_size, or the legacy combined heading3_content_size field.
    Never invents a body size from heading1/2/3_size or sizes_points."""
    body = _scalar_pt(font.get("body_size"))
    if body is not None:
        return body
    return _scalar_pt(font.get("heading3_content_size"))


def _heading_sizes(font: dict, *, include_legacy: bool = True) -> dict[str, float]:
    """Size per heading level the format defines. Without body_size, the older combined
    "Heading 3 and content size" also counts as the Heading 3 size."""
    sizes: dict[str, float] = {}
    for level in HEADING_LEVELS:
        number = _scalar_pt(font.get(f"{level}_size"))
        if number is not None:
            sizes[level] = number
    if (
        include_legacy
        and "heading3" not in sizes
        and not rule_is_set(font.get("body_size"))
        and rule_is_set(font.get("heading3_content_size"))
    ):
        legacy = _scalar_pt(font.get("heading3_content_size"))
        if legacy is not None:
            sizes["heading3"] = legacy
    return sizes


def _defined_heading_levels(font: dict) -> set[str]:
    """Heading roles with real size or style rules - not empty slots from heading_levels.

    `heading_levels` only sizes the editor UI (e.g. empty Heading 1 above a filled
    Heading 2). Blank levels must not be treated as rules to enforce.
    """
    defined: set[str] = set(_heading_sizes(font).keys())
    styles = font.get("heading_styles") if isinstance(font.get("heading_styles"), dict) else {}
    for key, style in styles.items():
        if key in HEADING_LEVELS and isinstance(style, dict) and style:
            defined.add(key)
    return {level for level in HEADING_LEVELS if level in defined}


def _lowest_defined_heading(defined: set[str]) -> str | None:
    if not defined:
        return None
    return min(defined, key=lambda role: int(role[len("heading") :]))


def _normalize_font_face(font: str | None) -> str | None:
    """Strip style suffixes so caption label/title faces compare as the same family."""
    if not font:
        return None
    face = str(font).strip()
    if not face or face == "inherited":
        return None
    face = re.sub(
        r"(?i)[,+]?\s*(bold|italic|oblique|regular|medium|light|black|heavy|roman|mt|ps)\b",
        "",
        face,
    )
    face = re.sub(r"[-\s_]+", "", face).lower()
    return face or None


def _line_attr_majority(unit: dict, attr: str, threshold: float = 0.55) -> bool | None:
    """True/False when pieces expose ``attr``; None when the parser did not measure it."""
    pieces = unit.get("spans") or unit.get("line_runs")
    if pieces is None:
        pieces = unit.get("runs") or []
    if not pieces:
        return None
    if not any(attr in piece for piece in pieces):
        return None
    total = matched = 0
    for piece in pieces:
        length = len(re.sub(r"\s", "", str(piece.get("text") or "")))
        if length <= 0:
            continue
        total += length
        if piece.get(attr):
            matched += length
    if total <= 0:
        return None
    return matched >= threshold * total


def _caption_style_signature(unit: dict) -> tuple | None:
    """Document-derived style key for caption continuation (face + size; weight optional)."""
    font, size = _dominant_font_sample(unit)
    if size is None:
        size = _dominant_size(unit)
    if size is None:
        return None
    face = _normalize_font_face(font)
    return (face, round(float(size), 1))


def _caption_styles_compatible(label: dict, candidate: dict) -> bool | None:
    """True when faces/sizes match; False on hard mismatch; None when unmeasurable (uncertain)."""
    left = _caption_style_signature(label)
    right = _caption_style_signature(candidate)
    if left is None or right is None:
        return None
    face_l, size_l = left
    face_r, size_r = right
    if face_l and face_r and face_l != face_r:
        return False
    if abs(float(size_l) - float(size_r)) > SIZE_TOLERANCE:
        return False
    return True


def _page_body_line_pitch(units: list[dict], page: int) -> float | None:
    """Median baseline-to-baseline pitch for body-like lines on one page (Rule #1)."""
    rows: list[dict] = []
    for unit in units:
        if int(unit.get("page_index") or 0) != page or not _has_box(unit):
            continue
        if not (unit.get("text") or "").strip():
            continue
        role = unit.get("role") or "body"
        if role in {"pagination", "empty", "table", "figure", "toc"}:
            continue
        rows.append(unit)
    rows.sort(
        key=lambda item: (
            float(item["bbox"][1]),
            float(item["bbox"][0]),
            int(item.get("line_index") or 0),
        )
    )
    gaps: list[float] = []
    for prev, nxt in zip(rows, rows[1:]):
        gap = float(nxt["bbox"][1]) - float(prev["bbox"][1])
        if gap > 0:
            gaps.append(gap)
    if not gaps:
        return None
    gaps.sort()
    return gaps[len(gaps) // 2]


def _same_column_overlap(a: dict, b: dict) -> bool:
    """True when two line boxes share horizontal span (same column / object band)."""
    if not (_has_box(a) and _has_box(b)):
        return True
    left = max(float(a["bbox"][0]), float(b["bbox"][0]))
    right = min(float(a["bbox"][2]), float(b["bbox"][2]))
    return right > left


def _looks_like_indented_body_opener(unit: dict, label: dict) -> bool:
    """True when candidate left edge looks like a body first-line indent vs the label column."""
    if not (_has_box(unit) and _has_box(label)):
        return False
    col_left, col_right = unit.get("column") or label.get("column") or (
        0.0,
        float(unit.get("page_width") or 612),
    )
    span = max(1.0, float(col_right) - float(col_left))
    size = _dominant_size(unit) or _dominant_size(label) or 11.0
    tol = _alignment_geom_tol(size, span)
    unit_left = float(unit["bbox"][0])
    label_left = float(label["bbox"][0])
    # Body openers sit inward of the body/column edge; caption titles usually track the label.
    indent_from_column = unit_left - float(col_left)
    indent_from_label = unit_left - label_left
    max_indent = max(0.75 * PT_PER_INCH, 0.22 * span)
    min_indent = max(0.28 * PT_PER_INCH, 2.0 * tol)
    if indent_from_label <= tol:
        return False
    return min_indent < indent_from_column <= max_indent


def _caption_layout_cap(rules: dict, kind: str) -> int | None:
    """Max caption lines from Format Fields (1 or 2), or None when structure is unset."""
    raw = (
        rules.get("table_layout_requirements") or rules.get("table_layout")
        if kind == "table"
        else rules.get("figure_layout_requirements") or rules.get("figure_layout")
    )
    if rule_unset(raw):
        return None
    structure = _parse_caption_line_structure(raw)
    if structure == CAPTION_LINE_ONE:
        return 1
    if structure in {CAPTION_LINE_LABEL_TITLE, CAPTION_LINE_TITLE_LABEL}:
        return 2
    return None


def _extend_caption_roles(units: list[dict], rules: dict) -> None:
    """Mark caption continuations from style + body pitch; never absorb body notes.

    Source of truth for caption extent used by spacing, alignment, and caption checks.
    Ambiguous neighbors become ``uncertain`` (not evaluated), not caption and not body evidence.
    """
    table_cap = _caption_layout_cap(rules, "table")
    figure_cap = _caption_layout_cap(rules, "figure")
    pitch_by_page: dict[int, float | None] = {}

    for index, unit in enumerate(units):
        if (unit.get("role") or "") != "caption":
            continue
        text = (unit.get("text") or "").strip()
        if not text:
            continue
        if (TABLE_LABEL_RE.match(text) or TABLE_CAPTION_RE.match(text)) and not _is_caption_prose_reference(
            text
        ):
            kind = "table"
            pattern = TABLE_LABEL_RE
            cap = table_cap
        elif (FIGURE_LABEL_RE.match(text) or FIGURE_CAPTION_RE.match(text)) and not _is_caption_prose_reference(
            text
        ):
            kind = "figure"
            pattern = FIGURE_LABEL_RE
            cap = figure_cap
        else:
            # Already a continuation from soft-wrap / prior pass.
            continue
        # One-line layout: label already carries the caption; do not absorb neighbors.
        if cap == 1:
            match = pattern.match(text)
            if match and _caption_template_inline_title(match):
                unit["role_evidence"] = "caption_label_one_line"
            continue
        page = int(unit.get("page_index") or 0)
        if page not in pitch_by_page:
            pitch_by_page[page] = _page_body_line_pitch(units, page)
        pitch = pitch_by_page[page]
        # Table-heavy pages may lack body peers — fall back to document median pitch.
        if not pitch:
            if None not in pitch_by_page:
                pitches = [
                    _page_body_line_pitch(units, p)
                    for p in {int(u.get("page_index") or 0) for u in units}
                ]
                pitches = [value for value in pitches if value]
                pitch_by_page[None] = (
                    sorted(pitches)[len(pitches) // 2] if pitches else None
                )
            pitch = pitch_by_page.get(None)
        label_h = (
            max(8.0, float(unit["bbox"][3]) - float(unit["bbox"][1]))
            if _has_box(unit)
            else float(_dominant_size(unit) or 11.0)
        )
        size_pt = float(_dominant_size(unit) or 11.0)
        # Continuations must sit within a band derived from this page's body pitch
        # (and the label's own geometry when pitch is unknown). Allow up to 2×
        # pitch so a caption-leading blank between label and title is not treated
        # as a new body paragraph (Rule #1: multiples of document pitch / label h).
        if pitch and pitch > 0:
            max_gap = 2.0 * float(pitch)
        else:
            max_gap = max(3.0 * label_h, 2.0 * size_pt * LINE_HEIGHT_FACTOR)
        max_extra = 1 if cap in {2, None} else 0
        if max_extra <= 0:
            continue

        def _try_direction(direction: int) -> None:
            nonlocal max_extra
            if max_extra <= 0:
                return
            cursor = index + direction
            stepped = 0
            while 0 <= cursor < len(units) and stepped < 4 and max_extra > 0:
                neighbor = units[cursor]
                if int(neighbor.get("page_index") or 0) != page:
                    break
                ntext = (neighbor.get("text") or "").strip()
                if not ntext:
                    cursor += direction
                    stepped += 1
                    continue
                # Body is preferred. Short title lines may have been marked ``table``
                # by cell-gap heuristics — reclaim only title candidates, never grid rows.
                nrole = neighbor.get("role") or "body"
                if nrole not in {"body", "uncertain", "table", "heading_other"}:
                    break
                if not _same_column_overlap(unit, neighbor):
                    break
                if _has_box(unit) and _has_box(neighbor):
                    gap = abs(float(neighbor["bbox"][1]) - float(unit["bbox"][1]))
                    if gap > max_gap + 0.5:
                        break
                if _is_caption_prose_reference(ntext):
                    break
                if TABLE_CAPTION_RE.match(ntext) or FIGURE_CAPTION_RE.match(ntext):
                    break
                if _looks_like_indented_body_opener(neighbor, unit):
                    break
                if not _caption_title_candidate(ntext, pattern):
                    # Long prose / narrative openers stay body.
                    break
                if nrole == "table":
                    # Real multi-cell rows keep wide span gaps; titles are single phrases.
                    try:
                        from app.indent_check import _looks_like_table_row

                        if _looks_like_table_row(neighbor) and len(ntext.split()) >= 8:
                            break
                    except Exception:
                        pass
                compatible = _caption_styles_compatible(unit, neighbor)
                if compatible is False:
                    break
                if compatible is None:
                    neighbor["role"] = "uncertain"
                    neighbor["role_evidence"] = "caption_style_unmeasurable"
                    break
                neighbor["role"] = "caption"
                neighbor["caption_continuation"] = True
                neighbor["role_evidence"] = f"caption_continuation_{kind}"
                neighbor.pop("table_row", None)
                if neighbor.get("source") == "table":
                    neighbor["source"] = "body"
                max_extra -= 1
                break

        # Prefer title below the label; title-then-label also probes above.
        _try_direction(1)
        if cap == 2 or cap is None:
            structure = _parse_caption_line_structure(
                rules.get("table_layout_requirements") or rules.get("table_layout")
                if kind == "table"
                else rules.get("figure_layout_requirements") or rules.get("figure_layout")
            )
            if structure == CAPTION_LINE_TITLE_LABEL or (
                structure is None and max_extra > 0 and not any(
                    u.get("caption_continuation") and u.get("page_index") == page
                    for u in units[max(0, index - 3) : index]
                )
            ):
                _try_direction(-1)


def _object_regions_for_role_marking(units: list[dict], page: int) -> tuple[list[list[float]], list[list[float]]]:
    """Return (all_objects, table_objects) large enough to contain interior text.

    Single false-positive ``table_row`` caption lines must not become regions that
    swallow themselves — require multi-line / drawing-sized boxes (Rule #1: size
    from the page's own text height).
    """
    heights = [
        max(0.0, float(unit["bbox"][3]) - float(unit["bbox"][1]))
        for unit in units
        if int(unit.get("page_index") or 0) == page
        and _has_box(unit)
        and (unit.get("text") or "").strip()
    ]
    heights.sort()
    text_h = heights[len(heights) // 2] if heights else 12.0
    min_region_h = max(2.0 * text_h, 20.0)

    drawings: list[list[float]] = []
    table_boxes: list[list[float]] = []
    for unit in units:
        if int(unit.get("page_index") or 0) != page or not _has_box(unit):
            continue
        box = [float(v) for v in unit["bbox"][:4]]
        height = max(0.0, box[3] - box[1])
        width = max(0.0, box[2] - box[0])
        page_w = float(unit.get("page_width") or 612) or 612.0
        page_h = float(unit.get("page_height") or 792) or 792.0
        area = width * height
        if area >= 0.55 * page_w * page_h or width >= 0.92 * page_w:
            continue
        if unit.get("has_drawing") and not (unit.get("text") or "").strip():
            drawings.append(box)
            continue
        if _is_table_unit(unit) and height >= min_region_h:
            table_boxes.append(box)
    table_objects = _merge_spacing_object_boxes(table_boxes)
    # Keep table regions that are still tall enough after merge.
    table_objects = [box for box in table_objects if (box[3] - box[1]) >= min_region_h]
    all_objects = _merge_spacing_object_boxes(drawings + table_objects)
    return all_objects, table_objects


def _mark_object_interior_text_roles(units: list[dict]) -> None:
    """Text whose box sits inside a table/figure object is not body for spacing/alignment."""
    pages = {int(unit.get("page_index") or 0) for unit in units}
    for page in pages:
        objects, table_objects = _object_regions_for_role_marking(units, page)
        if not objects:
            continue
        for unit in units:
            if int(unit.get("page_index") or 0) != page:
                continue
            role = unit.get("role") or "body"
            # Captions (labels + continuations) stay under Captions checks — never
            # demote into table/figure when a padded object bbox engulfs the line.
            if role in {"pagination", "toc", "empty", "caption"}:
                continue
            if _is_heading_role(role):
                continue
            text = (unit.get("text") or "").strip()
            if not text or not _has_box(unit):
                continue
            if (
                TABLE_LABEL_RE.match(text)
                or FIGURE_LABEL_RE.match(text)
                or TABLE_CAPTION_RE.match(text)
                or FIGURE_CAPTION_RE.match(text)
            ) and not _is_caption_prose_reference(text):
                continue
            if not _text_inside_spacing_object(unit, objects):
                continue
            # Geometry only — do not demote captions merely because table_row was
            # inherited from word-span heuristics outside the object.
            if _text_inside_spacing_object(unit, table_objects):
                unit["role"] = "table"
                unit["source"] = "table"
                unit["table_row"] = True
                unit["role_evidence"] = "inside_table_object"
                unit.pop("caption_continuation", None)
            elif role != "figure":
                unit["role"] = "figure"
                unit["role_evidence"] = "inside_figure_object"
                unit.pop("caption_continuation", None)


def _annotate_roles(units: list[dict], rules: dict) -> None:
    from app.indent_check import _looks_like_table_row, _mark_indent_table_units

    font = rules.get("font") or {}
    # The combined legacy size equals body text, so it cannot tell headings apart by size.
    heading_sizes = _heading_sizes(font, include_legacy=False)
    defined = _defined_heading_levels(font)
    lowest_heading = _lowest_defined_heading(defined)
    h2_plus_rules = any(
        level in defined or level in heading_sizes
        for level in HEADING_LEVELS
        if level != "heading1"
    )
    # Reuse indentation table detection so cell text is never classified as a heading.
    table_ids = _mark_indent_table_units(units)
    last_heading_level = 0
    for index, unit in enumerate(units):
        text = (unit.get("text") or "").strip()
        style = str(unit.get("style") or "").lower()
        size = _dominant_size(unit)
        unit["dominant_size"] = size
        if unit.get("has_drawing") and not text:
            unit["role"] = "figure"
            continue
        if not text:
            unit["role"] = "empty"
            continue
        if _is_page_number_text(text) or _is_running_edge(unit, rules):
            unit["role"] = "pagination"
            continue
        # Caption labels before table heuristics — word-span gaps can look like
        # cell gaps and would otherwise swallow Figure/Table lines as table rows.
        # Use the same label patterns as caption checks (Fig./Figure/Table N).
        if (
            TABLE_LABEL_RE.match(text) or FIGURE_LABEL_RE.match(text) or TABLE_CAPTION_RE.match(text) or FIGURE_CAPTION_RE.match(text)
        ) and not _is_caption_prose_reference(text):
            unit["role"] = "caption"
            unit["role_evidence"] = "caption_label"
            continue
        # Table cells are never headings — including cells that mention "Chapter I".
        # Pagination chapter-first uses section detection + numbering-gap inference.
        table_hit = (
            index in table_ids
            or unit.get("source") == "table"
            or unit.get("role") == "table"
            or unit.get("table_row")
            or _looks_like_table_row(unit)
        )
        if table_hit:
            # PDF column heuristics often swallow real H2/H3 section titles. Rescue
            # only as H2/H3 after a chapter — never feed them into H1 / numbered paths.
            if (
                h2_plus_rules
                and last_heading_level >= 1
                and not unit.get("table_row")
                and unit.get("source") != "table"
                and unit.get("role") != "table"
                and not _looks_like_table_row(unit)
                and _looks_like_heading_line(unit, text)
                and _is_section_heading_title(text)
            ):
                unit["role"] = "section_title_pending"
                continue
            unit["role"] = "table"
            # Keep source/table_row in sync so spacing + indent skip the same cells.
            unit["source"] = "table"
            unit["table_row"] = True
            continue
        # Contents / list-of-appendices entries are navigation, not Heading 1.
        if _is_toc_entry_line(text):
            unit["role"] = "toc"
            continue
        # Grid / sprint-plan cells often lack table_row marks but are still not headings.
        if "\t" in text or text.count("  ") >= 3:
            unit["role"] = "body"
            continue

        # Heading identity never uses measured point size - only style / structure,
        # and only after the hard prose / soft-wrap gate.
        heading_line = _looks_like_heading_line(unit, text)
        if heading_line and re.search(r"^title$", style) and (
            "heading1" in defined or "heading1" in heading_sizes
        ):
            unit["role"] = "heading1"
            last_heading_level = 1
            continue
        # Trust Word's Heading N style only for genuine title lines (structural,
        # numbered, or short standalone). Ordinary prose under Heading 1 stays body.
        # When the level has no size/style rule → heading_other (no size finding).
        style_level = HEADING_STYLE_RE.search(style)
        if style_level and heading_line and (
            _is_structural_heading_text(text)
            or _is_numbered_outline_heading(text)
            or _is_short_standalone_title(text)
        ):
            level_num = int(style_level.group(1))
            # H2+ only: reject form/CV chrome even when Word style says Heading N.
            if level_num >= 2 and _looks_like_field_or_chrome_label(text):
                unit["role"] = "heading_uncertain"
                continue
            role = f"heading{level_num}"
            unit["role"] = role if (role in defined or role in heading_sizes) else "heading_other"
            if _is_heading_role(unit["role"]):
                last_heading_level = int(unit["role"][len("heading") :])
            continue
        # Numbered titles follow outline depth (1 → H1, 1.1 → H2) when those levels exist.
        # Bare amounts ("500 for…") are rejected inside _is_numbered_outline_heading.
        if heading_line and _is_numbered_outline_heading(text):
            unit["role"] = _numbered_heading_role(text, defined, heading_sizes) or "heading_other"
            if _is_heading_role(unit["role"]):
                last_heading_level = int(unit["role"][len("heading") :])
            continue
        if heading_line and _is_structural_heading_text(text):
            # With defined heading rules, map to the lowest configured level (usually H1).
            # With none, mark heading_other so title lines are not judged as body size.
            if defined and lowest_heading:
                unit["role"] = "heading1" if "heading1" in defined else lowest_heading
            else:
                unit["role"] = "heading_other"
            if _is_heading_role(unit["role"]):
                last_heading_level = int(unit["role"][len("heading") :])
            continue
        # Unstyled section titles (PDF): pending until size-rank maps them to H2..N.
        # Title-page shorts (no chapter yet) stay heading_other. Does not change H1.
        if heading_line and _is_section_heading_title(text):
            body_pt = _body_size(font)
            confidence = _section_title_confidence(unit, text, body_pt)
            if h2_plus_rules and last_heading_level >= 1 and confidence >= SECTION_TITLE_CONFIDENCE_THRESHOLD:
                unit["role"] = "section_title_pending"
                unit["heading_confidence"] = confidence
            elif h2_plus_rules and last_heading_level >= 1:
                unit["role"] = "heading_uncertain"
                unit["heading_confidence"] = confidence
            else:
                unit["role"] = "heading_other"
            continue
        unit["role"] = "body"
    _resolve_section_title_pending(units, defined, heading_sizes, body_size=_body_size(font))
    # Soft-wrapped visual rows of one paragraph share one role (continuations must
    # not fall through to body and pick up body_size against the title's measured pt).
    para_role: dict = {}
    for unit in units:
        pidx = unit.get("paragraph_index")
        if pidx is None:
            continue
        if unit.get("soft_wrap_continuation") and pidx in para_role:
            unit["role"] = para_role[pidx]
        else:
            para_role[pidx] = unit.get("role")
    _mark_toc_lines(units)
    # Caption continuations + object-interior text: single source of truth for
    # caption / spacing / alignment eligibility.
    _extend_caption_roles(units, rules)
    _mark_object_interior_text_roles(units)


def _body_size_targets(font: dict) -> list[float]:
    """Point sizes that count as body text for role detection.

    Prefers body_size; falls back to sizes_points when body_size is unset so title
    lines still become heading_other instead of false body-size failures.
    """
    body = _body_size(font)
    if body is not None:
        return [float(body)]
    out: list[float] = []
    for value in font.get("sizes_points") or []:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if 6 <= number <= 72:
            out.append(number)
    return out


def _expected_size_for_role(role: str, font: dict) -> float | None:
    if _is_heading_role(role):
        return _heading_sizes(font).get(role)
    if role in {"body", "caption"}:
        return _body_size(font)
    return None


def _color_channels(color) -> tuple[int, int, int] | None:
    """PDF span colors are packed sRGB integers; Word run colors are hex strings (None = Automatic)."""
    if color is None or color == "":
        return None
    if isinstance(color, int):
        return (color >> 16) & 255, (color >> 8) & 255, color & 255
    text = str(color).strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", text):
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    return None


def _mostly_black(unit: dict) -> bool | None:
    """False when most of the line's visible text is clearly colored; None when color is unknown."""
    pieces = unit.get("spans") or unit.get("line_runs") or unit.get("runs") or []
    total = colored = 0
    for piece in pieces:
        length = len(re.sub(r"\s", "", str(piece.get("text") or "")))
        if not length:
            continue
        total += length
        channels = _color_channels(piece.get("color"))
        if channels and max(channels) > 0x50:
            colored += length
    if not total:
        return None
    return colored <= 0.5 * total


def _check_fonts(units: list[dict], rules: dict, stats: CategoryStats, collector: IssueCollector) -> None:
    font_rule = rules.get("font") or {}
    allowed_fonts = {_font_key(font) for font in font_rule.get("families", [])}
    listed_sizes = {
        round(number, 2)
        for size in font_rule.get("sizes_points") or []
        if (number := _scalar_pt(size)) is not None
    }
    # Stale profiles dumped heading sizes into sizes_points - strip those so unset H1
    # is not judged against H2/H3 point sizes.
    heading_only_sizes = {round(float(value), 2) for value in _heading_sizes(font_rule).values()}
    body_pt = _body_size(font_rule)
    if body_pt is not None:
        listed_sizes = {round(float(body_pt), 2)}
    elif heading_only_sizes:
        listed_sizes -= heading_only_sizes
    # IGNORE / list / blank role sizes must not activate font checks.
    role_sizes = _body_size(font_rule) is not None or bool(_heading_sizes(font_rule))
    color_rule = str(font_rule.get("color") or "").strip()
    # Blank / NA color is not a rule - do not invent Black/Automatic checks.
    want_black = (not rule_unset(color_rule)) and bool(
        re.search(r"black|automatic", color_rule, re.I)
    )
    if not allowed_fonts and not listed_sizes and not role_sizes and not want_black:
        # Blank / IGNORE font rules: not scored (0 units, leave applicable False).
        return
    stats.applicable = True
    required_families = ", ".join(font_rule.get("families") or [])
    color_roles = {"body", "caption"}
    for unit in units:
        role = unit.get("role") or "body"
        text = (unit.get("text") or "").strip()
        # Blank / spacing gaps and non-prose lines have nothing meaningful to measure.
        if not text or not _is_prose_font_text(text) or role in {
            "empty",
            "pagination",
            "figure",
            "toc",
            "heading_uncertain",
        }:
            continue
        words = _iter_font_words(unit)
        if not words:
            continue
        # No size rule for a role → automatically OK (nothing to follow).
        # sizes_points is a body-only fallback and must never invent heading sizes.
        expected_size = _expected_size_for_role(role, font_rule)
        # Heading N (or heading_other) with no headingN_size → pass; do not use H2/H3 bag sizes.
        heading_size_exempt = role in {"heading_other", "heading_uncertain"} or (
            _is_heading_role(role) and expected_size is None
        )
        check_color = want_black and (role in color_roles or _is_heading_role(role))
        for word_index, (word, pieces, word_start, word_end) in enumerate(words):
            fonts: list[str] = []
            sizes: list[float] = []
            color_ok = True
            for piece in pieces:
                font = piece.get("font")
                if font and not _is_decorative_font(font):
                    fonts.append(str(font))
                size = piece.get("size")
                if size is not None:
                    sizes.append(float(size))
                if check_color:
                    channels = _color_channels(piece.get("color"))
                    if channels and max(channels) > 0x50:
                        color_ok = False
            if not fonts and not sizes and not (check_color and pieces):
                # Nothing measurable on this word (inherited / empty runs).
                continue

            # Any non-compliant letter/run inside the word fails the whole word.
            offending_font = next((font for font in fonts if not _font_family_ok(font, allowed_fonts)), None)
            family_ok = offending_font is None
            # Family unknown (inherited) with a measured size: still score size only.
            if not fonts:
                family_ok = True

            size_ok = True
            offending_size: float | None = None
            if heading_size_exempt:
                size_ok = True
            elif expected_size is not None:
                for shown_size in sizes:
                    if not _size_matches(shown_size, expected_size):
                        size_ok = False
                        offending_size = shown_size
                        break
            elif listed_sizes and sizes and not role_sizes and role == "body":
                for shown_size in sizes:
                    if not any(abs(shown_size - allowed) <= SIZE_TOLERANCE for allowed in listed_sizes):
                        size_ok = False
                        offending_size = shown_size
                        break

            stats.observe(family_ok and size_ok and color_ok)
            if family_ok and size_ok and color_ok:
                continue

            pin = " ".join(str(word or "").split())[:100]
            # Single-character tokens are real visible text and must still raise issues.
            # Whitespace-only / empty pins are already skipped by _iter_font_words.
            if not pin:
                continue

            loc = _unit_location(unit, "Fonts")
            # Point at the word (including a lone letter) so the trace lands exactly.
            loc["excerpt"] = pin
            loc["word_index"] = word_index
            word_box = _estimate_word_bbox(unit, word_start, word_end)
            if word_box:
                loc["bbox"] = word_box
                loc["highlight_from"] = "stored_bbox"
            else:
                # Drop full-line bbox so the preview can locate by excerpt word only.
                loc.pop("bbox", None)
                loc["highlight_from"] = "word_excerpt"
            if not color_ok:
                collector.add(
                    "font_color",
                    "minor",
                    "Font color differs",
                    "Text is not in the font color required by the uploaded format mechanics.",
                    (
                        f"In “{pin}”, the text is printed in a color other than black; "
                        f"the format requires {font_rule.get('color')}."
                    ),
                    f"Select “{pin}” and set the font color to Automatic/Black.",
                    loc,
                )
            if not family_ok:
                detected = _font_display_name(offending_font)
                collector.add(
                    "font_family",
                    "critical",
                    "Font family differs",
                    "Text uses a font family not listed by the uploaded format mechanics.",
                    (
                        f"In “{pin}”, the detected font is {detected}, but the uploaded "
                        f"format mechanics require {required_families} for the manuscript text."
                    ),
                    f"Select “{pin}” and apply the format-mechanics font family.",
                    loc,
                )
            if not size_ok and offending_size is not None:
                role_label = (
                    _heading_label(role)
                    if _is_heading_role(role)
                    else {"caption": "caption", "body": "body text", "title_page": "title page text"}.get(
                        role, "text"
                    )
                )
                # Never print raw list brackets (e.g. "[11.0]") - only a scalar or "a or b".
                expected_text = _format_expected_pt(
                    expected_size if expected_size is not None else sorted(listed_sizes)
                )
                if not expected_text:
                    # Unset / unprintable expected size → no size issue.
                    continue
                # Separate issue types per role so Heading 1/2/body findings are not merged
                # into one card that reuses the first page's explanation.
                size_issue_type = f"font_size_{role}" if role and role != "body" else "font_size"
                collector.add(
                    size_issue_type,
                    "critical",
                    f"{role_label} font size differs",
                    f"This {role_label} does not use the point size required by the uploaded format.",
                    (
                        f"In “{pin}”, the measured font size is {offending_size:g} pt, but "
                        f"the uploaded format mechanics require {expected_text} pt for the {role_label}."
                    ),
                    f"Select “{pin}” and set the font size to {expected_text} pt.",
                    loc,
                )


def _expected_paper(rules: dict) -> tuple[float, float] | None:
    rule = rules.get("paper_size") or {}
    if rule.get("width_inches") and rule.get("height_inches"):
        return float(rule["width_inches"]), float(rule["height_inches"])
    if rule.get("name") in NAMED_PAPER:
        return NAMED_PAPER[rule["name"]]
    return None


def _page_sources(parsed: dict) -> list[tuple[int | None, float | None, float | None, dict]]:
    if (parsed.get("metadata") or {}).get("format") == "pdf":
        return [
            (
                page.get("page_index", 0),
                page.get("width_points", 0) / PT_PER_INCH,
                page.get("height_points", 0) / PT_PER_INCH,
                page,
            )
            for page in parsed.get("pages") or []
        ]
    return [
        (
            index,
            section.get("page_width_inches"),
            section.get("page_height_inches"),
            section,
        )
        for index, section in enumerate(parsed.get("sections") or [{}])
    ]


def _docx_page_sections(parsed: dict, units: list[dict]) -> dict[int, int]:
    """Section index for every page: the section of the first body paragraph that page shows."""
    sections = parsed.get("sections") or [{}]
    page_count = max((unit["page_index"] for unit in units), default=0) + 1
    first_on_page: dict[int, int] = {}
    for unit in units:
        if unit.get("section_index") is not None:
            first_on_page.setdefault(unit["page_index"], int(unit["section_index"]))
    mapping: dict[int, int] = {}
    current = 0
    for page in range(page_count):
        if first_on_page:
            current = first_on_page.get(page, current)
        else:
            # Files parsed before section tracking existed: spread sections evenly.
            current = page * len(sections) // page_count
        mapping[page] = min(len(sections) - 1, max(0, current))
    return mapping


def _docx_page_sources(parsed: dict, units: list[dict]) -> list[tuple[int, float | None, float | None, dict]]:
    """One margin check per Word section - page setup is section-level, not per rendered page."""
    sections = parsed.get("sections") or [{}]
    first_page: dict[int, int] = {}
    for page, index in sorted(_docx_page_sections(parsed, units).items()):
        first_page.setdefault(index, page)
    sources = []
    for index, section in enumerate(sections):
        page = first_page.get(index, index)
        sources.append((page, section.get("page_width_inches"), section.get("page_height_inches"), section))
    return sources


def _page_body_units(units: list[dict]) -> dict[int, list[dict]]:
    """Body lines per page for anchoring margin highlights (skip headers/footers/page numbers)."""
    by_page: dict[int, list[dict]] = defaultdict(list)
    for unit in units:
        if (unit.get("source") or "body") in CHROME_SOURCES:
            continue
        if unit.get("role") == "pagination":
            continue
        if not (unit.get("text") or "").strip():
            continue
        by_page[unit["page_index"]].append(unit)
    return by_page


def _margin_edge_bbox(side: str, width: float, height: float) -> list[float]:
    """Normalized page-edge band (PDF points) for margin highlights - not a body line."""
    band = max(24.0, min(width, height) * 0.07)
    if side in {"bottom", "footer"}:
        return [0.0, max(0.0, height - band), width, height]
    if side in {"top", "header"}:
        return [0.0, 0.0, width, band]
    if side == "left":
        return [0.0, 0.0, band, height]
    if side == "right":
        return [max(0.0, width - band), 0.0, width, height]
    return [0.0, 0.0, width, height]


def _margin_side_location(page: int | None, side: str, by_page: dict[int, list[dict]]) -> dict:
    """Locate a margin issue on the page edge - never on body line 1 / title text."""
    loc = _location(page if page is not None else 0, None, "Margins")
    loc["margin_side"] = side
    lines = by_page.get(page if page is not None else 0) or []
    sample = next((u for u in lines if u.get("page_width") and (u.get("page_height") or u.get("page_height_points"))), None)
    if sample:
        width = float(sample.get("page_width") or 612)
        height = float(sample.get("page_height") or sample.get("page_height_points") or 792)
        loc["page_width"] = width
        loc["page_height"] = height
        loc["bbox"] = _margin_edge_bbox(side, width, height)
        loc["page_index"] = sample.get("page_index", page)
    return loc


def _table_or_figure_pages(parsed: dict, units: list[dict]) -> set[int]:
    pages = {
        unit["page_index"]
        for unit in units
        if unit.get("source") == "table" or unit.get("has_drawing") or unit.get("role") in {"table", "caption"}
    }
    for page in parsed.get("pages") or []:
        if page.get("image_count") or any(line.get("table_row") for line in page.get("lines") or []):
            pages.add(page.get("page_index", 0))
    return pages


def _pdf_all_text_lines(page: dict) -> list[dict]:
    """Non-empty text lines with boxes — includes header/footer chrome."""
    lines: list[dict] = []
    for line in page.get("lines") or []:
        bbox = line.get("bbox")
        if not bbox or len(bbox) < 4:
            continue
        text = (line.get("text") or "").strip()
        if not text:
            continue
        lines.append(line)
    return lines


def _pdf_chrome_exclude_band_pt() -> float:
    """Fixed edge band (pt) for stripping running chrome from body measurements."""
    return PDF_MARGIN_CHROME_BAND_PT


def _pdf_body_lines(page: dict, rules: dict | None = None) -> list[dict]:
    """Body text only — page numbers and fixed edge chrome excluded.

    Expected header/footer rules are never consulted. Using the rule under test as
    the exclusion band made XAI "measured" inches change whenever the user edited
    format mechanics, even though the PDF geometry was unchanged.
    """
    _ = rules
    width = page.get("width_points")
    height = page.get("height_points")
    if not width or not height:
        return []
    band = _pdf_chrome_exclude_band_pt()
    body: list[dict] = []
    for line in page.get("lines") or []:
        bbox = line.get("bbox")
        if not bbox or len(bbox) < 4:
            continue
        text = (line.get("text") or "").strip()
        if not text or _is_page_number_text(text):
            continue
        # Never promote header/footer chrome into body — that hides chrome and
        # undercounts header/footer units on sparse pages.
        if float(bbox[1]) <= band or float(bbox[3]) >= float(height) - band:
            continue
        body.append(line)
    return body


def _pdf_body_side_edge_pt(edges: list[float], *, side: str) -> float | None:
    """Body column edge from line positions (points).

    Left: leftmost *significant* left-edge cluster (flush body), not a lone
    ornament and not the first-line-indent cluster when flush wraps exist.
    Right: rightmost significant right-edge cluster.
    """
    if not edges:
        return None
    if len(edges) == 1:
        return float(edges[0])
    # 2pt bins absorb PDF jitter without merging a 0.5" first-line indent cluster.
    bins = [round(float(edge) / 2.0) * 2.0 for edge in edges]
    counts = Counter(bins)
    min_count = 2 if len(edges) >= 4 else 1
    significant = [edge for edge, count in counts.items() if count >= min_count]
    if not significant:
        return min(edges) if side == "left" else max(edges)
    return min(significant) if side == "left" else max(significant)


def _pdf_page_margins(page: dict, rules: dict | None = None) -> dict[str, float] | None:
    width = page.get("width_points")
    height = page.get("height_points")
    lines = _pdf_body_lines(page, rules)
    if not lines or not width or not height:
        return None
    left_edges = [float(line["bbox"][0]) for line in lines]
    right_edges = [float(line["bbox"][2]) for line in lines]
    left_pt = _pdf_body_side_edge_pt(left_edges, side="left")
    right_pt = _pdf_body_side_edge_pt(right_edges, side="right")
    if left_pt is None or right_pt is None:
        return None
    left = left_pt / PT_PER_INCH
    right = (float(width) - right_pt) / PT_PER_INCH
    top = min(line["bbox"][1] for line in lines) / PT_PER_INCH
    bottom = (height - max(line["bbox"][3] for line in lines)) / PT_PER_INCH
    return {
        "left": round(left, 3),
        "right": round(right, 3),
        "top": round(top, 3),
        "bottom": round(bottom, 3),
    }


def _pdf_header_footer_margins(page: dict, rules: dict | None = None) -> dict[str, float]:
    """Measure Header-from-Top / Footer-from-Bottom from chrome above/below body text.

    Word's Header/Footer margin fields are distances from the page edge to the
    running header or footer. When a page has no chrome in that band, that side
    is omitted (undetermined) rather than guessed.

    Measurement is rule-agnostic: changing expected header/footer must not change
    the inches reported in XAI for the same PDF geometry. Chrome can still be
    measured when the page has little/no body text (edge-band fallback).
    """
    _ = rules
    width = page.get("width_points")
    height = page.get("height_points")
    if not width or not height:
        return {}
    all_lines = _pdf_all_text_lines(page)
    if not all_lines:
        return {}
    body = _pdf_body_lines(page)
    gap = 2.0
    if body:
        body_top = min(float(line["bbox"][1]) for line in body)
        body_bottom = max(float(line["bbox"][3]) for line in body)
        header_lines = [
            line for line in all_lines if float(line["bbox"][3]) <= body_top - gap
        ]
        footer_lines = [
            line for line in all_lines if float(line["bbox"][1]) >= body_bottom + gap
        ]
    else:
        # Sparse / chrome-only pages: use the fixed edge band, not a body envelope.
        band = _pdf_chrome_exclude_band_pt()
        header_lines = [line for line in all_lines if float(line["bbox"][3]) <= band]
        footer_lines = [
            line for line in all_lines if float(line["bbox"][1]) >= float(height) - band
        ]
    measured: dict[str, float] = {}
    if header_lines:
        measured["header"] = round(
            min(float(line["bbox"][1]) for line in header_lines) / PT_PER_INCH,
            3,
        )
    if footer_lines:
        measured["footer"] = round(
            (float(height) - max(float(line["bbox"][3]) for line in footer_lines)) / PT_PER_INCH,
            3,
        )
    return measured


def _pdf_document_side_setup_margins(parsed: dict, rules: dict) -> dict[str, float]:
    """Document left/right page-setup from the global flush body-edge cluster.

    Per-page left ink is often the first-line-indent cluster on pages that lack
    wrap lines, so averaging those page readings locks setup near the indent
    edge and under-flags. Pool body-line edges across the PDF and take the
    leftmost/rightmost *significant* cluster — the shared column / page margin.
    Sparse pages still contribute edges (they often expose the true margin).
    """
    left_edges: list[float] = []
    right_edges: list[float] = []
    widths: list[float] = []
    for page in parsed.get("pages") or []:
        width = page.get("width_points")
        lines = _pdf_body_lines(page, rules)
        if not width or len(lines) < 1:
            continue
        widths.append(float(width))
        for line in lines:
            bbox = line.get("bbox") or []
            if len(bbox) < 4:
                continue
            left_edges.append(float(bbox[0]))
            right_edges.append(float(bbox[2]))
    if len(left_edges) < 8 or not widths:
        return {}
    left_pt = _pdf_body_side_edge_pt(left_edges, side="left")
    right_pt = _pdf_body_side_edge_pt(right_edges, side="right")
    if left_pt is None or right_pt is None:
        return {}
    width = float(Counter(round(w) for w in widths).most_common(1)[0][0])
    return {
        "left": round(left_pt / PT_PER_INCH, 3),
        "right": round((width - right_pt) / PT_PER_INCH, 3),
    }


def _pdf_page_setup_margins(parsed: dict, rules: dict) -> dict[str, float]:
    """Document page-setup margins from pages full of text (+ global side edges).

    Top/bottom: a page that starts with a picture or ends early would otherwise
    look like it has a bigger margin. Left/right: recover the shared flush body
    edge from the whole PDF so indent-only pages do not inflate page setup.
    """
    tops: list[float] = []
    bottoms: list[float] = []
    for page in parsed.get("pages") or []:
        if len(_pdf_body_lines(page, rules)) < 8:
            continue
        measured = _pdf_page_margins(page, rules)
        if measured:
            tops.append(measured["top"])
            bottoms.append(measured["bottom"])
    setup: dict[str, float] = {}
    if len(tops) >= 3:
        # The margin is the closest text ever gets to the edge; skip one odd page as an outlier.
        setup["top"] = sorted(tops)[1]
        setup["bottom"] = sorted(bottoms)[1]
    setup.update(_pdf_document_side_setup_margins(parsed, rules))
    return setup


def _margin_delta(actual: float, expected: float, pdf_clearance: bool) -> float:
    """Positive = how far the margin fails the rule; 0 = within tolerance."""
    if pdf_clearance:
        # PDF text clearance: larger than required is fine; only too-small fails.
        deficit = expected - actual
        return max(0.0, deficit - MARGIN_TOLERANCE)
    return max(0.0, abs(actual - expected) - MARGIN_TOLERANCE)


def _margin_severity(delta: float) -> str:
    if delta <= 0.2:
        return "minor"
    if delta <= 0.45:
        return "moderate"
    return "critical"


def _expected_margin_sides(rules: dict) -> dict[str, float]:
    """Set margin sides that produce units: top/bottom/left/right/header/footer.

    Gutter is not a side unit — callers fold it into left when left is set.
    Blank / IGNORE values are omitted so they never inflate units_checked.
    """
    expected: dict[str, float] = {}
    for side, value in (rules.get("margins_inches") or {}).items():
        if side not in {"top", "bottom", "left", "right", "header", "footer"}:
            continue
        if value is None or (isinstance(value, str) and rule_unset(value)):
            continue
        try:
            expected[side] = float(value)
        except (TypeError, ValueError):
            continue
    return expected


def _check_margins(parsed: dict, units: list[dict], rules: dict, stats: CategoryStats, collector: IssueCollector) -> None:
    expected = _expected_paper(rules)
    # Header/Footer are first-class Format Fields (Word Header from Top / Footer from Bottom).
    # Unit cardinality (PDF): pages × |set measurable sides|; gutter is never its own unit.
    expected_margins = _expected_margin_sides(rules)
    raw_gutter = (rules.get("margins_inches") or {}).get("gutter")
    gutter = 0.0
    if raw_gutter is not None and not (isinstance(raw_gutter, str) and rule_unset(raw_gutter)):
        try:
            gutter = float(raw_gutter)
        except (TypeError, ValueError):
            gutter = 0.0
    if gutter > 0 and "left" in expected_margins:
        # A binding gutter is added to the inside (left) margin.
        expected_margins["left"] = round(expected_margins["left"] + gutter, 3)
    if not expected and not expected_margins:
        # Blank / IGNORE margins: not scored (0 units, leave applicable False).
        return
    stats.applicable = True

    body_by_page = _page_body_units(units)

    is_pdf = (parsed.get("metadata") or {}).get("format") == "pdf"
    sources = _page_sources(parsed) if is_pdf else _docx_page_sources(parsed, units)
    page_setup = _pdf_page_setup_margins(parsed, rules) if is_pdf else {}
    body_left = 0.0 if is_pdf else _docx_body_left_indent(units)
    body_right = 0.0 if is_pdf else _docx_body_indent(units, "right_indent_inches")
    landscape_rule = canonical_landscape_pages((rules.get("paper") or {}).get("landscape_pages"))
    figure_pages = _table_or_figure_pages(parsed, units) if landscape_rule == LANDSCAPE_TABLES_FIGURES else set()
    edge_sides = {"top", "bottom", "left", "right"}

    for page, width, height, source in sources:
        page_loc = _location(page if page is not None else 0, None, "Margins")

        # Paper size is reported under Margins but MUST NOT zero the margin score.
        if expected and width is not None and height is not None:
            orientation = str((rules.get("paper") or {}).get("orientation") or "").strip().lower()
            landscape_ok = orientation == "portrait" and width > height + 0.05 and (
                landscape_rule == LANDSCAPE_ANY
                or (landscape_rule == LANDSCAPE_TABLES_FIGURES and (page or 0) in figure_pages)
            )
            if landscape_ok:
                orientation = ""
            direct = abs(width - expected[0]) <= 0.15 and abs(height - expected[1]) <= 0.15
            rotated = abs(width - expected[1]) <= 0.15 and abs(height - expected[0]) <= 0.15
            if not (direct or rotated):
                collector.add(
                    "paper_size",
                    "critical",
                    "Paper size differs",
                    "The document page dimensions do not match the uploaded format mechanics.",
                    (
                        f"Measured page size is {width:.2f} × {height:.2f} inches; "
                        f"the format requires {expected[0]:.2f} × {expected[1]:.2f} inches."
                    ),
                    "In Page Setup, set the paper size to the format-mechanics dimensions.",
                    page_loc,
                )
            elif orientation in {"landscape", "portrait"} and (
                (orientation == "landscape" and width < height - 0.05)
                or (orientation == "portrait" and height < width - 0.05)
            ):
                collector.add(
                    "paper_orientation",
                    "moderate",
                    "Paper orientation differs",
                    "The page orientation does not match the uploaded format mechanics.",
                    f"Measured {width:.2f} × {height:.2f} inches; the format requires {orientation}"
                    + (
                        " (landscape pages are only allowed for tables and figures)."
                        if landscape_rule == LANDSCAPE_TABLES_FIGURES
                        else "."
                    ),
                    f"Set the document orientation to {orientation} in Page Setup.",
                    page_loc,
                )

        if is_pdf:
            # Per-page body clearance, then document-level page-setup fill, then chrome.
            # Never drop a whole page when only some sides are measurable — each set
            # side is observed independently so units_checked stays accurate.
            actual_margins = _pdf_page_margins(source, rules) or {}
            if page_setup:
                # Top/bottom: page setup always wins (sparse/short pages inflate ink gaps).
                for side in ("top", "bottom"):
                    if side in page_setup:
                        actual_margins[side] = page_setup[side]
                # Left/right: tighter (smaller) clearance of page ink vs document setup.
                # Indent-only pages can read ~rule-sized left ink while page setup is
                # smaller; using only per-page ink then under-flags vs the mechanics.
                for side in ("left", "right"):
                    if side not in page_setup:
                        continue
                    setup_value = float(page_setup[side])
                    if side in actual_margins:
                        actual_margins[side] = min(float(actual_margins[side]), setup_value)
                    else:
                        actual_margins[side] = setup_value
            # Header/Footer distances are independent of body-edge clearance.
            actual_margins.update(_pdf_header_footer_margins(source, rules))
        else:
            # Body text sits at the page margin plus the paragraph indent, which is what a PDF shows.
            actual_margins = {
                side: source.get(f"body_{side}_inches") or source.get(f"{side}_margin_inches")
                for side in ("top", "bottom")
            }
            actual_margins.update(
                {side: source.get(f"{side}_margin_inches") for side in ("left", "right")}
            )
            # Word Page Setup → Layout: Header / Footer from edge.
            actual_margins["header"] = source.get("header_margin_inches")
            actual_margins["footer"] = source.get("footer_margin_inches")
            if actual_margins.get("left") is not None:
                actual_margins["left"] = round(float(actual_margins["left"]) + body_left, 3)
            if actual_margins.get("right") is not None:
                actual_margins["right"] = round(float(actual_margins["right"]) + body_right, 3)

        if not expected_margins:
            continue

        # Score each side on its own so one mismatch cannot force Margins to 0%.
        for side, expected_value in expected_margins.items():
            actual = actual_margins.get(side)
            if actual is None:
                # No measurable chrome / page setup for this side → undetermined, no unit.
                continue
            actual = float(actual)
            # Body edges: clearance (too small fails). Header/Footer from edge: near-exact.
            clearance = side in edge_sides
            delta = _margin_delta(actual, expected_value, pdf_clearance=clearance)
            side_ok = delta <= 0
            stats.observe(side_ok)
            if side_ok:
                continue
            severity = _margin_severity(delta)
            if side in {"header", "footer"}:
                edge = "top" if side == "header" else "bottom"
                label = "Header" if side == "header" else "Footer"
                detail = (
                    f"The {label.lower()} sits about {actual:g}\" from the {edge} edge; "
                    f"the format requires {expected_value:g}\". "
                    f"Difference after tolerance: {delta:.2f}\"."
                )
                advice = (
                    f"In Page Setup → Layout, set {label} to {expected_value:g} inches "
                    f"from the {edge} edge."
                    if not is_pdf
                    else (
                        f"Move the {label.lower()} so it starts {expected_value:g}\" from the "
                        f"{edge} edge of the page."
                    )
                )
                title = f"{label} margin differs"
                summary = f"The {label.lower()} margin does not match the uploaded format mechanics."
            elif is_pdf:
                detail = (
                    f"Body text on this page starts about {actual:g}\" from the {side} edge "
                    f"(clearance). The format requires at least {expected_value:g}\". "
                    f"Shortfall after tolerance: {delta:.2f}\"."
                )
                advice = (
                    f"Increase the {side} page margin so body text stays at least "
                    f"{expected_value:g}\" from the {side} edge (headers/footers excluded)."
                )
                title = f"{side.title()} margin differs"
                summary = f"The {side} margin does not match the uploaded format mechanics."
            else:
                detail = (
                    f"Body text on this page sits {actual:g}\" from the {side} edge "
                    f"(page margin plus paragraph indent); the uploaded format requires at least "
                    f"{expected_value:g}\". Shortfall after tolerance: {delta:.2f}\"."
                )
                advice = (
                    f"In Page Setup → Margins, set {side} to exactly {expected_value:g} inches "
                    f"to match the format mechanics."
                )
                title = f"{side.title()} margin differs"
                summary = f"The {side} margin does not match the uploaded format mechanics."
            collector.add(
                f"{side}_margin",
                severity,
                title,
                summary,
                detail,
                advice,
                _margin_side_location(page, side, body_by_page),
            )


LINE_HEIGHT_FACTOR = 1.15  # single-spaced line height as a multiple of the font size


def _promote_pdf_table_cells(units: list[dict]) -> None:
    """Mark narrow PDF lines that sit in a detected table column as table cells.

    Multi-column rows get table_row when cell gaps are wide. Wrapped text in the
    left (or middle) column often has no gap on its own line, so it stayed body
    and falsely failed spacing/indent checks. Grow the table region by repeatedly
    absorbing nearby narrow column-aligned lines. Vector cell frames
    (``has_drawing``) also seed table membership. Borderless grids seed from
    side-by-side narrow blocks on the same baseline (same idea as indent marking).
    """
    by_page: dict[int, list[dict]] = defaultdict(list)
    for unit in units:
        by_page[int(unit.get("page_index") or 0)].append(unit)
    for page_units in by_page.values():
        drawings = [
            unit
            for unit in page_units
            if unit.get("has_drawing") and _has_box(unit) and not (unit.get("text") or "").strip()
        ]
        page_w = float((page_units[0].get("page_width") if page_units else 612.0) or 612.0)
        page_h = float((page_units[0].get("page_height") if page_units else 792.0) or 792.0)
        page_area = max(1.0, page_w * page_h)
        # Borderless multi-column rows: several narrow peers on one baseline.
        bands: dict[int, list[dict]] = defaultdict(list)
        for unit in page_units:
            if not _has_box(unit) or not (unit.get("text") or "").strip():
                continue
            if unit.get("source") == "table" or unit.get("table_row"):
                continue
            y_key = int(round(float(unit["bbox"][1]) / 4.0) * 4)
            bands[y_key].append(unit)
        for peers in bands.values():
            if len(peers) < 2:
                continue
            narrow = [
                unit
                for unit in peers
                if (float(unit["bbox"][2]) - float(unit["bbox"][0])) <= 0.55 * page_w
            ]
            if len(narrow) < 2:
                continue
            ordered = sorted(narrow, key=lambda item: float(item["bbox"][0]))
            side_by_side = 0
            for previous, current in zip(ordered, ordered[1:]):
                if float(current["bbox"][0]) >= float(previous["bbox"][2]) - 2.0:
                    side_by_side += 1
            if side_by_side >= 1:
                for unit in ordered:
                    unit["source"] = "table"
                    unit["table_row"] = True
        for drawing in drawings:
            db = drawing["bbox"]
            draw_w = float(db[2]) - float(db[0])
            draw_h = float(db[3]) - float(db[1])
            draw_area = max(0.0, draw_w * draw_h)
            if draw_area >= 0.55 * page_area or draw_w >= 0.92 * page_w:
                continue
            pad = 6.0
            region = [db[0] - pad, db[1] - pad, db[2] + pad, db[3] + pad]
            inside = []
            for unit in page_units:
                if not _has_box(unit) or not (unit.get("text") or "").strip():
                    continue
                if unit.get("source") == "table" or unit.get("table_row"):
                    continue
                box = unit["bbox"]
                if box[0] >= region[0] and box[2] <= region[2] and box[1] >= region[1] and box[3] <= region[3]:
                    inside.append(unit)
            if len(inside) >= 2 or (
                len(inside) == 1 and draw_area < 0.35 * page_area and draw_w < 0.7 * page_w
            ):
                for unit in inside:
                    unit["source"] = "table"
                    unit["table_row"] = True

        if not any(unit.get("table_row") or unit.get("source") == "table" for unit in page_units):
            # Still allow tab/grid seeds below when nothing else marked the page.
            for unit in page_units:
                if unit.get("source") == "table" or unit.get("table_row"):
                    continue
                text = unit.get("text") or ""
                if "\t" in text or text.count("  ") >= 3:
                    unit["source"] = "table"
                    unit["table_row"] = True
            if not any(unit.get("table_row") or unit.get("source") == "table" for unit in page_units):
                continue
        # Grow until nearby wrapped cell lines are absorbed.
        for _ in range(8):
            anchors = [
                unit
                for unit in page_units
                if (unit.get("table_row") or unit.get("source") == "table") and _has_box(unit)
            ]
            if not anchors:
                break
            # Include interior span x0s so right-column wraps of a merged row match.
            lefts: set[float] = set()
            for unit in anchors:
                lefts.add(round(float(unit["bbox"][0]) / 4.0) * 4.0)
                for span in unit.get("spans") or []:
                    box = span.get("bbox") or []
                    if len(box) < 4 or not str(span.get("text") or "").strip():
                        continue
                    lefts.add(round(float(box[0]) / 4.0) * 4.0)
            lefts_sorted = sorted(lefts)
            band_top = min(float(unit["bbox"][1]) for unit in anchors) - 8.0
            band_bottom = max(float(unit["bbox"][3]) for unit in anchors) + 8.0
            changed = False
            for unit in page_units:
                if unit.get("source") == "table" or unit.get("table_row"):
                    continue
                if (unit.get("role") or "body") != "body" or not _has_box(unit):
                    continue
                bbox = unit["bbox"]
                page_w_unit = float(unit.get("page_width") or 612.0)
                width = float(bbox[2]) - float(bbox[0])
                # Near-full-page prose between tables stays body; wide cells can still join.
                if width >= 0.85 * page_w_unit:
                    continue
                left = float(bbox[0])
                if not any(abs(left - edge) <= 10.0 for edge in lefts_sorted):
                    continue
                # Stay inside the seeded vertical band (+ one-line pad for wraps).
                # Do not absorb "near" body below the table — that cascade marked
                # real paragraphs after tables/figures as cells (false negatives).
                wrap_pad = 14.0
                if bbox[3] < band_top - wrap_pad or bbox[1] > band_bottom + wrap_pad:
                    continue
                # In-band sentence-like cell wraps must join. Only skip narrative
                # "Table/Figure N presents…" that a padded band might still touch.
                if _is_caption_prose_reference((unit.get("text") or "").strip()):
                    continue
                unit["source"] = "table"
                unit["table_row"] = True
                changed = True
            if not changed:
                break
        # Seed tables from tab / multi-space grid lines when no cell-gap row exists.
        for unit in page_units:
            if unit.get("source") == "table" or unit.get("table_row"):
                continue
            text = unit.get("text") or ""
            if "\t" in text or text.count("  ") >= 3:
                unit["source"] = "table"
                unit["table_row"] = True


def _is_prose_body(unit: dict) -> bool:
    if (unit.get("source") or "body") in NON_PROSE_SOURCES:
        return False
    role = unit.get("role") or "body"
    # Captions, object text, headings, and ambiguous lines are never body prose.
    if role != "body":
        return False
    # PDF grid cells / tab matrices are not body paragraphs for spacing/indent.
    if unit.get("table_row") or unit.get("has_drawing"):
        return False
    text = unit.get("text") or ""
    if "\t" in text or text.count("  ") >= 3:
        return False
    return True


def _has_box(unit: dict) -> bool:
    return len(unit.get("bbox") or []) >= 4


def _column_gaps(unit: dict) -> tuple[float, float, float]:
    """(space before the text, space after it, column width) in points for a PDF line."""
    left, right = unit.get("column") or (0.0, float(unit.get("page_width") or 612))
    return unit["bbox"][0] - left, right - unit["bbox"][2], max(1.0, right - left)


def _unit_font_pt(unit: dict) -> float:
    size = unit.get("dominant_size")
    if size:
        return float(size)
    for span in unit.get("spans") or []:
        if span.get("size"):
            return float(span["size"])
    return 11.0


def _pdf_typical_gaps(units: list[dict]) -> dict[int, float]:
    by_page: dict[int, list[float]] = defaultdict(list)
    previous = None
    for unit in units:
        if not (_has_box(unit) and _is_prose_body(unit)):
            continue
        if previous is not None and previous["page_index"] == unit["page_index"]:
            gap = unit["bbox"][1] - previous["bbox"][1]
            if gap > 0:
                by_page[unit["page_index"]].append(gap)
        previous = unit
    return {page: sorted(gaps)[len(gaps) // 2] for page, gaps in by_page.items() if gaps}


def _line_looks_like_paragraph_end(text: str) -> bool:
    """True when a line ends like a finished sentence / citation (not mid-wrap wording).

    End-of-line punctuation is only a cue. A trailing period after a short or
    numeric token (relative to other words on the same line) is treated as a
    false end — abbreviations, decimals, ``et al.`` — with no fixed word lists.

    A trailing bibliographic marker (``[n]`` / ``(Author, year)``) still ends the
    clause even when an abbreviation period appears earlier on the same line.
    """
    raw = " ".join(str(text or "").split()).strip()
    if not raw:
        return False
    # Citation markers at EOL terminate the clause on their own (IEEE ``[1]``,
    # APA ``(Name, 2021)``), including after ``et al.``.
    if re.search(r"(?:\[[^\]]{1,12}\]|\([^)]{3,80}\))\s*$", raw):
        return True
    # Sentence end, optional closing quotes/brackets.
    match = re.search(
        r"([.?!])[\"'`”’)\]]*\s*$",
        raw,
    )
    if not match:
        return False
    before = raw[: match.start(1)]
    token_m = re.search(r"([A-Za-z0-9]+)\s*$", before)
    if not token_m:
        return True
    token = token_m.group(1)
    if re.fullmatch(r"\d+", token):
        return False
    # Abbreviation-like false end: token before '.' is short vs this line's own
    # prior words (e.g. ``al.``, ``eg.``). Ordinary last words stay ends.
    if match.group(1) == "." and token.isalpha():
        alpha_tokens = re.findall(r"[A-Za-z]+", before)
        if len(alpha_tokens) >= 2:
            prior_lengths = sorted(len(t) for t in alpha_tokens[:-1])
            median_len = prior_lengths[len(prior_lengths) // 2]
            if median_len > 0 and len(token) * 2 <= median_len:
                return False
    return True


def _line_ink_width(unit: dict) -> float | None:
    if not _has_box(unit):
        return None
    width = float(unit["bbox"][2]) - float(unit["bbox"][0])
    return width if width > 0 else None


def _body_line_width_stats(units: list[dict]) -> dict[str, float | None]:
    """Document-derived ink-width median / MAD for shortness checks (no fixed pt)."""
    widths: list[float] = []
    for unit in units:
        if not _is_prose_body(unit):
            continue
        if not (unit.get("text") or "").strip():
            continue
        width = _line_ink_width(unit)
        if width is not None:
            widths.append(width)
    if not widths:
        return {"median": None, "mad": None}
    ordered = sorted(widths)
    mid = len(ordered) // 2
    median = (
        float(ordered[mid])
        if len(ordered) % 2
        else 0.5 * (float(ordered[mid - 1]) + float(ordered[mid]))
    )
    deviations = sorted(abs(w - median) for w in ordered)
    dmid = len(deviations) // 2
    mad = (
        float(deviations[dmid])
        if len(deviations) % 2
        else 0.5 * (float(deviations[dmid - 1]) + float(deviations[dmid]))
    )
    return {"median": median, "mad": mad}


def _line_is_visibly_short(unit: dict, width_stats: dict | None) -> bool:
    """True when ink width is below the document band and the line leaves a right gap.

    Flush-right / right-packed lines often have smaller ink width than flush-left
    peers; without a trailing gap they are not left-aligned paragraph tails.
    """
    if not width_stats:
        return False
    median = width_stats.get("median")
    mad = width_stats.get("mad")
    width = _line_ink_width(unit)
    if median is None or mad is None or width is None:
        return False
    if float(mad) <= 0:
        return False
    if width > float(median) - float(mad):
        return False
    _left_gap, right_gap, span = _column_gaps(unit)
    tol = _alignment_geom_tol(_dominant_size(unit) or _unit_font_pt(unit), span)
    # Reaches the right edge (full measure or right-packed) → not a left short tail.
    if right_gap <= max(3.0 * tol, 0.08 * span):
        return False
    return True


def _line_is_right_packed_tail(unit: dict, width_stats: dict | None) -> bool:
    """True when ink is clearly short, flush-right, and clearly inset on the left.

    That geometry is the normal last line of a right-aligned paragraph. It must
    count as finished so the next differently placed block can start — left-gap
    shortness alone excludes flush-right lines on purpose.

    Near-median flush-right rows are common mid-paragraph in right-aligned
    blocks; require a clearer shortfall than ``median - mad`` so those rows are
    not treated as paragraph tails.
    """
    if not width_stats or not _has_box(unit):
        return False
    median = width_stats.get("median")
    mad = width_stats.get("mad")
    width = _line_ink_width(unit)
    if median is None or mad is None or width is None:
        return False
    if float(mad) <= 0:
        return False
    short_band = float(median) - max(float(mad), 0.12 * float(median))
    if width > short_band:
        return False
    left_gap, right_gap, span = _column_gaps(unit)
    tol = _alignment_geom_tol(_dominant_size(unit) or _unit_font_pt(unit), span)
    if right_gap > tol:
        return False
    if left_gap <= max(2.0 * tol, 0.08 * span):
        return False
    return True


def _line_is_near_full_ambiguous(unit: dict) -> bool:
    """True when both edges are near the column — weak left/justify/right-body cue."""
    if not _has_box(unit):
        return False
    left_gap, right_gap, span = _column_gaps(unit)
    tol = _alignment_geom_tol(_dominant_size(unit) or _unit_font_pt(unit), span)
    edge = max(2.0 * tol, 0.08 * span)
    return left_gap <= edge and right_gap <= edge


def _line_looks_finished(unit: dict, width_stats: dict | None = None) -> bool:
    """Previous line looks finished: sentence/citation end, left short, or right-packed tail."""
    if _line_looks_like_paragraph_end(unit.get("text") or ""):
        return True
    if _line_is_visibly_short(unit, width_stats):
        return True
    return _line_is_right_packed_tail(unit, width_stats)


def _line_placement_signature(unit: dict) -> str | None:
    """Weak left/center/right placement for one line from its own column geometry.

    Uses only this unit's bbox + column (Rule #1). ``None`` means ambiguous —
    never invent a break or highlight split from weak evidence. Does not encode
    any expected mechanics rule.
    """
    if not _has_box(unit):
        return None
    column = unit.get("column")
    if not column or len(column) < 2:
        width = float(unit.get("page_width") or 612)
        column = (0.0, width)
    return _pdf_alignment(
        unit["bbox"],
        (float(column[0]), float(column[1])),
        font_size=_dominant_size(unit) or _unit_font_pt(unit),
    )


def _placement_segment_break(
    previous: dict,
    unit: dict,
    nxt: dict | None = None,
    *,
    width_stats: dict | None = None,
    prior: dict | None = None,
) -> bool:
    """Confirmed left/center/right placement break for scoring and highlights.

    A one-line placement flip never breaks. Break when the previous line looks
    finished (sentence end or document-short), the new placement persists onto
    the following line, or this is a terminal boundary after an established
    previous placement (no following line to confirm persistence). Returning to
    the placement that already preceded a one-line flip is not persistence.
    """
    prev_placement = _line_placement_signature(previous)
    curr_placement = _line_placement_signature(unit)
    if (
        prev_placement not in {"left", "center", "right"}
        or curr_placement not in {"left", "center", "right"}
        or prev_placement == curr_placement
    ):
        return False

    def _flip_recovery() -> bool:
        """True when curr resumes prior placement after a one-line mid-wrap flip."""
        if nxt is None or prior is None:
            return False
        if _line_placement_signature(nxt) != curr_placement:
            return False
        if _line_placement_signature(prior) != curr_placement:
            return False
        # Near-full "left" rows around a clear right/center line are often body
        # rows of that right/center block — not a left-paragraph flip recovery.
        if (
            curr_placement == "left"
            and prev_placement in {"right", "center"}
            and (
                _line_is_near_full_ambiguous(prior)
                or _line_is_near_full_ambiguous(unit)
            )
        ):
            return False
        return True

    text_finished = _line_looks_like_paragraph_end(previous.get("text") or "")
    if text_finished:
        return True
    if _line_is_visibly_short(previous, width_stats) or _line_is_right_packed_tail(
        previous, width_stats
    ):
        # Geometry-only "finished" still yields to true one-line flip recovery.
        if _flip_recovery():
            return False
        return True
    if nxt is not None and _line_placement_signature(nxt) == curr_placement:
        if _flip_recovery():
            return False
        return True
    # End of the contiguous unit list: an established prior placement means the
    # current line starts a new segment (e.g. right block then a final center).
    if nxt is None:
        prior_placement = _line_placement_signature(prior) if prior is not None else None
        if prior is None or prior_placement in {None, prev_placement}:
            return True
    return False


def _next_prose_body_unit(units: list[dict], start_index: int) -> dict | None:
    """Next contiguous prose body line after ``start_index``, or None if interrupted."""
    for index in range(start_index, len(units)):
        candidate = units[index]
        if candidate.get("role") == "pagination" or (candidate.get("source") or "body") in {
            "header",
            "footer",
        }:
            continue
        text = (candidate.get("text") or "").strip()
        if not text or not _is_prose_body(candidate):
            return None
        return candidate
    return None


def _starts_paragraph(
    unit: dict,
    previous: dict,
    typical_gaps: dict[int, float],
    nxt: dict | None = None,
    width_stats: dict | None = None,
    prior: dict | None = None,
) -> bool:
    if unit.get("paragraph_index") is not None and previous.get("paragraph_index") is not None:
        return unit["paragraph_index"] != previous["paragraph_index"]
    if unit.get("soft_wrap_continuation"):
        return False
    if not (_has_box(unit) and _has_box(previous)):
        return len((previous.get("text") or "").strip()) < 40
    left_gap, right_gap, span = _column_gaps(unit)
    prev_left_gap, prev_right_gap, prev_span = _column_gaps(previous)
    size = _dominant_size(unit)
    tol = _alignment_geom_tol(size, span)
    prev_tol = _alignment_geom_tol(_dominant_size(previous), prev_span)
    centered = (
        abs(left_gap - right_gap) <= tol
        and min(left_gap, right_gap) > max(2.0 * tol, 0.08 * span)
    )
    # Placement changes only when confirmed (finished previous line or persistent
    # new placement). Never on a one-line flip mid-wrap.
    placement_break = _placement_segment_break(
        previous, unit, nxt, width_stats=width_stats, prior=prior
    )
    # Real first-line indents are ~0.3"+. A 9pt nudge is normal PDF wrap jitter and
    # must not open a new paragraph (that false-flags mid-paragraph indent).
    deep_left = left_gap > max(18.0, 0.28 * PT_PER_INCH)
    # Modest first-line indent band from this column (Rule #1). Farther left insets
    # are right-packed shorts, not body first-line indents.
    max_first_indent = max(0.75 * PT_PER_INCH, 0.22 * span)
    prev_short = prev_right_gap > max(3.0 * prev_tol, 0.12 * prev_span)
    prev_at_body_left = prev_left_gap <= max(prev_tol, 0.08 * prev_span)
    prev_ended = _line_looks_like_paragraph_end(previous.get("text") or "")
    # Do NOT start a paragraph from deep_left alone — PDF left-edge jitter mid-line
    # (e.g. "correction…") was shredding real body paragraphs into single-line shards.
    indented = False
    # Justified/left body: previous row ended short on the body left edge, and this
    # line opens with a first-line indent (right-flush when justified).
    if (
        prev_short
        and prev_at_body_left
        and deep_left
        and left_gap <= max_first_indent
        and not centered
    ):
        indented = True
    # Full-width previous line that still ends a sentence/citation, then a real indent.
    elif (
        prev_ended
        and deep_left
        and left_gap <= max_first_indent
        and not centered
        and left_gap > max(0.35 * PT_PER_INCH, 0.05 * span)
    ):
        indented = True
    # Short previous sentence at the body left, next line flush (some paras omit indent).
    elif prev_short and prev_at_body_left and prev_ended and not centered:
        indented = True
    typical = typical_gaps.get(unit["page_index"])
    gap = unit["bbox"][1] - previous["bbox"][1] if unit["page_index"] == previous["page_index"] else None
    # Blank-line / section gaps only. ~1.3× median often is just looser body leading on
    # the same page (Rule #1: derive from page pitch, do not treat mild stretch as a break).
    size_pt = float(size or 12.0) or 12.0
    large_gap = bool(
        typical
        and gap is not None
        and gap > max(1.55 * float(typical), float(typical) + 0.55 * size_pt)
    )
    if unit["page_index"] != previous["page_index"]:
        # Soft wraps across a page break sit at the body edge; only a real indent starts a para.
        return indented or placement_break
    if indented or large_gap or placement_break:
        return True
    return False


def _prose_paragraphs(units: list[dict]) -> list[list[dict]]:
    """Body-text paragraphs, built the same way for Word files and PDFs."""
    typical_gaps = _pdf_typical_gaps(units)
    width_stats = _body_line_width_stats(units)
    paragraphs: list[list[dict]] = []
    current: list[dict] = []
    for index, unit in enumerate(units):
        text = (unit.get("text") or "").strip()
        if unit.get("role") == "pagination" or (unit.get("source") or "body") in {"header", "footer"}:
            continue
        if not text or not _is_prose_body(unit):
            if current:
                paragraphs.append(current)
                current = []
            continue
        nxt = _next_prose_body_unit(units, index + 1)
        prior = current[-2] if len(current) >= 2 else None
        if current and _starts_paragraph(
            unit,
            current[-1],
            typical_gaps,
            nxt=nxt,
            width_stats=width_stats,
            prior=prior,
        ):
            paragraphs.append(current)
            current = []
        current.append(unit)
    if current:
        paragraphs.append(current)
    return paragraphs


# Word multiples the checker compares against. PDF gap math often lands a little
# off these (1.5 is commonly measured as about 1.64, and sometimes ~1.88).
_SPACING_STANDARDS = (1.0, 1.15, 1.5, 2.0, 2.5, 3.0)


def _spacing_matches(actual: float, expected: float) -> bool:
    """True when a measured multiple is the spacing the mechanics require.

    A reading within 0.12 already matches. A slightly noisier reading matches
    when it sits on the same standard multiple as the requirement (1.64 → 1.5).

    PDF gap/font math also tends to inflate multiples upward (1.5 → ~1.88). Those
    still match the required standard when they stay clearly below the next higher
    standard and within a relative upward band — without treating real double
    spacing as 1.5.
    """
    if abs(actual - expected) <= 0.12:
        return True
    nearest = min(_SPACING_STANDARDS, key=lambda standard: (abs(actual - standard), standard))
    if abs(actual - nearest) <= 0.16 and abs(nearest - expected) <= 0.05:
        return True
    # Upward measurement bias only: do not widen downward (1.15 must not pass as 1.5).
    if actual <= expected:
        return False
    higher = [standard for standard in _SPACING_STANDARDS if standard > expected + 0.05]
    next_up = min(higher) if higher else expected + 1.0
    # Stay out of the next standard's direct match band (≤0.12 below next_up).
    if actual > next_up - 0.12:
        return False
    return (actual - expected) / max(expected, 0.5) <= 0.30


def _allowed_line_spacings(rules: dict) -> list[float]:
    """Primary spacing plus any additional multiples named in the mechanics guide."""
    values: list[float] = []
    for raw in list(rules.get("line_spacings") or []) + [rules.get("line_spacing")]:
        if raw is None or rule_unset(raw):
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if number not in values:
            values.append(number)
    return values


def _pdf_spacing_multiple(unit: dict, below: dict, *, allow_large: bool = False) -> float | None:
    """Estimate a Word-style line-spacing multiple from consecutive PDF line boxes.

    Uses font×1.15 (CSS/Word-like single) as the primary divisor. When an
    under-reported face size would inflate the multiple, also consider the ink
    box height and a plain font-size divisor, then keep the reading closest to a
    standard multiple.

    When ``allow_large`` is set, oversized gaps (after tables/figures or blank
    bands) still return a multiple so they can be flagged instead of skipped.
    """
    if not (_has_box(unit) and _has_box(below)):
        return None
    gap = float(below["bbox"][1]) - float(unit["bbox"][1])
    if gap <= 0:
        return None
    font = max(6.0, _unit_font_pt(unit))
    box_h = max(0.0, float(unit["bbox"][3]) - float(unit["bbox"][1]))
    candidates = [
        gap / (font * LINE_HEIGHT_FACTOR),
        gap / font,
    ]
    if box_h >= 6.0:
        candidates.append(gap / max(box_h, font * 0.85))
    upper = 12.0 if allow_large else 3.2
    scored: list[tuple[float, float]] = []
    for ratio in candidates:
        if not (0.6 <= ratio <= upper):
            continue
        nearest = min(_SPACING_STANDARDS, key=lambda standard: abs(ratio - standard))
        scored.append((abs(ratio - nearest), ratio))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1]))
    return round(min(scored[0][1], 9.0), 2)


def _is_title_page_unit(unit: dict) -> bool:
    """True for cover/title-page lines (role or mark from ``_mark_title_page``)."""
    if unit.get("title_page_text"):
        return True
    return (unit.get("role") or "") == "title_page"


def _spacing_looks_like_table_text(unit: dict) -> bool:
    """Table-marked units plus geometric row lookalikes from indent detection."""
    if _is_table_unit(unit):
        return True
    try:
        from app.indent_check import _looks_like_table_row

        return bool(_looks_like_table_row(unit))
    except Exception:
        return False


def _spacing_pair_skippable(unit: dict, below: dict) -> bool:
    """True when a consecutive pair should not count as body line spacing."""
    if (unit.get("page_index") != below.get("page_index")):
        return True
    # Title/cover pages use decorative leading — never body line-spacing units.
    if _is_title_page_unit(unit) or _is_title_page_unit(below):
        return True
    # WHY: any table cell (not only table↔table pairs) must stay out of body spacing.
    # Previously only both-table pairs were skipped, so unmarked/wrapped cells still
    # produced line-spacing false positives.
    if _spacing_looks_like_table_text(unit) or _spacing_looks_like_table_text(below):
        return True
    # Pure drawings / empty figure boxes have no typographic leading.
    if unit.get("has_drawing") and not (unit.get("text") or "").strip():
        return True
    if below.get("has_drawing") and not (below.get("text") or "").strip():
        return True
    return False


def _merge_spacing_object_boxes(boxes: list[list[float]]) -> list[list[float]]:
    """Union overlapping or touching object boxes so cell fragments form one region."""
    if not boxes:
        return []
    ordered = [list(box) for box in sorted(boxes, key=lambda item: (item[1], item[0], item[3], item[2]))]
    merged: list[list[float]] = []
    for box in ordered:
        if not merged:
            merged.append(box)
            continue
        prev = merged[-1]
        # Touching / overlapping in both axes (0.5pt float slack from existing pair math).
        horiz = not (box[2] < prev[0] - 0.5 or box[0] > prev[2] + 0.5)
        vert = not (box[3] < prev[1] - 0.5 or box[1] > prev[3] + 0.5)
        if horiz and vert:
            prev[0] = min(prev[0], box[0])
            prev[1] = min(prev[1], box[1])
            prev[2] = max(prev[2], box[2])
            prev[3] = max(prev[3], box[3])
            continue
        merged.append(box)
    # Second pass: earlier fragments may only touch after later unions grow.
    changed = True
    while changed and len(merged) > 1:
        changed = False
        next_merged: list[list[float]] = []
        for box in merged:
            if not next_merged:
                next_merged.append(box)
                continue
            hit = False
            for prev in next_merged:
                horiz = not (box[2] < prev[0] - 0.5 or box[0] > prev[2] + 0.5)
                vert = not (box[3] < prev[1] - 0.5 or box[1] > prev[3] + 0.5)
                if horiz and vert:
                    prev[0] = min(prev[0], box[0])
                    prev[1] = min(prev[1], box[1])
                    prev[2] = max(prev[2], box[2])
                    prev[3] = max(prev[3], box[3])
                    hit = True
                    changed = True
                    break
            if not hit:
                next_merged.append(box)
        merged = next_merged
    return merged


def _spacing_boundary_objects(units: list[dict], page: int) -> list[list[float]]:
    """Image / drawing / table bboxes on a page that break text-line spacing pairs.

    Built from the PDF's own extracted structure (``has_drawing`` images/drawings
    and table-marked cells). Page-sized frames are ignored so they do not wipe
    every pair on the page. RULE #1: geometry only — no sample literals.
    """
    objects: list[list[float]] = []
    page_w = 612.0
    page_h = 792.0
    for unit in units:
        if int(unit.get("page_index") or 0) != page or not _has_box(unit):
            continue
        page_w = float(unit.get("page_width") or page_w) or page_w
        page_h = float(unit.get("page_height") or page_h) or page_h
        box = [float(v) for v in unit["bbox"][:4]]
        width = max(0.0, box[2] - box[0])
        height = max(0.0, box[3] - box[1])
        area = width * height
        page_area = max(1.0, page_w * page_h)
        # Ignore page-engulfing frames (same guard as table promotion).
        if area >= 0.55 * page_area or width >= 0.92 * page_w:
            continue
        is_object = bool(unit.get("has_drawing") and not (unit.get("text") or "").strip())
        is_table = _is_table_unit(unit)
        if not (is_object or is_table):
            continue
        objects.append(box)
    return _merge_spacing_object_boxes(objects)


def _spacing_object_between_lines(unit: dict, below: dict, objects: list[list[float]]) -> bool:
    """True when an object bbox sits in the vertical gap between two text lines."""
    if not objects or not _has_box(unit) or not _has_box(below):
        return False
    upper = [float(v) for v in unit["bbox"][:4]]
    lower = [float(v) for v in below["bbox"][:4]]
    gap_top = upper[3]
    gap_bottom = lower[1]
    if gap_bottom <= gap_top + 0.5:
        return False
    for box in objects:
        # Vertical: object intersects the open band between the lines.
        if box[3] <= gap_top or box[1] >= gap_bottom:
            continue
        # Horizontal: object shares the text column (side ornaments stay out).
        if box[2] <= min(upper[0], lower[0]) or box[0] >= max(upper[2], lower[2]):
            continue
        return True
    return False


def _text_inside_spacing_object(unit: dict, objects: list[list[float]]) -> bool:
    """True when this text line's box lies inside a table/figure/drawing region."""
    if not objects or not _has_box(unit):
        return False
    box = [float(v) for v in unit["bbox"][:4]]
    cx = 0.5 * (box[0] + box[2])
    cy = 0.5 * (box[1] + box[3])
    for obj in objects:
        if obj[0] <= cx <= obj[2] and obj[1] <= cy <= obj[3]:
            return True
        # Majority-area containment (center can sit on a cell border).
        overlap_w = max(0.0, min(box[2], obj[2]) - max(box[0], obj[0]))
        overlap_h = max(0.0, min(box[3], obj[3]) - max(box[1], obj[1]))
        line_area = max(1e-6, (box[2] - box[0]) * (box[3] - box[1]))
        if (overlap_w * overlap_h) / line_area >= 0.5:
            return True
    return False


def _is_spacing_caption_or_title(unit: dict) -> bool:
    """Figure/table captions and titles are not body line-spacing units."""
    if (unit.get("role") or "") == "caption":
        return True
    text = (unit.get("text") or "").strip()
    if not text:
        return False
    if _is_caption_prose_reference(text):
        return False
    return bool(FIGURE_CAPTION_RE.match(text) or TABLE_CAPTION_RE.match(text))


def _spacing_caption_adjacent_to_object(
    unit: dict,
    objects: list[list[float]],
    page_text_units: list[dict],
) -> bool:
    """True when a caption/title is the nearest text above or below a page object.

    Structural neighbor only: same column as the object, and no other text line
    on the page sits between the caption and that object.
    """
    if not objects or not _has_box(unit) or not _is_spacing_caption_or_title(unit):
        return False
    box = [float(v) for v in unit["bbox"][:4]]
    for obj in objects:
        if box[2] <= obj[0] or box[0] >= obj[2]:
            continue
        # Overlapping the object vertically counts as attached.
        if not (box[3] <= obj[1] or box[1] >= obj[3]):
            return True
        below = box[1] >= obj[3] - 0.5
        above = box[3] <= obj[1] + 0.5
        if not (below or above):
            continue
        blocked = False
        for other in page_text_units:
            if other is unit or not _has_box(other):
                continue
            other_box = [float(v) for v in other["bbox"][:4]]
            if other_box[2] <= obj[0] or other_box[0] >= obj[2]:
                continue
            if below and obj[3] < other_box[1] < box[1]:
                blocked = True
                break
            if above and box[3] < other_box[1] < obj[1]:
                blocked = True
                break
        if not blocked:
            return True
    return False


def _looks_like_post_object_paragraph_text(text: str) -> bool:
    """True for body openers under a table/figure (including 'Table N presents…').

    Intentionally narrow: short Title Case labels must NOT match, or table-growth
    refusal leaves them as body and the existing section-title path marks Heading N
    (collateral FPs). Only narrative / sentence-like under-object prose qualifies.
    """
    value = " ".join(str(text or "").split()).strip()
    if not value:
        return False
    # "Table 11 presents…" / "Figure 3 shows…" — body, not caption/table chrome.
    if _is_caption_prose_reference(value):
        return True
    words = value.split()
    # Sentence body only — never bare Title Case section labels.
    if len(words) >= 6 and SENTENCE_END_RE.search(value):
        return True
    if len(words) >= 12 and ("," in value or len(value) >= 80):
        return True
    return False


def _refuse_table_growth_for_prose(unit: dict) -> bool:
    """True when under-object narrative body must stay body (not table growth).

    Does not blanket-keep mid-width Title Case lines as body — that leaked into
    heading detection. Scope: post-object paragraph checks only.
    """
    text = (unit.get("text") or "").strip()
    if not text or not _has_box(unit):
        return False
    return _is_caption_prose_reference(text) or _looks_like_post_object_paragraph_text(text)


def _visible_object_content_bottom(
    obj: list[float],
    units: list[dict],
    page: int,
) -> float | None:
    """Bottom of visible ink inside ``obj`` (text/drawings), not padded frame whitespace.

    Returns None when the visible edge cannot be derived confidently.
    Body prose and 'Table N presents…' lines are never treated as object ink —
    padded frames that swallow the gap would otherwise zero the measurement.

    Marked table/figure cells always count (including sentence-like description
    cells). Incomplete header rules alone must not win over lower cell ink —
    that inflated object→paragraph gaps into double-digit "line spacing".
    """
    drawing_bottoms: list[float] = []
    cell_bottoms: list[float] = []
    for unit in units:
        if int(unit.get("page_index") or 0) != page or not _has_box(unit):
            continue
        box = [float(v) for v in unit["bbox"][:4]]
        # Require horizontal overlap with the object column.
        if box[2] <= obj[0] or box[0] >= obj[2]:
            continue
        # Vertically intersect the object band (with slight slack).
        if box[3] < obj[1] - 0.5 or box[1] > obj[3] + 0.5:
            continue
        text = (unit.get("text") or "").strip()
        is_drawing = bool(unit.get("has_drawing") and not text)
        if is_drawing:
            drawing_bottoms.append(box[3])
            continue
        if not text:
            continue
        # Marked cells always define ink — even long description sentences.
        marked_cell = _is_table_unit(unit) or (unit.get("role") or "") in {"table", "figure"}
        if marked_cell:
            cell_bottoms.append(box[3])
            continue
        # Deep interior (clearly above the frame floor) counts even when the
        # cell text looks sentence-like; under-table body swallowed by padding
        # sits near obj[3] and is excluded here.
        if _text_inside_spacing_object(unit, [obj]):
            line_h = max(6.0, float(box[3]) - float(box[1]))
            if float(box[3]) <= float(obj[3]) - 0.75 * line_h:
                cell_bottoms.append(box[3])
                continue
        # Never let under-table body (or narrative Table/Figure refs) define ink bottom.
        if _is_caption_prose_reference(text) or _looks_like_post_object_paragraph_text(text):
            continue
        if _text_inside_spacing_object(unit, [obj]):
            cell_bottoms.append(box[3])
    # Lowest edge from drawings or cells — not drawings-only.
    bottoms = drawing_bottoms + cell_bottoms
    if bottoms:
        return max(bottoms)
    return None


def _object_gap_anchor_bottom(
    obj: list[float],
    units: list[dict],
    page: int,
) -> tuple[float | None, dict | None, str]:
    """Bottom edge for object→paragraph gap: caption below object, else visible ink.

    Returns (bottom_y, anchor_unit_or_none, status) where status is
    ``ok`` / ``uncertain``.
    """
    # Caption below the object (same column) becomes the gap start as a text edge.
    # Narrative "Table N presents…" is body, never a caption anchor.
    caption_below: list[dict] = []
    for unit in units:
        if int(unit.get("page_index") or 0) != page or not _has_box(unit):
            continue
        text = (unit.get("text") or "").strip()
        if _is_caption_prose_reference(text):
            continue
        if (unit.get("role") or "") != "caption":
            continue
        box = [float(v) for v in unit["bbox"][:4]]
        if box[2] <= obj[0] or box[0] >= obj[2]:
            continue
        if box[1] >= obj[3] - 0.5:
            caption_below.append(unit)
    if caption_below:
        # Use the caption baseline (bbox top) so the gap matches text-pair math
        # (below_top − caption_top), not caption-bottom padding into the next line.
        caption_below.sort(key=lambda item: float(item["bbox"][1]))
        last = caption_below[-1]
        return float(last["bbox"][1]), last, "ok"

    ink_bottom = _visible_object_content_bottom(obj, units, page)
    if ink_bottom is None:
        return None, None, "uncertain"
    # Prefer ink over padded structural bottom (ignore empty whitespace under cells).
    return ink_bottom, None, "ok"


def _first_prose_line_below_object(
    obj: list[float],
    units: list[dict],
    page: int,
    *,
    after_y: float,
    page_objects: list[list[float]] | None = None,
) -> dict | None:
    """First real body paragraph line below an object (same page/column).

    Accepts ordinary body and narrative Table/Figure references. Rejects true
    captions, cell chrome, and ink still inside the object band. Used so object
    →paragraph spacing/indent/alignment are not silently dropped when growth
    briefly marks under-table prose as table-like.
    """
    # Any table/figure region on the page — not only the current object — so a
    # cell under a header frame is never treated as the paragraph below.
    blockers = list(page_objects) if page_objects else [obj]
    if obj not in blockers and list(obj) not in blockers:
        blockers = [obj, *blockers]
    candidates: list[dict] = []
    for unit in units:
        if int(unit.get("page_index") or 0) != page or not _has_box(unit):
            continue
        text = (unit.get("text") or "").strip()
        if not text:
            continue
        if _is_title_page_unit(unit):
            continue
        role = str(unit.get("role") or "body")
        if role in {"pagination", "figure", "empty", "toc"}:
            continue
        if unit.get("has_drawing") and not text:
            continue
        box = [float(v) for v in unit["bbox"][:4]]
        if box[2] <= obj[0] or box[0] >= obj[2]:
            continue
        if box[1] <= after_y + 0.5:
            continue
        prose_like = _is_caption_prose_reference(text) or _looks_like_post_object_paragraph_text(text)
        # Still inside any object on the page → cell / label, not body below.
        if _text_inside_spacing_object(unit, blockers):
            if not prose_like:
                continue
            # Prose whose center sits inside a padded frame can still be the target
            # when it starts at/after the ink bottom (after_y).
            if box[1] < after_y + 0.5:
                continue
        # Spacing/indent under objects target body prose only — never Heading N lines.
        if role.startswith("heading"):
            continue
        if role == "caption" and not prose_like:
            continue
        if role in {"table", "figure"} and not prose_like:
            continue
        if (
            (_is_table_unit(unit) or _spacing_looks_like_table_text(unit))
            and not prose_like
        ):
            continue
        if role not in {"body", "uncertain", "caption", "table"} and not prose_like:
            continue
        candidates.append(unit)
    if not candidates:
        return None

    def _rank(item: dict) -> tuple:
        text = (item.get("text") or "").strip()
        prose = 1 if (
            _is_caption_prose_reference(text) or _looks_like_post_object_paragraph_text(text)
        ) else 0
        width = float(item["bbox"][2]) - float(item["bbox"][0])
        return (float(item["bbox"][1]), -prose, -width, float(item["bbox"][0]))

    candidates.sort(key=_rank)
    return candidates[0]


def _first_body_line_below_object(
    obj: list[float],
    units: list[dict],
    page: int,
    *,
    after_y: float,
) -> dict | None:
    """Backward-compatible alias for ``_first_prose_line_below_object``."""
    return _first_prose_line_below_object(obj, units, page, after_y=after_y)


def _substantial_objects_for_paragraph_gap(
    units: list[dict],
    page: int,
    objects: list[list[float]],
) -> list[list[float]]:
    """Keep drawings and tall table regions; drop single-cell / thin rule stubs.

    A lone ``table_row`` line is not a reliable object edge for paragraph-gap
    measurement (padding and cell chrome dominate). Rule #1: height floor from
    the page's own text line height.
    """
    heights = [
        max(0.0, float(unit["bbox"][3]) - float(unit["bbox"][1]))
        for unit in units
        if int(unit.get("page_index") or 0) == page
        and _has_box(unit)
        and (unit.get("text") or "").strip()
    ]
    heights.sort()
    text_h = heights[len(heights) // 2] if heights else 12.0
    min_h = max(2.0 * text_h, 20.0)
    drawing_boxes = {
        tuple(float(v) for v in unit["bbox"][:4])
        for unit in units
        if int(unit.get("page_index") or 0) == page
        and _has_box(unit)
        and unit.get("has_drawing")
        and not (unit.get("text") or "").strip()
    }
    kept: list[list[float]] = []
    for obj in objects:
        height = max(0.0, obj[3] - obj[1])
        if height >= min_h:
            kept.append(obj)
            continue
        key = (obj[0], obj[1], obj[2], obj[3])
        if key in drawing_boxes or any(
            abs(key[0] - d[0]) <= 0.5
            and abs(key[1] - d[1]) <= 0.5
            and abs(key[2] - d[2]) <= 0.5
            and abs(key[3] - d[3]) <= 0.5
            for d in drawing_boxes
        ):
            kept.append(obj)
    return kept


def _check_object_to_paragraph_spacing(
    units: list[dict],
    page: int,
    objects: list[list[float]],
    allowed: list[float],
    primary: float,
    stats: CategoryStats,
    collector: IssueCollector,
) -> None:
    """Measure object→first-body gap; flag only when clearly larger than rule + tolerance."""
    objects = _substantial_objects_for_paragraph_gap(units, page, objects)
    if not objects:
        return
    # Stable top-to-bottom so split/stacked objects each get a chance.
    ordered = sorted(objects, key=lambda box: (box[1], box[0], box[3], box[2]))
    for obj in ordered:
        bottom, anchor, status = _object_gap_anchor_bottom(obj, units, page)
        if status != "ok" or bottom is None:
            stats.observe_undetermined(1)
            continue
        below = _first_prose_line_below_object(
            obj, units, page, after_y=bottom, page_objects=ordered
        )
        if below is None:
            # No body under the object on this page/column (split table) → no unit.
            continue
        # Table / figure chrome must never host the line-spacing finding.
        if _is_table_unit(below) or _spacing_looks_like_table_text(below):
            continue
        if _text_inside_spacing_object(below, ordered):
            continue
        # Another object between the anchor and the body line → not this object's gap.
        gap_top = bottom
        gap_bottom = float(below["bbox"][1])
        if gap_bottom <= gap_top + 0.5:
            stats.observe_undetermined(1)
            continue
        blocked = False
        for other in ordered:
            if other is obj:
                continue
            if other[3] <= gap_top or other[1] >= gap_bottom:
                continue
            if other[2] <= max(obj[0], float(below["bbox"][0])) or other[0] >= min(
                obj[2], float(below["bbox"][2])
            ):
                continue
            blocked = True
            break
        if blocked:
            continue
        gap = gap_bottom - gap_top
        font = max(6.0, _unit_font_pt(below if anchor is None else anchor))
        single = font * LINE_HEIGHT_FACTOR
        if single <= 0:
            stats.observe_undetermined(1)
            continue
        measured = gap / single
        # Conservative: never flag a gap smaller than / matching the rule band.
        if any(_spacing_matches(measured, value) for value in allowed):
            stats.observe(True)
            continue
        if measured < primary:
            # Undersized object padding is unreliable — record as not evaluated.
            stats.observe_undetermined(1)
            continue
        # Only oversised gaps become findings.
        loc_unit = below
        _observe_spacing(loc_unit, measured, primary, stats, collector)


def _check_spacing(units: list[dict], rules: dict, stats: CategoryStats, collector: IssueCollector) -> None:
    allowed = _allowed_line_spacings(rules)
    if not allowed:
        # Blank / IGNORE / missing line spacing: not scored (0 units, leave applicable False).
        return
    stats.applicable = True
    primary = allowed[0]
    # Cover/title pages (PaperPilot page 1, school covers, …) are not body spacing.
    cover_pages = {
        page
        for page in {int(unit.get("page_index") or 0) for unit in units}
        if _is_title_or_cover_page(units, page)
    }

    # DOCX / formatted units: every visual line that carries an explicit spacing
    # value — including blank lines that create large gaps on the page.
    # Manuscript uploads are PDF-only — leave this path unchanged.
    formatted_units = [
        unit
        for unit in units
        if (unit.get("formatting") or {}).get("line_spacing") is not None
        and (unit.get("source") or "body") not in {"header", "footer"}
        and (unit.get("role") or "body") != "pagination"
        and not _is_title_page_unit(unit)
        and int(unit.get("page_index") or 0) not in cover_pages
        and not (unit.get("table_row") or unit.get("source") == "table")
    ]
    if formatted_units:
        for unit in formatted_units:
            measured = float((unit.get("formatting") or {})["line_spacing"])
            if any(_spacing_matches(measured, value) for value in allowed):
                stats.observe(True)
            else:
                _observe_spacing(unit, measured, primary, stats, collector)
        return

    # PDF: consecutive text lines per page. Figures/images/tables are boundaries —
    # never measure across an object (that counted the object's height as leading).
    # Text inside an object and object captions/titles are excluded.
    by_page: dict[int, list[dict]] = defaultdict(list)
    objects_by_page: dict[int, list[list[float]]] = {}
    page_text_candidates: dict[int, list[dict]] = defaultdict(list)
    # Same geometric table membership indent uses — catches unmarked borderless cells.
    try:
        from app.indent_check import _mark_indent_table_units

        spacing_table_ids = _mark_indent_table_units(units)
    except Exception:
        spacing_table_ids = set()
    spacing_table_refs = {
        id(units[index]) for index in spacing_table_ids if 0 <= index < len(units)
    }
    for unit in units:
        page = int(unit.get("page_index") or 0)
        if page not in objects_by_page:
            objects_by_page[page] = _spacing_boundary_objects(units, page)
        if (
            (unit.get("source") or "body") not in {"header", "footer"}
            and (unit.get("role") or "body") != "pagination"
            and (unit.get("role") or "body") != "uncertain"
            and not _is_title_page_unit(unit)
            and page not in cover_pages
            and (unit.get("text") or "").strip()
            and _has_box(unit)
        ):
            page_text_candidates[page].append(unit)
    for page, candidates in page_text_candidates.items():
        objects = objects_by_page.get(page) or []
        for unit in candidates:
            # Drop table cell text from the stream so body↔body pairs form across the
            # object and are rejected by the between-object boundary (not by cell padding).
            if id(unit) in spacing_table_refs or _spacing_looks_like_table_text(unit):
                continue
            # Cell / in-figure labels: inside the object → never a spacing unit.
            if _text_inside_spacing_object(unit, objects):
                continue
            # Caption/title next to an object: never pair with neighbors as body leading.
            if _spacing_caption_adjacent_to_object(unit, objects, candidates):
                continue
            by_page[page].append(unit)
    for page, page_units in by_page.items():
        page_units.sort(
            key=lambda item: (
                float((item.get("bbox") or [0, 0])[1]),
                int(item.get("line_index") or 0),
            )
        )
        objects = objects_by_page.get(page) or []
        for unit, below in zip(page_units, page_units[1:]):
            if _spacing_pair_skippable(unit, below):
                continue
            # WHY: text-only pairing dropped drawings, so last-above↔first-below
            # spanned the figure and minted a false line-spacing multiple.
            if _spacing_object_between_lines(unit, below, objects):
                continue
            actual = _pdf_spacing_multiple(unit, below, allow_large=True)
            if actual is None:
                stats.observe_undetermined(1)
                continue
            measured = float(actual)
            if any(_spacing_matches(measured, value) for value in allowed):
                stats.observe(True)
                continue
            _observe_spacing(unit, measured, primary, stats, collector)
        # Separate unit: object → first body paragraph below (same page/column).
        _check_object_to_paragraph_spacing(
            units, page, objects, allowed, primary, stats, collector
        )


def _observe_spacing(unit: dict, actual: float, expected: float, stats: CategoryStats, collector: IssueCollector) -> None:
    ok = _spacing_matches(actual, expected)
    stats.observe(ok)
    if not ok:
        loc = _unit_location(unit, "Spacing")
        if unit.get("paragraph_index") is not None:
            loc["paragraph_index"] = unit.get("paragraph_index")
        loc["rule_id"] = "line_spacing"
        loc["rule_source"] = "mechanics"
        loc["measured_value"] = f"{actual:g}"
        loc["expected_value"] = f"{expected:g}"
        loc["paragraph_type"] = unit.get("paragraph_type") or unit.get("role") or "body"
        collector.add(
            "line_spacing",
            "moderate",
            "Line spacing differs",
            "Line spacing does not match the mechanics.",
            f"This line uses {actual:g} line spacing; the mechanics specifies {expected:g}.",
            "Set the paragraph line spacing to the mechanics-specified value.",
            loc,
        )


def _docx_body_indent(units: list[dict], field: str) -> float:
    """The indent most body paragraphs use (Word files only; PDFs return 0)."""
    counts: Counter = Counter()
    seen: set = set()
    for unit in units:
        key = unit.get("paragraph_index")
        if key is None or key in seen or not _is_prose_body(unit) or not (unit.get("text") or "").strip():
            continue
        seen.add(key)
        counts[round(float((unit.get("formatting") or {}).get(field) or 0.0), 2)] += 1
    return counts.most_common(1)[0][0] if counts else 0.0


def _docx_body_left_indent(units: list[dict]) -> float:
    """First-line indents are measured from the left indent most body paragraphs use."""
    return _docx_body_indent(units, "left_indent_inches")


def _measured_indent(unit: dict, body_left: float) -> float | None:
    """How far the first line visibly starts to the right of the body text edge, in inches."""
    formatting = unit.get("formatting") or {}
    if formatting.get("first_line_indent_inches") is not None:
        visible = float(formatting.get("left_indent_inches") or 0.0) + float(formatting["first_line_indent_inches"])
        return round(visible - body_left, 3)
    if not _has_box(unit):
        return None
    left_gap, _right_gap, _span = _column_gaps(unit)
    return round(left_gap / PT_PER_INCH, 3)


LIST_ITEM_RE = re.compile(
    r"^(?:"
    r"\(\d+(?:\.\d+)*\)\s+"  # (1) / (1.2)
    r"|(?:\d+(?:\.\d+)*|[A-Za-z]|[ivxlcdm]+)[.)]\s+"  # 1. / 1.2 / a) / iv.
    r"|[-•●▪◦○]\s+"  # bullets
    r"|(?:Q(?:uestion)?|Question)\s*\d+(?:\s*[.:)]\s*|\s+)"  # Question 1: / Question 1
    r")",
    re.I,
)
DEFINITION_OF_TERMS_HEADING_RE = re.compile(r"^definition\s+of\s+terms\b", re.I)
# "PaperPilot. An AI..." / "Academic Documents. Scholarly materials..."
GLOSSARY_TERM_ENTRY_RE = re.compile(
    r"^(?P<term>[A-Z][A-Za-z0-9+/&'-]*(?:[ \u00a0-][A-Z][A-Za-z0-9+/&'-]*){0,7})"
    r"\.\s+(?P<body>.+)$"
)
_GLOSSARY_TERM_ABBREVIATIONS = frozenset(
    {
        "dr",
        "mr",
        "mrs",
        "ms",
        "prof",
        "fig",
        "eq",
        "vol",
        "no",
        "nos",
        "vs",
        "etc",
        "approx",
        "dept",
        "univ",
    }
)


def _is_list_like_paragraph(paragraph: list[dict]) -> bool:
    """Numbered / bulleted / Q&A lines are not body first-line-indent targets."""
    if not paragraph:
        return False
    unit = paragraph[0]
    if unit.get("list_item"):
        return True
    text = (unit.get("text") or "").strip()
    return bool(LIST_ITEM_RE.match(text))


def _is_glossary_term_paragraph(paragraph: list[dict]) -> bool:
    """Definition-of-terms entries (Term. Definition…) are not body first-line targets."""
    if not paragraph:
        return False
    text = (paragraph[0].get("text") or "").strip()
    match = GLOSSARY_TERM_ENTRY_RE.match(text)
    if not match:
        return False
    term = (match.group("term") or "").strip()
    body = (match.group("body") or "").strip()
    if not term or not body:
        return False
    # Avoid "Dr. Smith…" / "Fig. 1…" style abbreviations.
    if " " not in term and (len(term) < 4 or term.lower().rstrip(".") in _GLOSSARY_TERM_ABBREVIATIONS):
        return False
    # Require a real definition tail, not "Word. Short."
    if len(body) < 35 or len(body.split()) < 6:
        return False
    if not body[0].isupper():
        return False
    return True


def _has_hanging_indent(unit: dict) -> bool:
    """Hanging indents put the first line on the body edge; not a missing 0.5" first-line."""
    raw = (unit.get("formatting") or {}).get("first_line_indent_inches")
    if raw is None:
        return False
    try:
        return float(raw) < -0.05
    except (TypeError, ValueError):
        return False


def _paragraph_has_hanging_indent(paragraph: list[dict]) -> bool:
    """True for DOCX hanging formatting or PDF hanging geometry (bibliography wraps).

    Geometry: first line sits left of a *shared* continuation left-edge cluster.
    True right-align also insets shorter lines, but those left edges stay ragged
    (length-driven) and the inset is often huge — hanging wraps share one modest
    rail. Require ≥2 inset wraps so a single short right-aligned line is not
    mistaken for hanging (Rule #1: column/font-derived thresholds only).
    """
    if not paragraph:
        return False
    if any(_has_hanging_indent(unit) for unit in paragraph):
        return True
    boxed = [unit for unit in paragraph if _has_box(unit)]
    # Need first line + at least two wraps to establish a shared hanging rail.
    if len(boxed) < 3:
        return False
    first_x0 = float(boxed[0]["bbox"][0])
    rest_x0s = [float(unit["bbox"][0]) for unit in boxed[1:]]
    col_left, col_right = boxed[0].get("column") or (0.0, float(boxed[0].get("page_width") or 612))
    col_w = max(1.0, col_right - col_left)
    tol = _alignment_geom_tol(_dominant_size(boxed[0]), col_w)
    inset_x0s = [x0 for x0 in rest_x0s if (x0 - first_x0) > tol]
    if len(inset_x0s) < 2:
        return False
    # Shared hanging rail: continuation left edges agree tightly (font-scaled).
    rest_spread = max(inset_x0s) - min(inset_x0s)
    if rest_spread > 2.0 * tol:
        return False
    # Hanging outdent is modest vs measure; right-pack short lines inset far more.
    indent_depth = min(inset_x0s) - first_x0
    max_hang = max(3.0 * tol, 0.18 * col_w)
    return indent_depth <= max_hang


def _definition_of_terms_line_keys(units: list[dict]) -> set[tuple]:
    """Body lines that fall under a Definition of Terms heading until the next heading."""
    keys: set[tuple] = set()
    in_section = False
    for unit in units:
        text = (unit.get("text") or "").strip()
        role = unit.get("role") or "body"
        is_heading = str(role).startswith("heading")
        if text and (is_heading or DEFINITION_OF_TERMS_HEADING_RE.match(text)):
            if DEFINITION_OF_TERMS_HEADING_RE.match(text):
                in_section = True
                continue
            if in_section and is_heading:
                in_section = False
        if in_section and text and _is_prose_body(unit):
            keys.add((unit.get("page_index"), unit.get("line_index")))
    return keys


def _is_alignment_eligible_line(unit: dict, paragraph: list[dict], *, is_last: bool = False) -> bool:
    """Body lines that can evidence block alignment (exclude last row, stubs, chrome).

    Ragged-right lines must stay eligible — right-edge variance is how left-aligned
    text is distinguished from justified. Only the paragraph's last visual row,
    short stubs, lists, captions, and non-body roles are excluded.
    """
    if is_last and len(paragraph) > 1:
        return False
    # Alignment needs multi-line blocks; single-line geometry cannot separate left vs justify.
    if len(paragraph) < 2:
        return False
    if not _is_body_line(unit) or not _is_prose_body(unit):
        return False
    if (unit.get("role") or "body") != "body":
        return False
    if unit.get("role") == "pagination" or unit.get("role") == "caption":
        return False
    if _is_list_like_paragraph(paragraph):
        return False
    text = (unit.get("text") or "").strip()
    if not _has_box(unit):
        return False
    left, right = unit.get("column") or (0.0, float(unit.get("page_width") or 612))
    span = max(1.0, right - left)
    size = _dominant_size(unit)
    tol = _alignment_geom_tol(size, span)
    left_gap, right_gap, _ = _column_gaps(unit)
    line_width = float(unit["bbox"][2]) - float(unit["bbox"][0])
    right_flush_line = right_gap <= tol
    centered_line = (
        abs(left_gap - right_gap) <= tol and min(left_gap, right_gap) > max(2.0 * tol, 0.08 * span)
    )
    # Short / narrow lines are still evidence for right (ragged left) and center
    # (both edges ragged). Stubs that are neither are not alignment evidence.
    text_short = len(text) < 24 or len(text.split()) < 4
    narrow = line_width < 0.35 * span
    if (text_short or narrow) and not right_flush_line and not centered_line:
        return False
    # Deep left inset alone is normal for right-aligned / centered short lines.
    # Only skip floating chrome inset from both edges without center/right cues.
    deep = max(0.35 * span, 8.0 * tol)
    if left_gap > deep and right_gap > deep and not centered_line and not right_flush_line:
        return False
    return True


def _is_indent_eligible_paragraph(paragraph: list[dict]) -> bool:
    """True for real body paragraphs, including single-line ones that are full sentences.

    Multi-line prose is always eligible. One visual line still counts when it looks like
    a body sentence (not a label, caption stub, or short table cell).
    """
    if not paragraph or _is_list_like_paragraph(paragraph):
        return False
    if _is_glossary_term_paragraph(paragraph):
        return False
    unit = paragraph[0]
    if _is_title_page_unit(unit) or any(_is_title_page_unit(line) for line in paragraph):
        return False
    if _has_hanging_indent(unit):
        return False
    if unit.get("soft_wrap_continuation"):
        return False
    if unit.get("table_row") or unit.get("source") == "table":
        return False
    # Structural Label: value field blocks (CV/form) — same gate as PDF indent_check.
    from app.indent_check import _is_label_value_field_block

    if _is_label_value_field_block(paragraph):
        return False
    text = (unit.get("text") or "").strip()
    if not text:
        return False
    if len(paragraph) >= 2:
        return True
    # Single visual line: require sentence-like body text so labels stay out.
    if len(text) >= 45:
        return True
    return bool(re.search(r'[.?!]"?$', text)) and len(text.split()) >= 6


def _check_indentation(units: list[dict], rules: dict, stats: CategoryStats, collector: IssueCollector) -> None:
    """Indentation check. PDF manuscripts use indent_check (forked splitter).

    DOCX manuscript plumbing is left unchanged for non-PDF units. Shared helpers
    ``_starts_paragraph`` / ``_prose_paragraphs`` / ``_pdf_text_columns`` are not used.
    """
    from app.indent_check import (
        check_pdf_indentation,
        resolve_indent_rule,
        _is_pdf_units,
        _reference_section_line_ids,
    )

    rule = resolve_indent_rule(rules)
    # IGNORE / missing / unclear: 0 units, 0 issues, leave applicable False.
    if rule is None:
        return

    if _is_pdf_units(units):
        check_pdf_indentation(units, rules, stats, collector, unit_location_fn=_unit_location)
        return

    # --- Legacy DOCX path (unchanged measurement via paragraph formatting) ---
    expected = float(rule["value_in"])
    stats.applicable = True
    body_left = _docx_body_left_indent(units)
    glossary_section = _definition_of_terms_line_keys(units)
    reference_ids = _reference_section_line_ids(units)
    for paragraph in _prose_paragraphs(units):
        if not _is_indent_eligible_paragraph(paragraph):
            continue
        unit = paragraph[0]
        if (unit.get("page_index"), unit.get("line_index")) in glossary_section:
            continue
        # References / Bibliography entries are not body paragraphs.
        if any(id(line) in reference_ids for line in paragraph):
            continue
        actual = _measured_indent(unit, body_left)
        if actual is None:
            continue
        if actual > max(1.25, expected + 0.75):
            continue
        ok = abs(actual - expected) <= 0.12
        stats.observe(ok)
        if not ok:
            collector.add(
                "first_line_indent",
                "minor",
                "First-line indentation differs",
                "Paragraph indentation does not match the mechanics.",
                f"This paragraph starts at a {actual:g}-inch first-line indent; expected {expected:g} inches.",
                "Set the first-line indent to the mechanics-specified measurement.",
                _unit_location(unit, "Indentation"),
            )


def _alignment_is_non_text_object(unit: dict) -> bool:
    """True for images/drawings/figures that must never join an alignment highlight."""
    if not unit:
        return False
    role = (unit.get("role") or "").strip().lower()
    source = (unit.get("source") or "").strip().lower()
    if role in {"figure", "table", "caption"} or source in {"figure", "table", "image"}:
        return True
    if unit.get("has_drawing") and not (unit.get("text") or "").strip():
        return True
    return False


def _alignment_text_units(paragraph: list[dict]) -> list[dict]:
    """Body text lines only — never images, drawings, or empty chrome boxes."""
    rows: list[dict] = []
    for unit in paragraph:
        if _alignment_is_non_text_object(unit):
            continue
        if not _has_box(unit):
            continue
        if not (unit.get("text") or "").strip():
            continue
        if not _is_prose_body(unit):
            continue
        rows.append(unit)
    return rows


def _alignment_split_on_objects(
    paragraph: list[dict],
    *,
    units: list[dict],
) -> list[list[dict]]:
    """Split a reconstructed paragraph wherever a figure/table sits between lines.

    Keeps each alignment decision and highlight scoped to one contiguous text block
    so body-above + body-below an image never become one issue/bbox.
    """
    text_rows = _alignment_text_units(paragraph)
    if len(text_rows) <= 1:
        return [text_rows] if text_rows else []
    page_indexes = {int(unit.get("page_index") or 0) for unit in text_rows}
    objects_by_page = {
        page: _spacing_boundary_objects(units, page) for page in page_indexes
    }
    chunks: list[list[dict]] = []
    current: list[dict] = [text_rows[0]]
    for prev, nxt in zip(text_rows, text_rows[1:]):
        same_page = int(prev.get("page_index") or 0) == int(nxt.get("page_index") or 0)
        objects = objects_by_page.get(int(nxt.get("page_index") or 0), [])
        split = False
        if same_page and _spacing_object_between_lines(prev, nxt, objects):
            split = True
        elif same_page and _has_box(prev) and _has_box(nxt):
            # Large empty band between lines (image often missing as a unit).
            gap = float(nxt["bbox"][1]) - float(prev["bbox"][3])
            prev_h = max(1.0, float(prev["bbox"][3]) - float(prev["bbox"][1]))
            if gap > max(2.8 * prev_h, 36.0):
                split = True
        if split:
            if current:
                chunks.append(current)
            current = [nxt]
        else:
            current.append(nxt)
    if current:
        chunks.append(current)
    return chunks


def _alignment_scoring_blocks(
    object_block: list[dict],
    segments: list[list[dict]],
) -> list[list[dict]]:
    """Choose whole-paragraph vs placement segments for one alignment decision.

    Keep the whole block when segments do not expose two different hard
    alignments — near-full right/center rows often look ``left`` per line and
    would otherwise become undetermined shards.
    """
    if not object_block:
        return []
    if not segments:
        return [object_block]
    if len(segments) == 1:
        return segments
    hard_labels = {
        label
        for segment in segments
        for label in [_classify_paragraph_block_alignment(segment)]
        if label in {"left", "right", "center", "justify"}
    }
    if len(hard_labels) >= 2:
        return [segment for segment in segments if segment]
    return [object_block]


def _alignment_placement_segments(
    text_units: list[dict],
    *,
    width_stats: dict | None = None,
) -> list[list[dict]]:
    """Split body lines into contiguous placement segments for scoring and highlights.

    Same break rules as paragraph placement: confirmed left/center/right changes,
    page changes, and large vertical gaps. One-line placement flips stay together.
    """
    if not text_units:
        return []
    ordered = sorted(
        text_units,
        key=lambda unit: (
            int(unit.get("page_index") or 0),
            float(unit["bbox"][1]),
            float(unit["bbox"][0]),
        ),
    )
    stats = width_stats if width_stats is not None else _body_line_width_stats(text_units)
    clusters: list[list[dict]] = [[ordered[0]]]
    for index in range(len(ordered) - 1):
        prev = ordered[index]
        curr = ordered[index + 1]
        same_page = int(prev.get("page_index") or 0) == int(curr.get("page_index") or 0)
        if not same_page:
            clusters.append([curr])
            continue
        look_ahead = ordered[index + 2] if index + 2 < len(ordered) else None
        prior = ordered[index - 1] if index >= 1 else None
        if _placement_segment_break(
            prev, curr, look_ahead, width_stats=stats, prior=prior
        ):
            clusters.append([curr])
            continue
        gap = float(curr["bbox"][1]) - float(prev["bbox"][3])
        prev_h = max(1.0, float(prev["bbox"][3]) - float(prev["bbox"][1]))
        if gap > max(2.8 * prev_h, 36.0):
            clusters.append([curr])
        else:
            clusters[-1].append(curr)
    return clusters


def _alignment_contiguous_highlight_units(
    text_units: list[dict],
    anchor: dict,
    *,
    width_stats: dict | None = None,
) -> list[dict]:
    """Keep the highlight on one contiguous text cluster containing ``anchor``.

    Never bridge a large vertical gap (figures/pictures between wrapped text).
    Subdivide at confirmed placement changes (same shared rule as scoring) — never
    merge across scored units; never split on a one-line placement flip.
    """
    clusters = _alignment_placement_segments(text_units, width_stats=width_stats)
    if not clusters:
        return []
    anchor_id = id(anchor)
    for cluster in clusters:
        if any(id(unit) == anchor_id for unit in cluster):
            return cluster
    # Fallback: densest cluster on the anchor page.
    page = int(anchor.get("page_index") or 0)
    page_clusters = [
        cluster
        for cluster in clusters
        if any(int(unit.get("page_index") or 0) == page for unit in cluster)
    ] or clusters
    return max(page_clusters, key=len)


def _alignment_issue_anchor_and_location(
    paragraph: list[dict],
    qualifying: list[dict] | None,
    *,
    paragraph_id: str | None = None,
) -> tuple[dict | None, dict | None]:
    """Pick the PDF trace target for one paragraph alignment decision.

    Classification is paragraph-level. When a first-line indent is present, do not
    anchor the highlight on the indented opener alone — that makes a correct body
    alignment look like a first-line violation. Prefer a body-edge continuation and
    union **only contiguous body-text ink** so preview never paints images/figures
    or a second paragraph in the same box.
    """
    text_units = _alignment_text_units(paragraph)
    evidence = _paragraph_alignment_evidence_lines(paragraph) or [
        unit for unit in (qualifying or paragraph) if _has_box(unit) and (unit.get("text") or "").strip()
    ]
    evidence = [unit for unit in evidence if not _alignment_is_non_text_object(unit)]
    if not evidence and not text_units:
        return None, None
    use = evidence or text_units
    floor = text_units or use
    indent = _block_first_line_indent_signal(use) or (
        _block_first_line_indent_signal(floor) if len(floor) >= 2 else False
    )
    if indent and len(floor) >= 2:
        body_left = min(float(unit["bbox"][0]) for unit in floor[1:])
        candidates = [unit for unit in use[1:] if _has_box(unit)] or list(floor[1:])
        anchor = min(candidates, key=lambda unit: abs(float(unit["bbox"][0]) - body_left))
    else:
        anchor = use[0]
    location = _unit_location(anchor, "Alignment")
    highlight_units = _alignment_contiguous_highlight_units(floor, anchor)
    boxes = [
        unit["bbox"]
        for unit in highlight_units
        if len(unit.get("bbox") or []) >= 4 and not _alignment_is_non_text_object(unit)
    ]
    if len(boxes) >= 1:
        location["bbox"] = [
            float(min(box[0] for box in boxes)),
            float(min(box[1] for box in boxes)),
            float(max(box[2] for box in boxes)),
            float(max(box[3] for box in boxes)),
        ]
    location["highlight_from"] = "stored_bbox"
    # Stable per-paragraph identity so IssueCollector never merges two paragraphs.
    opener = floor[0] if floor else anchor
    if opener.get("paragraph_index") is not None:
        location["paragraph_index"] = opener.get("paragraph_index")
    pid = paragraph_id
    if not pid:
        page = int(opener.get("page_index") or 0)
        line = int(opener.get("line_index") or 0)
        pidx = opener.get("paragraph_index")
        pid = f"align-p{page}-L{line}" + (f"-P{pidx}" if pidx is not None else "")
    location["paragraph_id"] = pid
    return anchor, location


def _alignment_paragraph_exclusion_reason(
    paragraph: list[dict],
    *,
    units: list[dict],
    cover_pages: set[int],
    reference_ids: set,
    hardening: bool,
    page_overrides: dict,
) -> str | None:
    """Return why a reconstructed paragraph is not a body alignment unit, else None."""
    if _is_list_like_paragraph(paragraph):
        return "list"
    if any(_is_title_page_unit(unit) for unit in paragraph):
        return "title_page"
    if any(int(unit.get("page_index") or 0) in cover_pages for unit in paragraph):
        return "cover_page"
    if any(id(line) in reference_ids for line in paragraph):
        return "reference_section"
    if _paragraph_has_hanging_indent(paragraph):
        return "hanging_indent"
    if hardening:
        from app.indent_check import _is_heading_unit, _is_label_value_field_block

        if _is_label_value_field_block(paragraph):
            return "label_value"
        if any(_is_heading_unit(unit) for unit in paragraph):
            return "heading"
        if any((unit.get("role") or "") in {"caption", "uncertain"} for unit in paragraph):
            return "caption_or_uncertain_role"
    if any(
        _is_table_unit(unit)
        or _spacing_looks_like_table_text(unit)
        or (unit.get("has_drawing") and not (unit.get("text") or "").strip())
        or (unit.get("role") or "") in {"table", "figure", "caption", "uncertain"}
        or (unit.get("source") or "") in {"table", "figure"}
        for unit in paragraph
    ):
        return "table_figure_or_caption"
    page_indexes = {int(unit.get("page_index") or 0) for unit in paragraph}
    for page in page_indexes:
        objects = _spacing_boundary_objects(units, page)
        if any(
            int(unit.get("page_index") or 0) == page and _text_inside_spacing_object(unit, objects)
            for unit in paragraph
        ):
            return "inside_object"
    if len(paragraph) == 1:
        text = (paragraph[0].get("text") or "").strip()
        page_one = int(paragraph[0].get("page_index") or 0) + 1
        if not re.search(r'[.?!]"?$', text) and page_one not in page_overrides:
            return "single_line_non_sentence"
    return None


def _check_alignment(units: list[dict], rules: dict, stats: CategoryStats, collector: IssueCollector) -> None:
    raw = rules.get("alignment")
    page_overrides = parse_alignment_page_overrides(rules.get("alignment_page_overrides"))
    if rule_unset(raw) and not page_overrides:
        # Blank / IGNORE / missing alignment: not scored (0 units, leave applicable False).
        return
    # Accept synonyms ("Justified", "flush left", …); exact tokens alone missed legacy rules.
    expected = None if rule_unset(raw) else parse_alignment(raw)
    if expected not in {"left", "right", "center", "justify"} and not page_overrides:
        # Unparseable alignment with no page overrides: not scored.
        return
    stats.applicable = True
    hardening = _geometry_hardening_enabled()
    cover_pages = {
        page
        for page in {int(unit.get("page_index") or 0) for unit in units}
        if _is_title_or_cover_page(units, page)
    }
    # Same References / Bibliography gate as indentation — not body alignment units.
    from app.indent_check import _reference_section_line_ids

    reference_ids = _reference_section_line_ids(units)
    for paragraph in _prose_paragraphs(units):
        exclusion = _alignment_paragraph_exclusion_reason(
            paragraph,
            units=units,
            cover_pages=cover_pages,
            reference_ids=reference_ids,
            hardening=hardening,
            page_overrides=page_overrides,
        )
        if exclusion:
            stats.observe_excluded(exclusion, 1)
            continue

        # Figure/table between lines → separate paragraphs (never one shared issue/bbox).
        object_blocks = _alignment_split_on_objects(paragraph, units=units) or [paragraph]
        # Placement segments separate fused right/center/left runs for scoring and
        # highlights — but only when at least two segments hard-classify to
        # different alignments. Weak per-line labels inside one coherent block
        # must not shred it into undetermined shards.
        blocks: list[list[dict]] = []
        for object_block in object_blocks:
            text_rows = _alignment_text_units(object_block)
            segments = _alignment_placement_segments(text_rows) if text_rows else []
            blocks.extend(
                _alignment_scoring_blocks(object_block, segments)
            )
        for block in blocks:
            if not block:
                continue
            block_exclusion = _alignment_paragraph_exclusion_reason(
                block,
                units=units,
                cover_pages=cover_pages,
                reference_ids=reference_ids,
                hardening=hardening,
                page_overrides=page_overrides,
            )
            if block_exclusion:
                stats.observe_excluded(block_exclusion, 1)
                continue

            # Prefer explicit DOCX paragraph alignment when every line carries it.
            explicit = [_explicit_unit_alignment(unit) for unit in block]
            explicit_set = {value for value in explicit if value}
            docx_actual = None
            if explicit_set and all(value is not None for value in explicit):
                docx_actual = Counter(explicit).most_common(1)[0][0]

            # Every body line with a bbox contributes geometric evidence.
            evidence = _paragraph_alignment_evidence_lines(block)

            if docx_actual is None and len(evidence) < 2:
                if len(block) == 1 and explicit and explicit[0] in {"left", "right", "center", "justify"}:
                    docx_actual = explicit[0]
                    evidence = list(block)
                else:
                    # UNCERTAIN — recorded, never a compliance issue.
                    stats.observe_undetermined(max(1, len(evidence) or len(block)))
                    continue

            # Two-line paragraphs classify when geometry is sufficient; otherwise
            # _classify_paragraph_block_alignment returns None → UNCERTAIN below.
            actual = (
                docx_actual
                if docx_actual is not None
                else _classify_paragraph_block_alignment(block, qualifying=evidence)
            )
            if actual not in {"left", "right", "center", "justify"}:
                # UNCERTAIN — do not invent left/justify/right.
                stats.observe_undetermined(max(1, len(evidence) or len(block)))
                continue

            opener = block[0]
            paragraph_id = (
                f"align-p{int(opener.get('page_index') or 0)}"
                f"-L{int(opener.get('line_index') or 0)}"
                f"-P{opener.get('paragraph_index')}"
                f"-n{len(block)}"
            )
            # One segment decision → one location. Never merge with another placement.
            anchor, location = _alignment_issue_anchor_and_location(
                block,
                evidence,
                paragraph_id=paragraph_id,
            )
            if anchor is None or location is None:
                stats.observe_undetermined(max(1, len(evidence) or 1))
                continue
            page_one_based = int(anchor.get("page_index") or 0) + 1
            wanted = page_overrides.get(page_one_based) or expected
            if wanted not in {"left", "right", "center", "justify"}:
                stats.observe(True)
                continue
            ok = actual == wanted
            stats.observe(ok)
            if not ok:
                label = {
                    "left": "left-aligned",
                    "right": "right-aligned",
                    "center": "centered",
                    "justify": "justified",
                }.get(actual, actual)
                wanted_label = {
                    "left": "left-aligned",
                    "right": "right-aligned",
                    "center": "centered",
                    "justify": "justified",
                }.get(wanted, wanted)
                location["measured_value"] = actual
                location["expected_value"] = wanted
                collector.add(
                    "alignment",
                    "moderate",
                    "Alignment differs",
                    "Paragraph alignment does not match the uploaded format mechanics.",
                    f"This paragraph appears {label}; body text should be {wanted_label}.",
                    "Set body paragraphs to the mechanics-specified alignment.",
                    location,
                )


CHAPTER_ROMAN_RE = re.compile(r"^chapter\s+[ivxlc]+\b", re.I)
CHAPTER_ARABIC_RE = re.compile(r"^chapter\s+\d+\b", re.I)
# PDF/Word often split the opener across two lines: "CHAPTER" then "I" / "1".
CHAPTER_LABEL_ONLY_RE = re.compile(r"^(?:chapter|ch\.?)\.?$", re.I)
BACK_MATTER_RE = re.compile(r"^(references|bibliography|works\s+cited|literature\s+cited|appendix|appendices)\b", re.I)
PRELIM_HEADING_RE = re.compile(
    r"^(abstract|acknowledge?ments?|dedication|table\s+of\s+contents|contents|"
    r"list\s+of\s+(?:tables|figures|appendices|abbreviations|acronyms|plates)|approval\s+sheet|"
    r"certificat(?:e|ion)|executive\s+summary|preface|foreword|declaration)\b",
    re.I,
)
ROMAN_RE = re.compile(r"^(?=[mdclxvi]+$)m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$", re.I)
PAGE_TOKEN_RE = re.compile(
    r"^(?:page\s+)?[-\u2013\u2014]?\s*(\d{1,4}|[ivxlcdm]{1,7})\s*[-\u2013\u2014]?(?:\s*(?:of|/)\s*\d{1,4})?$",
    re.I,
)
BARE_PAGE_TOKEN_RE = re.compile(r"^(\d{1,4}|[ivxlcdm]{1,7})$", re.I)
ROMAN_STYLES = frozenset({"roman_lower", "roman_upper"})
ROMAN_NUMERALS = (
    (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
    (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
)
STYLE_LABELS = {"arabic": "Arabic (1, 2, 3)", "roman_lower": "lowercase Roman (i, ii, iii)",
                "roman_upper": "uppercase Roman (I, II, III)", "other": "letters or another style"}


def _roman_to_int(token: str) -> int:
    values = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    total = 0
    digits = [values[ch] for ch in token.lower()]
    for index, value in enumerate(digits):
        total += -value if index + 1 < len(digits) and digits[index + 1] > value else value
    return total


def _format_page_value(value: int, style: str) -> str:
    if style in ROMAN_STYLES and value > 0:
        out, rest = "", value
        for amount, numeral in ROMAN_NUMERALS:
            while rest >= amount:
                out += numeral
                rest -= amount
        return out if style == "roman_lower" else out.upper()
    return str(value)


def _arabic_folio_plausible(value: int, page_count: int | None = None) -> bool:
    """True when an arabic token can be a printed folio for this file (not a body date/ID).

    Rule #1: no sample-specific values — only calendar-year shape + length relative to
    the manuscript page count.
    """
    if value <= 0:
        return False
    if CALENDAR_YEAR_RE.match(str(value)):
        # Accept a year-sized folio only when the file itself is long enough to need it.
        if page_count is None or value > page_count:
            return False
    if page_count is not None and page_count > 0 and value > max(page_count + 50, page_count * 2):
        return False
    return True


def _is_page_number_text(text: str, page_count: int | None = None) -> bool:
    """PAGE_NUMBER_RE plus folio plausibility (bare calendar years are body dates)."""
    value = (text or "").strip()
    if not value or not PAGE_NUMBER_RE.match(value):
        return False
    if CALENDAR_YEAR_RE.match(value):
        return _arabic_folio_plausible(int(value), page_count)
    if value.isdigit():
        return _arabic_folio_plausible(int(value), page_count)
    return True


def _page_token(text: str, page_count: int | None = None) -> tuple[int, str] | None:
    """A printed page number ('7', 'iv', 'Page 3 of 10', '- 12 -') -> (value, style)."""
    match = PAGE_TOKEN_RE.match((text or "").strip())
    if not match:
        return None
    token = match.group(1)
    if token.isdigit():
        number = int(token)
        if not _arabic_folio_plausible(number, page_count):
            return None
        return number, "arabic"
    if not ROMAN_RE.match(token):
        return None
    style = "roman_lower" if token.islower() else "roman_upper" if token.isupper() else "other"
    return _roman_to_int(token), style


def _page_token_style(token: str, page_count: int | None = None) -> tuple[int, str] | None:
    value = (token or "").strip()
    if not value:
        return None
    if value.isdigit():
        number = int(value)
        if not _arabic_folio_plausible(number, page_count):
            return None
        return number, "arabic"
    if not ROMAN_RE.match(value):
        return None
    style = "roman_lower" if value.islower() else "roman_upper" if value.isupper() else "other"
    return _roman_to_int(value), style


# Running-head / combined edge text: optional words, then a folio at the end ("Smith 1", "TITLE  iv").
RUNNING_HEAD_FOLIO_RE = re.compile(
    r"^(?P<head>.{1,80}?)\s+[-\u2013\u2014]?\s*(?P<folio>\d{1,4}|[ivxlcdm]{1,7})\s*[-\u2013\u2014]?\s*$",
    re.I,
)
# Chapter / section / float labels whose trailing numeral is NOT a page folio.
NOT_RUNNING_HEAD_RE = re.compile(
    r"(?i)^(?:chapter|section|part|appendix|annexe?|unit|lesson|table|figure|fig\.?|plate|"
    r"schedule|exhibit|box)\b"
)


def _page_token_from_unit(
    unit: dict, page_count: int | None = None
) -> tuple[tuple[int, str], dict] | None:
    """Find a folio on an edge-band unit, including surname+number and multi-span headers.

    Returns ((value, style), geometry_unit) where geometry_unit carries the bbox used for
    placement (prefer the number span when present).
    """
    text = (unit.get("text") or "").strip()
    whole = _page_token(text, page_count)
    if whole:
        return whole, unit

    spans = list(unit.get("spans") or unit.get("line_runs") or unit.get("runs") or [])
    # Prefer the rightmost bare folio span (MLA/APA running head: name left, number right).
    best_span = None
    best_token = None
    for span in spans:
        span_text = " ".join(str(span.get("text") or "").split()).strip()
        bare = BARE_PAGE_TOKEN_RE.match(span_text)
        if not bare:
            continue
        token = _page_token_style(bare.group(1), page_count)
        if not token:
            continue
        bbox = span.get("bbox") or unit.get("bbox")
        x1 = float(bbox[2]) if bbox and len(bbox) >= 4 else -1.0
        if best_span is None or x1 >= float((best_span.get("bbox") or [0, 0, -1, 0])[2]):
            best_span = span if isinstance(span, dict) else {"text": span_text, "bbox": bbox}
            best_token = token
    if best_token is not None:
        # A lone "1" span on a CHAPTER / Table line is the label number, not a folio,
        # unless another non-folio span sits clearly to its left (running head).
        non_folio_left = False
        folio_x0 = float((best_span.get("bbox") or [0, 0, 0, 0])[0]) if isinstance(best_span, dict) else 0.0
        for span in spans:
            span_text = " ".join(str(span.get("text") or "").split()).strip()
            if not span_text or BARE_PAGE_TOKEN_RE.match(span_text):
                continue
            span_bbox = span.get("bbox") if isinstance(span, dict) else None
            if span_bbox and len(span_bbox) >= 4 and float(span_bbox[2]) <= folio_x0 + 1.0:
                non_folio_left = True
                break
            if not span_bbox and NOT_RUNNING_HEAD_RE.match(text):
                non_folio_left = False
                break
        if len(spans) <= 1 and NOT_RUNNING_HEAD_RE.match(text):
            best_token = None
        elif NOT_RUNNING_HEAD_RE.match(text) and not non_folio_left:
            best_token = None
        if best_token is not None:
            geo = dict(unit)
            if isinstance(best_span, dict) and best_span.get("bbox"):
                geo["bbox"] = best_span["bbox"]
            return best_token, geo

    # Merged running-head line with no usable spans: take a trailing folio token.
    match = RUNNING_HEAD_FOLIO_RE.match(text)
    if match:
        head = (match.group("head") or "").strip()
        # Avoid chapter/section titles, citations, and body sentences.
        if (
            head
            and len(head.split()) <= 8
            and not re.search(r"[.!?…]$", head)
            and not NOT_RUNNING_HEAD_RE.match(head)
            and not NOT_RUNNING_HEAD_RE.match(text)
        ):
            token = _page_token_style(match.group("folio"), page_count)
            if token:
                return token, unit
    return None


def _bare_chapter_numeral_kind(text: str) -> str | None:
    """Kind for a standalone chapter numeral line ('I' / '3'), else None."""
    value = (text or "").strip()
    if not value or len(value) > 7:
        return None
    if value.isdigit() and 1 <= int(value) <= 30:
        return "chapter_arabic"
    if ROMAN_RE.match(value):
        return "chapter_roman"
    return None


def _is_section_opener_text(text: str) -> bool:
    """True for CHAPTER / prelim / back-matter openers — never treat as table cells."""
    value = (text or "").strip()
    if not value:
        return False
    return bool(
        CHAPTER_ROMAN_RE.match(value)
        or CHAPTER_ARABIC_RE.match(value)
        or CHAPTER_RE.match(value)
        or CHAPTER_LABEL_ONLY_RE.match(value)
        or BACK_MATTER_RE.match(value)
        or PRELIM_HEADING_RE.match(value)
    )


def _is_chapter_opener_label_text(text: str) -> bool:
    """True for CHAPTER / Ch. labels (with or without the numeral on the same line)."""
    value = (text or "").strip()
    if not value:
        return False
    return bool(
        CHAPTER_LABEL_ONLY_RE.match(value)
        or CHAPTER_RE.match(value)
        or CHAPTER_ROMAN_RE.match(value)
        or CHAPTER_ARABIC_RE.match(value)
    )


def _is_split_chapter_numeral_unit(unit: dict, page_units: list[dict]) -> bool:
    """True when this bare numeral is the chapter id near a CHAPTER opener.

    Those tokens sit in the header band and must not be treated as page folios —
    including when the label and numeral are farther apart than one line, or the
    opener is a combined ``CHAPTER I`` / ``Chapter 2`` line while a bare numeral
    is also extracted nearby. Corner folios (outer margins) stay folios when the
    opener is centered away from them.
    """
    text = (unit.get("text") or "").strip()
    if not _bare_chapter_numeral_kind(text):
        return False
    unit_box = unit.get("bbox") if _has_box(unit) else None
    unit_top = float(unit_box[1]) if unit_box else None
    page_w = float(unit.get("page_width") or 0) or 612.0
    unit_mid = (
        (float(unit_box[0]) + float(unit_box[2])) / 2.0 if unit_box is not None else None
    )
    for other in page_units:
        if other is unit:
            continue
        label = (other.get("text") or "").strip()
        if not _is_chapter_opener_label_text(label):
            continue
        if not _has_box(other) or unit_top is None or unit_mid is None:
            # No geometry: still trust a CHAPTER label on the same page.
            return True
        other_box = other["bbox"]
        other_top = float(other_box[1])
        other_bottom = float(other_box[3])
        other_mid = (float(other_box[0]) + float(other_box[2])) / 2.0
        # Numeral under / near the CHAPTER label (split or loosely stacked openers).
        vertically_near = other_top <= unit_top + 12.0 and unit_top <= other_bottom + 140.0
        if not vertically_near:
            continue
        # Real top-right / top-left folios sit in the outer margin, away from a
        # centered chapter opener — keep those as page numbers.
        in_outer_corner = unit_mid >= 0.75 * page_w or unit_mid <= 0.25 * page_w
        opener_away = abs(unit_mid - other_mid) > 0.35 * page_w
        if in_outer_corner and opener_away:
            continue
        return True
    return False


def _is_table_like_unit(unit: dict) -> bool:
    """Table cells / grid rows must not open chapters (PDF often leaves them as source=body)."""
    if unit.get("source") == "table" or unit.get("role") in {"table", "caption", "figure"}:
        return True
    if unit.get("table_row") or unit.get("has_drawing"):
        return True
    text = (unit.get("text") or "")
    # Same grid heuristic used when assigning roles for sprint-plan / matrix cells.
    if "\t" in text or text.count("  ") >= 3:
        return True
    return False


def _narrow_column_unit(unit: dict) -> bool:
    """True when the line is much narrower than the page (typical wrapped table cell)."""
    if not _has_box(unit):
        return False
    bbox = unit["bbox"]
    page_w = float(unit.get("page_width") or 0) or 612.0
    width = float(bbox[2]) - float(bbox[0])
    return width > 0 and width < 0.55 * page_w


def _chapter_blocked_by_table_context(units: list[dict], page: int, candidate: dict) -> bool:
    """Reject chapter openers that sit inside / beside a table or schedule grid.

    Only the candidate's local context matters — a table later on the same chapter
    page must not cancel a real CHAPTER I opener at the top.
    """
    if _is_table_like_unit(candidate):
        return True
    page_units = [
        unit
        for unit in units
        if int(unit.get("page_index") or 0) == page and (unit.get("text") or "").strip()
    ]
    # Unmarked continuation / schedule cell: narrow column among other narrow lines
    # or sitting next to already-marked table cells.
    if not _narrow_column_unit(candidate):
        return False
    if not _has_box(candidate):
        return False
    cand = candidate["bbox"]
    near_table = False
    narrow_neighbors = 0
    for unit in page_units:
        if unit is candidate or not _has_box(unit):
            continue
        box = unit["bbox"]
        vertically_near = box[1] <= cand[3] + 48.0 and box[3] >= cand[1] - 48.0
        if not vertically_near:
            continue
        if _is_table_like_unit(unit):
            near_table = True
            break
        if _narrow_column_unit(unit):
            narrow_neighbors += 1
    if near_table:
        return True
    text = (candidate.get("text") or "").strip()
    # Split/real chapter titles are short lines next to other short titles (CHAPTER / I /
    # INTRODUCTION). That pattern is not a schedule grid — only an actual table blocks them.
    if (
        CHAPTER_RE.match(text)
        or CHAPTER_ROMAN_RE.match(text)
        or CHAPTER_ARABIC_RE.match(text)
        or CHAPTER_LABEL_ONLY_RE.match(text)
        or _bare_chapter_numeral_kind(text)
    ):
        return False
    return narrow_neighbors >= 2


def _section_starts(units: list[dict]) -> dict[int, str]:
    """Pages whose opening lines start a chapter or chapter-like section.

    Scan the first few content lines (skip blanks / orphan labels) until prose body
    begins. Running heads that repeat the previous title are not new chapters.
    Chapter arabic/roman openers must be emphasized (heading, bold, or ALL CAPS);
    bare short titles are not enough (avoids table-cell false positives).
    """
    heads: dict[int, list[dict]] = defaultdict(list)
    for unit in units:
        text = (unit.get("text") or "").strip()
        if (unit.get("source") or "body") != "body" or not text:
            continue
        if unit.get("role") in {"pagination", "toc", "empty"}:
            continue
        if _is_table_like_unit(unit):
            continue
        # Short window at the top of the page (PDF often inserts a stray line above CHAPTER).
        if len(heads[unit["page_index"]]) < 6:
            heads[unit["page_index"]].append(unit)
    starts: dict[int, str] = {}
    previous_title = ""
    previous_kind = ""
    for page in sorted(heads):
        accepted = None
        page_heads = heads[page]
        for index, unit in enumerate(page_heads):
            text = unit["text"].strip()
            # Hit normal body prose — stop looking for a chapter opener on this page.
            if len(text) > 60 or text.endswith(".") or re.search(r"\.{2,}\s*\S+$|…", text):
                break
            kind = (
                "chapter_roman" if CHAPTER_ROMAN_RE.match(text)
                else "chapter_arabic" if CHAPTER_ARABIC_RE.match(text)
                else "back_matter" if BACK_MATTER_RE.match(text)
                else "preliminary" if PRELIM_HEADING_RE.match(text)
                else None
            )
            partner = None
            # Split opener: "CHAPTER" on one line, "I" / "1" on the next.
            if not kind and CHAPTER_LABEL_ONLY_RE.match(text) and index + 1 < len(page_heads):
                partner = page_heads[index + 1]
                partner_text = (partner.get("text") or "").strip()
                kind = _bare_chapter_numeral_kind(partner_text)
                if kind:
                    text = f"{text} {partner_text}"
            if not kind:
                continue
            role = str(unit.get("role") or "")
            emphasized = role.startswith("heading") or _is_bold(unit) or text.isupper()
            if partner is not None:
                partner_role = str(partner.get("role") or "")
                partner_text = (partner.get("text") or "").strip()
                emphasized = emphasized or partner_role.startswith("heading") or _is_bold(partner) or partner_text.isupper()
            bare_title = len(text.split()) <= 3 and not re.search(r"[,:;]", text)
            # Real chapter openers are emphasized; bare "Chapter 3" schedule cells are not.
            if kind in {"chapter_roman", "chapter_arabic"}:
                if not emphasized:
                    continue
                if _chapter_blocked_by_table_context(units, page, unit):
                    continue
                if partner is not None and _chapter_blocked_by_table_context(units, page, partner):
                    continue
            elif not (emphasized or bare_title):
                continue
            folded = text.casefold()
            # Running head / continued chapter label on later pages is not a new chapter.
            if previous_title and folded == previous_title:
                continue
            if kind in {"chapter_roman", "chapter_arabic"} and kind == previous_kind and folded == previous_title:
                continue
            accepted = (kind, folded)
            break
        if not accepted:
            if heads[page]:
                previous_title = heads[page][0]["text"].strip().casefold()
            continue
        kind, folded = accepted
        starts[page] = kind
        previous_title = folded
        previous_kind = kind
    return starts



def _docx_page_marks(parsed: dict, units: list[dict], page_count: int) -> list[dict]:
    """Word prints page numbers from header/footer fields, so compute each page's number from the section setup."""
    sections = parsed.get("sections") or [{}]
    page_sections = _docx_page_sections(parsed, units)
    marks = []
    counter = 0
    previous = None
    for page in range(page_count):
        index = page_sections.get(page, 0)
        setup = (sections[index] if index < len(sections) else {}).get("page_number") or {}
        first_of_section = index != previous
        previous = index
        counter = setup["start"] if first_of_section and setup.get("start") is not None else counter + 1
        if "shown" in setup:
            placement = {"where": setup.get("where"), "align": setup.get("align")} if setup["shown"] else None
            if first_of_section and setup.get("different_first_page"):
                placement = setup.get("first_page")
        else:
            # Section data saved by an older parser: only placement and a hidden first page.
            placement = {"where": setup.get("where"), "align": setup.get("align")} if setup.get("where") else None
            if first_of_section and setup.get("first_page_hidden"):
                placement = None
        mark = {"page": page, "shown": bool(placement and placement.get("where")), "value": counter,
                "style": setup.get("format") or "arabic", "unit": None}
        if mark["shown"]:
            mark["vertical"] = "top" if placement["where"] == "header" else "bottom"
            mark["horizontal"] = placement.get("align") or "left"
        marks.append(mark)
    return marks


def _pdf_page_marks(parsed: dict, units: list[dict], page_count: int) -> list[dict]:
    """The printed number nearest the top or bottom edge of each PDF page."""
    del parsed  # reserved for future metadata cross-checks
    by_page: dict[int, list[dict]] = defaultdict(list)
    for unit in units:
        by_page[unit["page_index"]].append(unit)
    marks = []
    for page in range(page_count):
        best = None
        page_units = by_page.get(page, [])
        for unit in page_units:
            height = float(unit.get("page_height") or 0)
            width = float(unit.get("page_width") or 0)
            if not height or not width:
                continue
            # Candidate if the line itself or any span sits in the header/footer band.
            band_hits: list[tuple[list[float], dict]] = []
            unit_bbox = unit.get("bbox")
            if unit_bbox and len(unit_bbox) >= 4:
                band_hits.append((list(unit_bbox), unit))
            for span in unit.get("spans") or []:
                span_bbox = span.get("bbox") if isinstance(span, dict) else None
                if span_bbox and len(span_bbox) >= 4:
                    band_hits.append((list(span_bbox), unit))
            in_band = False
            for bbox, _owner in band_hits:
                if bbox[1] <= height * 0.15 or bbox[3] >= height * 0.85:
                    in_band = True
                    break
            if not in_band:
                continue
            unit_text = (unit.get("text") or "").strip()
            # Chapter / section labels (CHAPTER I, Chapter 2) are not page folios —
            # their numerals sit in the header band on chapter-opening pages.
            if _is_section_opener_text(unit_text) or CHAPTER_RE.match(unit_text):
                continue
            unit_role = str(unit.get("role") or "")
            if unit_role.startswith("heading") and BARE_PAGE_TOKEN_RE.match(unit_text):
                # Standalone chapter numeral line ("I", "IV") under a CHAPTER label.
                continue
            # Split CHAPTER / I (any role): the bare numeral is the chapter id, not a folio.
            if _is_split_chapter_numeral_unit(unit, page_units):
                continue
            found = _page_token_from_unit(unit, page_count)
            if not found:
                continue
            token, geo_unit = found
            bbox = geo_unit.get("bbox") or unit.get("bbox")
            if not bbox or len(bbox) < 4:
                continue
            if bbox[1] <= height * 0.15:
                vertical, distance = "top", bbox[1]
            elif bbox[3] >= height * 0.85:
                vertical, distance = "bottom", height - bbox[3]
            else:
                # Folio found via trailing text while the digit span is still near the edge.
                vertical = "top" if bbox[1] <= height * 0.5 else "bottom"
                distance = bbox[1] if vertical == "top" else height - bbox[3]
            middle = (bbox[0] + bbox[2]) / 2 / width
            horizontal = "left" if middle < 0.4 else "right" if middle > 0.6 else "center"
            if best is None or distance < best[0]:
                best = (distance, unit, token, vertical, horizontal)
        if best is None:
            marks.append({"page": page, "shown": False, "value": None, "style": None, "unit": None})
            continue
        _distance, unit, (value, style), vertical, horizontal = best
        marks.append({"page": page, "shown": True, "value": value, "style": style, "unit": unit,
                      "vertical": vertical, "horizontal": horizontal})
    return marks


def _position_label(vertical: str | None, horizontal: str | None) -> str:
    return " ".join(part for part in (vertical, horizontal) if part) or "the specified position"


def _check_pagination(
    units: list[dict], rules: dict, stats: CategoryStats, collector: IssueCollector, parsed: dict | None = None
) -> None:
    pagination = rules.get("pagination") or {}
    position = pagination.get("position")
    vertical, horizontal = page_position_parts(position)
    chapter_rule = chapter_first_page_rule(pagination.get("first_page_of_chapter"))
    title_rule = title_page_rule(pagination.get("title_page"))
    prelim_style = canonical_preliminary_style(pagination.get("preliminary_style"))
    body_numbering = canonical_body_numbering(pagination.get("body_numbering"))
    is_pdf = (parsed or {}).get("metadata", {}).get("format") == "pdf"
    page_count = max((unit["page_index"] for unit in units), default=-1) + 1
    if is_pdf:
        page_count = max(page_count, len((parsed or {}).get("pages") or []))
    # Explicit "No page numbers" for the whole manuscript: do not require numbers anywhere.
    if pagination_omits_all_numbers(position):
        _pass_all(stats, max(0, page_count))
        return
    if not any((vertical, horizontal, chapter_rule, title_rule, prelim_style, body_numbering)):
        # Blank / IGNORE / missing pagination rules: not scored (0 units, leave applicable False).
        return
    stats.applicable = True
    markers = set(canonical_chapter_markers(pagination.get("chapter_markers"))) or set(DEFAULT_CHAPTER_MARKERS)
    if page_count <= 0:
        return
    marks = _pdf_page_marks(parsed or {}, units, page_count) if is_pdf else _docx_page_marks(parsed or {}, units, page_count)

    starts = _section_starts(units)
    chapter_pages = {page for page, kind in starts.items() if kind in markers and page > 0}
    body_start = min((page for page, kind in starts.items() if kind.startswith("chapter_")), default=None)
    # Cover/title pages usually omit the page number even when mechanics only say "skip first page".
    # Title page stays unset by default: only auto-hide when page 1 looks cover-like, or the field is set.
    cover_like = page_count >= 2 and not _page_has_body_structure(
        [unit for unit in units if unit.get("page_index") == 0]
    )
    has_title = (title_rule is not None and page_count >= 2) or cover_like
    if title_rule is None and cover_like:
        # Soft cover skip: hide the mark but keep counting (matches typical Word title sections).
        title_rule = "hidden_counted"

    # When chapter-first is "no number shown", a blank folio between a higher number and a
    # restart (10 → blank → 2) is a hidden chapter opener even without a CHAPTER label.
    # A continuous skip (10 → blank → 12) stays a real missing number.
    if chapter_rule == "hidden":
        for index, mark in enumerate(marks):
            page = mark["page"]
            if page <= 0 or mark.get("shown") or page in chapter_pages:
                continue
            previous = next(
                (
                    item
                    for item in reversed(marks[:index])
                    if item.get("shown") and isinstance(item.get("value"), int)
                ),
                None,
            )
            following = next(
                (
                    item
                    for item in marks[index + 1 :]
                    if item.get("shown") and isinstance(item.get("value"), int)
                ),
                None,
            )
            if not previous or not following:
                continue
            if following["page"] - previous["page"] != 2 or page != previous["page"] + 1:
                continue
            if following["value"] < previous["value"]:
                chapter_pages.add(page)

    title_counts = title_rule in {"hidden_counted", "shown"}
    split_blocks = bool(body_start)

    def block_of(page: int) -> str:
        return "prelim" if split_blocks and page < body_start else "body"

    expected_style = {"prelim": None, "body": None}
    if prelim_style == PRELIM_ROMAN and split_blocks:
        expected_style["prelim"] = "roman_lower"
    elif prelim_style == PRELIM_ARABIC:
        expected_style["prelim"] = "arabic"
        expected_style["body"] = "arabic"
    if (prelim_style or body_numbering) and (split_blocks or prelim_style != PRELIM_ROMAN):
        expected_style["body"] = "arabic"

    def expected_value(page: int) -> int | None:
        """The number the first numbered page of a block should carry, when the rules pin it down.

        Absolute folio pinning requires an explicit body_numbering continuous/restart rule.
        A title-page hide/count setting alone must not force page N → printed N after chapter gaps.
        """
        if block_of(page) == "body" and split_blocks:
            if body_numbering == BODY_RESTART:
                return page - body_start + 1
            if body_numbering == BODY_CONTINUOUS and title_rule:
                return page + (1 if title_counts else 0)
            return None
        if body_numbering == BODY_CONTINUOUS and title_rule:
            return page + (1 if title_counts else 0)
        if title_rule and block_of(page) == "prelim" and (prelim_style or split_blocks):
            return page + (1 if title_counts else 0)
        # body_numbering unset: never absolute-pin from title_page alone.
        return None

    last_shown: dict[str, tuple[int, int]] = {}
    for mark in marks:
        page = mark["page"]
        unit = mark.get("unit")
        loc = _location(page, None, "Pagination")
        loc["page_region"] = mark.get("vertical") or vertical or "top"
        align = mark.get("horizontal") or horizontal
        if align:
            loc["page_align"] = align
        shown = mark["shown"]
        printed = _format_page_value(mark["value"], mark["style"] or "arabic") if shown else ""
        chapter_want_pos: tuple[str, str] | None = None
        if page == 0 and has_title:
            want, rule_kind = ("hidden" if title_rule != "shown" else "main"), "title"
        elif page in chapter_pages and chapter_rule:
            if chapter_rule == "hidden":
                want, rule_kind = "hidden", "chapter"
            elif chapter_rule == "same":
                want, rule_kind = "main", "chapter"
            else:
                # Explicit chapter-first corner (top_left…bottom_right), including legacy bottom_center.
                parts = str(chapter_rule).split("_", 1)
                if (
                    len(parts) == 2
                    and parts[0] in {"top", "bottom"}
                    and parts[1] in {"left", "center", "right"}
                ):
                    want, rule_kind = "chapter_position", "chapter"
                    chapter_want_pos = (parts[0], parts[1])
                else:
                    # Unknown legacy token → treat as hide (prior behavior).
                    want, rule_kind = "hidden", "chapter"
        else:
            want, rule_kind = ("main" if (vertical or horizontal) else None), "page"
        checked = want is not None
        ok = True

        if want == "hidden" and rule_kind == "chapter":
            # Intentionally hidden chapter-first pages break the prior sequence so a
            # restart (or fresh count) after the gap is not compared to pre-chapter folios.
            last_shown.pop(block_of(page), None)

        if want == "hidden" and shown:
            ok = False
            if rule_kind == "title":
                collector.add(
                    "pagination_title_page",
                    "minor",
                    "Page number shown on the title page",
                    "The uploaded format hides the page number on page 1 (the title page).",
                    f"Page 1 shows the page number “{printed}”.",
                    "Hide the page number on the title page (Word: Different First Page).",
                    loc,
                )
            else:
                collector.add(
                    "pagination_chapter_first",
                    "minor",
                    "Page number shown on chapter first page",
                    "The uploaded format hides page numbers on the first page of each chapter.",
                    f"File page {page + 1} (printed “{printed}”) was treated as a chapter start but shows a page number.",
                    "Hide the page number on the first page of each chapter (Word: Different First Page).",
                    loc,
                )
        elif want in {"main", "bottom_center", "chapter_position"}:
            if want == "main":
                want_v, want_h = vertical, horizontal
            elif want == "bottom_center":
                want_v, want_h = "bottom", "center"
            else:
                want_v, want_h = chapter_want_pos or ("bottom", "center")
            if not shown:
                ok = False
                where = "this chapter's first page" if rule_kind == "chapter" else f"page {page + 1}"
                collector.add(
                    "pagination_missing",
                    "moderate",
                    "Page number missing",
                    "The uploaded format requires a page number on this page.",
                    f"No page number was found on {where}.",
                    f"Add a page number at the {_position_label(want_v, want_h)} of the page.",
                    loc,
                )
            elif (want_v and mark.get("vertical") != want_v) or (want_h and mark.get("horizontal") != want_h):
                ok = False
                actual = _position_label(mark.get("vertical"), mark.get("horizontal"))
                if rule_kind == "chapter" and want in {"bottom_center", "chapter_position"}:
                    collector.add(
                        "pagination_chapter_first",
                        "minor",
                        "Chapter first page number position differs",
                        (
                            "The uploaded format places the page number at the "
                            f"{_position_label(want_v, want_h)} on each chapter's first page."
                        ),
                        f"Page {page + 1} starts a chapter; its page number is at the {actual}.",
                        (
                            "Put the chapter's first-page number at the "
                            f"{_position_label(want_v, want_h)} (Word: Different First Page)."
                        ),
                        loc,
                    )
                else:
                    collector.add(
                        "pagination_position",
                        "moderate",
                        "Page number position differs",
                        "The page number is not in the position required by the uploaded format.",
                        f"The page number on page {page + 1} is at the {actual}; the format requires the "
                        f"{_position_label(want_v, want_h)}.",
                        f"Move the page number to the {_position_label(want_v, want_h)} of the page.",
                        loc,
                    )

        if shown and want != "hidden":
            block = block_of(page)
            style_needed = expected_style[block]
            if style_needed:
                checked = True
                if mark["style"] != style_needed:
                    ok = False
                    part = "preliminary pages" if block == "prelim" else "the main body"
                    collector.add(
                        "pagination_style",
                        "moderate",
                        "Page number style differs",
                        f"The uploaded format numbers {part} in {STYLE_LABELS[style_needed]}.",
                        f"Page {page + 1} is numbered “{printed}” ({STYLE_LABELS.get(mark['style'], 'unknown style')}).",
                        f"Use {STYLE_LABELS[style_needed]} page numbers for {part} (Word: Format Page Numbers).",
                        loc,
                    )
            previous = last_shown.get(block)
            # Same printed page can yield two edge tokens; do not invent a sequence jump on itself.
            if previous and previous[0] == page:
                expected = previous[1]
            elif body_numbering and previous:
                # Sequence continuation only when body_numbering is explicitly set.
                expected = previous[1] + (page - previous[0])
            else:
                # title_page alone must not absolute-pin (avoids page 12→2 false sequence).
                expected = expected_value(page) if body_numbering else None
            if expected is not None:
                checked = True
                if mark["value"] != expected:
                    ok = False
                    want_text = _format_page_value(expected, mark["style"] or "arabic")
                    if previous:
                        detail = (
                            f"Page {page + 1} is numbered “{printed}”, but after "
                            f"“{_format_page_value(previous[1], mark['style'] or 'arabic')}” on page {previous[0] + 1} "
                            f"it should be “{want_text}”."
                        )
                    elif block == "body" and split_blocks and body_numbering == BODY_RESTART:
                        detail = f"Chapter 1 starts on page {page + 1} numbered “{printed}”; it should restart at 1."
                    else:
                        detail = f"Page {page + 1} is numbered “{printed}”; counting from page 1 it should be “{want_text}”."
                    collector.add(
                        "pagination_sequence",
                        "moderate",
                        "Page numbers out of sequence",
                        "Page numbers skip, repeat, or restart where the uploaded format does not allow it.",
                        detail,
                        "Fix the page numbering so it counts up by one (Word: Format Page Numbers → Start at).",
                        loc,
                    )
            last_shown[block] = (page, mark["value"])

        if checked:
            stats.observe(ok)

TABLE_LABEL_RE = re.compile(r"^\s*table\s+(\d+(?:\.\d+)*)\b\s*[:.\-\u2013]?\s*(.*)$", re.I)
FIGURE_LABEL_RE = re.compile(r"^\s*(figure|fig\.?)\s+(\d+(?:\.\d+)*)\b\s*[:.\-\u2013]?\s*(.*)$", re.I)

CAPTION_LINE_ONE = "one_line"
CAPTION_LINE_LABEL_TITLE = "label_then_title"
CAPTION_LINE_TITLE_LABEL = "title_then_label"

_CAPTION_STRUCTURE_LABELS = {
    CAPTION_LINE_ONE: "label+number and title on one line",
    CAPTION_LINE_LABEL_TITLE: "label+number on line 1, title on line 2",
    CAPTION_LINE_TITLE_LABEL: "title on line 1, label+number on line 2",
}

# Template forms like: Table <name[1..n]>  /  Figure <n>  /  Table [1..n]
# Also schema forms that leave the number tag open before a colon/title:
#   Figure <number[1..n] : Figure Title <bold, underlined>
# Nested style tags must not swallow the number placeholder (otherwise structure
# stays unset and figures look weaker than tables). Tables and figures share this.
_TEMPLATE_CAPTION_LABEL_RE = re.compile(
    r"(?i)^\s*(table|figure|fig\.?)\s+"
    r"(?:"
    r"<(?:number|name|n|label)\[[^\]]+\]>"  # <number[1..n]>
    r"|<(?:number|name|n|label)\[[^\]]+\]"  # unclosed <number[1..n]
    r"|<(?:number|name|n|label)(?=[\s:>]|$)"  # bare <number before :/space
    r"|<[^<>\n]+>"  # other closed placeholders (no nested <)
    r"|\[[^\]]+\]"
    r"|\{\{[^}]+\}\}"
    r"|\(\s*n\s*\)"
    r"|\bn\b"
    r"|#"
    r"|\d+(?:\.\d+)*"
    r")"
    r"\s*[:.\-\u2013]?\s*(.*)$"
)

# Whole-line prose label slots only ("Table and its number", "Figure number").
# Must not match instructional sentences ("Table number in bold, title on the next line").
_PROSE_CAPTION_LABEL_RE = re.compile(
    r"(?i)^\s*(table|figure|fig\.?)\s+"
    r"(?:"
    r"and\s+its\s+(?:number|name|label)"
    r"|with\s+its\s+(?:number|name|label)"
    r"|its\s+(?:number|name|label)"
    r"|(?:numbers?|names?|labels?)"
    r")"
    r"\s*[:.\-\u2013]?\s*"
    r"(<\s*(?:bold|italic|underlin(?:e|ed))"
    r"(?:\s*,\s*(?:bold|italic|underlin(?:e|ed)))*\s*>)?"
    r"\s*$"
)


def _caption_template_label_match(line: str) -> re.Match | None:
    text = (line or "").strip()
    if not text:
        return None
    return (
        _TEMPLATE_CAPTION_LABEL_RE.match(text)
        or _PROSE_CAPTION_LABEL_RE.match(text)
        or TABLE_LABEL_RE.match(text)
        or FIGURE_LABEL_RE.match(text)
    )


_STYLE_ONLY_TAG_RE = re.compile(
    r"(?i)^\s*<\s*(?:bold|italic|underlin(?:e|ed))"
    r"(?:\s*,\s*(?:bold|italic|underlin(?:e|ed)))*\s*>\s*$"
)


def _caption_template_inline_title(match: re.Match) -> str:
    """Title text on the same line as the Table/Figure label, if any.

    Style-only trailing tags (``<bold, underlined>``) are not a title by themselves.
    """
    if match.re is FIGURE_LABEL_RE:
        raw = (match.group(3) or "").strip()
    else:
        raw = (match.group(2) or "").strip()
    if not raw or _STYLE_ONLY_TAG_RE.match(raw):
        return ""
    return raw


def _is_caption_title_rule_line(line: str) -> bool:
    """True when a Format Field line is a caption-title slot (not label+number alone)."""
    low = " ".join(str(line or "").lower().split())
    return bool(low and re.search(r"\btitles?\b", low))


def _structure_from_template_lines(lines: list[str]) -> str | None:
    """A/B/C from a layout template that uses separate lines (or a split Format Field list)."""
    parts = [str(line or "").strip() for line in lines if str(line or "").strip()]
    if len(parts) < 2:
        return None
    first_m = _caption_template_label_match(parts[0])
    second_m = _caption_template_label_match(parts[1])
    if first_m and not second_m:
        # "Table <name[1..n]>" / "Table and its number" then a title line
        if _caption_template_inline_title(first_m):
            return CAPTION_LINE_ONE
        # Companion must be a title slot — placement-only bullets stay unset.
        if _is_caption_title_rule_line(parts[1]):
            return CAPTION_LINE_LABEL_TITLE
        return None
    if second_m and not first_m:
        # Title line then "Table <name[1..n]>" / "Table and its number"
        if _is_caption_title_rule_line(parts[0]):
            return CAPTION_LINE_TITLE_LABEL
        return None
    return None


def _structure_from_single_template_line(line: str) -> str | None:
    """One-line template: 'Table <name[1..n]>TABLE TITLE' (title glued or spaced after label)."""
    match = _caption_template_label_match(line)
    if not match:
        return None
    if _caption_template_inline_title(match):
        return CAPTION_LINE_ONE
    return None


def _parse_caption_line_structure(rule_value) -> str | None:
    """Return A/B/C line-structure mode from the user's layout wording, or None if unset.

    Accepts a string (possibly with newlines) or a list of strings (Format Fields that
    were split on newlines). Template forms like ``Table <name[1..n]>`` are supported.
    """
    if isinstance(rule_value, list):
        parts = [str(item).strip() for item in rule_value if str(item).strip()]
        templ = _structure_from_template_lines(parts)
        if templ:
            return templ
        rule_text = "\n".join(parts)
    else:
        rule_text = str(rule_value or "")

    raw = rule_text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = [line.strip() for line in raw.split("\n") if line.strip()]
    templ = _structure_from_template_lines(raw_lines)
    if templ:
        return templ
    if len(raw_lines) == 1:
        single = _structure_from_single_template_line(raw_lines[0])
        if single:
            return single

    text = " ".join(raw.split()).lower()
    if not text:
        return None
    has_next_line = bool(
        re.search(
            r"\b(?:on\s+(?:the\s+)?(?:next|following|second|2nd)\s+line|two[\s-]lines?|separate\s+lines?)\b",
            text,
        )
    )
    has_one_line = bool(
        re.search(
            r"\b(?:on\s+(?:the\s+)?(?:same|one|a\s+single)\s+line|single[\s-]line|one[\s-]line)\b",
            text,
        )
    )
    # C: title first, then label+number (do not treat "above the table" as title-first).
    title_first = bool(
        re.search(r"\btitle\b.{0,40}\bon\s+(?:the\s+)?(?:first|1st|top)\s+line\b", text)
        or re.search(r"\btitle\s+first\b", text)
        or re.search(
            r"\btitle\b.{0,40}\b(?:first|before)\b.{0,40}\b(?:label|number|table|figure|fig\.?)\b",
            text,
        )
    )
    title_on_next = bool(
        re.search(r"\btitle\b.{0,20}\bon\s+(?:the\s+)?(?:next|following|second|2nd)\s+line\b", text)
    )
    if title_first and not title_on_next:
        return CAPTION_LINE_TITLE_LABEL
    # B wins when a next/second-line cue is present (even if "one line" names the label alone).
    if has_next_line:
        return CAPTION_LINE_LABEL_TITLE
    # A: one/same line with no two-line cue
    if has_one_line:
        return CAPTION_LINE_ONE
    return None


def _layout_style_scopes(rule_text: str) -> dict[str, set[str]]:
    """Map each style word to scopes drawn from nearby anchors in the rule text.

    Publisher/school wording varies a lot (“title in bold”, “Title <bold, underlined>”,
    “number in bold with the title underlined”, “captions in bold”). Scope follows the
    closest of title / number / caption within a window; otherwise whole-caption.
    Tables and figures share this parser — kind is not special-cased.
    """
    text = " ".join(str(rule_text or "").split()).lower()
    # “Title case” is casing, not a style anchor for bold/underline.
    masked = re.sub(r"title\s+case", "_____ ____", text)

    def _positions(pattern: str) -> list[int]:
        return [match.start() for match in re.finditer(pattern, masked)]

    anchors = {
        "title": _positions(r"\btitle\b"),
        "number": _positions(r"\bnumbers?\b"),
        "caption": _positions(r"\bcaptions?\b"),
    }
    window = 48

    def _scopes_for(style_pattern: str) -> set[str]:
        found: set[str] = set()
        for match in re.finditer(style_pattern, masked):
            pos = match.start()
            # Prefer the noun before the style word (“number in bold”, “Title <bold>”).
            # Only look ahead when nothing precedes (“bold title”).
            preceding: tuple[int, str] | None = None
            following: tuple[int, str] | None = None
            for name, positions in anchors.items():
                for anchor_pos in positions:
                    if anchor_pos <= pos and pos - anchor_pos <= window:
                        distance = pos - anchor_pos
                        if preceding is None or distance < preceding[0]:
                            preceding = (distance, name)
                    elif anchor_pos > pos and anchor_pos - pos <= window:
                        distance = anchor_pos - pos
                        if following is None or distance < following[0]:
                            following = (distance, name)
            nearest = preceding or following
            found.add(nearest[1] if nearest else "whole")
        return found

    return {
        "bold": _scopes_for(r"\bbold\b"),
        "italic": _scopes_for(r"\bitalic\b"),
        "underline": _scopes_for(r"\bunderlin(?:e|ed)\b"),
    }


def _layout_rule_parts(rule_raw) -> list[str]:
    """Keep list entries separate so cross-section wording cannot bleed into captions."""
    if isinstance(rule_raw, list):
        return [str(item).strip() for item in rule_raw if str(item).strip()]
    text = _layout_rule_text(rule_raw)
    return [text] if text else []


def _layout_part_clauses(part: str) -> list[str]:
    """Split a layout bullet into sentence-like clauses so title-page wording cannot bleed."""
    text = " ".join(str(part or "").split()).strip()
    if not text:
        return []
    bits = re.split(r"(?<=[.!?])\s+|\s*;\s*|\s+\|\s+", text)
    return [bit.strip(" \t-:|") for bit in bits if bit and bit.strip(" \t-:|")]


def _is_caption_scoped_layout_part(part: str) -> bool:
    """True when a layout bullet/sentence is about table/figure captions, not headings/cover."""
    low = " ".join(str(part or "").lower().split())
    if not low:
        return False
    # "tables/figures included in one document" is manuscript packaging, not a caption rule.
    if re.search(
        r"\b(?:tables?|figures?|captions?)\b.{0,50}\b(?:included|contain(?:ed|s)?|one\s+document|same\s+document|single\s+document)\b"
        r"|\b(?:one|single|same)\s+document\b.{0,50}\b(?:tables?|figures?|sections?|captions?)\b",
        low,
    ) and not re.search(
        r"\b(?:caption\s+title|table\s+title|figure\s+title|fig\.?\s+title|"
        r"above|below|under|beneath|bold|italic|underline|title\s+case|all[\s-]?caps)\b",
        low,
    ):
        return False
    has_caption_object = bool(
        re.search(r"\b(captions?|tables?|figures?|fig\.?)\b", low)
    )
    heading_or_cover = bool(
        re.search(
            r"\b(heading\s*[1-6]?|chapter\s+(?:title|number|heading)|title\s+page|cover\s+page|"
            r"manuscript\s+title|running\s+head)\b",
            low,
        )
    )
    if heading_or_cover and not has_caption_object:
        return False
    if has_caption_object:
        return True
    # Placement-only bullets without an object stay eligible (legacy single-field rules).
    if re.search(r"\b(above|below|under|beneath|centered?|left|right|bold|italic|underline)\b", low):
        return not heading_or_cover
    return False


def _clause_states_caption_casing(clause: str) -> tuple[bool, bool]:
    """Return (upper, title_case) only when the clause itself is about caption/table/figure titles."""
    low = " ".join(str(clause or "").lower().split())
    if not low:
        return False, False
    # Title-page / heading casing must never arm caption checks (Rule #1: only explicit rules).
    if re.search(
        r"\b(heading\s*[1-6]?|chapter\s+(?:title|number|heading)|title\s+page|cover\s+page|"
        r"manuscript\s+title|running\s+head|paper\s+title|document\s+title)\b",
        low,
    ) and not re.search(r"\b(captions?|table\s+title|figure\s+title|fig\.?\s+title)\b", low):
        return False, False
    about_caption_title = bool(
        re.search(
            r"\b(?:captions?|table\s+titles?|figure\s+titles?|fig\.?\s+titles?)\b"
            r"|\b(?:tables?|figures?|fig\.?)\b.{0,40}\b(?:titles?|captions?)\b"
            r"|\b(?:titles?|captions?)\b.{0,40}\b(?:tables?|figures?|fig\.?)\b",
            low,
        )
    )
    # Short caption-field templates: "… title in italic title case …"
    if not about_caption_title and re.search(
        r"\b(?:the\s+)?titles?\b.{0,30}\b(?:title\s+case|all[\s-]?caps|uppercase|capital letters)\b",
        low,
    ):
        about_caption_title = _is_caption_scoped_layout_part(low)
    if not about_caption_title:
        return False, False
    upper = bool(re.search(r"\b(all[\s-]?caps|uppercase|capital letters|in caps)\b", low))
    title_case = "title case" in low
    return upper, title_case


def _caption_casing_from_parts(parts: list[str]) -> tuple[bool, bool]:
    """Derive ALL CAPS / Title Case only from explicit caption-title casing clauses."""
    upper = False
    title_case = False
    for part in parts:
        for clause in _layout_part_clauses(part) or [part]:
            clause_upper, clause_title = _clause_states_caption_casing(clause)
            upper = upper or clause_upper
            title_case = title_case or clause_title
    if upper:
        title_case = False
    return upper, title_case


def _rule_wants_caption_title(text: str, line_structure: str | None) -> bool:
    """True when the saved rule actually asks for a caption title (not 'title case' / title page)."""
    if line_structure:
        return True
    low = " ".join(str(text or "").lower().split())
    if not low:
        return False
    scrubbed = re.sub(r"\btitle\s+case\b", " ", low)
    scrubbed = re.sub(r"\btitle\s+page\b", " ", scrubbed)
    scrubbed = re.sub(r"\bmanuscript\s+title\b", " ", scrubbed)
    scrubbed = re.sub(r"\b(?:paper|document|chapter)\s+title\b", " ", scrubbed)
    scrubbed = re.sub(r"\s+", " ", scrubbed).strip()
    if re.search(r"\bcaptions?\b", scrubbed):
        return True
    if re.search(r"\b(?:table|figure|fig\.?)\s+titles?\b", scrubbed):
        return True
    if re.search(r"\btitles?\b", scrubbed) and re.search(
        r"\b(?:tables?|figures?|fig\.?|captions?)\b", scrubbed
    ):
        return True
    # Template tokens such as ``Table Title`` / ``<... Title ...>``.
    if re.search(r"<\s*[^>]*\btitle\b", low) or re.search(
        r"\b(?:table|figure)\s+title\b", low
    ):
        return True
    return False


def _layout_expectations(rule_raw) -> dict:
    """What a table or figure rule actually requires, read from the saved wording."""
    parts = _layout_rule_parts(rule_raw)
    caption_parts = [part for part in parts if _is_caption_scoped_layout_part(part)]
    # Styles/placement use caption-scoped text when available; fall back to all parts
    # only when nothing looked caption-specific (single legacy string with no keywords).
    scoped_for_styles = caption_parts if caption_parts else parts
    rule_text = " ".join(scoped_for_styles)
    text = " ".join(str(rule_text or "").split()).lower()
    upper, title_case = _caption_casing_from_parts(parts if parts else [rule_text])
    above = bool(re.search(r"\b(above|over)\b", text)) and not bool(
        re.search(r"\b(below|under|beneath)\b", text) and not re.search(r"\b(above|over)\b", text)
    )
    below = bool(re.search(r"\b(below|under|beneath)\b", text)) and not above
    if re.search(r"\b(above|over)\b", text) and re.search(r"\b(below|under|beneath)\b", text):
        above = bool(
            re.search(
                r"\b(placed|put|set|positioned|sit(?:s|ting)?)\s+above\b|\babove\s+(?:the|it|each)",
                text,
            )
        )
        below = bool(
            re.search(
                r"\b(placed|put|set|positioned|sit(?:s|ting)?)\s+below\b|\bbelow\s+(?:the|it|each)",
                text,
            )
        )
        if above and below:
            above, below = False, False

    scopes = _layout_style_scopes(text)
    bold_scopes = scopes["bold"]
    italic_scopes = scopes["italic"]
    underline_scopes = scopes["underline"]

    title_bold = "title" in bold_scopes
    number_bold = "number" in bold_scopes
    title_italic = "title" in italic_scopes
    title_underline = "title" in underline_scopes
    number_underline = "number" in underline_scopes
    # Whole-caption styles only when the wording is not already title/number scoped.
    bold = bool(bold_scopes & {"whole", "caption"}) and not title_bold and not number_bold
    italic = bool(italic_scopes & {"whole", "caption"}) and not title_italic
    underline = (
        bool(underline_scopes & {"whole", "caption"})
        and not title_underline
        and not number_underline
    )
    line_structure = _parse_caption_line_structure(rule_raw)

    return {
        "upper": upper,
        "title_case": title_case,
        "above": above and not below,
        "below": below and not above,
        "bold": bold,
        "italic": italic,
        "underline": underline,
        "number_bold": number_bold,
        "title_bold": title_bold,
        "title_italic": title_italic,
        "title_underline": title_underline,
        "number_underline": number_underline,
        "wants_title": _rule_wants_caption_title(text, line_structure),
        "line_structure": line_structure,
    }

def _caption_pieces(unit: dict) -> list[dict]:
    return list(unit.get("line_runs") or unit.get("spans") or unit.get("runs") or [])


def _bbox_union(pieces: list[dict]) -> list[float] | None:
    xs0: list[float] = []
    ys0: list[float] = []
    xs1: list[float] = []
    ys1: list[float] = []
    for piece in pieces:
        bbox = piece.get("bbox")
        if not bbox or len(bbox) < 4:
            continue
        try:
            xs0.append(float(bbox[0]))
            ys0.append(float(bbox[1]))
            xs1.append(float(bbox[2]))
            ys1.append(float(bbox[3]))
        except (TypeError, ValueError):
            continue
    if not xs0:
        return None
    return [min(xs0), min(ys0), max(xs1), max(ys1)]


def _caption_issue_loc_unit(
    unit: dict,
    *,
    title_unit: dict | None = None,
    title: str | None = None,
    title_pieces: list[dict] | None = None,
    prefer_title: bool = False,
) -> dict:
    """Point findings at the caption title when that is what failed — not the Table/Figure label."""
    if not prefer_title:
        return unit
    if title_unit is not None:
        return title_unit
    needle = " ".join(str(title or "").split()).strip()
    pieces = list(title_pieces or [])
    bbox = _bbox_union(pieces)
    if not needle and bbox is None:
        return unit
    loc_unit = dict(unit)
    if needle:
        loc_unit["text"] = needle
    if bbox is not None:
        loc_unit["bbox"] = bbox
    return loc_unit


def _caption_pieces_search_text(pieces: list[dict]) -> tuple[str, list[tuple[int, int, dict]]]:
    """Join caption spans for title/number matching, restoring spaces word-splits drop.

    Alignment may replace a line with per-word spans that omit inter-word spaces.
    Insert a single space between adjacent tokens when neither side already has
    boundary whitespace, then return (joined_text, piece_ranges).
    """
    parts: list[str] = []
    ranges: list[tuple[int, int, dict]] = []
    pos = 0
    prev_text = ""
    for piece in pieces:
        text = str(piece.get("text") or "")
        if not text:
            continue
        if prev_text and not prev_text[-1].isspace() and not text[0].isspace():
            # Keep "Fig." + "1" / "1." + ")" tight; space normal word boundaries.
            if not (prev_text[-1] in "([{/" or text[0] in ".,;:)]}%"):
                parts.append(" ")
                pos += 1
        start = pos
        parts.append(text)
        pos += len(text)
        ranges.append((start, pos, piece))
        prev_text = text
    return "".join(parts), ranges


def _caption_title_style_pieces(pieces: list[dict], title: str) -> list[dict]:
    """Runs/spans that cover the caption title only — not the Figure/Table number label.

    Rules often require the title underlined/bold while the label stays plain. Matching
    is driven by the extracted title text from whatever wording the user's format uses.
    """
    needle = " ".join(str(title or "").split()).strip()
    if not needle or not pieces:
        return []
    full, ranges = _caption_pieces_search_text(pieces)
    # Prefer the title after the label (usual “Figure N Title…” layout).
    idx = full.lower().rfind(needle.lower())
    if idx < 0:
        return []
    end = idx + len(needle)
    out: list[dict] = []
    for start, stop, piece in ranges:
        if stop <= idx or start >= end:
            continue
        out.append(piece)
    return out


def _caption_number_style_pieces(pieces: list[dict], title: str) -> list[dict]:
    """Runs/spans covering the Table/Figure label + number, excluding the title text."""
    if not pieces:
        return []
    needle = " ".join(str(title or "").split()).strip()
    if not needle:
        return list(pieces)
    full, ranges = _caption_pieces_search_text(pieces)
    idx = full.lower().rfind(needle.lower())
    if idx <= 0:
        return []
    out: list[dict] = []
    for start, stop, piece in ranges:
        if start >= idx:
            continue
        out.append(piece)
    return out


def _looks_like_caption_body_prose(text: str) -> bool:
    """True when text after a Table/Figure label is a body note, not a caption title.

    Structural shape only (Rule #1): sentence punctuation, or a long word run that
    titles do not use. Short titles (a few words, optional ALL CAPS) stay eligible.
    """
    value = " ".join(str(text or "").split()).strip()
    if not value:
        return False
    words = value.split()
    # A terminal sentence mark with real wording → explanatory paragraph.
    if len(words) >= 6 and re.search(r'[.?!]"?$', value):
        return True
    # Long runs are body notes even without a final period (wrapped first lines).
    if len(words) >= 15:
        return True
    if re.match(
        r"(?i)^(this|these|the\s+following|as\s+shown|as\s+illustrated|note\s+that|source)\b",
        value,
    ) and len(words) >= 6:
        return True
    return False


def _caption_title_candidate(text: str, pattern: re.Pattern) -> bool:
    """True when a nearby line can be a caption title (not another label / prose)."""
    value = " ".join(str(text or "").split()).strip()
    if not value or len(value) > 180:
        return False
    if pattern.match(value) or TABLE_LABEL_RE.match(value) or FIGURE_LABEL_RE.match(value):
        return False
    if _is_caption_prose_reference(value):
        return False
    if _looks_like_caption_body_prose(value):
        return False
    return True


def _caption_unit_top(unit: dict | None) -> float | None:
    """Top of unit bbox when known (PDF Y grows downward)."""
    if not unit:
        return None
    bbox = unit.get("bbox")
    if not bbox or len(bbox) < 2:
        return None
    try:
        return float(bbox[1])
    except (TypeError, ValueError):
        return None


def _caption_nearby_title(
    units: list[dict], index: int, direction: int, pattern: re.Pattern, *, limit: int = 4
) -> dict | None:
    """Nearest same-page title candidate in ``direction`` (+1 below / -1 above).

    Prefers role=caption continuations. Short body/heading_other title lines still
    count when they pass ``_caption_title_candidate`` (so unit tests and unscored
    soft titles work). Body prose / uncertain lines never become titles.
    """
    if direction not in (-1, 1) or limit < 1:
        return None
    unit = units[index]
    page = unit.get("page_index")
    label_y = _caption_unit_top(unit)
    label_bbox = unit.get("bbox") if _has_box(unit) else None
    label_h = (
        max(8.0, float(label_bbox[3]) - float(label_bbox[1]))
        if label_bbox and len(label_bbox) >= 4
        else float(_dominant_size(unit) or 11.0)
    )
    # Title sits within a few line-heights; body notes farther away stay out.
    max_gap = max(3.5 * label_h, 2.0 * float(_dominant_size(unit) or 11.0))
    stepped = 0
    cursor = index + direction
    while 0 <= cursor < len(units) and stepped < limit:
        neighbor = units[cursor]
        if neighbor.get("page_index") != page:
            break
        text = (neighbor.get("text") or "").strip()
        if not text:
            cursor += direction
            stepped += 1
            continue
        role = neighbor.get("role") or "body"
        neighbor_y = _caption_unit_top(neighbor)
        if label_y is not None and neighbor_y is not None:
            if abs(neighbor_y - label_y) > max_gap:
                break
        if role in {"pagination", "toc"}:
            break
        if _looks_like_caption_body_prose(text) or _is_caption_prose_reference(text):
            break
        if _caption_title_candidate(text, pattern):
            # Short title lines near a grid are often demoted to table/uncertain;
            # still count them for arrangement detection. Reject wide multi-cell rows.
            if role in {"table", "figure"}:
                try:
                    from app.indent_check import _looks_like_table_row

                    if _looks_like_table_row(neighbor) and len(text.split()) >= 8:
                        break
                except Exception:
                    pass
            return neighbor
        if role in {"table", "figure", "uncertain"}:
            break
        # Another label / long prose ends the caption neighborhood.
        break
    return None


def _detect_caption_line_structure(
    units: list[dict], index: int, kind: str, pattern: re.Pattern, match: re.Match
) -> tuple[str, str, dict | None]:
    """Return (structure, title_text, title_unit) for the caption at units[index].

    Prefer a title below the label (label-then-title) over a short line above.
    When PDF reading order flips neighbors, bbox Y decides which side the title
    is on.
    """
    unit = units[index]
    if kind == "table":
        inline_title = (match.group(2) or "").strip()
    else:
        inline_title = (match.group(3) or "").strip()
    if inline_title:
        return CAPTION_LINE_ONE, inline_title, None

    below = _caption_nearby_title(units, index, 1, pattern)
    above = _caption_nearby_title(units, index, -1, pattern)
    label_y = _caption_unit_top(unit)
    below_y = _caption_unit_top(below)
    above_y = _caption_unit_top(above)

    # A real title under the label always wins over a short heading above
    # (do not use Y-proximity — blanks between Table N and title make the
    # heading look "closer" and recreate the false title-then-label flag).
    if below is not None:
        # Neighbor listed after the label but drawn above it → title-then-label.
        if label_y is not None and below_y is not None and below_y < label_y - 1.0:
            return CAPTION_LINE_TITLE_LABEL, (below.get("text") or "").strip(), below
        return CAPTION_LINE_LABEL_TITLE, (below.get("text") or "").strip(), below

    if above is not None:
        # Neighbor listed before the label but drawn below it → label-then-title.
        if label_y is not None and above_y is not None and above_y > label_y + 1.0:
            return CAPTION_LINE_LABEL_TITLE, (above.get("text") or "").strip(), above
        return CAPTION_LINE_TITLE_LABEL, (above.get("text") or "").strip(), above

    return CAPTION_LINE_ONE, "", None

def _flag_caption(
    collector: IssueCollector,
    issue_type: str,
    unit: dict,
    title: str,
    detail: str,
    fix: str,
    *,
    measured=None,
    expected=None,
    excerpt: str | None = None,
) -> None:
    loc = _unit_location(
        unit,
        "Captions",
        measured=measured,
        expected=expected,
        element=unit.get("role") or "caption",
    )
    hint = " ".join(str(excerpt or "").split()).strip()
    if hint:
        loc["excerpt"] = hint[:140]
    collector.add(
        issue_type,
        "minor",
        title,
        "This table or figure does not follow the layout saved in format mechanics.",
        detail,
        fix,
        loc,
    )


def _check_one_caption(
    unit,
    kind: str,
    match: re.Match,
    expect: dict,
    collector: IssueCollector,
    *,
    units: list[dict] | None = None,
    index: int | None = None,
) -> bool:
    """Check one caption (with optional adjacent title line). Returns True when it passed.

    Callers may pass a single ``unit`` (style tests) or ``units`` + ``index`` (full scan)
    so two-line captions can resolve the title from a neighbor.
    """
    if units is None:
        units = [unit]
        index = 0
    elif index is None:
        index = 0
    unit = units[index]
    text = (unit.get("text") or "").strip()
    failed = False
    pattern = TABLE_LABEL_RE if kind == "table" else FIGURE_LABEL_RE
    structure, title, title_unit = _detect_caption_line_structure(units, index, kind, pattern, match)
    excerpt_hint = " ".join(part for part in (text, title) if part).strip()

    def flag(
        issue_type: str,
        title_text: str,
        detail: str,
        fix: str,
        *,
        measured=None,
        expected=None,
        loc_unit: dict | None = None,
        excerpt: str | None = None,
    ) -> None:
        nonlocal failed
        failed = True
        target = loc_unit or unit
        _flag_caption(
            collector,
            issue_type,
            target,
            title_text,
            detail,
            fix,
            measured=measured,
            expected=expected,
            excerpt=excerpt if excerpt is not None else (excerpt_hint or text),
        )

    if kind == "table":
        label = "Table"
    else:
        prefix = match.group(1) or ""
        label = "Figure"
        if prefix.lower().startswith("fig") and not prefix.lower().startswith("figure"):
            flag(
                "figure_caption",
                "Figure caption prefix differs",
                f"Found “{text}”; the format expects the caption to start with Figure and a number.",
                "Rewrite the caption so it starts with Figure and the figure number.",
                measured=text,
                expected="Figure N …",
            )

    pieces = _caption_pieces(unit)
    title_pieces = (
        _caption_pieces(title_unit)
        if title_unit is not None
        else (_caption_title_style_pieces(pieces, title) or (pieces if len(pieces) == 1 else []))
    )
    number_pieces = _caption_number_style_pieces(pieces, title) or (
        pieces if len(pieces) == 1 else []
    )
    title_loc = _caption_issue_loc_unit(
        unit,
        title_unit=title_unit,
        title=title,
        title_pieces=title_pieces,
        prefer_title=True,
    )

    wanted_structure = expect.get("line_structure")
    if wanted_structure and structure != wanted_structure:
        flag(
            f"{kind}_caption_line_structure",
            f"{label} caption line structure differs",
            (
                f"Detected {_CAPTION_STRUCTURE_LABELS.get(structure, structure)}; "
                f"the format requires {_CAPTION_STRUCTURE_LABELS.get(wanted_structure, wanted_structure)}."
            ),
            f"Rewrite this {label.lower()} caption so its line layout matches the format rule.",
            measured=_CAPTION_STRUCTURE_LABELS.get(structure, structure),
            expected=_CAPTION_STRUCTURE_LABELS.get(wanted_structure, wanted_structure),
            # Prefer the title line when present; excerpt keeps label+title for locate.
            loc_unit=title_loc if title else unit,
            excerpt=excerpt_hint or text,
        )

    if expect.get("wants_title") and not title:
        flag(
            f"{kind}_caption",
            f"{label} caption is missing its title",
            f"Found “{text}”; the format expects a {label.lower()} number and a title.",
            f"Add the {label.lower()} title on the caption line required by the format.",
            measured=text,
            expected=f"{label} N + title",
        )
    if title and expect.get("upper"):
        letters = [ch for ch in title if ch.isalpha()]
        if letters and not all(ch.isupper() for ch in letters):
            flag(
                f"{kind}_caption",
                f"{label} title is not in the required caption form",
                f"Found “{title}”; the format expects the {label.lower()} title in capital letters.",
                f"Retype the {label.lower()} title in capital letters.",
                measured=title,
                expected="ALL CAPS title",
                loc_unit=title_loc,
                excerpt=title,
            )
    elif title and expect.get("title_case") and not _is_title_case(title):
        flag(
            f"{kind}_caption",
            f"{label} title is not in the required caption form",
            f"Found “{title}”; the format expects the {label.lower()} title in Title Case.",
            f"Retype the {label.lower()} title in Title Case.",
            measured=title,
            expected="Title Case",
            loc_unit=title_loc,
            excerpt=title,
        )

    style_checks: list[tuple] = []
    if expect.get("bold"):
        style_checks.append(
            (
                "bold",
                pieces,
                f"{kind}_caption_style",
                0.6,
                f"{label} caption is not bold",
                f"Found “{text}”; the format expects this {label.lower()} caption in bold.",
                f"Select the {label.lower()} caption and turn on bold.",
            )
        )
    if expect.get("title_bold") and title_pieces:
        style_checks.append(
            (
                "bold",
                title_pieces,
                f"{kind}_caption_style",
                0.55,
                f"{label} title is not bold",
                f"Found “{title}”; the format expects the {label.lower()} title in bold.",
                f"Select the {label.lower()} title and turn on bold.",
            )
        )
    if (expect.get("italic") or expect.get("title_italic")) and title_pieces:
        style_checks.append(
            (
                "italic",
                title_pieces,
                f"{kind}_caption_style",
                0.4,
                f"{label} caption is not italic",
                f"Found “{title or text}”; the format expects italic text in this {label.lower()} caption.",
                f"Select the {label.lower()} title and turn on italic.",
            )
        )
    if expect.get("underline"):
        style_checks.append(
            (
                "underline",
                pieces,
                f"{kind}_caption_style",
                0.4,
                f"{label} caption is not underlined",
                f"Found “{text}”; the format expects this {label.lower()} caption underlined.",
                f"Select the {label.lower()} caption and turn on underline.",
            )
        )
    if expect.get("title_underline") and title_pieces:
        style_checks.append(
            (
                "underline",
                title_pieces,
                f"{kind}_caption_style",
                0.4,
                f"{label} title is not underlined",
                f"Found “{title}”; the format expects the {label.lower()} title underlined.",
                f"Select the {label.lower()} title and turn on underline.",
            )
        )
    if expect.get("number_bold") and number_pieces:
        style_checks.append(
            (
                "bold",
                number_pieces,
                f"{kind}_caption_style",
                0.55,
                f"{label} number is not bold",
                f"Found “{text}”; the format expects the {label.lower()} number in bold.",
                f"Select the {label.lower()} number and turn on bold.",
            )
        )
    if expect.get("number_underline") and number_pieces:
        style_checks.append(
            (
                "underline",
                number_pieces,
                f"{kind}_caption_style",
                0.55,
                f"{label} number is not underlined",
                f"Found “{text}”; the format expects the {label.lower()} number underlined.",
                f"Select the {label.lower()} number and turn on underline.",
            )
        )

    for attr, target_pieces, issue_type, threshold, issue_title, detail, fix in style_checks:
        if not target_pieces:
            continue
        # Skip attributes the parser could not measure (e.g. PDF without underline
        # strokes) so we never invent false negatives from missing data.
        if not any(attr in piece for piece in target_pieces):
            continue
        if _share(target_pieces, attr) < threshold:
            title_focused = "title" in issue_title.lower()
            flag(
                issue_type,
                issue_title,
                detail,
                fix,
                measured=f"not {attr}",
                expected=attr,
                loc_unit=title_loc if title_focused else unit,
                excerpt=(title if title_focused and title else None),
            )
    return not failed

def _is_table_unit(unit: dict) -> bool:
    # WHY: a single definition must win. An earlier duplicate that also checked
    # table_row was overwritten here, so unmarked PDF cells (table_row only)
    # leaked into body spacing/indent. Keep table_row in this canonical helper.
    return bool(
        unit.get("table_row")
        or unit.get("source") == "table"
        or unit.get("role") == "table"
    )


def _is_decorative_drawing(unit: dict) -> bool:
    """Logos, seals, and icons are not manuscript figures that need Figure n captions."""
    bbox = unit.get("bbox")
    if not bbox or len(bbox) < 4:
        return False
    width = float(bbox[2]) - float(bbox[0])
    height = float(bbox[3]) - float(bbox[1])
    # Under ~1.5" on both sides → decorative, not a content figure.
    limit = 1.5 * PT_PER_INCH
    return width > 0 and height > 0 and width < limit and height < limit


def _is_figure_unit(unit: dict) -> bool:
    if _is_table_unit(unit):
        return False
    if _is_decorative_drawing(unit):
        return False
    return bool(unit.get("has_drawing")) or unit.get("source") == "figure" or unit.get("role") == "figure"


def _layout_rule_text(value) -> str:
    """Normalize table/figure layout rules whether saved as a list or a single string."""
    if isinstance(value, list):
        return " ".join(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, str):
        return value.strip()
    return ""


def _object_clusters(units: list[dict], predicate) -> list[list[int]]:
    clusters: list[list[int]] = []
    current: list[int] = []
    for index, unit in enumerate(units):
        if predicate(unit) and ((unit.get("text") or "").strip() or unit.get("has_drawing")):
            current.append(index)
            continue
        if current:
            clusters.append(current)
            current = []
    if current:
        clusters.append(current)
    return clusters


def _nearest_caption(units: list[dict], cluster: list[int], pattern: re.Pattern, direction: int) -> int | None:
    start = cluster[0] - 1 if direction < 0 else cluster[-1] + 1
    step = -1 if direction < 0 else 1
    page = units[cluster[0]].get("page_index")
    seen = 0
    index = start
    while 0 <= index < len(units) and seen < 8:
        unit = units[index]
        if unit.get("page_index") != page and abs((unit.get("page_index") or 0) - (page or 0)) > 1:
            break
        text = (unit.get("text") or "").strip()
        role = unit.get("role") or "body"
        # Interior table/figure text is never a caption neighbor (role classifier).
        if role in {"table", "figure", "uncertain", "pagination", "toc"}:
            index += step
            continue
        # Real Figure/Table labels still count even if table_row was set by gap heuristics,
        # but only when the role classifier kept them as caption/body (outside the grid).
        caption_hit = bool(
            text
            and pattern.match(text)
            and not _is_caption_prose_reference(text)
            and role in {"caption", "body"}
        )
        if text and (caption_hit or not _is_table_unit(unit)):
            seen += 1
            if caption_hit:
                return index
            if seen >= 4 and len(text) > 80:
                break
        index += step
    return None


def _is_title_or_cover_page(units: list[dict], page: int | None) -> bool:
    """True for a multi-page manuscript's cover/title page (no body structure).

    Used to skip line spacing, alignment, and figure-caption checks on decorative
    first pages (PaperPilot title page, school covers) without requiring a
    pagination ``title_page`` mechanics field.
    """
    if page is None:
        return False
    page = int(page)
    if page != 0:
        return False
    # Single-page files are scored as body — do not treat the only page as a cover.
    if max((int(unit.get("page_index") or 0) for unit in units), default=0) < 1:
        return False
    page_units = [unit for unit in units if int(unit.get("page_index") or 0) == 0]
    return not _page_has_body_structure(page_units)


def _check_object_placement(
    units: list[dict],
    kind: str,
    expect: dict,
    collector: IssueCollector,
    stats: CategoryStats | None = None,
) -> None:
    if not expect["above"] and not expect["below"]:
        return
    pattern = TABLE_LABEL_RE if kind == "table" else FIGURE_LABEL_RE
    predicate = _is_table_unit if kind == "table" else _is_figure_unit
    label = "Table" if kind == "table" else "Figure"
    wanted = "above" if expect["above"] else "below"
    for cluster in _object_clusters(units, predicate):
        anchor = units[cluster[0]]
        if kind == "figure" and _is_title_or_cover_page(units, anchor.get("page_index")):
            continue
        before = _nearest_caption(units, cluster, pattern, -1)
        after = _nearest_caption(units, cluster, pattern, 1)
        if before is None and after is None:
            _flag_caption(
                collector,
                f"{kind}_caption_missing",
                anchor,
                f"{label} is missing its caption",
                f"This {label.lower()} has no “{label} n” caption; the format requires one {wanted} it.",
                f"Add a {label} number and title {wanted} this {label.lower()}.",
            )
            if stats is not None:
                stats.observe(False)
            continue
        present = before if wanted == "above" else after
        other = after if wanted == "above" else before
        if present is None and other is not None:
            _flag_caption(
                collector,
                f"{kind}_caption_placement",
                units[other],
                f"{label} caption is on the wrong side",
                f"The caption is {'below' if wanted == 'above' else 'above'} the {label.lower()}; "
                f"the format requires it {wanted}.",
                f"Move the {label.lower()} caption so it sits {wanted} the {label.lower()}.",
            )
            if stats is not None:
                stats.observe(False)
        elif present is not None and stats is not None:
            stats.observe(True)


def _check_captions(
    units: list[dict],
    rules: dict,
    collector: IssueCollector,
    stats: CategoryStats | None = None,
) -> None:
    table_raw = rules.get("table_layout_requirements") or rules.get("table_layout")
    figure_raw = rules.get("figure_layout_requirements") or rules.get("figure_layout")
    table_rules = "" if rule_unset(table_raw) else table_raw
    figure_rules = "" if rule_unset(figure_raw) else figure_raw
    if not table_rules and not figure_rules:
        return
    if stats is not None:
        stats.applicable = True
    kinds = []
    if table_rules:
        # Pass raw list/newlines so template line-structure survives.
        kinds.append(("table", TABLE_LABEL_RE, _layout_expectations(table_raw)))
    if figure_rules:
        kinds.append(("figure", FIGURE_LABEL_RE, _layout_expectations(figure_raw)))
    for kind, pattern, expect in kinds:
        for index, unit in enumerate(units):
            if (unit.get("source") or "body") in CHROME_SOURCES:
                continue
            text = (unit.get("text") or "").strip()
            if not text or _is_caption_prose_reference(text):
                continue
            # Role classifier is source of truth: table/figure interior text and
            # non-caption roles are never scored as caption lines. Unit tests may
            # set source=table without running annotate — honor that too.
            role = unit.get("role") or "body"
            if role in {"table", "figure", "uncertain", "pagination", "toc", "empty"}:
                continue
            if _is_table_unit(unit) and role != "caption":
                continue
            match = pattern.match(text)
            if match:
                ok = _check_one_caption(
                    unit,
                    kind,
                    match,
                    expect,
                    collector,
                    units=units,
                    index=index,
                )
                if stats is not None:
                    stats.observe(ok)
        # Placement findings stay in the issue list, but units are already counted
        # on caption lines — do not double-count the same object in Captions stats.
        _check_object_placement(units, kind, expect, collector, None)

def _expected_citation_families(style: str) -> set[str]:
    """Marker families allowed for the uploaded citation_style."""
    normalized = str(style or "").strip().upper()
    if normalized in {"IEEE", "VANCOUVER"}:
        return {"numeric"}
    if normalized == "MLA":
        return {"mla"}
    if normalized in {"APA", "HARVARD", "TURABIAN", "CHICAGO"}:
        return {"apa"}
    return set()


def _citation_marker_families(text: str) -> set[str]:
    """Which in-text marker families appear in a line (numeric / apa / mla)."""
    raw = text or ""
    found: set[str] = set()
    if IN_TEXT_NUMERIC_RE.search(raw):
        found.add("numeric")
    if IN_TEXT_APA_RE.search(raw):
        found.add("apa")
    if IN_TEXT_MLA_RE.search(raw):
        found.add("mla")
    return found


def _citation_family_phrase(family: str) -> str:
    """Human label for a marker family — describes markers, not the whole paper."""
    key = str(family or "").strip().lower()
    if key == "mla":
        return "MLA-style"
    if key == "numeric":
        return "numeric (IEEE-style)"
    if key == "apa":
        return "author-year (APA-style)"
    return key or "unknown"


def _citation_format_why(style: str, wrong_families: set[str]) -> tuple[str, str, str]:
    """summary, explanation, measured_value for a citation_format hit.

    Wording names marker families only (no 'this paper is MLA' overclaim).
    """
    style_name = str(style or "").strip().upper() or "required"
    ordered = sorted(wrong_families)
    phrases = [_citation_family_phrase(item) for item in ordered]
    if not phrases:
        measured = ""
        explanation = (
            f"In-text marker syntax does not match the uploaded {style_name} format. "
            "This check compares citation marker syntax only; it does not validate sources."
        )
    elif len(phrases) == 1:
        measured = ordered[0]
        explanation = (
            f"This line uses a {phrases[0]} in-text marker, which does not match "
            f"the uploaded {style_name} format. "
            "This check compares citation marker syntax only; it does not validate sources."
        )
    else:
        measured = ", ".join(ordered)
        joined = ", ".join(phrases[:-1]) + f" and {phrases[-1]}"
        explanation = (
            f"This line uses {joined} in-text markers, which do not match "
            f"the uploaded {style_name} format. "
            "This check compares citation marker syntax only; it does not validate sources."
        )
    summary = f"In-text markers do not follow the uploaded {style_name} format."
    return summary, explanation, measured


def _check_citations(
    units: list[dict],
    text: str,
    rules: dict,
    collector: IssueCollector,
    stats: CategoryStats | None = None,
) -> None:
    """Score in-text citation markers only — never the References / Bibliography list."""
    style = str(rules.get("citation_style") or "").upper()
    if not style or rule_unset(rules.get("citation_style")):
        # Blank / IGNORE / missing citation style: not scored (0 units, leave applicable False).
        return
    from app.citation_ml import classify_citation
    from app.indent_check import _reference_section_line_ids

    allowed = _expected_citation_families(style)
    if not allowed:
        # Unrecognized citation style: not scored.
        return

    reference_ids = _reference_section_line_ids(units)

    def _skip_citation_unit(unit: dict) -> bool:
        """Skip non-body targets and the reference list; only in-text markers count."""
        if id(unit) in reference_ids:
            return True
        if unit.get("source") == "table" or unit.get("role") in {"table", "caption", "figure"}:
            return True
        if unit.get("table_row") or unit.get("has_drawing"):
            return True
        unit_text = unit.get("text") or ""
        if "\t" in unit_text or unit_text.count("  ") >= 3:
            return True
        return False

    # Count markers from body lines only (ignore bibliography numbering / years).
    numeric = author_year = mla = 0
    for unit in units:
        if _skip_citation_unit(unit):
            continue
        raw = unit.get("text") or ""
        numeric += len(IN_TEXT_NUMERIC_RE.findall(raw))
        author_year += len(IN_TEXT_APA_RE.findall(raw))
        mla += len(IN_TEXT_MLA_RE.findall(raw))
    if numeric + author_year + mla == 0:
        return

    if stats is not None:
        stats.applicable = True

    # Per-marker (per-unit): flag any body line that contains a marker family the
    # uploaded style does not allow. Minority wrong citations are no longer
    # hidden by document-level majority vote.
    for unit in units:
        if _skip_citation_unit(unit):
            continue
        raw = unit.get("text") or ""
        families = _citation_marker_families(raw)
        if not families:
            continue
        wrong = families - allowed
        if stats is not None:
            stats.observe(not wrong)
        if not wrong:
            continue
        summary, explanation, measured = _citation_format_why(style, wrong)
        collector.add(
            "citation_format",
            "moderate",
            "Citation format does not match the uploaded style",
            summary,
            explanation,
            f"Reformat in-text citations using {style} conventions.",
            _unit_location(
                unit,
                "Citations",
                measured=measured or None,
                expected=style,
            ),
        )

    format_pins = {
        (loc.get("page"), loc.get("line"))
        for loc in (collector.items.get("citation_format") or {}).get("locations") or []
    }
    # CHICAGO/TURABIAN/HARVARD share author-year markers with APA for this classifier.
    style_aliases = {
        "APA": {"APA", "HARVARD", "CHICAGO", "TURABIAN"},
        "HARVARD": {"APA", "HARVARD", "CHICAGO", "TURABIAN"},
        "CHICAGO": {"APA", "HARVARD", "CHICAGO", "TURABIAN"},
        "TURABIAN": {"APA", "HARVARD", "CHICAGO", "TURABIAN"},
        "IEEE": {"IEEE", "VANCOUVER"},
        "VANCOUVER": {"IEEE", "VANCOUVER"},
        "MLA": {"MLA"},
    }
    expected_set = style_aliases.get(style, {style})

    for unit in units:
        if _skip_citation_unit(unit):
            continue
        raw = (unit.get("text") or "").strip()
        matches = IN_TEXT_NUMERIC_RE.findall(raw) + IN_TEXT_APA_RE.findall(raw) + IN_TEXT_MLA_RE.findall(raw)
        if not matches:
            continue
        snippet = matches[0]
        predicted = classify_citation(snippet)
        if not predicted or predicted["style_confidence"] < 0.62:
            continue
        predicted_style = predicted["citation_style"]
        detail = (
            f"The citation classifier predicted {predicted_style} with "
            f"{predicted['style_confidence']:.0%} confidence."
        )
        if predicted_style not in expected_set and predicted_style != style:
            loc = _unit_location(unit, "Citations")
            if (loc.get("page"), loc.get("line")) in format_pins:
                continue
            collector.add(
                "citation_style_ml",
                "moderate",
                "Citation style does not match the uploaded format",
                f"A citation appears to follow {predicted_style} instead of the uploaded {style} format.",
                detail,
                f"Rewrite this citation using {style} format from the uploaded mechanics.",
                loc,
            )


def _page_has_body_structure(page_units: list[dict]) -> bool:
    """A normal manuscript page has a section heading, a paragraph, or a table.

    Those pages are never the title page, even when they are the first page the
    scanner counted or the preview is showing a high printed page number.
    """
    for unit in page_units:
        if (unit.get("source") or "body") in CHROME_SOURCES:
            continue
        text = (unit.get("text") or "").strip()
        if not text:
            continue
        if unit.get("role") == "table" or unit.get("source") == "table":
            return True
        if _is_heading_role(unit.get("role")) and (
            CHAPTER_RE.match(text) or PRELIM_HEADING_RE.match(text) or BACK_MATTER_RE.match(text)
        ):
            return True
        if unit.get("role") in {"body", "caption"} and len(text) >= 80 and unit.get("source") != "table":
            return True
    return False


def _mark_title_page(units: list[dict], rules: dict) -> None:
    """Mark only real title-page lines. Later pages keep heading, body, and table roles.

    Structural cover detection runs for every multi-page manuscript (not only when
    pagination.title_page is set). The pagination field still controls page-number
    hide/count behavior separately via ``title_page_rule``.
    """
    _ = rules  # folio hide/count uses title_page_rule elsewhere; cover marking is structural
    if max((unit["page_index"] for unit in units), default=0) < 1:
        return
    first = [unit for unit in units if unit.get("page_index") == 0]
    if _page_has_body_structure(first):
        return
    for unit in first:
        if (unit.get("source") or "body") in CHROME_SOURCES:
            continue
        if unit.get("role") in {"empty", "pagination", "table", "caption", "toc"}:
            continue
        text = (unit.get("text") or "").strip()
        if not text or len(text) > 160:
            continue
        style = str(unit.get("style") or "").lower()
        # Real Heading styles / chapter titles stay headings - never “title page”.
        if HEADING_STYLE_RE.search(style) or CHAPTER_RE.match(text):
            continue
        unit["content_role"] = unit.get("role")
        unit["title_page_text"] = True
        unit["role"] = "title_page"


def _share(pieces: list[dict], key: str) -> float:
    total = flagged = 0
    for piece in pieces:
        length = len(re.sub(r"\s", "", str(piece.get("text") or "")))
        total += length
        if piece.get(key):
            flagged += length
    return flagged / total if total else 0.0


MINOR_TITLE_WORDS = {
    "a", "an", "the", "and", "but", "or", "nor", "for", "so", "yet", "as", "at", "by", "in", "of",
    "on", "to", "up", "via", "with", "from", "into", "over", "per", "vs",
}


def _is_title_case(text: str) -> bool:
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", text)
    letters = [ch for ch in text if ch.isalpha()]
    if not words or (len(letters) > 3 and all(ch.isupper() for ch in letters)):
        return False
    return all(word[0].isupper() for index, word in enumerate(words) if index == 0 or word.lower() not in MINOR_TITLE_WORDS)


def _heading_groups(units: list[dict]) -> list[tuple[str, list[dict]]]:
    """(level, lines) per heading: a Word paragraph, or a single PDF line."""
    groups: list[tuple[str, list[dict]]] = []
    for unit in units:
        role = unit.get("role")
        if not _is_heading_role(role) or not (unit.get("text") or "").strip():
            continue
        if (unit.get("source") or "body") != "body":
            continue
        key = unit.get("paragraph_index")
        if groups and key is not None and groups[-1][1][0].get("paragraph_index") == key:
            groups[-1][1].append(unit)
        else:
            groups.append((role, [unit]))
    return groups


def _check_heading_styles(units: list[dict], rules: dict, stats: CategoryStats, collector: IssueCollector) -> None:
    styles = (rules.get("font") or {}).get("heading_styles") or {}
    if not styles:
        return
    stats.applicable = True
    for level, lines in _heading_groups(units):
        wanted = styles.get(level)
        if not wanted:
            continue
        text = " ".join((unit.get("text") or "").strip() for unit in lines)
        pieces = [piece for unit in lines for piece in (unit.get("spans") or unit.get("line_runs") or unit.get("runs") or [])]
        problems: list[str] = []
        if "bold" in wanted and (_share(pieces, "bold") >= 0.6) != wanted["bold"]:
            problems.append("bold" if wanted["bold"] else "not bold")
        if "italic" in wanted and (_share(pieces, "italic") >= 0.6) != wanted["italic"]:
            problems.append("italic" if wanted["italic"] else "not italic")
        if wanted.get("case") == "upper":
            letters = [ch for ch in text if ch.isalpha()]
            if letters and not all(ch.isupper() for ch in letters) and _share(pieces, "caps") < 0.6:
                problems.append("in ALL CAPS")
        elif wanted.get("case") == "title" and not _is_title_case(text):
            problems.append("in Title Case")
        alignment = lines[0].get("alignment")
        if wanted.get("alignment") == "center" and alignment and alignment != "center":
            problems.append("centered")
        elif wanted.get("alignment") == "left" and alignment and alignment not in {"left", "justify"}:
            problems.append("aligned left")
        stats.observe(not problems)
        if not problems:
            continue
        label = _heading_label(level)
        required = ", ".join(problems)
        collector.add(
            f"{level}_style",
            "minor",
            f"{label} style differs",
            f"This {label} does not follow the heading style required by the uploaded format.",
            f"“{text[:80]}” should be {required}.",
            f"Format this {label} so it is {required}.",
            _unit_location(lines[0], "Fonts"),
        )


DOUBLE_SPACE_RE = re.compile(r"(?<=\S)[ \u00a0]{2,}(?=\S)")
SENTENCE_GAP_RE = re.compile(r"[.!?][\"'’”)\]]?([ \u00a0]+)(?=[\"'“(]?[A-Z])")
ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "prof", "st", "vs", "al", "pp", "p", "no", "vol", "jr", "sr", "e.g", "i.e", "etc", "fig", "eq"}


def _word_spacing_problem(text: str, rule: str) -> tuple[int, str] | None:
    """(character offset, problem) for the first spacing mistake in a paragraph."""
    if rule == WORD_SPACING_SINGLE:
        match = DOUBLE_SPACE_RE.search(text)
        return (match.start(), "two or more spaces in a row") if match else None
    for match in DOUBLE_SPACE_RE.finditer(text):
        if text[match.start() - 1] not in ".!?\"'’”)]":
            return match.start(), "two or more spaces between words"
    for match in SENTENCE_GAP_RE.finditer(text):
        if len(match.group(1)) != 1:
            continue
        word = re.search(r"(\S+)$", text[: match.start() + 1])
        token = (word.group(1) if word else "").strip("\"'’”)(").rstrip(".!?").lower()
        if len(token) <= 1 or token in ABBREVIATIONS:
            continue
        return match.start(1), "one space after the end of a sentence"
    return None


def _check_word_spacing(
    units: list[dict], parsed: dict, rules: dict, stats: CategoryStats, collector: IssueCollector
) -> None:
    raw_word = rules.get("word_spacing")
    rule = canonical_word_spacing(raw_word)
    if rule not in {WORD_SPACING_SINGLE, WORD_SPACING_TWO}:
        # Blank / IGNORE / missing word spacing: not scored (0 units, leave applicable False).
        return
    stats.applicable = True
    paragraph_text = {
        paragraph.get("paragraph_index"): str(paragraph.get("text") or "")
        for paragraph in parsed.get("paragraphs") or []
    }
    seen: set = set()
    for unit in units:
        if unit.get("role") not in {"body", "caption"} and not _is_heading_role(unit.get("role")):
            continue
        if (unit.get("source") or "body") != "body":
            continue
        key = unit.get("paragraph_index")
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
            text = paragraph_text.get(key, unit.get("text") or "")
        else:
            text = unit.get("text") or ""
        if len(text.strip()) < 2 or "\t" in text.strip() or re.search(r"\.{3,}|…", text):
            continue
        problem = _word_spacing_problem(text, rule)
        stats.observe(problem is None)
        if problem is None:
            continue
        offset, what = problem
        loc = _unit_location(unit, "Spacing")
        loc["excerpt"] = " ".join(text[max(0, offset - 40): offset + 40].split())
        expected = "one space between words" if rule == WORD_SPACING_SINGLE else "two spaces after each sentence"
        collector.add(
            "word_spacing",
            "minor",
            "Word spacing differs",
            "Spacing between words or sentences does not match the uploaded format.",
            f"This paragraph has {what}; the format requires {expected}.",
            "Use Find and Replace to replace two spaces with one."
            if rule == WORD_SPACING_SINGLE
            else "Put two spaces after each sentence and one space between words.",
            loc,
        )


def _filter_unset_heading_font_issues(issues: list[dict], mechanics_rules: dict) -> list[dict]:
    """Drop font-size findings for heading levels with no headingN_size in the format.

    Unset Heading 1 must never appear on Issues just because Heading 2/3 have sizes.
    Also strips list-bracket leaks ("[11.0]") from issue text. Role contradictions from
    Gemini are discarded in gemini_client / enrichment before wording is applied.
    """
    font = mechanics_rules.get("font") if isinstance(mechanics_rules.get("font"), dict) else {}
    sized = set(_heading_sizes(font, include_legacy=False).keys())
    kept: list[dict] = []
    for issue in issues:
        issue_type = str(issue.get("issue_type") or "")
        match = re.fullmatch(r"font_size_(heading\d+)", issue_type)
        if match and match.group(1) not in sized:
            continue
        # Titles like "Heading 1 font size differs" without a matching size rule.
        title = str(issue.get("title") or "")
        title_match = re.match(r"Heading\s+(\d+)\s+font size", title, re.I)
        if title_match:
            role = f"heading{title_match.group(1)}"
            if role not in sized and issue_type.startswith("font_size"):
                continue
        # Bracket cleanup only - Gemini role contradictions are rejected in gemini_client
        # before wording is applied (no post-hoc Heading→body rewrite reliance).
        for key in ("explanation", "recommendation", "summary"):
            text = issue.get(key)
            if isinstance(text, str) and "[" in text:
                issue[key] = re.sub(r"\[(\d+(?:\.\d+)?)\]", r"\1", text)
        for loc in issue.get("locations") or []:
            if not isinstance(loc, dict):
                continue
            for key in ("explanation", "recommendation", "summary"):
                text = loc.get(key)
                if isinstance(text, str) and "[" in text:
                    loc[key] = re.sub(r"\[(\d+(?:\.\d+)?)\]", r"\1", text)
        kept.append(issue)
    return kept


def _coerce_mechanics_rules(mechanics_rules) -> dict:
    """Custom/partial mechanics must always be a dict — never crash scan startup."""
    return mechanics_rules if isinstance(mechanics_rules, dict) else {}


def run_compliance_scan(
    parsed: dict,
    mechanics_rules: dict,
    tier: str = "free",
    on_progress=None,
    assist_items: list | None = None,
) -> dict:
    mechanics_rules = _coerce_mechanics_rules(mechanics_rules)
    parsed = parsed if isinstance(parsed, dict) else {"text": "", "metadata": {}, "pages": []}
    units = _document_units(parsed, mechanics_rules)
    _annotate_roles(units, mechanics_rules)
    _mark_title_page(units, mechanics_rules)
    # Keys must match BREAKDOWN_ORDER exactly ("Spacing", never "Line Spacing").
    stats = {name: CategoryStats() for name in BREAKDOWN_ORDER}
    if "Spacing" not in stats and "Line Spacing" in stats:
        stats["Spacing"] = stats["Line Spacing"]
    stats.setdefault("Spacing", CategoryStats())
    stats.setdefault("Captions", CategoryStats())
    collector = IssueCollector()
    checks = (
        ("Checking fonts", lambda: _check_fonts(units, mechanics_rules, stats["Fonts"], collector)),
        ("Checking heading styles", lambda: _check_heading_styles(units, mechanics_rules, stats["Fonts"], collector)),
        ("Checking margins", lambda: _check_margins(parsed, units, mechanics_rules, stats["Margins"], collector)),
        ("Checking indentation", lambda: _check_indentation(units, mechanics_rules, stats["Indentation"], collector)),
        ("Checking spacing", lambda: _check_spacing(units, mechanics_rules, stats["Spacing"], collector)),
        ("Checking word spacing", lambda: _check_word_spacing(units, parsed, mechanics_rules, stats["Spacing"], collector)),
        ("Checking alignment", lambda: _check_alignment(units, mechanics_rules, stats["Alignment"], collector)),
        ("Checking page numbers", lambda: _check_pagination(units, mechanics_rules, stats["Pagination"], collector, parsed)),
        ("Checking captions", lambda: _check_captions(units, mechanics_rules, collector, stats["Captions"])),
        ("Checking citations", lambda: _check_citations(units, parsed.get("text", ""), mechanics_rules, collector, stats["Citations"])),
    )
    total_checks = len(checks)
    for index, (label, run_check) in enumerate(checks, start=1):
        if on_progress:
            on_progress(index, total_checks, label)
        run_check()
    raw_issues = _filter_unset_heading_font_issues(collector.result(), mechanics_rules)
    # Gemini enrichment can take a while on large issue sets — surface it as scoring.
    if on_progress:
        on_progress(total_checks, total_checks, "Writing issue explanations")
    issues = enrich_compliance_issues(raw_issues, mechanics_rules, tier)
    # Re-apply after enrichment so Gemini cannot reintroduce unset Heading N findings
    # or list-bracket expected values from sizes_points.
    issues = _filter_unset_heading_font_issues(issues, mechanics_rules)
    issues.sort(key=lambda issue: (SEVERITY_ORDER.get(issue["severity"], 2), issue["issue_type"]))
    page_count = max((unit["page_index"] for unit in units), default=-1) + 1
    if (parsed.get("metadata") or {}).get("format") == "pdf":
        page_count = max(page_count, len(parsed.get("pages") or []))
    pagination = _pagination_meta(parsed, mechanics_rules)
    result = build_scoring_payload(stats, issues)
    # Visual/image assist is independent of scoring — never merge into issues or units.
    assist_findings: list = []
    marked = [
        item
        for item in (assist_items or [])
        if isinstance(item, dict) and item.get("assist_required") is not False
    ]
    if marked:
        try:
            from app.mechanics_gemini import assist_visual_mechanics

            assist_findings = assist_visual_mechanics(marked, parsed, mechanics_rules)
        except Exception:
            # Never silent when custom assist_items exist — surface unavailable explicitly.
            assist_findings = [
                {
                    "assist_item_id": item.get("id"),
                    "kind": item.get("kind") or "other",
                    "title": "AI assist unavailable",
                    "summary": "Gemini assist could not run for this requirement.",
                    "recommendation": "Review this visual/image requirement manually.",
                    "confidence": 0.0,
                    "status": "unavailable",
                }
                for item in marked[:40]
            ]
    result.update(
        {
            "issues": issues,
            "sections": build_sections(result["scoring"]),
            "page_count": page_count,
            "pagination": pagination,
            "assist_findings": assist_findings,
        }
    )
    return result

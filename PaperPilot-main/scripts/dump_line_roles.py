#!/usr/bin/env python3
"""Investigation dump: per-line roles, geometry, and column-guard probe.

Rule #1: outputs are for diagnosis only — never tune thresholds from these PDFs.

Usage (from PaperPilot-main/):
  .\\.venv\\Scripts\\python.exe scripts\\dump_line_roles.py path\\to\\a.pdf [more.pdf ...]
  .\\.venv\\Scripts\\python.exe scripts\\dump_line_roles.py --rules path\\to\\rules.json path\\to\\a.pdf
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

# Investigation-only default Format Fields (structure, not a document template).
DEFAULT_RULES = {
    "line_spacing": 1.5,
    "alignment": "justify",
    "font": {"body_size": 12, "body_font": "Times New Roman"},
    "table_layout_requirements": [
        "Table number with its title on the next line, title in capital letters, both above the table."
    ],
    "figure_layout_requirements": [
        "Figure number with its title on the next line, below the figure."
    ],
}


def _load_rules(path: str | None) -> dict:
    if not path:
        return dict(DEFAULT_RULES)
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"Rules file must be a JSON object: {path}")
    return data


def _cluster_column_count(units: list[dict], page: int) -> tuple[int, list[float]]:
    """Geometry-only left-edge mode count for dump (not a production classifier)."""
    lefts: list[float] = []
    for unit in units:
        if int(unit.get("page_index") or 0) != page:
            continue
        if not (unit.get("text") or "").strip():
            continue
        bbox = unit.get("bbox") or []
        if len(bbox) < 4:
            continue
        width = float(bbox[2]) - float(bbox[0])
        page_w = float(unit.get("page_width") or 612) or 612.0
        if width < 40 or width > 0.85 * page_w:
            continue
        lefts.append(round(float(bbox[0]) / 4.0) * 4.0)
    if len(lefts) < 6:
        return (1 if lefts else 0), []
    counts = Counter(lefts)
    modes = [edge for edge, n in counts.most_common(6) if n >= max(3, len(lefts) // 10)]
    # Count modes separated by a gutter-scale gap derived from page geometry.
    page_w = next(
        (
            float(u.get("page_width") or 612)
            for u in units
            if int(u.get("page_index") or 0) == page
        ),
        612.0,
    )
    min_sep = max(36.0, 0.12 * page_w)
    kept: list[float] = []
    for mode in sorted(modes):
        if not kept or (mode - kept[-1]) >= min_sep:
            kept.append(mode)
    return max(1, len(kept)), kept


def _column_guard_report(data: bytes) -> dict:
    from app.documents import (
        DocumentError,
        MULTI_COLUMN_MESSAGE,
        _assert_pdf_single_column,
        _page_has_side_by_side_columns,
        _pdf_page_line_boxes,
    )
    import fitz

    pages = []
    try:
        _assert_pdf_single_column(data)
        guard = "PASS"
        guard_error = None
    except DocumentError as exc:
        guard = "REJECT"
        guard_error = str(exc)

    with fitz.open(stream=data, filetype="pdf") as doc:
        for index in range(int(doc.page_count or 0)):
            page = doc.load_page(index)
            w = float(page.rect.width or 612) or 612.0
            h = float(page.rect.height or 792) or 792.0
            boxes = _pdf_page_line_boxes(page, page_width=w, page_height=h)
            dual = _page_has_side_by_side_columns(boxes, page_width=w, page_height=h)
            pages.append(
                {
                    "page_index": index,
                    "box_count": len(boxes),
                    "guard_sees_dual_column": bool(dual),
                }
            )
    return {
        "assert_single_column": guard,
        "assert_error": guard_error,
        "message_if_reject": MULTI_COLUMN_MESSAGE if guard == "REJECT" else None,
        "pages": pages,
    }


def _role_evidence(unit: dict) -> str:
    bits = []
    role = unit.get("role")
    if role:
        bits.append(f"role={role}")
    if unit.get("role_evidence"):
        bits.append(str(unit.get("role_evidence")))
    if unit.get("table_row") or unit.get("source") == "table":
        bits.append("table_mark")
    if unit.get("has_drawing"):
        bits.append("drawing")
    if unit.get("soft_wrap_continuation"):
        bits.append("soft_wrap")
    if unit.get("caption_continuation"):
        bits.append("caption_continuation")
    return "; ".join(bits) if bits else "none"


def dump_pdf(path: Path, rules: dict) -> dict:
    from app.compliance import _annotate_roles, _coerce_mechanics_rules, _document_units
    from app.documents import parse_document

    data = path.read_bytes()
    guard = _column_guard_report(data)
    parsed = parse_document(data, "pdf")
    mech = _coerce_mechanics_rules(rules)
    units = _document_units(parsed, mech)
    _annotate_roles(units, mech)

    by_page_cols: dict[int, dict] = {}
    max_cols = 0
    for page in {int(u.get("page_index") or 0) for u in units}:
        count, modes = _cluster_column_count(units, page)
        by_page_cols[page] = {"column_modes": count, "mode_x": modes}
        max_cols = max(max_cols, count)

    lines = []
    for index, unit in enumerate(units):
        text = (unit.get("text") or "").replace("\n", " ").strip()
        bbox = unit.get("bbox")
        lines.append(
            {
                "i": index,
                "page": int(unit.get("page_index") or 0),
                "line_index": unit.get("line_index"),
                "paragraph_index": unit.get("paragraph_index"),
                "column": unit.get("column"),
                "bbox": [round(float(v), 2) for v in bbox[:4]] if bbox and len(bbox) >= 4 else None,
                "text": text[:160],
                "role": unit.get("role"),
                "evidence": _role_evidence(unit),
            }
        )

    # Flag dump-level dual-column suspicion that still passed the upload guard.
    leak = None
    if guard["assert_single_column"] == "PASS" and max_cols >= 2:
        leak = (
            f"Dump left-edge clustering saw up to {max_cols} modes on a page, "
            "but assert_single_column_document PASSED. Guard requires flowing "
            "dual-column geometry (_modes_form_flowing_columns); dump modes alone "
            "are not sufficient to reject (tables/indents/callouts can share modes)."
        )
        dual_pages = [p for p in guard["pages"] if p["guard_sees_dual_column"]]
        if dual_pages:
            leak += f" Guard dual-flag pages={ [p['page_index'] for p in dual_pages] } (unexpected PASS)."

    return {
        "pdf": str(path),
        "page_count": max((int(u.get("page_index") or 0) for u in units), default=-1) + 1,
        "line_count": len(units),
        "role_counts": dict(Counter(str(u.get("role")) for u in units)),
        "column_count_max": max_cols,
        "columns_by_page": by_page_cols,
        "column_guard": guard,
        "column_guard_leak_note": leak,
        "lines": lines,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--rules", default=None)
    parser.add_argument("--out", default=None, help="Write JSON summary to this path")
    args = parser.parse_args()
    rules = _load_rules(args.rules)
    reports = []
    for pdf in args.pdfs:
        if not pdf.exists():
            print(f"MISSING: {pdf}", file=sys.stderr)
            continue
        report = dump_pdf(pdf, rules)
        reports.append(report)
        print("=" * 72)
        print(f"PDF: {report['pdf']}")
        print(f"pages={report['page_count']} lines={report['line_count']} roles={report['role_counts']}")
        print(f"column_count_max(dump)={report['column_count_max']}")
        print(f"assert_single_column={report['column_guard']['assert_single_column']}")
        if report["column_guard_leak_note"]:
            print(f"NOTE: {report['column_guard_leak_note']}")
        for line in report["lines"]:
            print(
                f"p{line['page']} i{line['i']} role={line['role']!s:16} "
                f"para={line['paragraph_index']!s:4} bbox={line['bbox']} "
                f"| {line['text'][:90]!s}"
            )
            print(f"    evidence: {line['evidence']}")
    if args.out:
        Path(args.out).write_text(json.dumps(reports, indent=2), encoding="utf-8")
        print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

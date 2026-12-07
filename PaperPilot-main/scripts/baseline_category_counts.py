#!/usr/bin/env python3
"""Baseline / before-after category issue and unit counts for investigation PDFs.

Rule #1: never tune thresholds from these files.

Usage:
  .\\.venv\\Scripts\\python.exe scripts\\baseline_category_counts.py [--tag baseline] pdf...
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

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
    "first_line_indent_inches": 0.5,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--rules", default=None)
    parser.add_argument("--tag", default="baseline")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    from app.compliance import run_compliance_scan
    from app.documents import parse_document

    rules = dict(DEFAULT_RULES)
    if args.rules:
        rules.update(json.loads(Path(args.rules).read_text(encoding="utf-8")))

    out_dir = Path(args.out) if args.out else ROOT / "testdata" / "baselines"
    out_dir.mkdir(parents=True, exist_ok=True)

    summaries = []
    for pdf in args.pdfs:
        if not pdf.exists():
            print(f"MISSING {pdf}", file=sys.stderr)
            continue
        parsed = parse_document(pdf.read_bytes(), "pdf")
        result = run_compliance_scan(parsed, rules, tier="pro")
        scoring = result.get("scoring") or {}
        categories = scoring.get("categories") or []
        units = scoring.get("units") or {}
        overall = scoring.get("overall") or {}
        issues = result.get("issues") or []
        by_type = Counter(i.get("issue_type") for i in issues)
        loc_counts = Counter()
        for issue in issues:
            loc_counts[str(issue.get("issue_type"))] += len(issue.get("locations") or [])
        breakdown = {
            item.get("category"): {
                "checked": item.get("units_checked"),
                "passed": item.get("units_passed"),
                "failed": item.get("units_failed"),
                "undetermined": item.get("units_undetermined"),
                "percent": (item.get("score") or {}).get("value"),
                "status": item.get("status"),
            }
            for item in categories
            if isinstance(item, dict)
        }
        row = {
            "tag": args.tag,
            "pdf": str(pdf),
            "page_count": result.get("page_count"),
            "overall": overall.get("value"),
            "units": units,
            "breakdown": breakdown,
            "issue_type_count": len(issues),
            "issue_location_counts": dict(loc_counts),
            "issues_by_type": dict(by_type),
            "issues": [
                {
                    "issue_type": i.get("issue_type"),
                    "title": i.get("title"),
                    "detail": (i.get("detail") or "")[:200],
                    "location_count": len(i.get("locations") or []),
                    "locations": [
                        {
                            "page": (loc or {}).get("page"),
                            "excerpt": ((loc or {}).get("excerpt") or "")[:120],
                            "measured": (loc or {}).get("measured_value"),
                            "expected": (loc or {}).get("expected_value"),
                        }
                        for loc in (i.get("locations") or [])[:8]
                    ],
                }
                for i in issues
            ],
        }
        summaries.append(row)
        safe = pdf.stem.replace(" ", "_")[:60]
        out_path = out_dir / f"{args.tag}_{safe}.json"
        out_path.write_text(json.dumps(row, indent=2), encoding="utf-8")
        print("=" * 72)
        print(f"[{args.tag}] {pdf.name}")
        print(
            f"  pages={row['page_count']} overall={row['overall']} "
            f"units={row['units']} issue_types={row['issue_type_count']}"
        )
        for name, stats in row["breakdown"].items():
            if not stats.get("checked") and not stats.get("failed") and not stats.get("undetermined"):
                continue
            print(
                f"  {name}: checked={stats['checked']} failed={stats['failed']} "
                f"undetermined={stats['undetermined']} pct={stats['percent']}"
            )
        print(f"  loc_counts={dict(loc_counts)}")
        print(f"  wrote {out_path}")

    index = out_dir / f"{args.tag}_index.json"
    index.write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    print(f"Index: {index}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

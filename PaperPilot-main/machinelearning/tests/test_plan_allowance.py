"""Plan allowance SSOT: Premium 50/36 used stays allowed; Free 3/3 blocks; no stray Free/3 literals."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from app.plan_allowance import PLAN_LIMITS, allowance_from_counts, plan_limit


ROOT = Path(__file__).resolve().parents[2]
API_APP = ROOT / "api" / "app"


class PlanAllowanceTests(unittest.TestCase):
    def test_premium_50_with_36_used_has_14_remaining(self):
        counts = allowance_from_counts(tier="premium", limit=plan_limit("premium"), used=36)
        self.assertEqual(counts["limit"], 50)
        self.assertEqual(counts["used"], 36)
        self.assertEqual(counts["remaining"], 14)

    def test_free_exhausted_blocks(self):
        counts = allowance_from_counts(tier="free", limit=plan_limit("free"), used=3)
        self.assertEqual(counts["remaining"], 0)
        self.assertEqual(counts["limit"], PLAN_LIMITS["free"])

    def test_catalogue_limits_are_single_source(self):
        self.assertEqual(plan_limit("free"), 3)
        self.assertEqual(plan_limit("premium"), 50)
        self.assertEqual(plan_limit("pro"), 75)

    def test_no_hard_coded_free_limit_outside_plan_allowance(self):
        """Guard: Free scan cap literals must not reappear outside plan_allowance / catalogue."""
        allowed = {
            API_APP / "plan_allowance.py",
            # Re-exports catalogue values; must not introduce a new literal 3.
            API_APP / "compliance_db.py",
            API_APP / "config.py",
        }
        pattern = re.compile(
            r"FREE_SCAN_LIMIT\s*=\s*3\b|free_scan_limit\s*[:=]\s*3\b|"
            r"You have used all 3 scans|exhausted all 3 scans",
            re.I,
        )
        offenders = []
        for path in API_APP.rglob("*.py"):
            if path.name.startswith("test_") or path in allowed:
                continue
            if path.name == "plan_allowance.py":
                continue
            text = path.read_text(encoding="utf-8")
            if pattern.search(text):
                offenders.append(str(path.relative_to(ROOT)))
        # compliance_db may still mention "3 scans" in docstrings — only flag assignments / user messages.
        self.assertEqual(offenders, [], msg=f"hard-coded Free/3 outside plan_allowance: {offenders}")


if __name__ == "__main__":
    unittest.main()

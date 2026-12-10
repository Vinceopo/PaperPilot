"""completed_at is set once when analysis finishes and stays stable."""

from __future__ import annotations

import unittest

from test_compliance_pipeline import FirebaseTestCase

from app import compliance_db

RULES = {
    "font": {"families": ["Times New Roman"], "sizes_points": [12]},
    "margins_inches": {"top": 1, "bottom": 1, "left": 1, "right": 1},
    "alignment": "justify",
}


def _parsed_doc():
    return {
        "text": "Hello",
        "metadata": {"format": "docx"},
        "paragraphs": [
            {
                "paragraph_index": 0,
                "style": "Normal",
                "text": "Hello",
                "lines": [{"line_index": 0, "text": "Hello"}],
                "runs": [{"text": "Hello", "font": "Times New Roman", "size": 12}],
                "formatting": {
                    "line_spacing": 2.0,
                    "alignment": "justify",
                    "first_line_indent_inches": 0.5,
                },
            }
        ],
        "pages": [],
    }


class CompletedAtTests(FirebaseTestCase):
    def setup_user(self, uid="owner"):
        mechanics = compliance_db.create_mechanics(
            uid, "Guide", "guide.docx", "docx", "Use Times New Roman.", _parsed_doc(), RULES
        )
        version, _ = compliance_db.create_version(
            uid, "Paper", mechanics["id"], "paper.docx", "docx", "text", _parsed_doc(), None
        )
        return mechanics, version

    def test_pending_scan_has_null_completed_at(self):
        mechanics, version = self.setup_user()
        pending = compliance_db.create_pending_scan(
            "owner", version["manuscript_id"], version["id"], mechanics["id"]
        )
        self.assertEqual(pending.get("status"), "running")
        self.assertTrue(pending.get("completed_at") in (None, ""))

    def test_finalize_sets_completed_at_once(self):
        mechanics, version = self.setup_user()
        pending = compliance_db.create_pending_scan(
            "owner", version["manuscript_id"], version["id"], mechanics["id"]
        )
        done = compliance_db.finalize_scan_from_ml(
            "owner",
            pending["id"],
            {"overall_score": 90.0, "issues": [], "sections": [], "page_count": 1, "pagination": {}},
        )
        first = done.get("completed_at")
        self.assertTrue(first)
        self.assertEqual(done.get("status"), "done")
        again = compliance_db.finalize_scan_from_ml(
            "owner",
            pending["id"],
            {"overall_score": 10.0, "issues": [], "sections": [], "page_count": 1, "pagination": {}},
        )
        self.assertEqual(again.get("completed_at"), first)
        self.assertEqual(again.get("overall_score"), done.get("overall_score"))

    def test_persist_scan_sets_completed_at(self):
        mechanics, version = self.setup_user()
        scan = compliance_db.persist_scan(
            "owner", version["manuscript_id"], version["id"], mechanics["id"], 80.0, [], []
        )
        self.assertEqual(scan.get("status"), "done")
        self.assertTrue(scan.get("completed_at"))
        self.assertEqual(scan.get("completed_at"), scan.get("created_at"))

    def test_backfill_only_fills_missing_finished_scans(self):
        mechanics, version = self.setup_user()
        scan = compliance_db.persist_scan(
            "owner", version["manuscript_id"], version["id"], mechanics["id"], 70.0, [], []
        )
        compliance_db._reference(
            f"{compliance_db.ROOT}/compliance_scans/owner/{scan['id']}/completed_at"
        ).delete()
        legacy = compliance_db.get_scan("owner", scan["id"])
        self.assertTrue(legacy.get("completed_at") in (None, ""))

        patched = compliance_db.backfill_completed_at_for_owner("owner")
        self.assertGreaterEqual(patched, 1)
        filled = compliance_db.get_scan("owner", scan["id"])
        self.assertEqual(filled.get("completed_at"), filled.get("updated_at"))

        again = compliance_db.backfill_completed_at_for_owner("owner")
        self.assertEqual(again, 0)


if __name__ == "__main__":
    unittest.main()

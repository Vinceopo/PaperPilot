"""Indent highlight anchors land on the first-line first word — not a rematch mid-paragraph."""

from __future__ import annotations

import unittest

from app.indent_check import _indent_anchor_bbox


class IndentHighlightAnchorTests(unittest.TestCase):
    def test_anchor_bbox_covers_first_word_not_whole_line(self):
        unit = {
            "text": "Opening word continues on this first line of the paragraph.",
            "bbox": [100.0, 200.0, 400.0, 214.0],
            "spans": [
                {"text": "Opening ", "bbox": [100.0, 200.0, 160.0, 214.0]},
                {
                    "text": "word continues on this first line of the paragraph.",
                    "bbox": [160.0, 200.0, 400.0, 214.0],
                },
            ],
        }
        box = _indent_anchor_bbox(unit, "Opening word continues")
        self.assertEqual(len(box), 4)
        # Stays on the first-word span (with pad), not the full line to x=400.
        self.assertLess(box[2], 180.0)
        self.assertGreaterEqual(box[0], 90.0)
        self.assertEqual(box[1], 200.0)
        self.assertEqual(box[3], 214.0)

    def test_missing_spans_keep_first_line_box(self):
        unit = {
            "text": "Opening word continues.",
            "bbox": [100.0, 200.0, 400.0, 214.0],
            "spans": [],
        }
        box = _indent_anchor_bbox(unit, "Opening word continues")
        self.assertEqual(box, [100.0, 200.0, 400.0, 214.0])


if __name__ == "__main__":
    unittest.main()

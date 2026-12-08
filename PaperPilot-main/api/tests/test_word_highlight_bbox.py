"""Word highlight boxes must cover the full token, not a thin proportional slice."""

from __future__ import annotations

import unittest

from app.compliance import _estimate_word_bbox


class WordHighlightBboxTests(unittest.TestCase):
    def test_padded_dedicated_span_uses_full_ink_box(self):
        # Regression: proportional slicing inside "  Research  " painted only the
        # middle of the token on variable-width fonts.
        text = "Hello Research world"
        start = text.index("Research")
        end = start + len("Research")
        unit = {
            "text": text,
            "bbox": [0.0, 10.0, 300.0, 24.0],
            "spans": [
                {"text": "Hello ", "bbox": [0.0, 10.0, 50.0, 24.0]},
                {"text": "  Research  ", "bbox": [50.0, 10.0, 180.0, 24.0]},
                {"text": "world", "bbox": [180.0, 10.0, 300.0, 24.0]},
            ],
        }
        # Rebuild text so span concatenation matches indices used by the helper.
        unit["text"] = "".join(span["text"] for span in unit["spans"])
        start = unit["text"].index("Research")
        end = start + len("Research")
        box = _estimate_word_bbox(unit, start, end)
        self.assertIsNotNone(box)
        self.assertLessEqual(box[0], 51.0)
        self.assertGreaterEqual(box[2], 179.0)

    def test_glyph_runs_union_to_full_word(self):
        unit = {
            "text": "AB",
            "bbox": [10.0, 0.0, 40.0, 12.0],
            "spans": [
                {"text": "A", "bbox": [10.0, 0.0, 22.0, 12.0]},
                {"text": "B", "bbox": [22.0, 0.0, 40.0, 12.0]},
            ],
        }
        box = _estimate_word_bbox(unit, 0, 2)
        self.assertIsNotNone(box)
        self.assertLessEqual(box[0], 11.0)
        self.assertGreaterEqual(box[2], 39.0)


if __name__ == "__main__":
    unittest.main()

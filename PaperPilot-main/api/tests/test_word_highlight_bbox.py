"""Word highlight boxes must cover the full token, not a thin proportional slice."""

from __future__ import annotations

import unittest

from app.compliance import _estimate_word_bbox, _unit_location


class WordHighlightBboxTests(unittest.TestCase):
    def test_keeps_line_bbox_when_word_box_unavailable(self):
        # Location fields only: never drop a known line box and force first-match rematch.
        unit = {
            "page_index": 0,
            "line_index": 3,
            "text": "Hello",
            "bbox": [72.0, 100.0, 200.0, 114.0],
            "page_width": 612,
            "page_height": 792,
            "spans": [],
        }
        loc = _unit_location(unit, "Fonts")
        self.assertTrue(loc.get("bbox"))
        # Mirror the font-check branch: no span geometry → keep line box.
        word_box = _estimate_word_bbox(unit, 0, 5)
        if word_box:
            loc["bbox"] = word_box
            loc["highlight_from"] = "stored_bbox"
        elif loc.get("bbox"):
            loc["highlight_from"] = "stored_bbox"
        else:
            loc.pop("bbox", None)
            loc["highlight_from"] = "word_excerpt"
        self.assertEqual(loc.get("highlight_from"), "stored_bbox")
        self.assertTrue(loc.get("bbox"))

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

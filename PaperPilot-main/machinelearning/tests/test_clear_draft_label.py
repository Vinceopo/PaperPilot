"""Guard: mechanics draft abandon control is labeled Cancel, not Clear draft.

Regression for the misleading "Clear draft" label (behavior unchanged).
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SURFACES = (
    ROOT / "web" / "src" / "components" / "cockpit" / "MechanicsPanel.jsx",
    ROOT / "mobile" / "src" / "screens" / "UploadScreen.js",
)


class ClearDraftLabelTests(unittest.TestCase):
    def test_ui_surfaces_say_cancel_not_clear_draft(self):
        for path in SURFACES:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(
                "Clear draft",
                text,
                msg=f"{path} still shows the misleading Clear draft label",
            )
            # Visible / accessible Cancel for the draft-abandon control.
            self.assertRegex(
                text,
                r'(aria-label="Cancel"|accessibilityLabel="Cancel"|>\s*Cancel\s*</)',
                msg=f"{path} must expose Cancel for the draft-abandon control",
            )


if __name__ == "__main__":
    unittest.main()

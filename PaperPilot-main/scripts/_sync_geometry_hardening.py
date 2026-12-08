"""Sync geometry-hardening blocks from api compliance → machinelearning compliance."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "api" / "app" / "compliance.py").read_text(encoding="utf-8")
ML_PATH = ROOT / "machinelearning" / "app" / "compliance.py"
ml = ML_PATH.read_text(encoding="utf-8")


def replace_named(src: str, dst: str, start_pat: str, end_pat: str) -> str:
    sm = re.search(start_pat, src, re.M)
    dm = re.search(start_pat, dst, re.M)
    if not sm or not dm:
        raise SystemExit(f"missing {start_pat}")
    se = re.search(end_pat, src[sm.start() + 1 :], re.M)
    de = re.search(end_pat, dst[dm.start() + 1 :], re.M)
    if not se or not de:
        raise SystemExit(f"missing end for {start_pat}")
    s_end = sm.start() + 1 + se.start()
    d_end = dm.start() + 1 + de.start()
    block = src[sm.start() : s_end]
    print(f"sync {start_pat} -> {len(block)} bytes")
    return dst[: dm.start()] + block + dst[d_end:]


# CategoryStats through _pass_all
ml = replace_named(API, ml, r"^class CategoryStats:", r"^def _pass_all\(")

# Insert new helpers before _classify_block_alignment if missing, then replace classify block
# through _line_fonts
if "_alignment_vote_confidence" not in ml:
    # Replace old _classify_block_alignment with helpers + new classify
    ml = replace_named(
        API,
        ml,
        r"^def _classify_block_alignment\(",
        r"^def _line_fonts\(",
    )
    # Prepend helpers from API that sit just before classify
    sm = re.search(r"^def _alignment_vote_confidence\(", API, re.M)
    em = re.search(r"^def _classify_block_alignment\(", API, re.M)
    helpers = API[sm.start() : em.start()]
    ml = ml.replace(
        "def _classify_block_alignment(",
        helpers + "def _classify_block_alignment(",
        1,
    )
    print("inserted alignment vote helpers")
else:
    ml = replace_named(
        API,
        ml,
        r"^def _alignment_vote_confidence\(",
        r"^def _line_fonts\(",
    )

ml = replace_named(API, ml, r"^def _check_alignment\(", r"^CHAPTER_ROMAN_RE = ")

ML_PATH.write_text(ml, encoding="utf-8")
print("wrote", ML_PATH)

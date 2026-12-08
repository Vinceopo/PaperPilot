from __future__ import annotations

import re
from pathlib import Path

SRC = Path(r"C:\Users\vince\Downloads\PaperPilot-main\PaperPilot-main\machinelearning\app\compliance.py")
DST = Path(r"C:\Users\vince\Downloads\paperpilot-ml-render\app\compliance.py")

api = SRC.read_text(encoding="utf-8")
ml = DST.read_text(encoding="utf-8")


def extract_block(src: str, start_pat: str, end_pat: str) -> str:
    sm = re.search(start_pat, src, re.M)
    if not sm:
        raise SystemExit(f"missing start {start_pat}")
    s_start = sm.start()
    em = re.search(end_pat, src[s_start + 1 :], re.M)
    if not em:
        raise SystemExit(f"missing end {end_pat}")
    return src[s_start : s_start + 1 + em.start()]


def replace_from_to(dst: str, start_pat: str, end_pat: str, block: str) -> str:
    sm = re.search(start_pat, dst, re.M)
    if not sm:
        raise SystemExit(f"missing dst start {start_pat}")
    s_start = sm.start()
    em = re.search(end_pat, dst[s_start + 1 :], re.M)
    if not em:
        raise SystemExit(f"missing dst end {end_pat}")
    s_end = s_start + 1 + em.start()
    return dst[:s_start] + block + dst[s_end:]


block1 = extract_block(api, r"^def _alignment_geom_tol\(", r"^def _line_fonts\(")
ml = replace_from_to(ml, r"^def _pdf_alignment\(", r"^def _line_fonts\(", block1)
print("synced alignment helpers + _pdf_alignment")

# Hanging-indent exclusion helper (may be absent on older ML trees).
block_hang = extract_block(
    api, r"^def _paragraph_has_hanging_indent\(", r"^def _definition_of_terms_line_keys\("
)
if re.search(r"^def _paragraph_has_hanging_indent\(", ml, re.M):
    ml = replace_from_to(
        ml,
        r"^def _paragraph_has_hanging_indent\(",
        r"^def _definition_of_terms_line_keys\(",
        block_hang,
    )
    print("synced _paragraph_has_hanging_indent (replace)")
else:
    sm = re.search(r"^def _definition_of_terms_line_keys\(", ml, re.M)
    if not sm:
        raise SystemExit("missing _definition_of_terms_line_keys in ML")
    ml = ml[: sm.start()] + block_hang + ml[sm.start() :]
    print("synced _paragraph_has_hanging_indent (insert)")

block2 = extract_block(
    api, r"^def _is_alignment_eligible_line\(", r"^def _is_indent_eligible_paragraph\("
)
ml = replace_from_to(
    ml, r"^def _is_alignment_eligible_line\(", r"^def _is_indent_eligible_paragraph\(", block2
)
print("synced _is_alignment_eligible_line")

block3 = extract_block(api, r"^def _check_alignment\(", r"^CHAPTER_ROMAN_RE = ")
ml = replace_from_to(ml, r"^def _check_alignment\(", r"^CHAPTER_ROMAN_RE = ", block3)
print("synced _check_alignment")

block4 = extract_block(api, r"^def _starts_paragraph\(", r"^def _prose_paragraphs\(")
ml = replace_from_to(ml, r"^def _starts_paragraph\(", r"^def _prose_paragraphs\(", block4)
print("synced _starts_paragraph")

old = (
    '            pin = " ".join(str(word or "").split())[:100]\n'
    "            # Never emit a 1-character excerpt — rematchers skip it and paint the wrong token.\n"
    "            if len(pin) < 2:\n"
    "                continue\n"
    "\n"
    '            loc = _unit_location(unit, "Fonts")\n'
    "            # Point at the word so a single wrong letter still surfaces clearly.\n"
    '            loc["excerpt"] = pin'
)
new = (
    '            pin = " ".join(str(word or "").split())[:100]\n'
    "            # Single-character tokens are real visible text and must still raise issues.\n"
    "            # Whitespace-only / empty pins are already skipped by _iter_font_words.\n"
    "            if not pin:\n"
    "                continue\n"
    "\n"
    '            loc = _unit_location(unit, "Fonts")\n'
    "            # Point at the word (including a lone letter) so the trace lands exactly.\n"
    '            loc["excerpt"] = pin'
)
if old in ml:
    ml = ml.replace(old, new)
    print("synced font single-char fix")
elif "Single-character tokens are real visible text" in ml:
    print("font single-char fix already present")
else:
    raise SystemExit("font pin block not found in ML")

DST.write_text(ml, encoding="utf-8")
print("wrote", DST)

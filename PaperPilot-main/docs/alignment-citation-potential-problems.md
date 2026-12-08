# Alignment & Citation — potential / possible problems

Date: 2026-12-09  
Branch: `Migrated-to-fresh-vercel`  
Probe file: `CHAPTER I-ALL-EXCLUDING-CAPTION.pdf`  
Rule #1: use document-derived geometry / user mechanics — no sample-specific literals.

This inventory lists problems that can affect Alignment unit counts, alignment labels, and Citation XAI “Why” text. Items marked **Evidence** were reproduced on the probe PDF or confirmed in code. Items marked **Hypothesis** are plausible failure modes from the same paths.

---

## Observed on probe PDF

| Category | Observed | Engine record |
|----------|----------|---------------|
| Alignment | “3 units” (user expects ~5 paragraphs) | `checked=3`, `undetermined=5`, `excluded=5` (`single_line_non_sentence`) |
| Citations | Unit count looks right | `checked=4`, `failed=2`, `passed=2` — detection OK; Why text weak |

Pipeline rebuilt the page into **12** prose chunks instead of ~5 visual body paragraphs. Only 3 multi-line survivors received hard labels (`left` / `right` / `center`).

---

## A. Alignment unit counting (why “3” instead of “5”)

1. **Paragraph shredding via `large_gap`** — Page median gap (~19pt) makes slightly larger body leading (~25pt) look like paragraph breaks; each line becomes its own “paragraph.” **Evidence**
2. **False indent breaks mid-paragraph** — Mid-line left inset (`deep_left`) without a short previous line starts a new paragraph (APA block split at “correction…”). **Evidence**
3. **Single-line shards excluded** — Shredded lines hit `single_line_non_sentence` and never become units. **Evidence** (5 excluded)
4. **Weak shards undetermined** — `<2` evidence lines or `actual is None` → undetermined, not counted in `units_checked`. **Evidence** (5 undetermined)
5. **Only hard labels count** — `units_checked` = `observe()` only; excluded/undetermined invisible in the “3 units” total. **By design** (confusing UX)
6. **Headings not body units** — `CHAPTER I` / `INTRODUCTION` correctly skipped; users may still count them as “paragraphs.”
7. **PDF has no reliable `paragraph_index`** — Breaks depend entirely on geometry heuristics.
8. **Mixed leading on one page** — Single + looser spacing on same page breaks the “one typical gap” model.
9. **Column / margin estimate errors** — Wrong column left/right distorts indent and flush signals used for breaks. **Hypothesis**
10. **Soft-wrap / hyphenation** — Lines ending mid-word or short wraps can look like paragraph ends. **Hypothesis**

---

## B. Alignment classification accuracy (wrong left / right / center / justify)

11. **Left vs justify ambiguity** — Both flush left; justify needs dual-edge or gap stretch. **Known**
12. **Tight justify flush band** — Small PDF right-edge noise fails dual-edge → not justify. **Known**
13. **Missing per-word spans** — One span per line → gap stretch unmeasurable. **Known**
14. **Equal-space justify looks left** — Constant inflated gaps without clear dual-edge. **Known**
15. **False `left` when near-full** — Ambiguous near-flush rights + constant gaps can still land on left. **Prior finding**
16. **False `right` / `center` on noisy boxes** — Probe survivors labeled right/center from jittery left/right edges. **Evidence**
17. **First-line indent confusion** — Indent ≠ alignment; can bias left-edge clusters.
18. **Short last line handling** — Mis-marked / unmarked finals skew justify majorities.
19. **Center lookalikes** — Near-full lines have midpoints near column center → center/left/justify confusion.
20. **Single-line paragraphs** — Geometry never returns justify from one line.
21. **DOCX vs PDF path mismatch** — DOCX can use explicit alignment; PDF cannot → same content type behaves differently.
22. **Rule expects justify, measured wrong** — Issues say “appears left/right/center” even when human intent is justify (classification error, not count error).

---

## C. Citation detection vs XAI Why

23. **Generic Why for `citation_format`** — Detects wrong family but explanation is only the syntax disclaimer. **Evidence**
24. **No measured/expected on citation locations** — `measured_value` / `expected_value` null → UI can’t show “found MLA, need APA.” **Evidence**
25. **Summary names expected style only** — Says “not APA” but not “this is MLA/IEEE.” **Evidence**
26. **Location Why wins over Gemini rewrite** — Enrichment updates issue-level text; UI prefers `loc.explanation` → stale generic Why. **Code path**
27. **`consolidateXai` can hide Why** — If Why ≈ finding, Why is dropped. **Code path**
28. **Two issue types (`citation_format` vs `citation_style_ml`)** — Format path weak Why; ML path better Why but may be skipped when format already pinned the line.
29. **Family aliases** — APA/Harvard/Chicago share markers; Why may oversimplify.
30. **Mixed markers on one line** — Line can have more than one family; current Why doesn’t list them.
31. **False marker matches** — Regex FPs (bracket numbers, MLA lookalikes) → correct “hit” count, wrong semantic Why if improved poorly. **Hypothesis**
32. **Tables/captions skipped** — Intentional; citations only in those places won’t count.
33. **Reference-list vs in-text** — Different heuristics; Why wording differs / can be vague.
34. **Gemini may dilute precision** — Can rewrite Why into softer prose that drops marker-type facts (when it does apply).

---

## D. Scoring / product / UX

35. **“Units” ≠ “paragraphs you see”** — Alignment unit = evaluated reconstructed block, not visual paragraph count.
36. **Undetermined not obvious** — User sees “3 units” and assumes 2 were ignored without explanation.
37. **Excluded reasons not shown in UI** — `exclusion_reasons` exist in stats but may not surface clearly.
38. **Category score distortion** — Few checked units + all failing → harsh Alignment % even if most text wasn’t evaluated.
39. **Issue count vs unit count mismatch** — Issues and units can diverge after splits/merges.

---

## E. Extraction / document quality (upstream)

40. **Irregular PDF glyph boxes** — Left edges jump (79, 109, 203…) → bad breaks + bad alignment. **Evidence**
41. **Justified PDF extraction artifacts** — Word processors often emit odd per-line boxes for justify.
42. **No native PDF alignment flag** — Always inferred.
43. **Inconsistent line pitch after figures/headings** — Poisons `typical_gaps`.
44. **Multi-column / unusual margins** — Column inference wrong → cascading errors. **Hypothesis**

---

## F. Risks if we “just fix” without care

45. **Merging true paragraphs** — Requiring short-previous for breaks can glue distinct paras with full last lines.
46. **Missing real blank-line breaks** — Stronger `large_gap` threshold may miss some para separations.
47. **False justify after looser dual-edge** — Trading false-left for false-justify.
48. **Citation Why overclaiming** — Naming “MLA” when regex only saw a lookalike.
49. **Test/API drift** — Fixing only `machinelearning/` if `api/` is a mirror copy.
50. **Rule #1 violation** — Tuning constants to this CHAPTER I file would break other manuscripts.

---

## Highest-impact for reported symptoms

| Symptom | Main problem IDs |
|---------|------------------|
| Alignment shows 3 units, not 5 | **1, 2, 3, 4, 5** |
| Wrong alignment labels on survivors | **11–16, 40** |
| Citations count OK, Why weak | **23–28** |

---

## Key code areas

| Area | Primary locations |
|------|-------------------|
| Paragraph reconstruction | `machinelearning/app/compliance.py` — `_starts_paragraph`, `_prose_paragraphs`, `_pdf_typical_gaps` |
| Alignment scoring | `machinelearning/app/compliance.py` — `_check_alignment`, `_classify_block_alignment`, `CategoryStats` |
| Unit totals | `machinelearning/app/scoring.py` — `units_checked` from `checked` only |
| Citations | `machinelearning/app/compliance.py` — `_check_citations`, `_citation_marker_families` |
| XAI / Why UI | `web/src/components/cockpit/IssuesDetectedPanel.jsx`, `IssueTracingSection.jsx` (`consolidateXai`) |
| Gemini wording | `machinelearning/app/gemini_client.py` — issue-level rewrite; locations often unchanged |
| Tests | `machinelearning/tests/test_alignment_and_single_char_font.py`, `test_citations.py` |

---

## Suggested fix direction (not implemented in this doc)

1. **Alignment count** — Fix `_starts_paragraph` so mixed leading and mid-paragraph left jitter do not shred real paragraphs (Rule #1: document-derived thresholds). Prefer UNCERTAIN over inventing left/right/center/justify when evidence is weak.
2. **Citation Why** — Put detected marker family + expected style into `explanation` / `measured_value` / `expected_value` on each `citation_format` location so XAI states what was found and why it was flagged.

---

## Probe command notes

Reproduced on Windows PowerShell with:

- PyMuPDF line geometry dump of the probe PDF
- `parse_document` + `_prose_paragraphs` + `_check_alignment` / `_check_citations` / `run_compliance_scan` under APA + justify mechanics

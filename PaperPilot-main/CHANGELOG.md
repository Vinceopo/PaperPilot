# Changelog

## Phase 2 regression fixes (`fix/paperpilot-phase2-regressions`)

### 1. Clear Draft → Cancel (label only)
- **Root cause:** Upload Mechanics control was labeled “Clear draft” while acting as a cancel/reset of the in-progress mechanics draft.
- **Fix:** Renamed visible label / strings to **Cancel** across web, mobile, tests; handlers unchanged.

### 2. Indent Issue Tracing anchor
- **Root cause:** Highlights used stored full-line/`wantsWordHighlight` boxes instead of the first-line indent gutter/anchor.
- **Fix:** Indent paint resolves from the paragraph’s first-line indent geometry via a shared paint plan helper.

### 3. Highlight size (full word)
- **Root cause:** Word boxes were proportional character slices under variable-width fonts, so highlights covered only part of the word.
- **Fix:** Estimate word bbox from real span/PDF item geometry so the highlight covers the whole word.

### 4. Scan-limit SSOT mismatch
- **Root cause:** UI plan catalogues and API limits could disagree; cached Premium could outlive a Free server resolution.
- **Fix:** Single `plan_allowance` catalogue; clients sync live subscription remaining/limit from the server.

### 5. Expiry → Free with blocked scans
- **Root cause:** Paid expiry/downgrade zeroed `scans_used`, granting Free scans immediately; reminder copy was missing.
- **Fix:** On **expiry only**, downgrade to Free with `scans_used = Free catalogue limit` for one month after downgrade (idempotent). Cancel path left unchanged (fresh Free).

### 6. Free counter after successful scan
- **Root cause:** Mobile (and some web paths) did not apply successful-scan usage immediately.
- **Fix:** Apply usage / refresh remaining as soon as a scan result is produced.

### 7. Tables vs line spacing / indent
- **Root cause:** Spacing skipped only when **both** units were table-marked; unmarked `table_row` cells still scored as body. A later `_is_table_unit` duplicate also overwrote the `table_row`-aware helper.
- **Fix:** Skip any spacing pair that touches a table unit; keep one canonical `_is_table_unit` that includes `table_row`.

### 8. Paragraph alignment (justify → “left”)
- **Root cause:** `left_flush && !right_flush` treated PDF right-edge jitter beyond `1.5 * geom_tol` as left-aligned.
- **Fix:** Document-derived wider right-edge band + near-margin majority evidence for justify; drop first-line indent from ≥2-line measure sets; remove duplicate ML `_alignment_geom_tol`.

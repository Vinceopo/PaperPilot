# PaperPilot bug investigation (Phase 0–1)

Date: 2026-12-05  
Branch at investigation: `Migrated-to-fresh-vercel`  
Scope: eight reported regressions. **No Phase 2 code changes in this document.**  
Cross-checks: [Clear Draft + highlights](41b355ab-9525-4b2f-b24f-1fb8aa4d4b79), [scan limits + expiry](71b87619-f9cb-4024-bf54-7591a738e76e), [alignment + tables](fa1f2371-3d03-4561-9776-264d56a94b8e).

---

## Phase 0 — Map & baseline

### Repo map (relevant surfaces)

| Area | Primary locations |
|------|-------------------|
| Clear draft UI | `web/src/components/cockpit/MechanicsPanel.jsx`, `mobile/src/screens/UploadScreen.js` |
| Upload cancel / session reset | `web/src/App.jsx` (`clearUploadSession`), `ManuscriptPanel.jsx` (“Cancel” / “Cancel upload”) — **separate** from Clear draft |
| Highlight / tracing (web) | `web/src/lib/documentPreviewLocate.js`, `web/src/components/cockpit/DocumentPagePreview.jsx`, `web/src/lib/scanMapper.js`, `web/src/lib/tracedIssues.js` |
| Highlight / tracing (mobile) | `mobile/src/lib/documentPreviewLocate.js` (partial), `mobile/.../traceViewerHtml.js` (**third** paint copy), `TraceDocumentViewer.js`, `DocumentReferenceScreen.js` |
| Indent detection | `api/app/indent_check.py` (= `machinelearning/app/indent_check.py`, byte-identical) |
| Alignment / spacing / tables | `api/app/compliance.py`, `machinelearning/app/compliance.py` (near-duplicate; ML has **duplicate** `_alignment_geom_tol`) |
| PDF extraction | `api/app/documents.py` (= ML copy) |
| Scan limits / expiry | `api/app/compliance_db.py` (`subscription_snapshot`, `check_scan_eligibility`, `_drop_paid_access`, `_plan_limit`) — **no `expiresAt` field**; uses `renews_at` / `period_end` |
| Client plan display | `web/src/lib/plans.js`, `mobile/src/lib/plans.js`, Subscription screens; mobile header uses manual `limit - used` |
| Scan deduct | `finalize_scan_from_ml` + `_claim_scan_usage` / `_increment_scan_usage` (ML path idempotent); `persist_scan` increments without claim |

### Phase 0 baseline (recorded)

Environment: Windows PowerShell, `.venv` present, **pytest not installed** in venv. Ran via `python -m unittest`.

| Suite | Result |
|-------|--------|
| `test_alignment_and_single_char_font` + `test_rule_check_scope_fixes` + `test_first_line_indent` | **33 OK** |
| Same + `test_indent_pdf` + `test_indent_scope` | **59 ran, 2 FAIL** (both in `test_indent_scope`) |
| Web vitest | **Not runnable** — `vitest` not in `web/node_modules`; `package.json` has no `test` script |
| Full lint/build | Not run yet (Phase 2 gate) |

Pre-existing failures (do not “fix” as part of the eight unless they share root cause):

1. `IndentScopeTests.test_body_paragraph_still_flagged_when_wrong` — expects `loc.rule_id == "first_line_indent"`, got `None`.
2. `IndentScopeTests.test_front_matter_personal_info_never_flagged` — acknowledgements-style body still flagged for indent.

### Dependency health (`/jdabs-deps`)

- **Root**: private orchestrator `package.json` (scripts only).
- **Web**: React 18 + Vite 6 + Tailwind 3 + Firebase 11 + pdfjs + docx-preview. No test runner declared.
- **API/ML**: FastAPI stack in `requirements.txt`; `pytest` not pinned (tests use unittest). Firebase Admin, PyMuPDF, python-docx.
- **Duplicates**: plan limits in `web/src/lib/plans.js`, `mobile/src/lib/plans.js`, `api/app/compliance_db.py` (`FREE_SCAN_LIMIT=3` / `PREMIUM=50` / `PRO=75`). `config.free_scan_limit` and `config.disable_scan_limit` are **defined but never used** in enforcement.
- **api vs machinelearning `compliance.py`**: near-duplicate; key classifier bodies match, but ML has a **second** `_alignment_geom_tol` (incomplete sync — second def wins at runtime). `indent_check.py` / `documents.py` / `scoring.py` byte-identical. Dual-tree deploy remains a regression vector.
- **Recommended**: no new packages for the planned fixes. Ask before installing pytest/vitest.

---

## Phase 1 — Root causes (per problem)

### 1. Clear Draft button — label vs behavior

**What's happening (confirmed)**  
“Clear draft” is **not** the analyze-session cancel path. It only resets **Upload Mechanics** in-progress state:

- Web `MechanicsPanel.jsx:89-96` / click `538-545`; mobile `UploadScreen.js:400-407` / `1238-1244`.
- Clears: guide file, file status, `extractMeta`, conflict notice, `uploadForm` → `emptyMechanicsForm()` (web also clears `<input>`).
- Does **not** clear: Customize tab form, saved mechanics list, manuscript scan session, navigation.
- Also invoked after successful Save (upload stay) on both platforms.

Analyze cancel is separate: `clearUploadSession` (`App.jsx:371-385`) and UI **“Cancel upload”** (`App.jsx:2577`, mobile `1486`). No i18n keys; inline English only. No `aria-label` / `accessibilityLabel` on Clear draft.

Clearing the file hides the Format Fields editor, which can **feel** like terminating a session even though Format Fields were cleared in state.

**Root cause**  
Misleading label relative to user expectation in the SCOPED brief (rename to Cancel, keep behavior). Code already abandons the mechanics draft; it does not call `clearUploadSession`.

**Phase 2 implication**  
Per SCOPED 2.1: rename “Clear draft” → “Cancel” in web + mobile + comments only. Do **not** wire it to `clearUploadSession` unless product explicitly changes scope (would collide with existing “Cancel upload”).

---

### 2. Indentation tracing false positive (highlight in wrong place)

**What's happening**  
Indent issues set `highlight_from: "stored_bbox"` and the first-line unit bbox in `indent_check.py` ~1125–1140. The preview prefers bbox for indent (`DocumentPagePreview.jsx` ~648–670, `preferBbox = indentIssue || …`).

**Root cause (high confidence)**  
Several cooperating gaps:

1. **`wantsWordHighlight`** (`documentPreviewLocate.js` ~550–558) treats `stored_bbox` + excerpt ≤ 48 chars as a **word** highlight. Indent openings are short → word path can engage.
2. When ink box + wordHighlight, the preview paints **normalized bbox** (`DocumentPagePreview.jsx` ~687–700). Indent bbox is the **full first-line ink box**, not the indent gutter / first word only — user sees highlight on the wrong horizontal span.
3. If bbox is missing/weak, DOCX/PDF rematch uses excerpt needles; indent path uses `paragraphStart` but short needles can still land mid-paragraph (historical bug; tests in `documentPreviewLocate.test.js` partially guard Y, not always X).
4. Dual client copies (`web` + `mobile` `documentPreviewLocate.js`) — fix one, the other can regress.

**Evidence**  
- Server: `api/app/indent_check.py` 1125–1140  
- Client: `wantsWordHighlight`, `DocumentPagePreview.jsx` 648–700  
- Prior commits: `045052f Fixed : Indentation`, `0e5181d TracingFixed`, `930ea96 Stable Tracing display`

**Why it returns**  
No single shared “anchor → paint” helper. **Three** client paint stacks: web `DocumentPagePreview`, mobile `documentPreviewLocate` (missing `isIndentationIssue` / `preferBbox` / word helpers), and mobile `traceViewerHtml.js` (indent-unaware hybrid lineY + bbox). Mobile `DocumentReferenceScreen` / `useScanFlow.traceTarget` omit `highlight_from` / `word_index`. Few tests assert indent highlight X/Y equals first-line indent region; mobile locate tests have no indent cases.

---

### 3. Inconsistent highlight size (partial word/text)

**What's happening**  
Font and similar findings use `_estimate_word_bbox` (`compliance.py` ~260–313), which slices span/line boxes **by character index proportion** (assumes equal character width). Variable-width fonts → box covers only part of the glyph run. Client then paints that partial normalized box when `wordHighlight && hasInkBox`.

**Root cause (confirmed)**  
Proportional character geometry + client always preferring scanner word bbox when present (`DocumentPagePreview.jsx` ~685–700), without expanding to the full pdf.js text-item / span union for the token.

**Why it returns**  
Same estimator lives in api + ML trees; UI paint logic duplicated web/mobile; tests cover single-char font *detection* more than *full-token bbox coverage*.

---

### 4. Scan-limit validation mismatch (Premium 50/36/14 vs “all 3 scans”)

**What's happening**  
`UpgradeRequired` message is `You have used all {limit} scans for this {window}.` (`compliance_db.py` ~47–57). Message **“all 3”** means the **server** resolved `limit == 3` → Free tier in `subscription_snapshot`.

Subscription UI uses the same `scanAllowance(subscription, tier)` as the header (`plans.js`). Web `storeSubscription` (`App.jsx` ~300–310) **blocks applying a Free snapshot over a Paid one** unless the Free row has a newer stamp — so the UI can keep showing Premium 50 / 36 used / 14 remaining while analyze hits the API and gets Free/limit 3.

**Root cause (high confidence)**  
**Client/server plan divergence**, amplified by:

1. Lazy expiry / coverage in `subscription_snapshot` (~1309–1352): paid window closed → `_drop_paid_access` → Free, `limit=3`. Message “all 3” means server `limit` was 3 (`UpgradeRequired` ~57).
2. Web `storeSubscription` anti-downgrade + `paidActivatedRef` keeps Premium 50/36/14 in UI while Analyze may still call API (`App.jsx:300-309`, `1376-1381`).
3. Server `check_scan_eligibility` counts **in-flight** scans (`1912-1914`); client gate and `_assert_scan_inputs` do **not** — secondary mismatch path (would usually say “all 50” if still Premium).
4. Mobile: header/Subscription use manual `limit - used` (ignore API `remaining`); Account uses `scanAllowance` — screens can disagree among themselves.
5. Four limit definitions; `settings.free_scan_limit` / `disable_scan_limit` dead.

**Not confirmed without a live user row**  
Exact reason that Premium row lost coverage (`renews_at`, legacy 30-day, `premium_ended`). Mechanism for UI Premium + API Free/3 is confirmed.

**Why it returns**  
No shared server module consumed identically by web/mobile/API; no test that GET `/subscription` and `check_scan_eligibility` agree for one UID.

---

### 5. Subscription expiry (one month, reminder, fall back to Free)

**What's happening today**

- **No `expiresAt` field.** Paid-through date is `renews_at` / `billing_period_end` from `_billing_period_end` → `_add_months` with end-of-month clamp (~90–109), in **BILLING_TZ (UTC+8)**, stored as UTC ISO.
- On read, expired paid → `_drop_paid_access(..., status="expired")` (~1340–1344).
- **`_drop_paid_access` sets `scans_used: 0`** and new Free `period_*` via `_month_bounds` (~1286–1306) → **immediate fresh 3 Free scans** (same on cancel).
- UI: status “Expired” when free + `status === "expired"`. **No** dedicated “Your plan has expired. Please upgrade again.” No expiring-soon notification (`notifications.js` only on successful payment).
- Account “Expires…” via `scanResetLabel` for Premium is prepaid-access end (`renews_at`), not Free scan `reset_at`.

**Free monthly cycle (confirmed — do not guess)**  

```text
_usage_bounds(free): return _month_bounds(now)
_month_bounds: start = now.replace(day=1, 00:00:00); end = first of next month
```

- Free allowance resets on the **1st of the calendar month of the `now` datetime** passed in.
- `_subscription_row` uses `_now()` which is **UTC** (`compliance_db.py` ~82–83, 1129–1137).
- Unlike Premium, Free does **not** go through `BILLING_TZ` (UTC+8) in `_month_bounds`.
- Anchor for Free is **not** signup day; it is **UTC calendar month**.

**Gap vs stated requirement**  
Requirement: after expiry, remind user; if they do not upgrade, fall to Free and **wait until the Free monthly cycle** for 3 scans.  
Current code: expiry **immediately refills** Free to 0 used / 3 remaining. Cancel path does the same (and UI copy promises “3 scans this month”).

**Root cause**  
Expiry reminder UX missing; downgrade refill policy conflicts with the stated product rule; Free window TZ may surprise PH users near month boundaries.

---

### 6. Free plan counter not deducting (or late)

**What's happening**

- Server: deduct only on successful finalize, idempotent via `_claim_scan_usage` (`compliance_db.py` ~2074–2205). Correct intent.
- Web: optimistic `applySuccessfulScanUsage` when live scan stage is `done` while still `analyzing`, then `GET /subscription` (`App.jsx` ~682–723). Can feel **late** if stage/`result` timing lags.
- **Mobile: `applySuccessfulScanUsage` does not exist** (`mobile/src/lib/plans.js`); `AppDataContext` never optimistically bumps usage after a scan — only occasional `getSubscription` refresh.

**Root cause (confirmed for mobile; partial for web)**  
Mobile missing the web optimistic/refresh path. Web may still race until stage=`done`. `storeSubscription` races are partially mitigated (won’t undo a higher `used`).

**Why it returns**  
Parity fixes landed on web (`plans.reset.test.js`) without the same helper/wiring on mobile (`git` notes earlier mobile sync commits, but current tree has no `applySuccessfulScanUsage` on mobile).

---

### 7. Tables flagged as line spacing / indentation

**What's happening**  
Marked table units are skipped when `table_row` / `source=="table"` (`_check_spacing` DOCX path; `_spacing_pair_skippable` when **both** lines are table; indent via `_looks_like_table_row` / `_promote_pdf_table_cells`).

**Root cause (high confidence)**  
Incomplete table membership for real PDFs:

1. PDF spacing still walks **all** consecutive text lines; pairs are skipped only if **both** are table — body↔table edges and **unmarked** cell wraps still score (`compliance.py` ~2962–3035).
2. `_promote_pdf_table_cells` needs drawings, cell-gap rows, or tab/multi-space seeds (~2677–2779). Borderless / evenly wrapped single-column cells often stay `source=body`.
3. Tests in `test_rule_check_scope_fixes.py` mostly use **pre-marked** `table_row=True` units — they do not prove detection on unmarked grid text.

**Why it returns**  
Promotion heuristics tightened to avoid eating body after tables (comment ~2762–2763); that tradeoff re-opens unmarked cells. api/ML must stay synced.

---

### 8. Paragraph alignment false positives (justified → “left”)

**What's happening**  
Classification is intended at **block** level (`_classify_block_alignment`, `_check_alignment` ~1252–1365, 3316–3390): drops last line from eligibility; can drop indented first line when ≥3 measure lines; unset/IGNORE passes.

Existing tests (`test_alignment_and_single_char_font.py`) cover clean left vs flush-right justify **without** first-line indent; right edges are essentially perfect (`x1 ≈ column right`).

**Root cause (high confidence)**  
1. **`left_flush && !right_flush → "left"`** (`compliance.py` ~1330–1331). Real justified PDF lines often have right-edge jitter beyond `1.5 * _alignment_geom_tol` → confident “left” mismatch vs user rule `justify`.
2. With first-line indent and only **two** interior measure lines, indent drop (`len(boxed) >= 3`) may not run; mixed left edges can also yield `"right"` or thin evidence.
3. Weak paragraph grouping (`_prose_paragraphs`) can feed odd line sets; short paras correctly undetermined, but 3+ noisy lines false-flag.
4. Prior “Alignment Enhanced” (`3eea65d`) improved structure but tests still use idealized geometry — regressions on real PDFs aren’t locked.
5. ML `compliance.py` duplicate `_alignment_geom_tol` shows sync tooling can leave partial copies (`scripts/_sync_align_to_paperpilot_ml.py` targets an external tree).

**Why it returns**  
Fixes tuned without synthetic “justified + indent + short last + noisy right edge” fixtures; dual `compliance.py` trees invite partial deploys.

---

## Cross-cutting: why fixes come back

| Mechanism | Evidence |
|-----------|----------|
| Duplicate logic (web/mobile, api/ML) | plans.js ×2; documentPreviewLocate ×2; compliance.py dual tree |
| No single server module consumed by all UIs for quota | Client recomputes via `PLAN_LIMITS`; server `_plan_limit`; cache can disagree |
| Stale client subscription | `storeSubscription` anti-downgrade; localStorage cache |
| Client-only or server-only fixes | Mobile missing `applySuccessfulScanUsage` |
| Coordinate / partial span mapping | `_estimate_word_bbox`; `wantsWordHighlight` + stored_bbox |
| Line vs paragraph | Alignment mostly paragraph-level now; spacing still line-pair; indent has forked splitter |
| Missing structural context | Table promotion gaps |
| Weak regression tests | Idealized alignment fixtures; table tests pre-mark cells; no quota UI↔API agreement test; vitest not installed in this checkout |

---

## Confirmed Free-cycle behavior (for your review before Phase 2.3)

- **Anchor**: UTC calendar month (1st 00:00 → next 1st), from `_month_bounds(_now())`.
- **Not** anchored to signup or upgrade day.
- **Not** using `BILLING_TZ` (Premium billing uses UTC+8).
- **On paid expiry/cancel**: code currently **zeros `scans_used`** → user gets 3 Free scans immediately.

If product rule is “after expiry, wait until next Free cycle for 3 scans,” Phase 2 must change `_drop_paid_access` (and possibly cancel) — **this needs an explicit go-ahead** because it changes current cancel UX copy as well if applied there.

---

## Open questions (max 3) before Phase 2

1. **Expiry → Free scans**: On expiry only (not cancel), should we set `scans_used = FREE_SCAN_LIMIT` (blocked until next UTC month start) instead of `0`? Leave cancel as “fresh 3” per current Subscription copy?
2. **Clear draft**: Confirm rename **only** of MechanicsPanel / UploadScreen “Clear draft” → “Cancel” (no behavior change), even though the handler clears local form state rather than `clearUploadSession`?
3. **Indent scope baseline failures**: Treat the 2 failing `test_indent_scope` tests as out of scope unless they block indent/highlight work?

---

## Suggested next step

`/jdabs-plan` checklist below → await go-ahead → then Phase 2 surgical fixes on a **new branch**, **one commit per problem**, then Phase 3 hardening tests + CHANGELOG.

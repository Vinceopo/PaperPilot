/**
 * Issue Tracing + XAI - document preview with clickable findings.
 * Reuses ReferenceTracing highlight/scroll logic and IssuesDetectedPanel issue data.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import DocumentPagePreview from "./DocumentPagePreview.jsx";
import { categoryForIssue, normalizeDetectedIssues } from "./IssuesDetectedPanel.jsx";
import { normalizeIssueLocation } from "../../lib/scanMapper.js";
import {
  isApproximateTracing,
  isMarginTarget,
  isValidNormalizedBbox,
  shouldUsePaginationEdge,
} from "../../lib/documentPreviewLocate.js";
import {
  filterIssuesByActiveRules,
  formatCount,
  hasValue,
  plural,
} from "../../lib/scoreFormat.js";

const SEVERITY = {
  minor: {
    label: "Minor",
    tag: "bg-amber-100 text-amber-700 border-amber-200",
    pill: "bg-amber-100 text-amber-800 border-amber-200",
    pillActive: "bg-amber-200 text-amber-900 border-amber-400 ring-2 ring-amber-300/70",
    active: "bg-amber-50/90 ring-1 ring-inset ring-amber-300",
  },
  moderate: {
    label: "Moderate",
    tag: "bg-orange-100 text-orange-700 border-orange-200",
    pill: "bg-orange-100 text-orange-800 border-orange-200",
    pillActive: "bg-orange-200 text-orange-900 border-orange-400 ring-2 ring-orange-300/70",
    active: "bg-orange-50/90 ring-1 ring-inset ring-orange-300",
  },
  critical: {
    label: "Critical",
    tag: "bg-rose-100 text-rose-700 border-rose-200",
    pill: "bg-rose-100 text-rose-800 border-rose-200",
    pillActive: "bg-rose-200 text-rose-900 border-rose-400 ring-2 ring-rose-300/70",
    active: "bg-rose-50/90 ring-1 ring-inset ring-rose-300",
  },
};

const CATEGORY_ORDER = [
  "Fonts",
  "Margins",
  "Indentation",
  "Line Spacing",
  "Alignment",
  "Pagination",
  "Captions",
  "Citations",
  "Other",
];

function formatLocation(entry) {
  const parts = [];
  const printed = String(entry.printed_page_label || entry.printedPageLabel || "").trim();
  if (printed && entry.page != null && String(printed) !== String(entry.page)) {
    parts.push(`Page ${printed} (sheet ${entry.page})`);
  } else if (printed) {
    parts.push(`Page ${printed}`);
  } else if (entry.page != null) {
    parts.push(`Page ${entry.page}`);
  }
  if (entry.line != null) parts.push(`Line ${entry.line}`);
  return parts.length ? parts.join(", ") : "Document";
}

function distinctText(primary, secondary) {
  const a = String(primary || "").trim();
  const b = String(secondary || "").trim();
  if (!b) return "";
  if (!a) return b;
  if (a.toLowerCase() === b.toLowerCase()) return "";
  if (a.toLowerCase().includes(b.toLowerCase()) || b.toLowerCase().includes(a.toLowerCase())) {
    return a.length >= b.length ? "" : b;
  }
  return b;
}

/** One concise XAI block per issue - no repeated finding / why / fix copy. */
function consolidateXai(entry) {
  const finding = String(entry.finding || "").trim() || "Formatting discrepancy detected";
  const why = distinctText(finding, entry.explanation);
  const fix = distinctText(finding, distinctText(why, entry.recommendation));
  const rule = String(entry.section || entry.category || "").trim();
  return { finding, why, fix, rule };
}

export default function IssueTracingSection({
  result,
  file = null,
  documentLoading = false,
  issueTotal = null,
  tracedByCategory = null,
}) {
  const [activeIssueId, setActiveIssueId] = useState(null);
  const [scrollTarget, setScrollTarget] = useState(null);
  const [highlight, setHighlight] = useState(null);
  const [locateMiss, setLocateMiss] = useState(false);
  const [categoryFilter, setCategoryFilter] = useState("all");

  const formatChecks = result?.formatChecks || [];
  const pageCount = result?.pageCount || 0;
  const paginationNote = result?.pagination?.note || "";
  const approximateTrace = isApproximateTracing(result?.pagination);

  const { entries, hiddenLocations } = useMemo(
    () => normalizeDetectedIssues(formatChecks, pageCount),
    [formatChecks, pageCount]
  );

  const enrichedEntries = useMemo(() => {
    const mapped = entries.map((entry) => ({
      ...entry,
      // Normalize Spacing→Line Spacing and infer from issue_type when section is General.
      category: categoryForIssue(entry),
      printed_page_label: entry.printed_page_label || entry.location?.printed_page_label,
      printedPageLabel: entry.printedPageLabel || entry.location?.printedPageLabel,
    }));
    return filterIssuesByActiveRules(mapped, result?.mechanicsRules);
  }, [entries, result?.mechanicsRules]);

  const categoryCounts = useMemo(() => {
    // Prefer the same map Score Breakdown used, so chips never drift.
    if (tracedByCategory && typeof tracedByCategory === "object") {
      return { ...tracedByCategory };
    }
    const c = {};
    enrichedEntries.forEach((e) => {
      const key = e.category || "Other";
      c[key] = (c[key] || 0) + 1;
    });
    return c;
  }, [enrichedEntries, tracedByCategory]);

  const categoryOptions = useMemo(() => {
    const present = Object.keys(categoryCounts);
    const ordered = CATEGORY_ORDER.filter((name) => categoryCounts[name]);
    const extras = present
      .filter((name) => !CATEGORY_ORDER.includes(name))
      .sort((a, b) => a.localeCompare(b));
    return [...ordered, ...extras];
  }, [categoryCounts]);

  const filteredEntries = useMemo(() => {
    if (categoryFilter === "all") return enrichedEntries;
    return enrichedEntries.filter((entry) => entry.category === categoryFilter);
  }, [enrichedEntries, categoryFilter]);

  useEffect(() => {
    setCategoryFilter("all");
    setActiveIssueId(null);
    setHighlight(null);
    setScrollTarget(null);
    setLocateMiss(false);
  }, [formatChecks]);

  const locationPaintable = useCallback((loc) => {
    if (!loc) return false;
    if (isMarginTarget(loc) || shouldUsePaginationEdge(loc)) return true;
    // PDF fraction boxes only — DOCX preview ignores them (different coordinates).
    if (isValidNormalizedBbox(loc.bbox)) return true;
    if (loc.page != null && (loc.line != null || String(loc.excerpt || "").trim())) return true;
    return false;
  }, []);

  const resolveLocation = useCallback(
    (entry) => {
      if (entry.location) {
        const own = normalizeIssueLocation(entry.location);
        if (
          own.page != null ||
          own.line != null ||
          own.bbox ||
          own.excerpt ||
          own.margin_side ||
          own.page_region
        ) {
          return own;
        }
      }
      const normExcerpt = (value) =>
        String(value || "")
          .replace(/\s+/g, " ")
          .trim()
          .toLowerCase();
      const entryExcerpt = normExcerpt(entry.excerpt || entry.finding);
      let pageLineMatch = null;
      for (const check of formatChecks) {
        // Match the same rule - do not reuse another category's highlight at the same page/line.
        if (entry.issue_type && check.issue_type && entry.issue_type !== check.issue_type) continue;
        if (entry.section && check.section && entry.section !== check.section) continue;
        for (const loc of check.locations || []) {
          const samePage = loc.page === entry.page;
          const sameLine =
            entry.line == null
              ? loc.line == null || loc.line === undefined
              : loc.line === entry.line;
          const locExcerpt = normExcerpt(loc.excerpt);
          // Captions / multi-issue pages: prefer the location whose excerpt matches this row.
          if (entryExcerpt && locExcerpt && (locExcerpt === entryExcerpt || locExcerpt.includes(entryExcerpt) || entryExcerpt.includes(locExcerpt))) {
            if (samePage || entry.page == null) return loc;
          }
          if (samePage && sameLine && !pageLineMatch) {
            pageLineMatch = loc;
          }
        }
      }
      if (pageLineMatch) return pageLineMatch;
      return normalizeIssueLocation({
        page: entry.page,
        line: entry.line,
        section: entry.section,
        margin_side: entry.margin_side,
        page_region: entry.page_region,
        excerpt: entry.excerpt || "",
      });
    },
    [formatChecks]
  );

  const onSelectIssue = useCallback(
    (entry) => {
      const loc = resolveLocation(entry);
      setActiveIssueId(entry.id);
      const marked = {
        ...loc,
        severity: entry.severity,
        finding: entry.finding || entry.title || "",
        explanation: entry.explanation || loc.explanation || "",
        recommendation: entry.recommendation || loc.recommendation || "",
        section: entry.section || loc.section,
        issue_type: entry.issue_type || "",
        margin_side: loc.margin_side || loc.marginSide || "",
        page_region: loc.page_region || loc.pageRegion || "",
        page_align: loc.page_align || loc.pageAlign || entry.page_align || "",
        word_index: loc.word_index ?? loc.wordIndex ?? entry.word_index ?? null,
        highlight_from: loc.highlight_from || loc.highlightFrom || entry.highlight_from || "",
        // Keep finding text as a locate hint when excerpt is missing.
        excerpt: loc.excerpt || entry.excerpt || "",
      };
      // Pagination: never paint body line 1 / chapter text - header/footer chip only.
      if (String(marked.section || "").toLowerCase() === "pagination") {
        marked.line = null;
        marked.excerpt = "";
        marked.bbox = null;
        if (!marked.page_region) marked.page_region = "top";
      }
      setLocateMiss(false);
      setHighlight({ id: entry.id, ...marked });
      if (locationPaintable(marked)) {
        setScrollTarget({ ...marked, token: Date.now() });
      } else {
        setScrollTarget(null);
        setLocateMiss(true);
      }
    },
    [resolveLocation, locationPaintable]
  );

  // Do not auto-jump to the first issue - wait until the user clicks/traces one.
  useEffect(() => {
    if (!filteredEntries.length) {
      setActiveIssueId(null);
      setHighlight(null);
      setScrollTarget(null);
      return;
    }
    if (activeIssueId && !filteredEntries.some((e) => e.id === activeIssueId)) {
      setActiveIssueId(null);
      setHighlight(null);
      setScrollTarget(null);
    }
  }, [filteredEntries, activeIssueId]);

  const hasPreview = Boolean(
    file || documentLoading || result?.cloudinaryUrl || result?.documentPreview
  );
  const showingFiltered = categoryFilter !== "all";
  // Always count the cards in this list — never Non-Compliant Units (that caused 335 vs 8).
  const listTotal = enrichedEntries.length;
  const displayIssueTotal = hasValue(issueTotal)
    ? Math.max(0, Math.round(Number(issueTotal)))
    : listTotal;
  // If parent total disagrees with the visible list, trust the list.
  const syncedTotal =
    displayIssueTotal === listTotal || listTotal === 0 ? displayIssueTotal : listTotal;
  const issueCountLabel = showingFiltered
    ? `${formatCount(filteredEntries.length)} in ${categoryFilter} · ${formatCount(syncedTotal)} ${plural(syncedTotal, "issue")} total`
    : `${formatCount(syncedTotal)} ${plural(syncedTotal, "issue")}`;

  return (
    <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
      <div className="border-b border-slate-100 bg-[#f8fffd] px-5 py-3">
        <h3 className="text-sm font-bold text-slate-800">Issue tracing &amp; XAI</h3>
        <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500">
          Select a finding to highlight it in the manuscript. Category issue counts match Score
          Breakdown above. Filter by category to narrow the list.
          {hiddenLocations > 0
            ? ` ${formatCount(hiddenLocations)} additional matching locations are available in the list.`
            : ""}
        </p>
        {approximateTrace ? (
          <p className="mt-1 rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] leading-relaxed text-amber-900">
            Approximate locations - this Word file was scanned without exact page breaks. Highlights
            may be off by a page. For precise tracing, upload a PDF of the same manuscript (or
            open/save the DOCX in Word so rendered page breaks are stored).
          </p>
        ) : null}
        {paginationNote ? (
          <p className="mt-1 text-[11px] leading-relaxed text-slate-500">{paginationNote}</p>
        ) : null}
      </div>

      <div className="grid gap-0 lg:grid-cols-[minmax(0,1.15fr)_minmax(280px,0.85fr)]">
        <div className="max-h-[50vh] min-h-0 overflow-hidden border-b border-slate-100 bg-[#e8ecf1] p-3 max-md:max-h-[42vh] lg:max-h-none lg:min-h-[20rem] lg:border-b-0 lg:border-r">
          {hasPreview ? (
            <>
              <DocumentPagePreview
                file={file}
                loading={documentLoading}
                documentUrl={result?.cloudinaryUrl || ""}
                documentName={result?.documentName || ""}
                preview={result?.documentPreview}
                scrollTarget={scrollTarget}
                highlight={highlight}
                emptyLabel="Preview unavailable for this version."
                paged
                pageCountHint={pageCount}
                onLocateResult={({ ok }) => setLocateMiss(!ok)}
              />
              {locateMiss && activeIssueId ? (
                <p className="mt-2 rounded-md border border-slate-200 bg-white/90 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600">
                  Location unavailable
                </p>
              ) : null}
            </>
          ) : (
            <div className="grid h-full min-h-[12rem] place-items-center rounded-xl border border-dashed border-slate-300 bg-white/60 px-6 text-center text-sm text-slate-500 lg:min-h-[16rem]">
              Document preview will appear when the manuscript file or document URL is available.
            </div>
          )}
        </div>

        <aside className="flex max-h-[min(42rem,78vh)] flex-col bg-white max-md:max-h-none">
          <div className="shrink-0 space-y-2.5 border-b border-slate-100 px-4 py-3">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="text-sm font-bold text-slate-800">{issueCountLabel}</p>
                <p className="text-[11px] text-slate-500">
                  Click to jump to the matching page and line when location data is available.
                </p>
              </div>
              {showingFiltered ? (
                <button
                  type="button"
                  onClick={() => setCategoryFilter("all")}
                  className="shrink-0 text-[11px] font-semibold text-[#0d9488] underline-offset-2 hover:underline"
                >
                  Clear filter
                </button>
              ) : null}
            </div>

            <label className="block min-w-0">
              <span className="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">
                Category
              </span>
              <select
                value={categoryFilter}
                onChange={(e) => setCategoryFilter(e.target.value)}
                className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-[12px] font-semibold text-slate-700 shadow-sm outline-none transition focus:border-[#16bfa8] focus:ring-2 focus:ring-[#16bfa8]/25"
                aria-label="Filter by category"
              >
                <option value="all">
                  All categories ({formatCount(syncedTotal)})
                </option>
                {categoryOptions.map((name) => {
                  const count = categoryCounts[name] || 0;
                  return (
                    <option key={name} value={name}>
                      {name} ({formatCount(count)})
                    </option>
                  );
                })}
              </select>
            </label>
          </div>

          <ul className="pp-scroll min-h-0 flex-1 divide-y divide-slate-100 overflow-y-auto">
            {filteredEntries.map((entry) => {
              const active = entry.id === activeIssueId;
              const tone = SEVERITY[entry.severity] || SEVERITY.minor;
              const xai = consolidateXai(entry);
              const loc = resolveLocation(entry);
              const canLocate = locationPaintable(loc);
              const showUnavailable = !canLocate || (active && locateMiss);

              return (
                <li key={entry.id}>
                  <button
                    type="button"
                    onClick={() => onSelectIssue(entry)}
                    className={`w-full px-4 py-3.5 text-left transition ${
                      active ? tone.active : "hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="text-[11px] font-bold uppercase tracking-wide text-[#16bfa8]">
                        {formatLocation(entry)}
                      </p>
                      <span
                        className={`rounded-full border px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide ${tone.tag}`}
                      >
                        {tone.label}
                      </span>
                      {entry.category ? (
                        <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-[10px] font-semibold text-slate-600">
                          {entry.category}
                        </span>
                      ) : null}
                      {showUnavailable ? (
                        <span className="text-[10px] font-semibold text-slate-400">
                          Location unavailable
                        </span>
                      ) : null}
                    </div>

                    <p className="mt-1.5 text-sm font-semibold text-slate-800">{xai.finding}</p>

                    {xai.rule ? (
                      <p className="mt-1 text-[11px] text-slate-500">
                        <span className="font-semibold text-slate-600">Rule · </span>
                        {xai.rule}
                      </p>
                    ) : null}

                    {xai.why ? (
                      <p className="mt-2 text-[12px] leading-relaxed text-slate-600">
                        <span className="font-semibold text-slate-700">Why · </span>
                        {xai.why}
                      </p>
                    ) : null}

                    {xai.fix ? (
                      <p className="mt-2 rounded-lg border border-[#16bfa8]/25 bg-[#f0fdfb] px-2.5 py-1.5 text-[11px] font-medium leading-relaxed text-[#0d7a6a]">
                        <span className="font-bold">Fix · </span>
                        {xai.fix}
                      </p>
                    ) : null}
                  </button>
                </li>
              );
            })}

            {!enrichedEntries.length ? (
              <li className="px-4 py-10 text-center">
                <p className="text-sm font-semibold text-slate-700">No formatting issues detected</p>
                <p className="mt-1 text-xs text-slate-400">
                  All formatting checks passed against the confirmed mechanics.
                </p>
              </li>
            ) : null}

            {enrichedEntries.length > 0 && filteredEntries.length === 0 ? (
              <li className="px-4 py-10 text-center">
                <p className="text-sm font-semibold text-slate-700">No issues match these filters</p>
                <button
                  type="button"
                  onClick={() => setCategoryFilter("all")}
                  className="mt-2 text-xs font-semibold text-[#0d9488] underline-offset-2 hover:underline"
                >
                  Clear filter
                </button>
              </li>
            ) : null}
          </ul>
        </aside>
      </div>
    </div>
  );
}

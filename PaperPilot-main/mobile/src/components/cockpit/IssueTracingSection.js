/**
 * Issue Tracing + XAI — document preview with clickable findings.
 * Layout and copy match web IssueTracingSection (stacked on phone width).
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { Modal, Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
import { normalizeIssueLocation } from "../../lib/scanMapper";
import { isApproximateTracing } from "../../lib/documentPreviewLocate";
import {
  filterIssuesByActiveRules,
  formatCount,
  hasValue,
  plural,
} from "../../lib/scoreFormat";
import { colors } from "../../theme";
import TraceDocumentViewer from "./TraceDocumentViewer";
import {
  categoryForIssue,
  normalizeDetectedIssues,
} from "./IssuesDetectedPanel";

const SEVERITY = {
  minor: {
    label: "Minor",
    tagBg: "#fef3c7",
    tagBorder: "#fde68a",
    tagText: "#b45309",
    activeBg: "rgba(255,251,235,0.9)",
    activeRing: "#fcd34d",
  },
  moderate: {
    label: "Moderate",
    tagBg: "#ffedd5",
    tagBorder: "#fed7aa",
    tagText: "#c2410c",
    activeBg: "rgba(255,247,237,0.9)",
    activeRing: "#fdba74",
  },
  critical: {
    label: "Critical",
    tagBg: "#ffe4e6",
    tagBorder: "#fecdd3",
    tagText: "#be123c",
    activeBg: "rgba(255,241,242,0.9)",
    activeRing: "#fda4af",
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
  previewHostHeight = 420,
}) {
  const [activeIssueId, setActiveIssueId] = useState(null);
  const [highlight, setHighlight] = useState(null);
  const [categoryFilter, setCategoryFilter] = useState("all");
  const [pickerOpen, setPickerOpen] = useState(false);

  const formatChecks = result?.formatChecks || [];
  const pageCount = result?.pageCount || 0;
  const paginationNote = result?.pagination?.note || "";
  const approximateTrace = isApproximateTracing(result?.pagination);
  const cloudinaryUrl = result?.cloudinaryUrl || "";
  const documentName = result?.documentName || "";
  const documentPreview = result?.documentPreview || null;

  const { entries, hiddenLocations } = useMemo(
    () => normalizeDetectedIssues(formatChecks, pageCount),
    [formatChecks, pageCount]
  );

  const enrichedEntries = useMemo(() => {
    const mapped = entries.map((entry) => ({
      ...entry,
      category: categoryForIssue(entry),
      printed_page_label: entry.printed_page_label || entry.location?.printed_page_label,
      printedPageLabel: entry.printedPageLabel || entry.location?.printedPageLabel,
    }));
    return filterIssuesByActiveRules(mapped, result?.mechanicsRules);
  }, [entries, result?.mechanicsRules]);

  const categoryCounts = useMemo(() => {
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
  }, [formatChecks]);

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
        if (entry.issue_type && check.issue_type && entry.issue_type !== check.issue_type) continue;
        if (entry.section && check.section && entry.section !== check.section) continue;
        for (const loc of check.locations || []) {
          const samePage = loc.page === entry.page;
          const sameLine =
            entry.line == null
              ? loc.line == null || loc.line === undefined
              : loc.line === entry.line;
          const locExcerpt = normExcerpt(loc.excerpt);
          if (
            entryExcerpt &&
            locExcerpt &&
            (locExcerpt === entryExcerpt ||
              locExcerpt.includes(entryExcerpt) ||
              entryExcerpt.includes(locExcerpt))
          ) {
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
        excerpt: loc.excerpt || entry.excerpt || "",
      };
      if (String(marked.section || "").toLowerCase() === "pagination") {
        marked.line = null;
        marked.excerpt = "";
        marked.bbox = null;
        if (!marked.page_region) marked.page_region = "top";
      }
      setHighlight({ id: entry.id, ...marked });
    },
    [resolveLocation]
  );

  useEffect(() => {
    if (!filteredEntries.length) {
      setActiveIssueId(null);
      setHighlight(null);
      return;
    }
    if (activeIssueId && !filteredEntries.some((e) => e.id === activeIssueId)) {
      setActiveIssueId(null);
      setHighlight(null);
    }
  }, [filteredEntries, activeIssueId]);

  const hasPreview = Boolean(file || documentLoading || cloudinaryUrl || documentPreview);
  const showingFiltered = categoryFilter !== "all";
  const listTotal = enrichedEntries.length;
  const displayIssueTotal = hasValue(issueTotal)
    ? Math.max(0, Math.round(Number(issueTotal)))
    : listTotal;
  const syncedTotal =
    displayIssueTotal === listTotal || listTotal === 0 ? displayIssueTotal : listTotal;
  const issueCountLabel = showingFiltered
    ? `${formatCount(filteredEntries.length)} in ${categoryFilter} · ${formatCount(syncedTotal)} ${plural(syncedTotal, "issue")} total`
    : `${formatCount(syncedTotal)} ${plural(syncedTotal, "issue")}`;

  const filterLabel =
    categoryFilter === "all"
      ? `All categories (${formatCount(syncedTotal)})`
      : `${categoryFilter} (${formatCount(categoryCounts[categoryFilter] || 0)})`;

  return (
    <View style={styles.card}>
      <View style={styles.head}>
        <Text style={styles.headTitle}>Issue tracing & XAI</Text>
        <Text style={styles.headSub}>
          Select a finding to highlight it in the manuscript. Category issue counts match Score
          Breakdown above. Filter by category to narrow the list.
          {hiddenLocations > 0
            ? ` ${formatCount(hiddenLocations)} additional matching locations are available in the list.`
            : ""}
        </Text>
        {approximateTrace ? (
          <Text style={styles.approxNote}>
            Approximate locations - this Word file was scanned without exact page breaks. Highlights
            may be off by a page. For precise tracing, upload a PDF of the same manuscript (or
            open/save the DOCX in Word so rendered page breaks are stored).
          </Text>
        ) : null}
        {paginationNote ? <Text style={styles.paginationNote}>{paginationNote}</Text> : null}
      </View>

      <View style={styles.previewPane}>
        {hasPreview ? (
          <View style={[styles.previewFrame, { height: previewHostHeight }]}>
            <TraceDocumentViewer
              key={file?.uri || cloudinaryUrl || "empty"}
              file={file}
              documentUrl={cloudinaryUrl}
              documentName={documentName || file?.name || ""}
              preview={documentPreview}
              pageCount={pageCount}
              formatChecks={formatChecks}
              highlight={highlight}
              emptyLabel="Preview unavailable for this version."
              paged
              fillHeight
              pageCountHint={pageCount || 0}
              hostHeight={previewHostHeight}
            />
          </View>
        ) : (
          <View style={styles.previewEmpty}>
            <Text style={styles.previewEmptyText}>
              Document preview will appear when the manuscript file or document URL is available.
            </Text>
          </View>
        )}
      </View>

      <View style={styles.aside}>
        <View style={styles.asideHead}>
          <View style={{ flex: 1, minWidth: 0 }}>
            <Text style={styles.issueCount}>{issueCountLabel}</Text>
            <Text style={styles.issueHint}>
              Tap to jump to the matching page and line when location data is available.
            </Text>
          </View>
          {showingFiltered ? (
            <Pressable onPress={() => setCategoryFilter("all")} hitSlop={8}>
              <Text style={styles.clearFilter}>Clear filter</Text>
            </Pressable>
          ) : null}
        </View>

        <Text style={styles.categoryLabel}>Category</Text>
        <Pressable
          onPress={() => setPickerOpen(true)}
          style={styles.categoryBtn}
          accessibilityRole="button"
          accessibilityLabel="Filter by category"
        >
          <Text style={styles.categoryBtnText} numberOfLines={1}>
            {filterLabel}
          </Text>
          <Text style={styles.categoryChevron}>▾</Text>
        </Pressable>

        <View style={styles.list}>
          {filteredEntries.map((entry) => {
            const active = entry.id === activeIssueId;
            const tone = SEVERITY[entry.severity] || SEVERITY.minor;
            const xai = consolidateXai(entry);
            const loc = resolveLocation(entry);
            const canLocate = loc.page != null || loc.line != null || loc.bbox || loc.excerpt;

            return (
              <Pressable
                key={entry.id}
                onPress={() => onSelectIssue(entry)}
                style={[
                  styles.issueRow,
                  active && {
                    backgroundColor: tone.activeBg,
                    borderLeftColor: tone.activeRing,
                    borderLeftWidth: 3,
                  },
                ]}
              >
                <View style={styles.tagRow}>
                  <Text style={styles.locText}>{formatLocation(entry)}</Text>
                  <View
                    style={[styles.sevTag, { backgroundColor: tone.tagBg, borderColor: tone.tagBorder }]}
                  >
                    <Text style={[styles.sevTagText, { color: tone.tagText }]}>{tone.label}</Text>
                  </View>
                  {entry.category ? (
                    <View style={styles.catTag}>
                      <Text style={styles.catTagText}>{entry.category}</Text>
                    </View>
                  ) : null}
                  {!canLocate ? <Text style={styles.unavailable}>Location unavailable</Text> : null}
                </View>

                <Text style={styles.finding}>{xai.finding}</Text>

                {xai.rule ? (
                  <Text style={styles.metaLine}>
                    <Text style={styles.metaStrong}>Rule · </Text>
                    {xai.rule}
                  </Text>
                ) : null}

                {xai.why ? (
                  <Text style={styles.whyLine}>
                    <Text style={styles.metaStrong}>Why · </Text>
                    {xai.why}
                  </Text>
                ) : null}

                {xai.fix ? (
                  <View style={styles.fixBox}>
                    <Text style={styles.fixText}>
                      <Text style={styles.fixStrong}>Fix · </Text>
                      {xai.fix}
                    </Text>
                  </View>
                ) : null}
              </Pressable>
            );
          })}

          {!enrichedEntries.length ? (
            <View style={styles.emptyList}>
              <Text style={styles.emptyTitle}>No formatting issues detected</Text>
              <Text style={styles.emptyBody}>
                All formatting checks passed against the confirmed mechanics.
              </Text>
            </View>
          ) : null}

          {enrichedEntries.length > 0 && filteredEntries.length === 0 ? (
            <View style={styles.emptyList}>
              <Text style={styles.emptyTitle}>No issues match these filters</Text>
              <Pressable onPress={() => setCategoryFilter("all")} style={{ marginTop: 8 }}>
                <Text style={styles.clearFilter}>Clear filter</Text>
              </Pressable>
            </View>
          ) : null}
        </View>
      </View>

      <Modal visible={pickerOpen} transparent animationType="fade" onRequestClose={() => setPickerOpen(false)}>
        <View style={styles.modalBackdrop}>
          <Pressable style={StyleSheet.absoluteFillObject} onPress={() => setPickerOpen(false)} />
          <View style={styles.modalSheet}>
            <Text style={styles.modalTitle}>Filter by category</Text>
            <ScrollView style={{ maxHeight: 360 }}>
              <Pressable
                onPress={() => {
                  setCategoryFilter("all");
                  setPickerOpen(false);
                }}
                style={[styles.modalOption, categoryFilter === "all" && styles.modalOptionActive]}
              >
                <Text style={styles.modalOptionText}>
                  All categories ({formatCount(syncedTotal)})
                </Text>
              </Pressable>
              {categoryOptions.map((name) => {
                const count = categoryCounts[name] || 0;
                const active = categoryFilter === name;
                return (
                  <Pressable
                    key={name}
                    onPress={() => {
                      setCategoryFilter(name);
                      setPickerOpen(false);
                    }}
                    style={[styles.modalOption, active && styles.modalOptionActive]}
                  >
                    <Text style={styles.modalOptionText}>
                      {name} ({formatCount(count)})
                    </Text>
                  </Pressable>
                );
              })}
            </ScrollView>
          </View>
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    overflow: "hidden",
    borderRadius: 16,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    shadowColor: "#0f172a",
    shadowOpacity: 0.04,
    shadowRadius: 2,
    shadowOffset: { width: 0, height: 1 },
    elevation: 1,
  },
  head: {
    borderBottomWidth: 1,
    borderBottomColor: "#f1f5f9",
    backgroundColor: "#f8fffd",
    paddingHorizontal: 18,
    paddingVertical: 12,
  },
  headTitle: { fontSize: 14, fontWeight: "700", color: "#1e293b" },
  headSub: { marginTop: 4, fontSize: 11, lineHeight: 16, color: "#64748b" },
  approxNote: {
    marginTop: 8,
    fontSize: 11,
    lineHeight: 16,
    color: "#92400e",
    backgroundColor: "#fffbeb",
    borderWidth: 1,
    borderColor: "#fde68a",
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 8,
  },
  paginationNote: { marginTop: 6, fontSize: 11, lineHeight: 16, color: "#64748b" },
  previewPane: {
    backgroundColor: "#e8ecf1",
    padding: 12,
    borderBottomWidth: 1,
    borderBottomColor: "#f1f5f9",
  },
  previewFrame: { overflow: "hidden", borderRadius: 8, backgroundColor: "#e8ecf1" },
  previewEmpty: {
    minHeight: 180,
    borderRadius: 12,
    borderWidth: 1,
    borderStyle: "dashed",
    borderColor: "#cbd5e1",
    backgroundColor: "rgba(255,255,255,0.6)",
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 20,
  },
  previewEmptyText: { fontSize: 13, lineHeight: 18, color: "#64748b", textAlign: "center" },
  aside: { backgroundColor: colors.white },
  asideHead: {
    flexDirection: "row",
    alignItems: "flex-start",
    justifyContent: "space-between",
    gap: 10,
    paddingHorizontal: 16,
    paddingTop: 12,
    paddingBottom: 8,
    borderBottomWidth: 0,
  },
  issueCount: { fontSize: 14, fontWeight: "700", color: "#1e293b" },
  issueHint: { marginTop: 2, fontSize: 11, lineHeight: 16, color: "#64748b" },
  clearFilter: { fontSize: 11, fontWeight: "600", color: "#0d9488", textDecorationLine: "underline" },
  categoryLabel: {
    marginTop: 4,
    paddingHorizontal: 16,
    fontSize: 10,
    fontWeight: "700",
    letterSpacing: 0.6,
    textTransform: "uppercase",
    color: "#94a3b8",
  },
  categoryBtn: {
    marginTop: 6,
    marginHorizontal: 16,
    marginBottom: 10,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    borderRadius: 8,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    paddingHorizontal: 12,
    paddingVertical: 10,
  },
  categoryBtnText: { flex: 1, fontSize: 12, fontWeight: "600", color: "#334155" },
  categoryChevron: { marginLeft: 8, fontSize: 12, color: "#64748b" },
  list: { borderTopWidth: 1, borderTopColor: "#f1f5f9" },
  issueRow: {
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: "#f1f5f9",
    paddingHorizontal: 16,
    paddingVertical: 14,
  },
  tagRow: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 6 },
  locText: {
    fontSize: 11,
    fontWeight: "700",
    letterSpacing: 0.4,
    textTransform: "uppercase",
    color: "#16bfa8",
  },
  sevTag: {
    borderRadius: 999,
    borderWidth: 1,
    paddingHorizontal: 8,
    paddingVertical: 2,
  },
  sevTagText: { fontSize: 10, fontWeight: "700", letterSpacing: 0.4, textTransform: "uppercase" },
  catTag: {
    borderRadius: 999,
    borderWidth: 1,
    borderColor: "#e2e8f0",
    backgroundColor: "#f8fafc",
    paddingHorizontal: 8,
    paddingVertical: 2,
  },
  catTagText: { fontSize: 10, fontWeight: "600", color: "#475569" },
  unavailable: { fontSize: 10, fontWeight: "600", color: "#94a3b8" },
  finding: { marginTop: 6, fontSize: 14, fontWeight: "600", color: "#1e293b", lineHeight: 20 },
  metaLine: { marginTop: 4, fontSize: 11, color: "#64748b", lineHeight: 16 },
  whyLine: { marginTop: 8, fontSize: 12, color: "#475569", lineHeight: 18 },
  metaStrong: { fontWeight: "600", color: "#334155" },
  fixBox: {
    marginTop: 8,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: "rgba(22,191,168,0.25)",
    backgroundColor: "#f0fdfb",
    paddingHorizontal: 10,
    paddingVertical: 8,
  },
  fixText: { fontSize: 11, fontWeight: "500", color: "#0d7a6a", lineHeight: 16 },
  fixStrong: { fontWeight: "700" },
  emptyList: { paddingHorizontal: 16, paddingVertical: 36, alignItems: "center" },
  emptyTitle: { fontSize: 14, fontWeight: "600", color: "#334155" },
  emptyBody: { marginTop: 4, fontSize: 12, color: "#94a3b8", textAlign: "center" },
  modalBackdrop: {
    flex: 1,
    backgroundColor: "rgba(15,23,42,0.45)",
    justifyContent: "center",
    padding: 24,
  },
  modalSheet: {
    borderRadius: 16,
    backgroundColor: colors.white,
    paddingVertical: 12,
    maxHeight: "70%",
    zIndex: 1,
  },
  modalTitle: {
    fontSize: 14,
    fontWeight: "700",
    color: "#0f172a",
    paddingHorizontal: 16,
    paddingBottom: 8,
  },
  modalOption: { paddingHorizontal: 16, paddingVertical: 12 },
  modalOptionActive: { backgroundColor: "#f0fdfb" },
  modalOptionText: { fontSize: 13, fontWeight: "600", color: "#334155" },
});

import { useCallback, useEffect } from "react";
import { Alert, BackHandler, Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
import { useFocusEffect } from "@react-navigation/native";
import Svg, { Circle, Path } from "react-native-svg";
import { useAppData } from "../context/AppDataContext";
import { colors } from "../theme";
import AppShell from "../components/shell/AppShell";
import { PaperPilotMark } from "../components/shell/PaperPilotLogo";
import IssuesDetectedPanel from "../components/cockpit/IssuesDetectedPanel";
import TraceDocumentViewer from "../components/cockpit/TraceDocumentViewer";
import PrimaryButton from "../components/ui/PrimaryButton";
import {
  CATEGORY_STATUS_LABEL,
  compliancePercentFromUnits,
  displayScoreCategory,
  filterScoreBreakdownByRules,
  formatCategoryIssuesDetail,
  formatCount,
  formatPct,
  formatScore,
  hasValue,
  reconcileDisplayedUnits,
  resolveCategoryUnitDisplays,
  roundSharesToTotal,
} from "../lib/scoreFormat";
import {
  countTracedIssuesByCategory,
  tracedCountForCategory,
} from "../lib/tracedIssues";
import { isApproximateTracing } from "../lib/documentPreviewLocate";
import { APP_TIME_ZONE } from "../lib/timeZone";

/** Match web ScanResultsScreen score bands. */
function scoreBand(score) {
  if (!hasValue(score))
    return { label: "NOT EVALUATED", text: "#64748b", ring: "#cbd5e1", border: "#e2e8f0", bg: "#f8fafc" };
  if (score >= 80)
    return { label: "GOOD STANDING", text: "#157347", ring: "#157347", border: "#b7e4c7", bg: "#eaf7ef" };
  if (score >= 50)
    return { label: "UNDER REVIEW", text: "#B57200", ring: "#B57200", border: "#f0d9a0", bg: "#fff8e8" };
  return { label: "ATTENTION REQUIRED", text: "#B02A37", ring: "#B02A37", border: "#f0c2c7", bg: "#fdf0f1" };
}

function formatReportDate(value) {
  if (!value) return "-";
  const raw = String(value);
  const d = new Date(raw.length <= 10 ? `${raw}T12:00:00` : raw);
  if (Number.isNaN(d.getTime())) return "-";
  try {
    const datePart = d.toLocaleDateString("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
      timeZone: APP_TIME_ZONE,
    });
    if (raw.length <= 10) return datePart;
    const timePart = d.toLocaleTimeString("en-US", {
      hour: "numeric",
      minute: "2-digit",
      timeZone: APP_TIME_ZONE,
    });
    return `${datePart} · ${timePart}`;
  } catch {
    return "-";
  }
}

function ringStroke(score) {
  if (!hasValue(score)) return "#cbd5e1";
  if (score >= 80) return "#157347";
  if (score >= 50) return "#B57200";
  return "#B02A37";
}

function CategoryScoreCard({
  metric,
  score,
  status,
  displayTotal,
  displayNonCompliant,
  issuesFound,
  displayScore,
  notice,
}) {
  const unreliable = String(status || "").toLowerCase() === "could_not_check_reliably";
  const zeroUnits = hasValue(displayTotal) && Number(displayTotal) === 0;
  // Ring % uses failed units. Subtitle “issues found” uses traced Issue Tracing cards only.
  const fromUnits = unreliable || zeroUnits
    ? null
    : compliancePercentFromUnits(displayTotal, displayNonCompliant);
  const pct =
    fromUnits != null
      ? fromUnits
      : unreliable || zeroUnits
        ? null
        : hasValue(displayScore)
          ? Number(displayScore)
          : hasValue(score)
            ? Number(score)
            : null;
  const evaluated = hasValue(pct);
  const safe = evaluated ? Math.max(0, Math.min(100, Number(pct))) : 0;
  const name = String(metric || "Category").trim() || "Category";
  const radius = 26;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference - (safe / 100) * circumference;
  const stroke = ringStroke(evaluated ? safe : null);
  // Never fall back to unitsFailed — that caused Fonts 16 vs tracing 8.
  const findingCount = hasValue(issuesFound) ? Math.max(0, Math.round(Number(issuesFound))) : 0;
  const detail = unreliable
    ? String(notice || CATEGORY_STATUS_LABEL.could_not_check_reliably)
    : zeroUnits
      ? CATEGORY_STATUS_LABEL[status] || "Not applicable"
      : formatCategoryIssuesDetail(findingCount, displayTotal)
        || (evaluated ? null : CATEGORY_STATUS_LABEL[status] || "Not evaluated")
        || (evaluated ? "0 issues found on 0 total units checked" : "Not evaluated");

  return (
    <View style={styles.catCard}>
      <View style={styles.catRingWrap}>
        <Svg width={64} height={64} viewBox="0 0 64 64" style={{ transform: [{ rotate: "-90deg" }] }}>
          <Circle cx={32} cy={32} r={radius} fill="none" stroke="#e2e8f0" strokeWidth={5.5} />
          <Circle
            cx={32}
            cy={32}
            r={radius}
            fill="none"
            stroke={stroke}
            strokeWidth={5.5}
            strokeLinecap="round"
            strokeDasharray={`${circumference}`}
            strokeDashoffset={evaluated ? offset : circumference}
          />
        </Svg>
        <View style={styles.catRingCenter}>
          <Text style={[styles.catRingValue, { color: evaluated ? stroke : "#94a3b8", fontSize: 11 }]}>
            {evaluated ? formatPct(safe, 2) : "-"}
          </Text>
        </View>
      </View>
      <View style={styles.catCopy}>
        <Text style={styles.catTitle} numberOfLines={1}>
          {name}
        </Text>
        <Text style={styles.catDetail}>{detail}</Text>
      </View>
    </View>
  );
}

function DownloadIcon() {
  return (
    <Svg width={14} height={14} viewBox="0 0 24 24" fill="none">
      <Path
        d="M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5M7.5 12l4.5 4.5m0 0l4.5-4.5M12 16.5V3"
        stroke={colors.white}
        strokeWidth={2.5}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </Svg>
  );
}

export default function ScanResultScreen({ navigation }) {
  const { scanFlow, handleBackToDashboard } = useAppData();
  const hasResult = Boolean(scanFlow?.result);

  const goBack = useCallback(() => {
    handleBackToDashboard();
    navigation.navigate("Library");
  }, [handleBackToDashboard, navigation]);

  // Android back would otherwise land on Upload while the scan is still on "results" (a blank page).
  useFocusEffect(
    useCallback(() => {
      if (!hasResult) return undefined;
      const sub = BackHandler.addEventListener("hardwareBackPress", () => {
        goBack();
        return true;
      });
      return () => sub.remove();
    }, [hasResult, goBack])
  );

  return (
    <AppShell
      active="results"
      breadcrumb="Dashboard"
      title="Scan Results"
      onBack={hasResult ? goBack : undefined}
    >
      <ScanResultBody navigation={navigation} />
    </AppShell>
  );
}

function ScanResultBody({ navigation }) {
  const { scanFlow } = useAppData();
  const result = scanFlow?.result;

  // Mirror web: hard-refresh / empty Results is not a sticky destination - send authors home.
  useEffect(() => {
    if (result) return undefined;
    const t = setTimeout(() => navigation.navigate("Library"), 0);
    return () => clearTimeout(t);
  }, [result, navigation]);

  if (!result) {
    return (
      <View style={styles.emptyWrap}>
        <Text style={styles.emptyTitle}>No compliance result yet</Text>
        <Text style={styles.emptyBody}>
          Open a manuscript version or run Analyse from Upload. Returning to My Manuscripts…
        </Text>
        <PrimaryButton
          title="My Manuscripts"
          onPress={() => navigation.navigate("Library")}
          style={{ marginTop: 18, minWidth: 160 }}
        />
        <PrimaryButton
          title="Go to Upload"
          onPress={() => navigation.navigate("Upload")}
          style={{ marginTop: 10, minWidth: 160, backgroundColor: colors.sidebar }}
        />
      </View>
    );
  }

  const {
    documentTitle = "Untitled Document",
    campus,
    college,
    scannedAt,
    citationStyle = "APA",
    formatMechanicsName = "",
    overallScore = null,
    rightPct,
    wrongPct,
    scoreBreakdown = [],
    mechanicsRules = null,
    formatChecks = [],
    pageCount = 0,
    pagination = null,
    cloudinaryUrl = "",
    documentName = "",
    documentPreview = null,
    unitsChecked,
    unitsPassed,
    unitsFailed,
    scoringConsistency = null,
  } = result;

  const issueTypes = formatChecks.filter((c) => c.result === "FAIL" || c.result === "REVIEW").length;
  const activeBreakdown = filterScoreBreakdownByRules(scoreBreakdown, mechanicsRules);
  const categoryDisplays = resolveCategoryUnitDisplays(activeBreakdown);
  // Single source of truth shared with Issue Tracing (same expand + filter pipeline).
  const traced = countTracedIssuesByCategory(formatChecks, pageCount || 0, mechanicsRules);
  const categoryCards = categoryDisplays.map((row) => {
    const name = displayScoreCategory(row.metric || row.section || "");
    const issuesFound = tracedCountForCategory(traced.byCategory, name);
    return {
      ...row,
      metric: name || row.metric || row.section,
      issuesFound,
      displayIssueCount: issuesFound,
    };
  });
  // Total Units stay unit-based; Non-Compliant must equal Total issues found (traced cards).
  const { total: totalUnits } = reconcileDisplayedUnits(
    { unitsChecked, unitsPassed, unitsFailed },
    categoryCards,
  );
  const nonCompliantUnits = Math.max(0, Math.round(Number(traced.total) || 0));
  const compliantUnits = hasValue(totalUnits)
    ? Math.max(0, Math.round(Number(totalUnits)) - nonCompliantUnits)
    : null;
  // Format Mechanics profile name only — never fall back to citation style (same as web).
  void citationStyle;
  const formatLabel = String(formatMechanicsName || "").trim() || "Format mechanics";
  // Bar shares only - percent numbers are not shown in the public results UI.
  const fromOverallUnits =
    hasValue(totalUnits) && totalUnits > 0 && hasValue(nonCompliantUnits)
      ? [
          compliancePercentFromUnits(totalUnits, nonCompliantUnits),
          (Number(nonCompliantUnits) / Number(totalUnits)) * 100,
        ]
      : [rightPct, wrongPct];
  const [shownRight, shownWrong] = roundSharesToTotal(fromOverallUnits, 2);
  const compliantShare = hasValue(shownRight) ? Math.max(0, Math.min(100, Number(shownRight))) : 0;
  const nonCompliantShare = hasValue(shownWrong) ? Math.max(0, Math.min(100, Number(shownWrong))) : 0;
  const evaluatedCards = categoryCards.filter(
    (row) => hasValue(row.displayTotal) && Number(row.displayTotal) > 0 && hasValue(row.displayScore),
  );
  const overallFromCards = evaluatedCards.length
    ? evaluatedCards.reduce((sum, row) => sum + Number(row.displayScore), 0) / evaluatedCards.length
    : overallScore;
  const overallBand = scoreBand(overallFromCards);
  const evaluatedOverall = hasValue(overallFromCards);
  const scannedLabel = formatReportDate(scannedAt);
  const generatedLabel = formatReportDate(new Date().toISOString());

  const versionLabel = `v${scanFlow.versionNumber || 1}.0`;
  const hasPreview = Boolean(scanFlow.file || cloudinaryUrl || documentPreview);

  async function onDownload() {
    const report = await scanFlow.downloadReport();
    if (report?.shared) {
      // Share sheet already presented the PDF (same report as web).
      return;
    }
    if (scanFlow.downloadError) {
      Alert.alert("Download failed", scanFlow.downloadError);
      return;
    }
    if (report?.summary) Alert.alert("Analysis report", report.summary);
  }

  function openReferenceTracing(entry = null) {
    // Open the tracer without auto-jump unless the user picked a specific issue.
    scanFlow.openDocumentTrace(entry || null);
    navigation.navigate("DocumentReference");
  }

  return (
    <ScrollView style={styles.root} contentContainerStyle={styles.scroll}>
      {/* Web-matched header: brand lockup + download */}
      <View style={styles.brandRow}>
        <View style={styles.brandLockup}>
          <PaperPilotMark size={40} />
          <Text style={styles.brandWord}>PAPERPILOT</Text>
          <Text style={styles.brandResults}>* RESULTS</Text>
        </View>
        <Pressable
          onPress={onDownload}
          disabled={scanFlow.downloadBusy}
          style={({ pressed }) => [
            styles.downloadBtn,
            pressed && { backgroundColor: colors.accentHover },
            scanFlow.downloadBusy && { opacity: 0.5 },
          ]}
        >
          <DownloadIcon />
          <Text style={styles.downloadText}>
            {scanFlow.downloadBusy ? "Generating PDF…" : `Download full report · ${versionLabel}`}
          </Text>
        </Pressable>
      </View>
      {scanFlow.downloadError ? (
        <Text style={styles.downloadError} accessibilityRole="alert">
          {scanFlow.downloadError}
        </Text>
      ) : null}

      {/* Meta strip — Document / Format / Scanned / Generated */}
      <View style={styles.metaCard}>
        <View style={styles.metaGrid}>
          <View style={styles.metaCell}>
            <Text style={styles.metaLabel}>Document</Text>
            <Text style={styles.metaValue} numberOfLines={2}>
              {documentTitle}
              <Text style={styles.metaVersion}> {versionLabel}</Text>
            </Text>
            {campus || college ? (
              <Text style={styles.metaSub} numberOfLines={1}>
                {[college, campus].filter(Boolean).join(" · ")}
              </Text>
            ) : null}
          </View>
          <View style={styles.metaCell}>
            <Text style={styles.metaLabel}>Format mechanics</Text>
            <Text style={styles.metaValue} numberOfLines={2}>
              {formatLabel}
            </Text>
          </View>
          <View style={styles.metaCell}>
            <Text style={styles.metaLabel}>Scanned</Text>
            <Text style={styles.metaValue}>{scannedLabel}</Text>
          </View>
          <View style={styles.metaCell}>
            <Text style={styles.metaLabel}>Generated</Text>
            <Text style={styles.metaValue}>{generatedLabel}</Text>
          </View>
        </View>
      </View>

      {/* Overall score + share bar + unit tiles (one card, like web) */}
      <View style={styles.card}>
        <Text style={styles.cardKicker}>Overall compliance score</Text>
        <View style={styles.overallScoreLine}>
          <Text style={[styles.overallScoreValue, { color: overallBand.text }]}>
            {evaluatedOverall ? formatScore(overallFromCards, 0) : "-"}
          </Text>
          {evaluatedOverall ? (
            <Text style={[styles.overallScorePct, { color: overallBand.text }]}>%</Text>
          ) : null}
        </View>
        <View
          style={[
            styles.bandPill,
            { alignSelf: "flex-start", marginTop: 12, backgroundColor: overallBand.bg, borderColor: overallBand.border },
          ]}
        >
          <Text style={[styles.bandText, { color: overallBand.text }]}>{overallBand.label}</Text>
        </View>

        <View style={styles.dualRow}>
          <Text style={[styles.dualLabel, { color: "#157347" }]}>Compliant</Text>
          <Text style={[styles.dualLabel, { color: "#B02A37" }]}>Non-Compliant</Text>
        </View>
        <View style={styles.shareBar}>
          {hasValue(shownRight) || hasValue(shownWrong) ? (
            <>
              <View style={[styles.shareSeg, { flex: compliantShare || 0.0001, backgroundColor: "#157347" }]} />
              <View style={[styles.shareSeg, { flex: nonCompliantShare || 0.0001, backgroundColor: "#B02A37" }]} />
            </>
          ) : null}
        </View>

        <View style={styles.statGrid}>
          <View style={styles.stat}>
            <Text style={[styles.statNum, { color: "#1e293b" }]}>{formatCount(totalUnits)}</Text>
            <Text style={styles.statLabel}>Total Units</Text>
          </View>
          <View style={styles.stat}>
            <Text style={[styles.statNum, { color: "#157347" }]}>{formatCount(compliantUnits)}</Text>
            <Text style={styles.statLabel}>Compliant Units</Text>
          </View>
          <View style={styles.stat}>
            <Text style={[styles.statNum, { color: "#B02A37" }]}>{formatCount(nonCompliantUnits)}</Text>
            <Text style={styles.statLabel}>Non-Compliant Units</Text>
          </View>
        </View>

        {scoringConsistency && !scoringConsistency.ok ? (
          <Text style={styles.consistencyWarn} accessibilityRole="alert">
            These results failed an internal consistency check. Re-run the analysis before relying on
            them.
          </Text>
        ) : null}
      </View>

      <View style={styles.card}>
        <Text style={styles.breakdownTitle}>Score Breakdown</Text>
        <View style={styles.catGrid}>
          {categoryCards.map((item) => (
            <CategoryScoreCard
              key={item.metric || item.section}
              metric={item.metric || item.section}
              score={item.displayScore ?? item.score}
              status={item.status}
              displayTotal={item.displayTotal}
              displayNonCompliant={item.displayNonCompliant}
              issuesFound={item.issuesFound}
              displayScore={item.displayScore}
              notice={item.notice}
            />
          ))}
        </View>
      </View>

      {/* assistFindings still computed server-side; public results UI hidden */}

      {/* Issue tracing & XAI — preview + findings (web IssueTracingSection, stacked on mobile) */}
      <View style={styles.tracingCard}>
        <View style={styles.tracingHead}>
          <Text style={styles.tracingTitle}>Issue tracing & XAI</Text>
          <Text style={styles.tracingSub}>
            Select a finding to open it in the manuscript. Category issue counts match Score Breakdown
            above.
          </Text>
          {isApproximateTracing(pagination) ? (
            <Text style={styles.approxNote}>
              Approximate locations - this Word file was scanned without exact page breaks. Highlights
              may be off by a page. For precise tracing, upload a PDF of the same manuscript.
            </Text>
          ) : null}
        </View>

        {hasPreview ? (
          <View style={styles.previewBody}>
            <View style={styles.previewFrame}>
              <TraceDocumentViewer
                key={scanFlow.file?.uri || cloudinaryUrl || "empty"}
                file={scanFlow.file}
                documentUrl={cloudinaryUrl}
                documentName={documentName || scanFlow.file?.name || ""}
                preview={documentPreview}
                pageCount={pageCount}
                formatChecks={formatChecks}
                highlight={null}
                emptyLabel="Preview unavailable for this version."
                paged
                fillHeight
                pageCountHint={pageCount || 0}
                hostHeight={520}
              />
            </View>
          </View>
        ) : (
          <View style={styles.previewEmpty}>
            <Text style={styles.previewEmptyText}>
              Document preview will appear when the manuscript file or document URL is available.
            </Text>
          </View>
        )}

        <View style={styles.issuesBlock}>
          <View style={styles.issuesHead}>
            <View style={{ flex: 1, minWidth: 160 }}>
              <Text style={styles.issuesTitle}>
                {issueTypes > 0
                  ? `${issueTypes} issue type${issueTypes === 1 ? "" : "s"}`
                  : "Findings"}
              </Text>
              <Text style={styles.issuesSub}>
                Tap to jump to the matching page and line when location data is available.
              </Text>
            </View>
          </View>
          <IssuesDetectedPanel
            formatChecks={formatChecks}
            pageCount={pageCount}
            pagination={pagination}
            mechanicsRules={mechanicsRules}
            onTraceIssue={(entry) => openReferenceTracing(entry)}
          />
        </View>
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.pageBg },
  scroll: { padding: 16, paddingBottom: 40, gap: 20 },
  emptyWrap: {
    flex: 1,
    backgroundColor: colors.pageBg,
    alignItems: "center",
    justifyContent: "center",
    padding: 28,
  },
  emptyTitle: { fontSize: 18, fontWeight: "700", color: colors.text },
  emptyBody: {
    marginTop: 8,
    fontSize: 14,
    lineHeight: 20,
    color: colors.muted,
    textAlign: "center",
  },
  brandRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 12,
  },
  brandLockup: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 10, flex: 1, minWidth: 180 },
  brandWord: {
    fontSize: 18,
    fontWeight: "700",
    letterSpacing: 1.2,
    color: "#172033",
  },
  brandResults: {
    fontSize: 13,
    fontWeight: "600",
    letterSpacing: 1.4,
    color: "#4a5568",
  },
  downloadBtn: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    borderRadius: 999,
    borderWidth: 1,
    borderColor: "#bfeee5",
    backgroundColor: colors.accent,
    paddingHorizontal: 16,
    paddingVertical: 10,
  },
  downloadText: { fontSize: 11, fontWeight: "700", color: colors.white },
  downloadError: { fontSize: 12, color: "#f43f5e" },
  metaCard: {
    borderRadius: 16,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    paddingHorizontal: 18,
    paddingVertical: 16,
    shadowColor: "#0f172a",
    shadowOpacity: 0.04,
    shadowRadius: 2,
    shadowOffset: { width: 0, height: 1 },
    elevation: 1,
  },
  metaGrid: { flexDirection: "row", flexWrap: "wrap", gap: 16 },
  metaCell: { width: "45%", flexGrow: 1, minWidth: 140 },
  metaLabel: {
    fontSize: 10,
    fontWeight: "700",
    letterSpacing: 1.4,
    textTransform: "uppercase",
    color: "#94a3b8",
  },
  metaValue: { marginTop: 4, fontSize: 13, fontWeight: "700", color: "#0f172a" },
  metaVersion: { fontWeight: "600", color: "#64748b" },
  metaSub: { marginTop: 2, fontSize: 11, color: "#64748b" },
  dualRow: {
    marginTop: 20,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
  },
  dualLabel: { fontSize: 13, fontWeight: "600" },
  shareBar: {
    marginTop: 10,
    height: 6,
    borderRadius: 999,
    overflow: "hidden",
    backgroundColor: "#eeeeee",
    flexDirection: "row",
  },
  shareSeg: { height: "100%" },
  consistencyWarn: {
    marginTop: 12,
    overflow: "hidden",
    borderWidth: 1,
    borderColor: "#fde68a",
    backgroundColor: "#fffbeb",
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 8,
    fontSize: 11,
    lineHeight: 16,
    color: "#92400e",
    textAlign: "center",
  },
  catGrid: { marginTop: 16, gap: 10 },
  catCard: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    borderRadius: 16,
    borderWidth: 1,
    borderColor: "#e2e8f0",
    backgroundColor: "#f4f6f8",
    paddingHorizontal: 12,
    paddingVertical: 12,
  },
  catRingWrap: { width: 64, height: 64, alignItems: "center", justifyContent: "center" },
  catRingCenter: {
    position: "absolute",
    top: 0,
    right: 0,
    bottom: 0,
    left: 0,
    alignItems: "center",
    justifyContent: "center",
  },
  catRingValue: { fontSize: 12, fontWeight: "800" },
  catCopy: { flex: 1, minWidth: 0 },
  catTitle: { fontSize: 14, fontWeight: "700", color: "#1e293b" },
  catDetail: { marginTop: 2, fontSize: 11, lineHeight: 15, color: "#64748b" },
  overallScoreLine: { flexDirection: "row", alignItems: "flex-end", gap: 2, marginTop: 8 },
  overallScoreValue: { fontSize: 48, fontWeight: "800", fontVariant: ["tabular-nums"], lineHeight: 52 },
  overallScorePct: { fontSize: 24, fontWeight: "800", fontVariant: ["tabular-nums"], paddingBottom: 6 },
  card: {
    borderRadius: 16,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    padding: 20,
    shadowColor: "#0f172a",
    shadowOpacity: 0.04,
    shadowRadius: 2,
    shadowOffset: { width: 0, height: 1 },
    elevation: 1,
  },
  cardKicker: {
    fontSize: 10,
    fontWeight: "700",
    letterSpacing: 1.6,
    textTransform: "uppercase",
    color: "#94a3b8",
  },
  breakdownTitle: { fontSize: 17, fontWeight: "700", color: "#0f172a" },
  bandPill: { borderWidth: 1, borderRadius: 999, paddingHorizontal: 12, paddingVertical: 4 },
  bandText: { fontSize: 10, fontWeight: "700", letterSpacing: 0.8, textTransform: "uppercase" },
  statGrid: { marginTop: 16, flexDirection: "row", gap: 8 },
  stat: {
    flex: 1,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.border,
    paddingVertical: 12,
    paddingHorizontal: 8,
    alignItems: "center",
    backgroundColor: colors.white,
  },
  statNum: { fontSize: 20, fontWeight: "800", fontVariant: ["tabular-nums"] },
  statLabel: {
    marginTop: 2,
    fontSize: 9,
    fontWeight: "700",
    letterSpacing: 0.6,
    textTransform: "uppercase",
    color: "#64748b",
    textAlign: "center",
  },
  tracingCard: {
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
  tracingHead: {
    borderBottomWidth: 1,
    borderBottomColor: "#f1f5f9",
    backgroundColor: "#f8fffd",
    paddingHorizontal: 18,
    paddingVertical: 12,
  },
  tracingTitle: { fontSize: 14, fontWeight: "700", color: "#1e293b" },
  tracingSub: { marginTop: 4, fontSize: 11, lineHeight: 16, color: "#64748b" },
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
  previewBody: { backgroundColor: "#e8ecf1", padding: 12 },
  previewFrame: { height: 520, overflow: "hidden", borderRadius: 8, backgroundColor: "#e8ecf1" },
  previewEmpty: {
    minHeight: 180,
    margin: 12,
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
  issuesBlock: { backgroundColor: colors.white, paddingHorizontal: 12, paddingTop: 12, paddingBottom: 8 },
  issuesHead: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "flex-end",
    justifyContent: "space-between",
    gap: 8,
    marginBottom: 10,
    paddingHorizontal: 4,
  },
  issuesTitle: { fontSize: 14, fontWeight: "700", color: "#1e293b" },
  issuesSub: { marginTop: 2, fontSize: 11, lineHeight: 16, color: "#94a3b8" },
});

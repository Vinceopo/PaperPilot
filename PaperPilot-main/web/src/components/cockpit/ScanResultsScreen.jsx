/**
 * ScanResultsScreen - report-style results matching the compliance design:
 * brand lockup, meta strip, overall score + Compliant/Non-Compliant bar, breakdown,
 * and Issue tracing & XAI (preview + clickable findings in one section).
 */

import IssueTracingSection from "./IssueTracingSection.jsx";
import { PaperPilotMark } from "../PaperPilotLogo.jsx";
import {
  CATEGORY_STATUS_LABEL,
  displayScoreCategory,
  filterScoreBreakdownByRules,
  formatCategoryIssuesDetail,
  formatCount,
  compliancePercentFromUnits,
  formatPct,
  formatOverallScore,
  formatScore,
  hasValue,
  reconcileDisplayedUnits,
  resolveCategoryUnitDisplays,
  roundSharesToTotal,
} from "../../lib/scoreFormat.js";
import {
  countTracedIssuesByCategory,
  tracedCountForCategory,
} from "../../lib/tracedIssues.js";
import { APP_TIME_ZONE } from "../../lib/timeZone.js";

function scoreBand(score) {
  if (!hasValue(score))
    return {
      label: "NOT EVALUATED",
      textColor: "text-slate-500",
      badgeBorder: "border-slate-200",
      badgeBg: "bg-slate-50",
      scoreColor: "text-slate-500",
    };
  if (score >= 80)
    return {
      label: "GOOD STANDING",
      textColor: "text-[#157347]",
      badgeBorder: "border-[#b7e4c7]",
      badgeBg: "bg-[#eaf7ef]",
      scoreColor: "text-[#157347]",
    };
  if (score >= 50)
    return {
      label: "UNDER REVIEW",
      textColor: "text-[#B57200]",
      badgeBorder: "border-[#f0d9a0]",
      badgeBg: "bg-[#fff8e8]",
      scoreColor: "text-[#B57200]",
    };
  return {
    label: "ATTENTION REQUIRED",
    textColor: "text-[#B02A37]",
    badgeBorder: "border-[#f0c2c7]",
    badgeBg: "bg-[#fdf0f1]",
    scoreColor: "text-[#B02A37]",
  };
}

function ringStroke(score) {
  if (!hasValue(score)) return "#cbd5e1";
  if (score >= 80) return "#157347";
  if (score >= 50) return "#B57200";
  return "#B02A37";
}

function formatReportDate(value, { missingLabel = "-" } = {}) {
  if (value == null || value === "") return missingLabel;
  const raw = String(value);
  const d = new Date(raw.length <= 10 ? `${raw}T12:00:00` : raw);
  if (Number.isNaN(d.getTime())) return missingLabel;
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
}

function CategoryScoreCard({
  metric,
  score,
  status,
  displayTotal,
  displayNonCompliant,
  displayUndetermined,
  issuesFound,
  displayScore,
  notice,
}) {
  const unreliable = String(status || "").toLowerCase() === "could_not_check_reliably";
  const zeroUnits = hasValue(displayTotal) && Number(displayTotal) === 0;
  // Ring % uses failed units. Subtitle “issues found” uses traced Issue Tracing cards.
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
  const findingCount = hasValue(issuesFound) ? Math.max(0, Math.round(Number(issuesFound))) : 0;
  const detail = unreliable
    ? String(notice || CATEGORY_STATUS_LABEL.could_not_check_reliably)
    : zeroUnits
      ? CATEGORY_STATUS_LABEL[status] || "Not applicable"
      : formatCategoryIssuesDetail(findingCount, displayTotal, displayUndetermined)
        || (evaluated ? null : CATEGORY_STATUS_LABEL[status] || "Not evaluated")
        || (evaluated ? "0 issues found on 0 total units checked" : "Not evaluated");

  return (
    <div className="flex items-center gap-3 rounded-2xl border border-slate-200 bg-[#f4f6f8] px-3.5 py-3">
      <div className="relative h-16 w-16 shrink-0">
        <svg width="64" height="64" viewBox="0 0 64 64" className="-rotate-90" aria-hidden>
          <circle cx="32" cy="32" r={radius} fill="none" stroke="#e2e8f0" strokeWidth="5.5" />
          <circle
            cx="32"
            cy="32"
            r={radius}
            fill="none"
            stroke={stroke}
            strokeWidth="5.5"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={evaluated ? offset : circumference}
            className="transition-[stroke-dashoffset] duration-700 ease-out"
          />
        </svg>
        <div className="absolute inset-0 flex items-center justify-center">
          <span
            className={`text-[12px] font-extrabold tabular-nums leading-none ${
              evaluated ? "" : "text-slate-400"
            }`}
            style={evaluated ? { color: stroke } : undefined}
          >
            {evaluated ? formatPct(safe, 2) : "-"}
          </span>
        </div>
      </div>
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-bold text-slate-800">{name}</p>
        <p className="mt-0.5 text-[11px] leading-snug text-slate-500">{detail}</p>
      </div>
    </div>
  );
}

export default function ScanResultsScreen({
  result,
  versionNumber = 1,
  file = null,
  documentLoading = false,
  downloadBusy = false,
  downloadError = "",
  onDownload,
}) {
  if (!result) return null;

  const {
    documentTitle = "Untitled Document",
    campus,
    college,
    scannedAt,
    generatedAt = null,
    formatMechanicsName = "",
    overallScore = null,
    rightPct,
    wrongPct,
    scoreBreakdown = [],
    mechanicsRules = null,
    unitsChecked,
    unitsPassed,
    unitsFailed,
    scoringConsistency = null,
  } = result;

  const activeBreakdown = filterScoreBreakdownByRules(scoreBreakdown, mechanicsRules);
  const categoryDisplays = resolveCategoryUnitDisplays(activeBreakdown);
  // Single source of truth shared with Issue Tracing (same expand + filter pipeline).
  const traced = countTracedIssuesByCategory(
    result.formatChecks || [],
    result.pageCount || 0,
    mechanicsRules
  );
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

  // Header tiles use failed units (same basis as category rings). Issue Tracing
  // keeps its own card count — mixing those made leftover units look "compliant".
  const {
    total: totalUnits,
    compliant: compliantUnits,
    nonCompliant: nonCompliantUnits,
  } = reconcileDisplayedUnits(
    { unitsChecked, unitsPassed, unitsFailed },
    categoryCards,
  );
  // Format Mechanics profile name only — never fall back to citation style (e.g. APA).
  const formatLabel = String(formatMechanicsName || "").trim() || "Format mechanics";
  // Bar shares only - percent numbers are not shown in the public results UI.
  const fromOverallUnits =
    hasValue(totalUnits) && totalUnits > 0 && hasValue(nonCompliantUnits)
      ? [
          compliancePercentFromUnits(totalUnits, nonCompliantUnits),
          (Number(nonCompliantUnits) / Number(totalUnits)) * 100,
        ]
      : [rightPct, wrongPct];
  const [shownCompliant, shownNonCompliant] = roundSharesToTotal(fromOverallUnits, 2);
  const evaluatedCards = categoryCards.filter(
    (row) => hasValue(row.displayTotal) && Number(row.displayTotal) > 0 && hasValue(row.displayScore),
  );
  const overallFromCards = evaluatedCards.length
    ? evaluatedCards.reduce((sum, row) => sum + Number(row.displayScore), 0) / evaluatedCards.length
    : overallScore;
  const band = scoreBand(overallFromCards);
  const evaluated = hasValue(overallFromCards);
  const compliantShare = hasValue(shownCompliant)
    ? Math.max(0, Math.min(100, Number(shownCompliant)))
    : 0;
  const nonCompliantShare = hasValue(shownNonCompliant)
    ? Math.max(0, Math.min(100, Number(shownNonCompliant)))
    : 0;

  const versionLabel = `v${versionNumber}.0`;
  const scannedLabel = formatReportDate(scannedAt);
  // Stored completion time only — never the clock at view/export time.
  const generatedLabel = formatReportDate(generatedAt, { missingLabel: "Not available" });

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
          <PaperPilotMark className="h-9 w-9 sm:h-11 sm:w-11" />
          <span className="font-['Quicksand',sans-serif] text-base font-bold tracking-[0.08em] text-[#172033] sm:text-xl">
            PAPERPILOT
          </span>
          <span className="font-['Quicksand',sans-serif] text-xs font-semibold tracking-[0.1em] text-[#4a5568] sm:text-base">
            * RESULTS
          </span>
        </div>
        <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row sm:flex-wrap sm:items-center sm:gap-3">
          {downloadError ? (
            <p className="text-xs text-rose-500" role="alert">
              {downloadError}
            </p>
          ) : null}
          <button
            type="button"
            onClick={onDownload}
            disabled={downloadBusy}
            className="inline-flex w-full items-center justify-center gap-2 rounded-full border border-[#bfeee5] bg-[#16bfa8] px-5 py-3 text-xs font-bold text-white shadow-sm transition hover:border-[#12ae99] hover:bg-[#12ae99] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#16bfa8]/40 disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto sm:py-2.5"
          >
            <svg
              viewBox="0 0 24 24"
              className="h-3.5 w-3.5"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.5"
              aria-hidden="true"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                d="M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5M7.5 12l4.5 4.5m0 0l4.5-4.5M12 16.5V3"
              />
            </svg>
            {downloadBusy ? "Generating PDF…" : `Download full report · ${versionLabel}`}
          </button>
        </div>
      </div>

      <div className="rounded-2xl border border-slate-200 bg-white px-4 py-4 shadow-sm sm:px-6">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.14em] text-slate-400">Document</p>
            <p
              className="mt-1 truncate text-sm font-bold text-slate-900"
              title={`${documentTitle} · ${versionLabel}`}
            >
              {documentTitle}
              <span className="ml-1.5 font-semibold text-slate-500">{versionLabel}</span>
            </p>
            {(campus || college) && (
              <p className="mt-0.5 truncate text-xs text-slate-500">
                {[college, campus].filter(Boolean).join(" · ")}
              </p>
            )}
          </div>
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.14em] text-slate-400">
              Format mechanics
            </p>
            <p className="mt-1 truncate text-sm font-bold text-slate-900" title={formatLabel}>
              {formatLabel}
            </p>
          </div>
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.14em] text-slate-400">Scanned</p>
            <p className="mt-1 text-sm font-bold text-slate-900">{scannedLabel}</p>
          </div>
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.14em] text-slate-400">Generated</p>
            <p className="mt-1 text-sm font-bold text-slate-900">{generatedLabel}</p>
          </div>
        </div>
      </div>

      <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6">
        <div className="grid gap-6 sm:gap-8 lg:grid-cols-[minmax(12rem,0.9fr)_minmax(0,1.4fr)] lg:items-center">
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.16em] text-slate-400">
              Overall compliance score
            </p>
            <div className="mt-2 flex flex-wrap items-end gap-1">
              <span className={`text-4xl font-extrabold tabular-nums leading-none sm:text-5xl ${band.scoreColor}`}>
                {evaluated ? formatOverallScore(overallFromCards, { issueCount: traced.total }) : "-"}
              </span>
              {evaluated ? (
                <span className={`pb-1 text-xl font-extrabold tabular-nums sm:text-2xl ${band.scoreColor}`}>%</span>
              ) : null}
            </div>
            <span
              className={`mt-3 inline-flex rounded-full border px-3 py-1 text-[10px] font-bold uppercase tracking-wider ${band.textColor} ${band.badgeBg} ${band.badgeBorder}`}
            >
              {band.label}
            </span>
          </div>

          <div className="space-y-4">
            <div className="flex flex-wrap items-start justify-between gap-3 text-sm font-semibold">
              <p className="text-[#157347]">Compliant</p>
              <p className="text-[#B02A37]">Non-Compliant</p>
            </div>
            <div className="flex h-1.5 overflow-hidden rounded-full bg-[#eeeeee]">
              {hasValue(shownCompliant) || hasValue(shownNonCompliant) ? (
                <>
                  <div
                    className="h-full bg-[#157347] transition-all duration-700"
                    style={{ width: `${compliantShare}%` }}
                  />
                  <div
                    className="h-full bg-[#B02A37] transition-all duration-700"
                    style={{ width: `${nonCompliantShare}%` }}
                  />
                </>
              ) : null}
            </div>

            <div className="grid grid-cols-3 gap-1.5 sm:gap-2">
              <div className="rounded-xl border border-slate-200 px-1.5 py-2.5 text-center sm:px-3 sm:py-3">
                <p className="text-lg font-extrabold tabular-nums text-slate-800 sm:text-xl">
                  {formatCount(totalUnits)}
                </p>
                <p className="mt-0.5 text-[9px] font-bold uppercase leading-tight tracking-wide text-slate-500 sm:text-[10px]">
                  Total Units
                </p>
              </div>
              <div className="rounded-xl border border-slate-200 px-1.5 py-2.5 text-center sm:px-3 sm:py-3">
                <p className="text-lg font-extrabold tabular-nums text-[#157347] sm:text-xl">
                  {formatCount(compliantUnits)}
                </p>
                <p className="mt-0.5 text-[9px] font-bold uppercase leading-tight tracking-wide text-slate-500 sm:text-[10px]">
                  Compliant
                </p>
              </div>
              <div className="rounded-xl border border-slate-200 px-1.5 py-2.5 text-center sm:px-3 sm:py-3">
                <p className="text-lg font-extrabold tabular-nums text-[#B02A37] sm:text-xl">
                  {formatCount(nonCompliantUnits)}
                </p>
                <p className="mt-0.5 text-[9px] font-bold uppercase leading-tight tracking-wide text-slate-500 sm:text-[10px]">
                  Non-Compliant
                </p>
              </div>
            </div>
          </div>
        </div>

        {scoringConsistency && !scoringConsistency.ok ? (
          <p
            className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-center text-[11px] text-amber-800"
            role="alert"
          >
            These results failed an internal consistency check. Re-run the analysis before relying on
            them.
          </p>
        ) : null}
      </div>

      <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6">
        <h3 className="text-base font-bold text-slate-900 sm:text-lg">Score Breakdown</h3>
        <div className="mt-4 grid grid-cols-1 gap-3 sm:mt-5 sm:grid-cols-2 md:grid-cols-4">
          {categoryCards.map((item) => (
            <CategoryScoreCard
              key={item.metric || item.section}
              metric={item.metric || item.section}
              score={item.displayScore ?? item.score}
              status={item.status}
              displayTotal={item.displayTotal}
              displayNonCompliant={item.displayNonCompliant}
              displayUndetermined={item.displayUndetermined}
              issuesFound={item.issuesFound}
              displayScore={item.displayScore}
              notice={item.notice}
            />
          ))}
        </div>
      </div>

      <IssueTracingSection
        result={result}
        file={file}
        documentLoading={documentLoading}
        issueTotal={traced.total}
        tracedByCategory={traced.byCategory}
      />

      {/* assistFindings still computed server-side; public results UI hidden */}
    </div>
  );
}

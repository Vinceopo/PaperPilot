/**
 * Shared score-band helpers - used by table badges, border bars, stat cards,
 * and the version detail view so colors/labels can never disagree.
 */

export function scoreBand(score) {
  if (score == null || score === "" || !Number.isFinite(Number(score))) {
    return {
      key: "not_evaluated",
      label: "NOT EVALUATED",
      status: "not_evaluated",
      color: "slate",
      barClass: "bg-slate-300",
      pillClass: "bg-slate-100 text-slate-600 border-slate-200",
      textClass: "text-slate-500",
      softClass: "bg-slate-50 text-slate-600",
    };
  }
  const n = Number(score);
  if (n >= 80) {
    return {
      key: "compliant",
      label: "GOOD STANDING",
      status: "compliant",
      color: "emerald",
      barClass: "bg-emerald-500",
      pillClass: "bg-emerald-100 text-emerald-700 border-emerald-200",
      textClass: "text-emerald-600",
      softClass: "bg-emerald-50 text-emerald-700",
    };
  }
  if (n >= 50) {
    return {
      key: "needs_revision",
      label: "UNDER REVIEW",
      status: "needs_revision",
      color: "amber",
      barClass: "bg-amber-500",
      pillClass: "bg-amber-100 text-amber-800 border-amber-200",
      textClass: "text-amber-600",
      softClass: "bg-amber-50 text-amber-800",
    };
  }
  return {
    key: "critical",
    label: "ATTENTION REQUIRED",
    status: "critical",
    color: "rose",
    barClass: "bg-rose-500",
    pillClass: "bg-rose-100 text-rose-700 border-rose-200",
    textClass: "text-rose-600",
    softClass: "bg-rose-50 text-rose-700",
  };
}

const BAND_TONES = {
  compliant: { pillBg: "#d1fae5", pillBorder: "#a7f3d0", pillText: "#047857", text: "#059669", bar: "#10b981" },
  needs_revision: { pillBg: "#fef3c7", pillBorder: "#fde68a", pillText: "#92400e", text: "#d97706", bar: "#f59e0b" },
  critical: { pillBg: "#ffe4e6", pillBorder: "#fecdd3", pillText: "#be123c", text: "#e11d48", bar: "#f43f5e" },
  not_evaluated: { pillBg: "#f1f5f9", pillBorder: "#e2e8f0", pillText: "#475569", text: "#64748b", bar: "#cbd5e1" },
};

/** React Native colors for a band (same palette as the web Tailwind classes). */
export function bandTone(band) {
  return BAND_TONES[band?.key] || BAND_TONES.critical;
}

/** Raw scan timestamp string on a version (ISO preferred; date-only last resort). */
export function versionScanTimeRaw(version) {
  return String(
    version?.scannedAt || version?.scanResult?.scannedAt || version?.scannedDate || ""
  ).trim();
}

/** Comparable instant for a scan timestamp. */
export function scanTimeMs(value) {
  const raw = String(value || "").trim();
  if (!raw) return 0;
  const iso = raw.length <= 10 ? `${raw}T12:00:00` : raw;
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? ms : 0;
}

/** Latest version = highest versionNumber, then most recent scan instant. */
export function latestVersion(manuscript) {
  const versions = Array.isArray(manuscript?.versions) ? [...manuscript.versions] : [];
  if (!versions.length) return null;
  versions.sort((a, b) => {
    const vn = (Number(b.versionNumber) || 0) - (Number(a.versionNumber) || 0);
    if (vn !== 0) return vn;
    return scanTimeMs(versionScanTimeRaw(b)) - scanTimeMs(versionScanTimeRaw(a));
  });
  return versions[0];
}

/** Most recent scan activity on a manuscript (max instant across versions). */
export function latestScanTimeMs(manuscript) {
  const versions = Array.isArray(manuscript?.versions) ? manuscript.versions : [];
  let best = 0;
  for (const version of versions) {
    const ms = scanTimeMs(versionScanTimeRaw(version));
    if (ms > best) best = ms;
  }
  if (best > 0) return best;
  if (manuscript?.latest) {
    return scanTimeMs(versionScanTimeRaw(manuscript.latest));
  }
  return scanTimeMs(versionScanTimeRaw(latestVersion(manuscript)));
}

/** Most recent scan timestamp string (for display / legacy callers). */
export function latestScanTime(manuscript) {
  const versions = Array.isArray(manuscript?.versions) ? manuscript.versions : [];
  let bestRaw = "";
  let bestMs = 0;
  for (const version of versions) {
    const raw = versionScanTimeRaw(version);
    const ms = scanTimeMs(raw);
    if (ms > bestMs || (ms === bestMs && raw > bestRaw)) {
      bestMs = ms;
      bestRaw = raw;
    }
  }
  if (bestRaw) return bestRaw;
  const latest = manuscript?.latest || latestVersion(manuscript);
  return versionScanTimeRaw(latest);
}

/** Newest-scanned manuscripts first so My Manuscripts surfaces the last scan. */
export function sortManuscriptsByLatestScan(items) {
  return [...(Array.isArray(items) ? items : [])].sort((a, b) => {
    const dt = latestScanTimeMs(b) - latestScanTimeMs(a);
    if (dt !== 0) return dt;
    const vn =
      (Number(latestVersion(b)?.versionNumber) || 0) -
      (Number(latestVersion(a)?.versionNumber) || 0);
    if (vn !== 0) return vn;
    return String(a?.title || "").localeCompare(String(b?.title || ""));
  });
}

/** Table-facing fields always derived from the latest version. */
export function manuscriptSummary(manuscript) {
  const latest = latestVersion(manuscript);
  const score = latest?.score == null || latest?.score === "" ? null : Number(latest.score);
  const band = scoreBand(Number.isFinite(score) ? score : null);
  const versionCount = Array.isArray(manuscript?.versions) ? manuscript.versions.length : 0;
  return {
    ...manuscript,
    latestScore: score,
    status: band.status,
    band,
    scannedDate: latest?.scannedDate || versionScanTimeRaw(latest).slice(0, 10),
    scannedAt: versionScanTimeRaw(latest) || latestScanTime(manuscript),
    latest,
    versionCount,
    latestVersionLabel: latest ? `v${latest.versionNumber}.0` : "-",
  };
}

import { useEffect, useMemo, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Filter,
  Search,
  Trash2,
  Upload,
} from "lucide-react";
import { manuscriptSummary, sortManuscriptsByLatestScan } from "../../lib/scoreBand.js";
import { formatScore } from "../../lib/scoreFormat.js";
import { removeManuscriptVersion } from "../../lib/scannedLibrary.js";
import { deleteManuscriptVersion } from "../../api.js";
import { APP_TIME_ZONE } from "../../lib/timeZone.js";
import ManuscriptDetailModal from "./ManuscriptDetailModal.jsx";
import ConfirmDialog from "../ConfirmDialog.jsx";

const PAGE_SIZE = 8;
const STATUS_FILTERS = [
  { id: "all", label: "All" },
  { id: "compliant", label: "Good Standing" },
  { id: "needs_revision", label: "Under Review" },
  { id: "critical", label: "Attention Required" },
];

function formatDate(iso) {
  if (!iso) return "-";
  try {
    return new Date(iso + (iso.length <= 10 ? "T12:00:00" : "")).toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
      timeZone: APP_TIME_ZONE,
    });
  } catch {
    return iso;
  }
}

function formatMeta(row) {
  const parts = [];
  const institution = String(row.institution || "").trim();
  if (institution && institution !== "-" && institution !== "—") parts.push(institution);
  const formatName = String(row.formatMechanicsName || "").trim();
  if (formatName) parts.push(formatName);
  if (row.versionCount > 0) {
    parts.push(
      `${row.versionCount} version${row.versionCount === 1 ? "" : "s"} (${row.latestVersionLabel})`
    );
  }
  return parts.join(" · ");
}

function StatCard({ label, value, sub, accent }) {
  return (
    <div className="rounded-xl border border-slate-200/80 bg-white px-4 py-3.5 shadow-sm">
      <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</p>
      <p className={`mt-1.5 text-xl font-bold tabular-nums text-[#0F1729] ${accent || ""}`}>{value}</p>
      {sub ? <p className={`mt-1 text-xs font-medium ${sub.className}`}>{sub.text}</p> : null}
    </div>
  );
}

function SkeletonPulse({ className = "" }) {
  return <div className={`animate-pulse rounded-md bg-slate-200/80 ${className}`} />;
}

/** Layout-matched placeholder while the manuscript library loads from the API. */
export function MyManuscriptsSkeleton() {
  return (
    <div
      className="flex min-h-[calc(100dvh-7.5rem)] flex-col"
      role="status"
      aria-busy="true"
      aria-live="polite"
    >
      <div className="flex shrink-0 items-center justify-between gap-3">
        <div>
          <p className="text-sm font-semibold text-[#0F1729]">Loading your manuscripts…</p>
          <p className="mt-0.5 text-xs text-slate-500">Retrieving your library and scan history.</p>
        </div>
        <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-500 shadow-sm">
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-[#16bfa8]" aria-hidden="true" />
          Syncing
        </span>
      </div>

      <div className="mt-4 grid shrink-0 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }, (_, i) => (
          <div
            key={i}
            className="rounded-xl border border-slate-200/80 bg-white px-4 py-3.5 shadow-sm"
          >
            <SkeletonPulse className="h-3 w-24" />
            <SkeletonPulse className="mt-3 h-7 w-14" />
            <SkeletonPulse className="mt-2 h-3 w-20" />
          </div>
        ))}
      </div>

      <div className="mt-4 flex shrink-0 flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <SkeletonPulse className="h-11 w-full max-w-md rounded-xl" />
        <div className="flex gap-2">
          <SkeletonPulse className="h-11 w-28 rounded-xl" />
          <SkeletonPulse className="h-11 w-32 rounded-xl" />
        </div>
      </div>

      {/* Mobile card skeletons */}
      <div className="mt-4 space-y-3 md:hidden">
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0 flex-1">
                <SkeletonPulse className="h-4 w-[min(100%,14rem)]" />
                <SkeletonPulse className="mt-2 h-3 w-[min(100%,10rem)]" />
              </div>
              <SkeletonPulse className="h-6 w-12 shrink-0 rounded-full" />
            </div>
            <div className="mt-3 flex gap-2">
              <SkeletonPulse className="h-5 w-24 rounded-full" />
              <SkeletonPulse className="h-5 w-20 rounded-full" />
            </div>
            <div className="mt-3 flex gap-2 border-t border-slate-100 pt-3">
              <SkeletonPulse className="h-11 flex-1 rounded-lg" />
              <SkeletonPulse className="h-11 w-11 rounded-lg" />
            </div>
          </div>
        ))}
      </div>

      {/* Desktop table skeleton */}
      <div className="mt-4 hidden min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm md:flex">
        <div className="border-b border-slate-100 bg-[#F8FAFC] px-5 py-3">
          <div className="flex gap-8">
            <SkeletonPulse className="h-3 w-16" />
            <SkeletonPulse className="h-3 w-14" />
            <SkeletonPulse className="h-3 w-12" />
            <SkeletonPulse className="h-3 w-14" />
            <SkeletonPulse className="ml-auto h-3 w-16" />
          </div>
        </div>
        <div className="divide-y divide-slate-100">
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="flex items-center gap-4 px-5 py-3.5">
              <div className="min-w-0 flex-1">
                <SkeletonPulse className="h-4 w-[min(100%,14rem)]" />
                <SkeletonPulse className="mt-2 h-3 w-[min(100%,10rem)]" />
              </div>
              <SkeletonPulse className="h-3 w-20 shrink-0" />
              <SkeletonPulse className="h-6 w-12 shrink-0 rounded-full" />
              <SkeletonPulse className="h-6 w-24 shrink-0 rounded-full" />
              <div className="flex shrink-0 gap-2">
                <SkeletonPulse className="h-8 w-12 rounded-lg" />
                <SkeletonPulse className="h-8 w-8 rounded-lg" />
              </div>
            </div>
          ))}
        </div>
        <div className="mt-auto flex shrink-0 items-center justify-between border-t border-slate-100 bg-[#F8FAFC] px-5 py-3">
          <SkeletonPulse className="h-3 w-40" />
          <div className="flex gap-1">
            <SkeletonPulse className="h-9 w-9 rounded-lg" />
            <SkeletonPulse className="h-9 w-9 rounded-lg" />
            <SkeletonPulse className="h-9 w-9 rounded-lg" />
          </div>
        </div>
      </div>
      <span className="sr-only">Loading your manuscripts. Retrieving your library and scan history.</span>
    </div>
  );
}

/**
 * My Manuscripts - checker/viewer only (no content editing).
 * Only manuscripts the user has scanned appear here (no demo seed data).
 */
export default function MyManuscriptsScreen({
  items: itemsProp = [],
  onItemsChange,
  tier = "free",
  onUpgrade,
  onUploadNew,
  onPermanentDelete,
  onOpenSavedResult,
  resolveSavedResult,
  onDetailOpenChange,
  closeDetailRef,
}) {
  const items = Array.isArray(itemsProp) ? itemsProp : [];
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [filterOpen, setFilterOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [viewId, setViewId] = useState(null);
  const [deleteId, setDeleteId] = useState(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  useEffect(() => {
    onDetailOpenChange?.(Boolean(viewId));
    return () => onDetailOpenChange?.(false);
  }, [viewId, onDetailOpenChange]);

  useEffect(() => {
    if (!closeDetailRef) return undefined;
    closeDetailRef.current = () => setViewId(null);
    return () => {
      closeDetailRef.current = null;
    };
  }, [closeDetailRef]);

  function setItems(updater) {
    const next = typeof updater === "function" ? updater(items) : updater;
    onItemsChange?.(next);
  }

  const summaries = useMemo(() => items.map(manuscriptSummary), [items]);

  const stats = useMemo(() => {
    const total = summaries.length;
    const underReview = summaries.filter((m) => m.status === "needs_revision").length;
    const compliant = summaries.filter((m) => m.status === "compliant").length;
    const critical = summaries.filter((m) => m.status === "critical").length;
    const addedThisMonth = items.filter((m) => m.createdThisMonth).length;
    return { total, underReview, compliant, critical, addedThisMonth };
  }, [summaries, items]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return sortManuscriptsByLatestScan(
      summaries.filter((m) => {
        if (statusFilter !== "all" && m.status !== statusFilter) return false;
        if (!q) return true;
        return (m.title || "").toLowerCase().includes(q);
      })
    );
  }, [summaries, query, statusFilter]);

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount);
  const pageRows = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  const viewing = items.find((m) => m.id === viewId) || null;
  const pendingDelete = items.find((m) => m.id === deleteId) || null;

  async function deleteVersion(manuscriptId, versionId) {
    const manuscript = items.find((m) => m.id === manuscriptId);
    const version = (manuscript?.versions || []).find((v) => v.id === versionId);
    if (version?.versionId) {
      try {
        await deleteManuscriptVersion({
          manuscriptId: manuscript.serverManuscriptId || manuscript.id,
          versionId: version.versionId,
        });
      } catch (err) {
        // 404 means it is already gone on the server (e.g. deleted on another device).
        if (err?.status !== 404) throw err;
      }
    }
    setItems((prev) => removeManuscriptVersion(prev, manuscriptId, versionId));
  }

  async function confirmDelete() {
    if (!deleteId || !pendingDelete) return;
    setDeleteBusy(true);
    setDeleteError("");
    try {
      if (onPermanentDelete) await onPermanentDelete(pendingDelete);
      else setItems((prev) => prev.filter((m) => m.id !== deleteId));
      if (viewId === deleteId) setViewId(null);
      setDeleteId(null);
    } catch (err) {
      setDeleteError(err?.message || "Could not delete this manuscript.");
    } finally {
      setDeleteBusy(false);
    }
  }

  if (viewing) {
    return (
      <div>
        <ManuscriptDetailModal
          manuscript={viewing}
          tier={tier}
          onUpgrade={onUpgrade}
          onDeleteVersion={deleteVersion}
          onOpenResult={(version) => onOpenSavedResult?.(viewing, version)}
          resolveResult={resolveSavedResult}
        />
        {pendingDelete && (
          <ConfirmDialog
            open
            title="Delete manuscript?"
            message={
              deleteError ||
              `“${pendingDelete.title}” and all of its versions will be removed permanently. Uploading this title again starts at version 1.`
            }
            confirmLabel="Delete"
            tone="danger"
            busy={deleteBusy}
            onCancel={() => {
              if (deleteBusy) return;
              setDeleteError("");
              setDeleteId(null);
            }}
            onConfirm={confirmDelete}
          />
        )}
      </div>
    );
  }

  return (
    <div className="flex min-h-[calc(100dvh-7.5rem)] flex-col">
      {/* Stat cards */}
      <div className="grid shrink-0 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Total Manuscripts"
          value={stats.total}
          sub={{
            text: `+${stats.addedThisMonth} this month`,
            className: "text-emerald-600",
          }}
        />
        <StatCard
          label="Good Standing"
          value={stats.compliant}
          accent="text-emerald-600"
          sub={{ text: "Good", className: "text-emerald-600" }}
        />
        <StatCard
          label="Under Review"
          value={stats.underReview}
          accent="text-amber-600"
          sub={{ text: "Needs attention", className: "text-amber-600" }}
        />
        <StatCard
          label="Attention Required"
          value={stats.critical}
          accent="text-rose-600"
          sub={{ text: "Requires fix", className: "text-rose-600" }}
        />
      </div>

      {/* Search + filters */}
      <div className="mt-4 flex shrink-0 flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <label className="relative block w-full max-w-md">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
          <input
            type="search"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setPage(1);
            }}
            placeholder="Search manuscripts..."
            className="w-full rounded-xl border border-slate-200 bg-white py-3 pl-10 pr-3 text-sm text-slate-700 outline-none transition focus:border-[#16bfa8] focus:ring-2 focus:ring-[#16bfa8]/20 md:py-2.5"
          />
        </label>

        <div className="flex flex-wrap items-stretch gap-2 sm:items-center">
          <div className="relative min-w-0 flex-1 sm:flex-none">
            <button
              type="button"
              onClick={() => setFilterOpen((o) => !o)}
              className="inline-flex h-11 w-full items-center justify-center gap-2 rounded-xl border border-slate-200 bg-white px-4 text-sm font-semibold text-slate-600 shadow-sm hover:bg-slate-50 sm:h-auto sm:w-auto sm:justify-start sm:py-2.5"
            >
              <Filter className="h-4 w-4" />
              {STATUS_FILTERS.find((f) => f.id === statusFilter)?.label || "All"}
            </button>
            {filterOpen && (
              <>
                <button type="button" className="fixed inset-0 z-10 cursor-default" aria-label="Close filter" onClick={() => setFilterOpen(false)} />
                <ul className="absolute right-0 z-20 mt-1 min-w-[180px] overflow-hidden rounded-xl border border-slate-200 bg-white py-1 shadow-lg">
                  {STATUS_FILTERS.map((f) => (
                    <li key={f.id}>
                      <button
                        type="button"
                        className={`block w-full px-4 py-2.5 text-left text-sm font-medium ${
                          statusFilter === f.id ? "bg-[#F5F6F8] text-[#0F1729]" : "text-slate-600 hover:bg-slate-50"
                        }`}
                        onClick={() => {
                          setStatusFilter(f.id);
                          setFilterOpen(false);
                          setPage(1);
                        }}
                      >
                        {f.label}
                      </button>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>

          <button
            type="button"
            onClick={onUploadNew}
            className="inline-flex h-11 min-w-0 flex-1 items-center justify-center gap-2 rounded-xl bg-[#0F1729] px-4 text-sm font-bold text-white shadow-sm transition hover:bg-[#1E293B] sm:h-auto sm:flex-none sm:py-2.5"
          >
            <Upload className="h-4 w-4" />
            Upload New
          </button>
        </div>
      </div>

      {/* Mobile: stacked cards. Desktop (md+): table unchanged. */}
      <div className="mt-4 flex min-h-0 flex-1 flex-col md:overflow-hidden md:rounded-xl md:border md:border-slate-200 md:bg-white md:shadow-sm">
        {/* Mobile card list */}
        <div className="space-y-3 md:hidden">
          {pageRows.length === 0 ? (
            <div className="rounded-xl border border-slate-200 bg-white px-4 py-14 text-center text-sm text-slate-400 shadow-sm">
              {items.length === 0
                ? "No manuscripts yet. Upload and analyse a document to see it here."
                : "No manuscripts match your search or filter."}
            </div>
          ) : (
            pageRows.map((row) => {
              const meta = formatMeta(row);
              return (
                <article
                  key={row.id}
                  className="relative overflow-hidden rounded-xl border border-slate-200 bg-white p-4 shadow-sm"
                >
                  <span className={`absolute inset-y-3 left-0 w-1 rounded-r ${row.band.barClass}`} />
                  <div className="pl-2">
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-semibold leading-snug text-[#0F1729]">{row.title}</p>
                        {meta ? <p className="mt-1 text-xs leading-relaxed text-slate-500">{meta}</p> : null}
                      </div>
                      <span className={`inline-flex shrink-0 rounded-full border px-2.5 py-0.5 text-sm font-bold tabular-nums ${row.band.pillClass}`}>
                        {formatScore(row.latestScore, 0)}
                      </span>
                    </div>
                    <div className="mt-3 flex flex-wrap items-center gap-2">
                      <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-[11px] font-semibold tracking-wide ${row.band.pillClass}`}>
                        {row.band.label}
                      </span>
                      <span className="text-xs text-slate-500">{formatDate(row.scannedDate)}</span>
                    </div>
                    <div className="mt-3 flex items-center gap-2 border-t border-slate-100 pt-3">
                      <button
                        type="button"
                        onClick={() => setViewId(row.id)}
                        className="inline-flex min-h-11 flex-1 items-center justify-center rounded-lg bg-[#0F1729] px-3 text-sm font-semibold text-white"
                        aria-label={`View ${row.title}`}
                      >
                        View
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setDeleteError("");
                          setDeleteId(row.id);
                        }}
                        className="grid h-11 w-11 place-items-center rounded-lg border border-slate-200 text-slate-500 transition hover:bg-rose-50 hover:text-rose-600"
                        aria-label={`Delete ${row.title}`}
                        title="Delete"
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </div>
                  </div>
                </article>
              );
            })
          )}
        </div>

        {/* Desktop table */}
        <div className="hidden min-h-0 flex-1 overflow-hidden md:block">
          <table className="min-w-full text-left text-sm">
            <thead className="border-b border-slate-100 bg-[#F8FAFC] text-xs font-semibold uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-5 py-3">Title</th>
                <th className="px-4 py-3 whitespace-nowrap">Scanned</th>
                <th className="px-4 py-3">Score</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {pageRows.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-5 py-16 text-center text-sm text-slate-400">
                    {items.length === 0
                      ? "No manuscripts yet. Upload and analyse a document to see it here."
                      : "No manuscripts match your search or filter."}
                  </td>
                </tr>
              ) : (
                pageRows.map((row) => {
                  const meta = formatMeta(row);
                  return (
                    <tr key={row.id} className="border-b border-slate-100 last:border-0 hover:bg-slate-50/60">
                      <td className="relative px-5 py-3">
                        <span className={`absolute inset-y-2 left-0 w-1 rounded-r ${row.band.barClass}`} />
                        <p className="text-sm font-semibold text-[#0F1729]">{row.title}</p>
                        {meta ? <p className="mt-0.5 text-sm text-slate-500">{meta}</p> : null}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-sm text-slate-600">{formatDate(row.scannedDate)}</td>
                      <td className="px-4 py-3">
                        <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-sm font-bold tabular-nums ${row.band.pillClass}`}>
                          {formatScore(row.latestScore, 0)}
                        </span>
                      </td>
                      <td className="px-4 py-3">
                        <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-xs font-semibold tracking-wide ${row.band.pillClass}`}>
                          {row.band.label}
                        </span>
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex items-center justify-end gap-1">
                          <button
                            type="button"
                            onClick={() => setViewId(row.id)}
                            className="rounded-lg px-2.5 py-1.5 text-sm font-semibold text-slate-600 transition hover:bg-slate-100 hover:text-[#0F1729]"
                            aria-label={`View ${row.title}`}
                          >
                            View
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setDeleteError("");
                              setDeleteId(row.id);
                            }}
                            className="grid h-8 w-8 place-items-center rounded-lg text-slate-500 transition hover:bg-rose-50 hover:text-rose-600"
                            aria-label={`Delete ${row.title}`}
                            title="Delete"
                          >
                            <Trash2 className="h-4 w-4" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Footer */}
        <div className="mt-3 flex shrink-0 flex-col gap-3 rounded-xl border border-slate-200 bg-[#F8FAFC] px-4 py-3 sm:flex-row sm:items-center sm:justify-between md:mt-0 md:rounded-none md:border-0 md:border-t md:border-slate-100 md:px-5">
          <p className="text-sm text-slate-500">
            Showing {pageRows.length} of {filtered.length} manuscripts
            {filtered.length !== items.length ? ` (filtered from ${items.length})` : ""}
          </p>

          {/* Mobile: compact prev / Page X of Y / next. Desktop: full numeric pager. */}
          <div className="flex items-center justify-center gap-2 sm:justify-end md:hidden">
            <button
              type="button"
              disabled={safePage <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="grid h-11 w-11 place-items-center rounded-lg border border-slate-200 bg-white text-slate-500 disabled:opacity-40"
              aria-label="Previous page"
            >
              <ChevronLeft className="h-4 w-4" />
            </button>
            <p className="min-w-[7rem] text-center text-sm font-semibold tabular-nums text-slate-600">
              {safePage} / {pageCount}
            </p>
            <button
              type="button"
              disabled={safePage >= pageCount}
              onClick={() => setPage((p) => Math.min(pageCount, p + 1))}
              className="grid h-11 w-11 place-items-center rounded-lg border border-slate-200 bg-white text-slate-500 disabled:opacity-40"
              aria-label="Next page"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </div>
          <div className="hidden items-center gap-1 md:flex">
            <button
              type="button"
              disabled={safePage <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="grid h-9 w-9 place-items-center rounded-lg border border-slate-200 bg-white text-slate-500 disabled:opacity-40"
              aria-label="Previous page"
            >
              <ChevronLeft className="h-4 w-4" />
            </button>
            {Array.from({ length: pageCount }, (_, i) => i + 1).map((n) => (
              <button
                key={n}
                type="button"
                onClick={() => setPage(n)}
                className={`grid h-9 min-w-9 place-items-center rounded-lg px-2 text-sm font-semibold ${
                  n === safePage ? "bg-[#0F1729] text-white" : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                }`}
              >
                {n}
              </button>
            ))}
            <button
              type="button"
              disabled={safePage >= pageCount}
              onClick={() => setPage((p) => Math.min(pageCount, p + 1))}
              className="grid h-9 w-9 place-items-center rounded-lg border border-slate-200 bg-white text-slate-500 disabled:opacity-40"
              aria-label="Next page"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </div>
        </div>
      </div>

      {pendingDelete && (
        <ConfirmDialog
          open
          title="Delete manuscript?"
          message={
            deleteError ||
            `“${pendingDelete.title}” and all of its versions will be removed permanently. Uploading this title again starts at version 1.`
          }
          confirmLabel="Delete"
          tone="danger"
          busy={deleteBusy}
          onCancel={() => {
            if (deleteBusy) return;
            setDeleteError("");
            setDeleteId(null);
          }}
          onConfirm={confirmDelete}
        />
      )}
    </div>
  );
}

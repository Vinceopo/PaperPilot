import { useEffect, useMemo, useRef, useState } from "react";
import { Animated, Easing, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import { useAppData } from "../context/AppDataContext";
import { colors } from "../theme";
import AppShell from "../components/shell/AppShell";
import ConfirmDialog from "../components/ui/ConfirmDialog";
import ManuscriptDetailModal from "../components/cockpit/ManuscriptDetailModal";
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  FilterIcon,
  SearchIcon,
  TrashIcon,
  UploadIcon,
} from "../components/shell/icons";
import { bandTone, manuscriptSummary, sortManuscriptsByLatestScan } from "../lib/scoreBand";
import { removeManuscriptVersion } from "../lib/scannedLibrary";
import { deleteManuscriptVersion } from "../api";
import { formatScore } from "../lib/scoreFormat";
import { APP_TIME_ZONE } from "../lib/timeZone";

const PAGE_SIZE = 5;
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
  if (row.institution && row.institution !== "-") parts.push(row.institution);
  const formatName = String(row.mechanicsName || row.formatMechanicsName || "").trim();
  if (formatName) parts.push(formatName);
  if (row.versionCount > 0) {
    parts.push(
      `${row.versionCount} version${row.versionCount === 1 ? "" : "s"} (${row.latestVersionLabel})`
    );
  }
  const scanned = formatDate(row.scannedDate);
  if (scanned && scanned !== "-") parts.push(scanned);
  return parts.join(" · ");
}

function StatCard({ label, value, sub, accent }) {
  return (
    <View style={styles.statCard}>
      <Text style={styles.statLabel}>{label}</Text>
      <Text style={[styles.statValue, accent ? { color: accent } : null]}>{value}</Text>
      {sub ? <Text style={[styles.statSub, { color: sub.color }]}>{sub.text}</Text> : null}
    </View>
  );
}

function SkeletonPulse({ style, opacity }) {
  return <Animated.View style={[styles.skeletonPulse, style, { opacity }]} />;
}

/** Layout-matched placeholder while the manuscript library loads (matches web animate-pulse). */
function MyManuscriptsSkeleton() {
  const pulse = useRef(new Animated.Value(0.45)).current;

  useEffect(() => {
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(pulse, {
          toValue: 1,
          duration: 750,
          easing: Easing.inOut(Easing.ease),
          useNativeDriver: true,
        }),
        Animated.timing(pulse, {
          toValue: 0.45,
          duration: 750,
          easing: Easing.inOut(Easing.ease),
          useNativeDriver: true,
        }),
      ])
    );
    loop.start();
    return () => loop.stop();
  }, [pulse]);

  return (
    <View style={styles.skeletonRoot} accessibilityRole="progressbar" accessibilityLabel="Loading manuscripts">
      <View style={styles.skeletonHeader}>
        <View style={{ flex: 1 }}>
          <Text style={styles.skeletonTitle}>Loading your manuscripts…</Text>
          <Text style={styles.skeletonSub}>Retrieving your library and scan history.</Text>
        </View>
        <View style={styles.skeletonSync}>
          <Animated.View style={[styles.skeletonDot, { opacity: pulse }]} />
          <Text style={styles.skeletonSyncText}>Syncing</Text>
        </View>
      </View>

      <View style={styles.statGrid}>
        {Array.from({ length: 4 }, (_, i) => (
          <View key={i} style={styles.statCard}>
            <SkeletonPulse opacity={pulse} style={{ height: 10, width: 72 }} />
            <SkeletonPulse opacity={pulse} style={{ marginTop: 10, height: 22, width: 40 }} />
            <SkeletonPulse opacity={pulse} style={{ marginTop: 8, height: 10, width: 64 }} />
          </View>
        ))}
      </View>

      <View style={styles.skeletonToolbar}>
        <SkeletonPulse opacity={pulse} style={{ height: 40, flex: 1, borderRadius: 10 }} />
        <SkeletonPulse opacity={pulse} style={{ height: 40, width: 88, borderRadius: 10 }} />
        <SkeletonPulse opacity={pulse} style={{ height: 40, width: 104, borderRadius: 10 }} />
      </View>

      <View style={styles.listPanel}>
        <View style={styles.listHeader}>
          <SkeletonPulse opacity={pulse} style={{ height: 10, flex: 1 }} />
          <SkeletonPulse opacity={pulse} style={{ height: 10, width: 36 }} />
          <SkeletonPulse opacity={pulse} style={{ height: 10, width: 72 }} />
          <SkeletonPulse opacity={pulse} style={{ height: 10, width: 72 }} />
        </View>
        {Array.from({ length: 5 }, (_, i) => (
          <View key={i} style={styles.skeletonRow}>
            <View style={{ flex: 1, gap: 8 }}>
              <SkeletonPulse opacity={pulse} style={{ height: 14, width: "70%" }} />
              <SkeletonPulse opacity={pulse} style={{ height: 11, width: "48%" }} />
            </View>
            <SkeletonPulse opacity={pulse} style={{ height: 28, width: 28, borderRadius: 14 }} />
            <SkeletonPulse opacity={pulse} style={{ height: 28, width: 72, borderRadius: 999 }} />
          </View>
        ))}
        <View style={styles.listFooter}>
          <SkeletonPulse opacity={pulse} style={{ height: 10, width: 140 }} />
          <View style={{ flexDirection: "row", gap: 4 }}>
            <SkeletonPulse opacity={pulse} style={{ height: 30, width: 30, borderRadius: 8 }} />
            <SkeletonPulse opacity={pulse} style={{ height: 30, width: 30, borderRadius: 8 }} />
            <SkeletonPulse opacity={pulse} style={{ height: 30, width: 30, borderRadius: 8 }} />
          </View>
        </View>
      </View>
    </View>
  );
}

/**
 * My Manuscripts - checker/viewer only (no content editing).
 * Only manuscripts the user has scanned appear here.
 */
export default function ManuscriptsScreen({ navigation }) {
  const {
    scannedLibrary,
    updateScannedLibrary,
    deleteManuscriptPermanently,
    openSavedResult,
    resolveSavedResult,
    handleBackToDashboard,
    tier,
    loading,
  } = useAppData();
  const items = Array.isArray(scannedLibrary) ? scannedLibrary : [];
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [filterOpen, setFilterOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [viewId, setViewId] = useState(null);
  const [deleteId, setDeleteId] = useState(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");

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
    updateScannedLibrary(removeManuscriptVersion(items, manuscriptId, versionId));
  }

  async function confirmDelete() {
    if (!deleteId || !pendingDelete) return;
    setDeleteBusy(true);
    setDeleteError("");
    try {
      await deleteManuscriptPermanently(pendingDelete);
      if (viewId === deleteId) setViewId(null);
      setDeleteId(null);
    } catch (err) {
      setDeleteError(err?.message || "Could not delete this manuscript.");
    } finally {
      setDeleteBusy(false);
    }
  }

  function onUploadNew() {
    // Clear any open results first, then open Upload at step 1 (Format Mechanics).
    handleBackToDashboard();
    navigation.navigate("Upload", { fresh: true });
  }

  async function onOpenResult(manuscript, version) {
    if (!(await openSavedResult(manuscript, version))) return;
    setViewId(null);
    navigation.navigate("Results");
  }

  if (loading) {
    return (
      <AppShell active="manuscripts" breadcrumb="Dashboard / My Manuscripts" title="My Manuscripts">
        <MyManuscriptsSkeleton />
      </AppShell>
    );
  }

  if (viewing) {
    return (
      <AppShell
        active="manuscripts"
        breadcrumb="Dashboard / My Manuscripts"
        title="Manuscript Detail"
        onBack={() => setViewId(null)}
      >
        <ScrollView
          style={styles.root}
          contentContainerStyle={styles.scroll}
          keyboardShouldPersistTaps="handled"
        >
          <ManuscriptDetailModal
            manuscript={viewing}
            tier={tier}
            onUpgrade={() => {
              setViewId(null);
              navigation.navigate("Subscription");
            }}
            onDeleteVersion={deleteVersion}
            onOpenResult={(version) => onOpenResult(viewing, version)}
            resolveResult={resolveSavedResult}
          />
        </ScrollView>
        <ConfirmDialog
          open={Boolean(pendingDelete)}
          title="Delete manuscript?"
          message={
            deleteError ||
            (pendingDelete
              ? `“${pendingDelete.title}” and all of its versions will be removed permanently. Uploading this title again starts at version 1.`
              : "")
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
      </AppShell>
    );
  }

  return (
    <AppShell active="manuscripts" breadcrumb="Dashboard / My Manuscripts" title="My Manuscripts">
      <ScrollView
        style={styles.root}
        contentContainerStyle={styles.scroll}
        keyboardShouldPersistTaps="handled"
      >
        <View style={styles.statGrid}>
          <StatCard
            label="Total Manuscripts"
            value={stats.total}
            sub={{ text: `+${stats.addedThisMonth} this month`, color: "#059669" }}
          />
          <StatCard
            label="Good Standing"
            value={stats.compliant}
            accent="#059669"
            sub={{ text: "Good", color: "#059669" }}
          />
          <StatCard
            label="Under Review"
            value={stats.underReview}
            accent="#d97706"
            sub={{ text: "Needs attention", color: "#d97706" }}
          />
          <StatCard
            label="Attention Required"
            value={stats.critical}
            accent="#e11d48"
            sub={{ text: "Requires fix", color: "#e11d48" }}
          />
        </View>

        <View style={styles.toolbar}>
          <View style={styles.searchWrap}>
            <View style={styles.searchIcon} pointerEvents="none">
              <SearchIcon size={16} />
            </View>
            <TextInput
              value={query}
              onChangeText={(text) => {
                setQuery(text);
                setPage(1);
              }}
              placeholder="Search manuscripts..."
              placeholderTextColor={colors.muted}
              style={styles.searchInput}
              returnKeyType="search"
              clearButtonMode="while-editing"
              autoCorrect={false}
            />
          </View>

          <View style={styles.toolbarActions}>
            <View style={styles.filterWrap}>
              <Pressable
                onPress={() => setFilterOpen((o) => !o)}
                style={({ pressed }) => [styles.filterBtn, pressed && styles.filterBtnPressed]}
                accessibilityState={{ expanded: filterOpen }}
              >
                <FilterIcon size={14} />
                <Text style={styles.filterText}>
                  {STATUS_FILTERS.find((f) => f.id === statusFilter)?.label || "All"}
                </Text>
              </Pressable>
              {filterOpen ? (
                <View style={styles.filterMenu}>
                  {STATUS_FILTERS.map((f) => {
                    const active = statusFilter === f.id;
                    return (
                      <Pressable
                        key={f.id}
                        style={({ pressed }) => [
                          styles.filterOption,
                          active && styles.filterOptionActive,
                          pressed && !active && styles.filterOptionPressed,
                        ]}
                        onPress={() => {
                          setStatusFilter(f.id);
                          setFilterOpen(false);
                          setPage(1);
                        }}
                      >
                        <Text style={[styles.filterOptionText, active && styles.filterOptionTextActive]}>
                          {f.label}
                        </Text>
                      </Pressable>
                    );
                  })}
                </View>
              ) : null}
            </View>

            <Pressable
              onPress={onUploadNew}
              style={({ pressed }) => [styles.uploadBtn, pressed && styles.uploadBtnPressed]}
            >
              <UploadIcon size={14} />
              <Text style={styles.uploadText}>Upload New</Text>
            </Pressable>
          </View>
        </View>

        <View style={styles.listPanel}>
          <View style={styles.listHeader}>
            <Text style={[styles.listHeaderCell, styles.listHeaderTitle]}>Manuscript</Text>
            <Text style={[styles.listHeaderCell, styles.listHeaderScore]}>Score</Text>
            <Text style={[styles.listHeaderCell, styles.listHeaderStatus]}>Status</Text>
            <Text style={[styles.listHeaderCell, styles.listHeaderActions]}>Actions</Text>
          </View>

          {pageRows.length === 0 ? (
            <View style={styles.emptyCard}>
              <Text style={styles.emptyText}>
                {items.length === 0
                  ? "No manuscripts yet. Upload and analyse a document to see it here."
                  : "No manuscripts match your search or filter."}
              </Text>
            </View>
          ) : (
            pageRows.map((row) => {
              const tone = bandTone(row.band);
              const meta = formatMeta(row);
              return (
                <View key={row.id} style={styles.msRow}>
                  <View style={[styles.bandBar, { backgroundColor: tone.bar }]} />
                  <Pressable
                    onPress={() => setViewId(row.id)}
                    style={({ pressed }) => [styles.msRowBody, pressed && styles.msRowPressed]}
                    accessibilityRole="button"
                    accessibilityLabel={`View ${row.title}`}
                  >
                    <View style={styles.msTitleCol}>
                      <Text style={styles.rowTitle} numberOfLines={2}>
                        {row.title}
                      </Text>
                      {meta ? (
                        <Text style={styles.rowMeta} numberOfLines={1}>
                          {meta}
                        </Text>
                      ) : null}
                    </View>

                    <View
                      style={[
                        styles.scoreCircle,
                        { backgroundColor: tone.pillBg, borderColor: tone.pillBorder },
                      ]}
                    >
                      <Text style={[styles.scoreCircleText, { color: tone.pillText }]}>
                        {formatScore(row.latestScore, 0)}
                      </Text>
                    </View>

                    <View
                      style={[styles.pill, { backgroundColor: tone.pillBg, borderColor: tone.pillBorder }]}
                    >
                      <Text style={[styles.statusPillText, { color: tone.pillText }]}>
                        {row.band.label}
                      </Text>
                    </View>

                    <View style={styles.actionsCell}>
                      <Pressable
                        onPress={() => setViewId(row.id)}
                        style={({ pressed }) => [styles.viewBtn, pressed && styles.viewBtnPressed]}
                        accessibilityLabel={`View ${row.title}`}
                      >
                        <Text style={styles.viewText}>View</Text>
                      </Pressable>
                      <Pressable
                        onPress={() => {
                          setDeleteError("");
                          setDeleteId(row.id);
                        }}
                        style={({ pressed }) => [styles.trashBtn, pressed && styles.trashBtnPressed]}
                        accessibilityLabel={`Delete ${row.title}`}
                      >
                        {({ pressed }) => (
                          <TrashIcon size={15} color={pressed ? "#e11d48" : colors.slate} />
                        )}
                      </Pressable>
                    </View>
                  </Pressable>
                </View>
              );
            })
          )}

          <View style={styles.listFooter}>
            <Text style={styles.showing}>
              Showing {pageRows.length} of {filtered.length} manuscripts
              {filtered.length !== items.length ? ` (filtered from ${items.length})` : ""}
            </Text>

            <View style={styles.pager}>
              <Pressable
                disabled={safePage <= 1}
                onPress={() => setPage((p) => Math.max(1, p - 1))}
                style={[styles.pageArrow, safePage <= 1 && styles.pageDisabled]}
                accessibilityLabel="Previous page"
              >
                <ChevronLeftIcon size={16} />
              </Pressable>
              {Array.from({ length: pageCount }, (_, i) => i + 1).map((n) => (
                <Pressable
                  key={n}
                  onPress={() => setPage(n)}
                  style={[styles.pageNum, n === safePage ? styles.pageNumActive : styles.pageNumIdle]}
                >
                  <Text style={[styles.pageNumText, n === safePage && styles.pageNumTextActive]}>{n}</Text>
                </Pressable>
              ))}
              <Pressable
                disabled={safePage >= pageCount}
                onPress={() => setPage((p) => Math.min(pageCount, p + 1))}
                style={[styles.pageArrow, safePage >= pageCount && styles.pageDisabled]}
                accessibilityLabel="Next page"
              >
                <ChevronRightIcon size={16} />
              </Pressable>
            </View>
          </View>
        </View>

      </ScrollView>

      <ConfirmDialog
        open={Boolean(pendingDelete)}
        title="Delete manuscript?"
        message={
          deleteError ||
          (pendingDelete
            ? `“${pendingDelete.title}” and all of its versions will be removed permanently. Uploading this title again starts at version 1.`
            : "")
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
    </AppShell>
  );
}

const cardShadow = {
  shadowColor: "#0f172a",
  shadowOpacity: 0.05,
  shadowRadius: 2,
  shadowOffset: { width: 0, height: 1 },
  elevation: 1,
};

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.pageBg },
  skeletonRoot: { flex: 1, paddingHorizontal: 16, paddingTop: 8, paddingBottom: 24 },
  skeletonHeader: {
    flexDirection: "row",
    alignItems: "flex-start",
    justifyContent: "space-between",
    gap: 12,
    marginBottom: 4,
  },
  skeletonTitle: { fontSize: 13, fontWeight: "700", color: "#0F1729" },
  skeletonSub: { marginTop: 2, fontSize: 11, color: colors.muted },
  skeletonSync: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    borderRadius: 999,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    paddingHorizontal: 10,
    paddingVertical: 6,
  },
  skeletonDot: { width: 6, height: 6, borderRadius: 3, backgroundColor: colors.accent },
  skeletonSyncText: { fontSize: 11, fontWeight: "600", color: colors.muted },
  skeletonPulse: { backgroundColor: "rgba(226,232,240,0.9)", borderRadius: 6 },
  skeletonToolbar: { marginTop: 12, flexDirection: "row", alignItems: "center", gap: 8 },
  skeletonRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    paddingHorizontal: 14,
    paddingVertical: 14,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: "#f1f5f9",
  },
  loadingBox: {
    flex: 1,
    minHeight: 240,
    alignItems: "center",
    justifyContent: "center",
    gap: 10,
    margin: 12,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
  },
  loadingText: { fontSize: 13, color: colors.muted },
  scroll: { padding: 12, paddingBottom: 32 },
  statGrid: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  statCard: {
    flexBasis: "47%",
    flexGrow: 1,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: "rgba(226,232,240,0.8)",
    backgroundColor: colors.white,
    paddingHorizontal: 10,
    paddingVertical: 8,
    ...cardShadow,
  },
  statLabel: {
    fontSize: 9,
    fontWeight: "600",
    letterSpacing: 0.4,
    textTransform: "uppercase",
    color: colors.muted,
  },
  statValue: {
    marginTop: 4,
    fontSize: 18,
    fontWeight: "700",
    color: "#0F1729",
    fontVariant: ["tabular-nums"],
  },
  statSub: { marginTop: 2, fontSize: 10, fontWeight: "500" },
  toolbar: { marginTop: 14, gap: 8, zIndex: 10, elevation: 10 },
  searchWrap: { position: "relative", justifyContent: "center" },
  searchIcon: { position: "absolute", left: 10, zIndex: 1 },
  searchInput: {
    borderRadius: 10,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    paddingVertical: 8,
    paddingLeft: 36,
    paddingRight: 10,
    fontSize: 13,
    color: "#334155",
  },
  toolbarActions: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "flex-end",
    alignItems: "center",
    gap: 6,
  },
  filterWrap: { position: "relative", zIndex: 20 },
  filterBtn: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    paddingHorizontal: 12,
    paddingVertical: 8,
    ...cardShadow,
  },
  filterBtnPressed: { backgroundColor: "#f8fafc" },
  filterText: { fontSize: 11, fontWeight: "600", color: "#475569" },
  filterMenu: {
    position: "absolute",
    top: "100%",
    right: 0,
    marginTop: 4,
    minWidth: 168,
    overflow: "hidden",
    borderRadius: 10,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    paddingVertical: 4,
    shadowColor: "#0f172a",
    shadowOpacity: 0.12,
    shadowRadius: 12,
    shadowOffset: { width: 0, height: 6 },
    elevation: 8,
  },
  filterOption: { paddingHorizontal: 14, paddingVertical: 8 },
  filterOptionActive: { backgroundColor: "#F5F6F8" },
  filterOptionPressed: { backgroundColor: "#f8fafc" },
  filterOptionText: { fontSize: 12, fontWeight: "500", color: "#475569" },
  filterOptionTextActive: { color: "#0F1729" },
  uploadBtn: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    borderRadius: 10,
    backgroundColor: "#0F1729",
    paddingHorizontal: 12,
    paddingVertical: 8,
    ...cardShadow,
  },
  uploadBtnPressed: { backgroundColor: "#1E293B" },
  uploadText: { fontSize: 11, fontWeight: "700", color: colors.white },
  listPanel: {
    marginTop: 12,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    overflow: "hidden",
    ...cardShadow,
  },
  listHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    borderBottomWidth: 1,
    borderBottomColor: "#f1f5f9",
    backgroundColor: "#F8FAFC",
    paddingHorizontal: 14,
    paddingVertical: 10,
  },
  listHeaderCell: {
    fontSize: 10,
    fontWeight: "700",
    letterSpacing: 0.4,
    textTransform: "uppercase",
    color: colors.muted,
  },
  listHeaderTitle: { flex: 1 },
  listHeaderScore: { width: 36, textAlign: "center" },
  listHeaderStatus: { width: 72, textAlign: "center" },
  listHeaderActions: { width: 72, textAlign: "right" },
  emptyCard: {
    paddingHorizontal: 16,
    paddingVertical: 36,
  },
  emptyText: { fontSize: 13, color: colors.muted, textAlign: "center" },
  msRow: {
    position: "relative",
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: "#f1f5f9",
    backgroundColor: colors.white,
  },
  msRowPressed: { backgroundColor: "#f8fafc" },
  msRowBody: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingLeft: 14,
    paddingRight: 10,
    paddingTop: 12,
    paddingBottom: 12,
  },
  msTitleCol: { flex: 1, minWidth: 0, gap: 4 },
  bandBar: {
    position: "absolute",
    top: 0,
    bottom: 0,
    left: 0,
    width: 3,
  },
  rowTitle: { fontSize: 14, fontWeight: "700", color: "#0F1729" },
  rowMeta: { fontSize: 11, color: colors.muted, lineHeight: 15 },
  scoreCircle: {
    width: 28,
    height: 28,
    borderRadius: 14,
    borderWidth: 1,
    alignItems: "center",
    justifyContent: "center",
  },
  scoreCircleText: { fontSize: 11, fontWeight: "700", fontVariant: ["tabular-nums"] },
  pill: {
    width: 72,
    alignItems: "center",
    borderWidth: 1,
    borderRadius: 999,
    paddingHorizontal: 6,
    paddingVertical: 2,
  },
  statusPillText: { fontSize: 9, fontWeight: "700", letterSpacing: 0.4, textAlign: "center" },
  actionsCell: {
    width: 72,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "flex-end",
    gap: 2,
  },
  viewBtn: { borderRadius: 6, paddingHorizontal: 8, paddingVertical: 6 },
  viewBtnPressed: { backgroundColor: "#f1f5f9" },
  viewText: { fontSize: 12, fontWeight: "600", color: "#475569" },
  trashBtn: { width: 32, height: 32, borderRadius: 6, alignItems: "center", justifyContent: "center" },
  trashBtnPressed: { backgroundColor: "#fff1f2" },
  listFooter: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 10,
    borderTopWidth: 1,
    borderTopColor: "#f1f5f9",
    backgroundColor: "#F8FAFC",
    paddingHorizontal: 14,
    paddingVertical: 10,
  },
  showing: { flexShrink: 1, fontSize: 11, color: colors.slate },
  pager: { flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 4 },
  pageArrow: {
    width: 30,
    height: 30,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    alignItems: "center",
    justifyContent: "center",
  },
  pageDisabled: { opacity: 0.4 },
  pageNum: {
    minWidth: 30,
    height: 30,
    borderRadius: 8,
    paddingHorizontal: 8,
    alignItems: "center",
    justifyContent: "center",
  },
  pageNumActive: { backgroundColor: "#0F1729" },
  pageNumIdle: { borderWidth: 1, borderColor: colors.border, backgroundColor: colors.white },
  pageNumText: { fontSize: 11, fontWeight: "600", color: "#475569" },
  pageNumTextActive: { color: colors.white },
});

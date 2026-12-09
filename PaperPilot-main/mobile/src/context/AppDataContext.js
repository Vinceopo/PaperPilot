import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { AppState } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { onAuthStateChanged } from "firebase/auth";
import { auth } from "../firebase";
import { enforceAuthSession, signOutUser } from "../services/auth";
import {
  deleteManuscript as deleteManuscriptRequest,
  deleteMechanics as deleteMechanicsRequest,
  extractMechanics,
  getComplianceScan,
  getProfile,
  getScanDocument,
  getSubscription,
  isInvalidAuthTokenError,
  itemsFrom,
  listManuscripts,
  listMechanics,
  listScans,
  previewManuscript,
  renameMechanics as renameMechanicsRequest,
  saveMechanicsProfile,
  updateMechanicsProfile,
  uploadManuscriptVersion,
} from "../api";
import { isServerId, mapComplianceScanToResult, scanTargetIds } from "../lib/scanMapper";
import { supportedCitationStyle } from "../lib/formatMechanicsForm";
import {
  applySuccessfulScanUsage,
  isPaidTier,
  normalizeTier,
  planLimit,
  scanAllowance,
} from "../lib/plans";
import { useScanFlow } from "../hooks/useScanFlow";
import { latestVersion } from "../lib/scoreBand";
import {
  attachScanResult,
  dismissScanIds,
  loadDismissedScanIds,
  loadScannedManuscripts,
  mergeServerScans,
  normalizeTitle,
  removeManuscriptVersion,
  saveScannedManuscripts,
  upsertFromScanResult,
  versionScanId,
  versionToScanResult,
} from "../lib/scannedLibrary";
import { loadCachedMechanics, saveCachedMechanics } from "../lib/mechanicsCache";
import {
  loadNotifications,
  saveNotifications,
  pushNotification as pushNotificationEntry,
  notificationFromScan,
  notificationFromSubscription,
  notificationFromUpload,
  unreadCount,
  markAllRead as markAllReadEntries,
  markOneRead as markOneReadEntries,
  removeNotification as removeNotificationEntry,
} from "../lib/notifications";

function subscriptionCacheKey(uid) {
  return uid ? `paperpilot.subscription.${uid}` : "";
}

async function readCachedSubscription(uid) {
  if (!uid) return null;
  try {
    const raw = await AsyncStorage.getItem(subscriptionCacheKey(uid));
    const parsed = raw ? JSON.parse(raw) : null;
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

async function writeCachedSubscription(uid, next) {
  if (!uid || !next) return;
  try {
    await AsyncStorage.setItem(subscriptionCacheKey(uid), JSON.stringify(next));
  } catch {
    // Ignore quota failures.
  }
}

/** Prefer updated_at so a newer server snapshot can replace an older one. */
function subscriptionStamp(sub) {
  return String(sub?.updated_at || sub?.renews_at || sub?.billing_period_end || "");
}

const AppDataContext = createContext(null);

export function AppDataProvider({ children }) {
  const [user, setUser] = useState(null);
  const [authReady, setAuthReady] = useState(!auth);
  const [mechanics, setMechanics] = useState([]);
  const [selectedMechanicsId, setSelectedMechanicsId] = useState("");
  const [manuscripts, setManuscripts] = useState([]);
  const [currentManuscript, setCurrentManuscript] = useState(null);
  const [currentVersion, setCurrentVersion] = useState(null);
  const [subscription, setSubscription] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [mechanicsBusy, setMechanicsBusy] = useState(false);
  const [manuscriptBusy, setManuscriptBusy] = useState(false);
  const [upgradeMessage, setUpgradeMessage] = useState("");
  const [scannedLibrary, setScannedLibrary] = useState([]);
  const [libraryUid, setLibraryUid] = useState(null);
  const [notifications, setNotifications] = useState([]);
  const [fileDetailsNotice, setFileDetailsNotice] = useState("");
  const [manuscriptReady, setManuscriptReady] = useState(false);
  const [uploadCancelKey, setUploadCancelKey] = useState(0);
  const [uploadWizardStep, setUploadWizardStep] = useState(1);
  const [wizardMaxStep, setWizardMaxStep] = useState(1);

  const lastSavedScanKey = useRef("");
  const subscriptionLoadedRef = useRef("");
  // Plan replies can arrive out of order (a refresh on returning from PayMongo finishing
  // after the checkout confirm), so a reply requested before the latest plan update is dropped.
  const subscriptionTicketRef = useRef(0);
  const subscriptionAppliedRef = useRef(0);
  const subscriptionRef = useRef(null);
  const nextSubscriptionTicket = useCallback(() => ++subscriptionTicketRef.current, []);
  const storeSubscription = useCallback((next, ticket, opts = {}) => {
    if (!next || typeof next !== "object") return false;
    const order = ticket ?? ++subscriptionTicketRef.current;
    if (order < subscriptionAppliedRef.current) return false;

    const current = subscriptionRef.current;
    const nextTier = String(next.tier || "free").toLowerCase();
    const currentTier = String(current?.tier || "free").toLowerCase();
    // After PayMongo confirm, an in-flight GET /subscription often still returns Free.
    // That stale snapshot must not wipe the paid plan from the header / scan limits.
    // A newer Free snapshot (explicit cancel, or period ended) is still allowed through.
    // WHY: expired Free must replace cached Premium so Analyze and Subscription agree.
    const nextStatus = String(next.status || "").toLowerCase();
    const serverEndedPaid =
      nextStatus === "expired" || nextStatus === "canceled" || nextStatus === "cancelled";
    if (
      !opts.allowDowngrade &&
      !serverEndedPaid &&
      isPaidTier(currentTier) &&
      !isPaidTier(nextTier)
    ) {
      const curStamp = subscriptionStamp(current);
      const nextStamp = subscriptionStamp(next);
      if (!(curStamp && nextStamp && nextStamp > curStamp)) {
        return false;
      }
    }

    // A GET /subscription that races ahead of Firebase scan credit must not undo a
    // fresher local used count (Free remaining flashing after a successful scan).
    let resolved = next;
    if (!opts.allowDowngrade && current && normalizeTier(nextTier) === normalizeTier(currentTier)) {
      const curUsed = Math.max(0, Number(current.used ?? current.scans_used) || 0);
      const nextUsed = Math.max(0, Number(next.used ?? next.scans_used) || 0);
      const samePeriod =
        String(current.period_end || current.reset_at || "") ===
        String(next.period_end || next.reset_at || "");
      if (samePeriod && nextUsed < curUsed) {
        const limit = Math.max(0, Number(next.limit) || planLimit(nextTier) || 0);
        resolved = {
          ...next,
          used: curUsed,
          remaining: Math.max(0, limit - curUsed),
        };
      }
    }

    subscriptionAppliedRef.current = order;
    subscriptionRef.current = resolved;
    setSubscription(resolved);
    subscriptionLoadedRef.current = auth?.currentUser?.uid || "";
    void writeCachedSubscription(auth?.currentUser?.uid, resolved);
    return true;
  }, []);
  const authUidRef = useRef("");
  const scannedLibraryRef = useRef([]);
  // A dashboard load started before a delete can finish after it; never show deleted formats again.
  const deletedMechanicsRef = useRef(new Set());
  // Bumped on every local save/rename/edit/delete so an older dashboard load can't overwrite it.
  const mechanicsChangeRef = useRef(0);
  const silentLoadRef = useRef(null);
  const withoutDeletedMechanics = useCallback(
    (items) => items.filter((item) => !deletedMechanicsRef.current.has(item.id)),
    []
  );

  /** Apply a server/local mechanics list; never wipe a non-empty list with a transient empty reply. */
  const applyMechanicsList = useCallback(
    (items, { allowEmpty = false, preferId = "" } = {}) => {
      const next = withoutDeletedMechanics(Array.isArray(items) ? items : []);
      let applied = next;
      setMechanics((current) => {
        if (!next.length && current.length && !allowEmpty) {
          applied = current;
          return current;
        }
        const uid = auth?.currentUser?.uid;
        if (uid) void saveCachedMechanics(next, uid);
        return next;
      });
      setSelectedMechanicsId((current) => {
        if (preferId && applied.some((item) => item.id === preferId)) return preferId;
        if (current && applied.some((item) => item.id === current)) return current;
        return applied[0]?.id || "";
      });
      return applied;
    },
    [withoutDeletedMechanics]
  );
  const notificationsRef = useRef([]);
  const uploadSessionRef = useRef(0);
  const currentManuscriptRef = useRef(null);
  const manuscriptsRef = useRef([]);

  scannedLibraryRef.current = scannedLibrary;
  notificationsRef.current = notifications;
  currentManuscriptRef.current = currentManuscript;
  manuscriptsRef.current = manuscripts;

  function goToUploadWizardStep(step) {
    if (step < 1 || step > wizardMaxStep) return;
    setUploadWizardStep(step);
  }

  function advanceUploadWizard(step) {
    setUploadWizardStep(step);
    setWizardMaxStep((max) => Math.max(max, step));
  }

  function resetUploadWizard(step = 1) {
    setUploadWizardStep(step);
    setWizardMaxStep(step);
  }

  const resolveManuscript = useCallback((title, documentId) => {
    const list = scannedLibraryRef.current || [];
    const byId = documentId ? list.find((m) => m.id === documentId) : null;
    if (byId) return byId;
    const key = normalizeTitle(title);
    if (!key) return null;
    return list.find((m) => normalizeTitle(m.title) === key) || null;
  }, []);

  const currentVersionRef = useRef(null);
  currentVersionRef.current = currentVersion;
  const mechanicsRef = useRef(mechanics);
  mechanicsRef.current = mechanics;
  const selectedMechanicsIdRef = useRef(selectedMechanicsId);
  selectedMechanicsIdRef.current = selectedMechanicsId;

  const getActiveManuscript = useCallback(() => {
    const m = currentManuscriptRef.current;
    if (!m) return null;
    return { id: m.id, title: m.title };
  }, []);

  const getScanTarget = useCallback(async () => {
    const version = currentVersionRef.current;
    const manuscript = currentManuscriptRef.current;
    const { versionId, manuscriptId, ready } = scanTargetIds(version, manuscript);
    if (!ready) {
      throw new Error("Wait until the manuscript finishes uploading, then analyse.");
    }
    const mechanicsId = selectedMechanicsIdRef.current;
    const profile = mechanicsRef.current.find((item) => item.id === mechanicsId);
    const citationStyle = supportedCitationStyle(profile?.rules?.citation_style);
    const assistItems = Array.isArray(profile?.assist_items) ? profile.assist_items : [];
    return {
      manuscriptId,
      versionId,
      citationStyle,
      assistItems,
      assistExpected: assistItems.length > 0,
      pageCount: version?.page_count,
      versionNumber: version?.version_number,
      cloudinaryUrl: version?.cloudinary_url || "",
      documentPreview: version?.parsed_data || version?.preview || null,
      sourceFilename: version?.source_filename || version?.filename || "",
    };
  }, []);

  const scanFlow = useScanFlow({
    mechanicsId: selectedMechanicsId,
    resolveManuscript,
    getActiveManuscript,
    getScanTarget,
    tier: String(subscription?.tier || "free").toLowerCase(),
  });
  const scanFlowRef = useRef(scanFlow);
  scanFlowRef.current = scanFlow;

  function persistNotifications(next) {
    setNotifications(next);
    void saveNotifications(next, user?.uid);
  }

  function appendNotifications(entries) {
    const list = Array.isArray(entries) ? entries : entries ? [entries] : [];
    if (!list.length) return;
    let next = notificationsRef.current;
    for (const entry of list) {
      if (!entry) continue;
      next = pushNotificationEntry(next, entry);
    }
    if (next !== notificationsRef.current) persistNotifications(next);
  }

  function cancelManuscriptUpload() {
    uploadSessionRef.current += 1;
    setUploadCancelKey((key) => key + 1);
    setFileDetailsNotice("");
    setManuscriptReady(false);
    setCurrentVersion(null);
    scanFlow.selectFile(null);
    setError("");
    setCurrentManuscript((m) => {
      if (!m?.id) return null;
      const inLibrary = scannedLibraryRef.current.some((item) => item.id === m.id);
      return inLibrary ? m : null;
    });
    setUploadWizardStep(2);
    setWizardMaxStep((max) => Math.min(max, 2));
  }

  function handleBackToDashboard() {
    setManuscriptReady(false);
    setFileDetailsNotice("");
    setCurrentVersion(null);
    resetUploadWizard(1);
    scanFlow.backToDashboard();
  }

  useEffect(() => {
    let cancelled = false;
    let unsubscribe = () => {};

    if (!auth) {
      setAuthReady(true);
      return undefined;
    }

    (async () => {
      try {
        await enforceAuthSession(auth);
      } catch {
        // Fall through to auth listener.
      }
      if (cancelled) return;
      unsubscribe = onAuthStateChanged(auth, (next) => {
        if (cancelled) return;
        setUser(next);
        authUidRef.current = next?.uid || "";
        setAuthReady(true);
        if (next?.uid) {
          const uid = next.uid;
          void readCachedSubscription(uid).then((cached) => {
            if (cancelled || !cached) return;
            if (authUidRef.current !== uid) return;
            if (subscriptionLoadedRef.current === uid) return;
            // Seed cache without a ticket so a live API reply can still replace it.
            subscriptionRef.current = cached;
            setSubscription(cached);
          });
        }
      });
    })();

    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const loaded = await loadScannedManuscripts(user?.uid);
      if (cancelled) return;
      scannedLibraryRef.current = loaded;
      setScannedLibrary(loaded);
      setLibraryUid(user?.uid || "");
      if (loaded.length) await saveScannedManuscripts(loaded, user?.uid);
      lastSavedScanKey.current = "";
      const notes = await loadNotifications(user?.uid);
      if (!cancelled) setNotifications(notes);
      // Show last-known Saved Mechanics immediately - never flash empty while the API loads.
      const cachedMechanics = await loadCachedMechanics(user?.uid);
      if (cancelled || !cachedMechanics.length) return;
      setMechanics(cachedMechanics);
      setSelectedMechanicsId((current) =>
        current && cachedMechanics.some((item) => item.id === current)
          ? current
          : cachedMechanics[0]?.id || ""
      );
    })();
    return () => {
      cancelled = true;
    };
  }, [user?.uid]);

  // Refresh scan allowance as soon as a live scan finishes (stage "done"), not only
  // after the analyzing animation advances to results — otherwise Free remaining lags.
  const countedScanRef = useRef("");
  useEffect(() => {
    if (!user) return undefined;
    const stage = String(scanFlow.analyzeProgress?.stage || "").toLowerCase();
    const liveDone =
      Boolean(scanFlow.result) && stage === "done" && scanFlow.step === "analyzing";
    const onResults = scanFlow.step === "summary" || scanFlow.step === "results";
    if (!liveDone && !onResults) return undefined;

    const scanKey =
      String(scanFlow.result?.scanId || scanFlow.result?.id || scanFlow.result?.documentId || "") +
      ":" +
      String(scanFlow.result?.versionId || scanFlow.versionNumber || "");

    if (liveDone && scanKey && scanKey !== countedScanRef.current) {
      countedScanRef.current = scanKey;
      const optimistic = applySuccessfulScanUsage(subscriptionRef.current);
      if (optimistic) {
        storeSubscription(optimistic, nextSubscriptionTicket(), { allowUsageBump: true });
      }
    }

    let cancelled = false;
    const ticket = nextSubscriptionTicket();
    getSubscription()
      .then((next) => {
        if (!cancelled) storeSubscription(next, ticket);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [
    scanFlow.step,
    scanFlow.result,
    scanFlow.analyzeProgress?.stage,
    scanFlow.versionNumber,
    user,
    nextSubscriptionTicket,
    storeSubscription,
  ]);

  useEffect(() => {
    // Only a fresh scan is saved; reopening a stored result must not add a version.
    if (!scanFlow.persistScan) return;
    // Saving before the stored library loads would overwrite it with this scan alone.
    if (libraryUid !== (user?.uid || "")) return;
    if (!scanFlow.result || !["summary", "results"].includes(scanFlow.step)) return;
    const key = `${scanFlow.result.documentId}|${scanFlow.versionNumber}|${scanFlow.result.scannedAt || ""}`;
    if (lastSavedScanKey.current === key) return;
    lastSavedScanKey.current = key;
    setScannedLibrary((prev) => {
      const next = upsertFromScanResult(prev, scanFlow.result, scanFlow.versionNumber);
      void saveScannedManuscripts(next, user?.uid);
      return next;
    });
    appendNotifications(notificationFromScan(scanFlow.result, scanFlow.versionNumber));
  }, [scanFlow.step, scanFlow.result, scanFlow.versionNumber, scanFlow.persistScan, user?.uid, libraryUid]);

  // Ensure the API has a database profile the first time it is requested.
  // creates their database profile the first time it is requested.
  useEffect(() => {
    if (!user?.uid) return;
    getProfile().catch(() => {});
  }, [user?.uid]);

  const loadDashboard = useCallback(async (opts) => {
    if (!auth?.currentUser) return;
    const silent = opts?.silent === true;
    const uid = auth.currentUser.uid;
    if (!silent) {
      setLoading(true);
      setError("");
    }
    try {
      // Mirror web: retry when local caches were wiped and the first reply is empty/cold.
      const maxAttempts = silent ? 1 : 3;
      let mechanicsResult;
      let manuscriptsResult;
      let subscriptionResult;
      let scansResult;
      let subscriptionTicket = nextSubscriptionTicket();
      let mechanicsChange = mechanicsChangeRef.current;

      for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
        subscriptionTicket = nextSubscriptionTicket();
        mechanicsChange = mechanicsChangeRef.current;
        // A failure on one resource must not wipe the others that loaded.
        [mechanicsResult, manuscriptsResult, subscriptionResult, scansResult] =
          await Promise.allSettled([listMechanics(), listManuscripts(), getSubscription(), listScans()]);

        if (attempt >= maxAttempts) break;

        const mechItems =
          mechanicsResult.status === "fulfilled"
            ? itemsFrom(mechanicsResult.value, "mechanics")
            : [];
        const scanItems =
          scansResult.status === "fulfilled" ? itemsFrom(scansResult.value, "items") : [];
        const gotAnyRows = mechItems.length > 0 || scanItems.length > 0;
        const localMechEmpty = (await loadCachedMechanics(uid)).length === 0;
        const localLibEmpty =
          !(scannedLibraryRef.current || []).length &&
          (await loadScannedManuscripts(uid)).length === 0;
        const localSubEmpty = !subscriptionRef.current;
        const wipedLocal = localMechEmpty && localLibEmpty && localSubEmpty;
        const transientFail = [
          mechanicsResult,
          manuscriptsResult,
          subscriptionResult,
          scansResult,
        ].some((result) => {
          if (result.status !== "rejected") return false;
          const status = result.reason?.status;
          return status === 0 || status === 502 || status === 503 || status === 504;
        });
        const suspiciousEmpty = wipedLocal && !gotAnyRows;

        if (!transientFail && !suspiciousEmpty) break;
        await new Promise((resolve) => setTimeout(resolve, 750 * attempt));
      }

      if (scansResult.status === "fulfilled") {
        const dismissed = await loadDismissedScanIds(uid);
        const { items, changed } = mergeServerScans(
          scannedLibraryRef.current,
          itemsFrom(scansResult.value, "items"),
          dismissed,
          scansResult.value?.deleted
        );
        if (changed) {
          scannedLibraryRef.current = items;
          setScannedLibrary(items);
          void saveScannedManuscripts(items, uid);
        }
      }

      const failures = [];
      // Formats changed on screen while this load was in flight; the on-screen list is newer.
      const mechanicsStale = mechanicsChange !== mechanicsChangeRef.current;
      if (mechanicsResult.status === "fulfilled" && !mechanicsStale) {
        // Empty API replies during warm-up must not clear Saved Mechanics.
        applyMechanicsList(itemsFrom(mechanicsResult.value, "mechanics"), {
          allowEmpty: false,
        });
      } else if (mechanicsResult.status === "rejected") {
        failures.push(mechanicsResult.reason?.message || "Could not load format mechanics.");
      }
      if (manuscriptsResult.status === "fulfilled") {
        setManuscripts(itemsFrom(manuscriptsResult.value, "manuscripts"));
      } else {
        failures.push(manuscriptsResult.reason?.message || "Could not load manuscripts.");
      }
      if (subscriptionResult.status === "fulfilled") {
        storeSubscription(subscriptionResult.value, subscriptionTicket);
      } else {
        failures.push(subscriptionResult.reason?.message || "Could not load subscription.");
      }
      const authFailure = [mechanicsResult, manuscriptsResult, subscriptionResult, scansResult].find(
        (result) => result.status === "rejected" && isInvalidAuthTokenError(result.reason)
      );
      if (authFailure) {
        await signOutUser(auth);
        if (!silent) {
          setError(
            authFailure.reason?.message ||
              "Your session is out of date. Sign in again with the same account you use on the web."
          );
        }
      } else if (failures.length && !silent) {
        setError(failures[0]);
      }
    } finally {
      if (!silent) setLoading(false);
    }
  }, [nextSubscriptionTicket, storeSubscription, applyMechanicsList]);

  const refreshSubscription = useCallback(async () => {
    if (!auth?.currentUser) return null;
    try {
      const ticket = nextSubscriptionTicket();
      const data = await getSubscription();
      storeSubscription(data, ticket);
      return data;
    } catch {
      return null;
    }
  }, [nextSubscriptionTicket, storeSubscription]);

  /** Use a subscription snapshot returned by the API (cancel, confirm, switch) right away. */
  function applySubscription(next, opts = {}) {
    if (!storeSubscription(next, undefined, opts)) return;
    const note = notificationFromSubscription(next);
    if (note) appendNotifications(note);
  }

  // Wait for the device library so server scans merge into it rather than being overwritten.
  useEffect(() => {
    if (user) {
      if (libraryUid === user.uid) loadDashboard();
    } else {
      subscriptionLoadedRef.current = "";
      subscriptionAppliedRef.current = ++subscriptionTicketRef.current;
      subscriptionRef.current = null;
      setMechanics([]);
      setManuscripts([]);
      setSubscription(null);
      setCurrentManuscript(null);
      setCurrentVersion(null);
      setSelectedMechanicsId("");
      setScannedLibrary([]);
      setNotifications([]);
      setManuscriptReady(false);
      setFileDetailsNotice("");
      setUpgradeMessage("");
      resetUploadWizard(1);
      // The next account on this device must not inherit (or save) this user's scan.
      scanFlow.backToDashboard();
    }
  }, [user, libraryUid, loadDashboard]);

  // Pick up formats, versions, scan counts and plan changes made on another device:
  // on returning to the app and every 30 seconds while it is open.
  useEffect(() => {
    if (!user?.uid || libraryUid !== user.uid) return undefined;
    const refresh = () => {
      if (AppState.currentState !== "active" || silentLoadRef.current) return;
      silentLoadRef.current = loadDashboard({ silent: true })
        .catch(() => {})
        .finally(() => {
          silentLoadRef.current = null;
        });
    };
    const listener = AppState.addEventListener("change", (state) => {
      if (state === "active") refresh();
    });
    const timer = setInterval(refresh, 30000);
    return () => {
      clearInterval(timer);
      listener.remove();
    };
  }, [user?.uid, libraryUid, loadDashboard]);

  function handleGateError(err) {
    if (err?.code === "upgrade_required" || err?.detail?.code === "upgrade_required") {
      setUpgradeMessage(err.message);
      return true;
    }
    return false;
  }

  async function onExtractMechanics(fileAsset) {
    setError("");
    return extractMechanics({
      uri: fileAsset.uri,
      name: fileAsset.name,
      mimeType: fileAsset.mimeType,
    });
  }

  async function onSaveMechanicsProfile(payload) {
    setMechanicsBusy(true);
    setError("");
    try {
      const created = await saveMechanicsProfile({
        name: payload.name,
        rules: payload.rules,
        sourceFilename: payload.source_filename || payload.sourceFilename,
        fileType: payload.file_type || payload.fileType,
        extractedText: payload.extracted_text || payload.extractedText,
        ignoredFields: payload.ignored_fields || payload.ignoredFields,
        assistItems: payload.assist_items || payload.assistItems,
      });
      mechanicsChangeRef.current += 1;
      const savedProfile = created?.id
        ? {
            ...created,
            rules: created.rules || payload.rules || {},
            ignored_fields: Array.isArray(created.ignored_fields)
              ? created.ignored_fields
              : Array.isArray(payload.ignored_fields)
                ? payload.ignored_fields
                : Array.isArray(payload.ignoredFields)
                  ? payload.ignoredFields
                  : [],
          }
        : null;
      if (savedProfile?.id) {
        setMechanics((current) => {
          const next = [savedProfile, ...current.filter((item) => item.id !== savedProfile.id)];
          const uid = auth?.currentUser?.uid;
          if (uid) void saveCachedMechanics(next, uid);
          return next;
        });
        setSelectedMechanicsId(savedProfile.id);
      }
      try {
        const data = await listMechanics();
        const listed = withoutDeletedMechanics(itemsFrom(data, "mechanics"));
        const merged = savedProfile?.id
          ? [savedProfile, ...listed.filter((item) => item.id !== savedProfile.id)]
          : listed;
        applyMechanicsList(merged, { allowEmpty: false, preferId: savedProfile?.id || "" });
      } catch {
        // The saved format is already on screen; the next refresh brings the full list.
      }
      return true;
    } catch (err) {
      throw err;
    } finally {
      setMechanicsBusy(false);
    }
  }

  async function onPreviewManuscript(fileAsset) {
    setError("");
    return previewManuscript({
      uri: fileAsset.uri,
      name: fileAsset.name,
      mimeType: fileAsset.mimeType,
    });
  }

  async function onMechanicsUpdateProfile(mechanicsId, payload, { quiet = false } = {}) {
    if (!quiet) setMechanicsBusy(true);
    if (!quiet) setError("");
    try {
      const updated = await updateMechanicsProfile(mechanicsId, {
        name: payload.name,
        rules: payload.rules,
        ignoredFields: payload.ignored_fields || payload.ignoredFields,
      });
      mechanicsChangeRef.current += 1;
      setMechanics((current) => {
        const next = current.map((item) => {
          if (item.id !== mechanicsId) return item;
          return {
            ...item,
            ...updated,
            rules: updated?.rules != null ? updated.rules : payload.rules || {},
            ignored_fields: Array.isArray(updated?.ignored_fields)
              ? updated.ignored_fields
              : Array.isArray(payload.ignored_fields)
                ? payload.ignored_fields
                : Array.isArray(payload.ignoredFields)
                  ? payload.ignoredFields
                  : [],
          };
        });
        const uid = auth?.currentUser?.uid;
        if (uid) void saveCachedMechanics(next, uid);
        return next;
      });
      setSelectedMechanicsId(mechanicsId);
      return true;
    } finally {
      if (!quiet) setMechanicsBusy(false);
    }
  }

  async function onMechanicsRename(mechanicsId, name) {
    setMechanicsBusy(true);
    setError("");
    try {
      const updated = await renameMechanicsRequest(mechanicsId, name);
      mechanicsChangeRef.current += 1;
      setMechanics((current) => {
        const next = current.map((item) => (item.id === mechanicsId ? updated : item));
        const uid = auth?.currentUser?.uid;
        if (uid) void saveCachedMechanics(next, uid);
        return next;
      });
      return true;
    } catch (err) {
      setError(err.message);
      return false;
    } finally {
      setMechanicsBusy(false);
    }
  }

  async function onMechanicsDelete(mechanicsId) {
    setMechanicsBusy(true);
    setError("");
    try {
      try {
        await deleteMechanicsRequest(mechanicsId);
      } catch (err) {
        // 404 means it is already gone on the server (e.g. deleted on another device).
        if (err?.status !== 404) throw err;
      }
      deletedMechanicsRef.current.add(mechanicsId);
      mechanicsChangeRef.current += 1;
      const remainingItems = mechanics.filter((item) => item.id !== mechanicsId);
      applyMechanicsList(remainingItems, {
        allowEmpty: true,
        preferId: selectedMechanicsId === mechanicsId ? "" : selectedMechanicsId,
      });
      if (selectedMechanicsId === mechanicsId) {
        setCurrentVersion(null);
        setCurrentManuscript(null);
      }
      return true;
    } catch (err) {
      setError(err.message);
      return false;
    } finally {
      setMechanicsBusy(false);
    }
  }

  function selectUploadTarget(id) {
    if (!id) {
      setCurrentManuscript(null);
      return;
    }
    const m = scannedLibraryRef.current.find((item) => item.id === id);
    if (m) setCurrentManuscript({ id: m.id, title: m.title });
  }

  const updateScannedLibrary = useCallback(
    (next) => {
      const previous = scannedLibraryRef.current;
      const kept = new Set(next.flatMap((m) => (m.versions || []).map(versionScanId)));
      void dismissScanIds(
        previous
          .flatMap((m) => (m.versions || []).map(versionScanId))
          .filter((id) => id && !kept.has(id)),
        user?.uid
      );
      scannedLibraryRef.current = next;
      setScannedLibrary(next);
      void saveScannedManuscripts(next, user?.uid);
      const current = currentManuscriptRef.current;
      const sameManuscript = (m) =>
        m.id === current?.id || (current?.title && normalizeTitle(m.title) === normalizeTitle(current.title));
      const before = previous.find(sameManuscript);
      const after = next.find(sameManuscript);
      if (before && (after?.versions?.length || 0) < (before.versions?.length || 0)) {
        const latest = after ? latestVersion(after) : null;
        const flow = scanFlowRef.current;
        const viewingThis =
          flow?.result && (flow.result.documentId === before.id || flow.result.documentId === after?.id);
        const onVersionScreen = ["summary", "documentTrace", "results"].includes(flow?.step);
        if (!latest) {
          setCurrentVersion(null);
          setManuscriptReady(false);
          setFileDetailsNotice("");
          setUploadWizardStep(1);
          setWizardMaxStep(1);
          if (viewingThis && onVersionScreen) flow.backToDashboard();
        } else {
          setCurrentVersion((ver) => (ver ? { ...ver, version_number: latest.versionNumber } : ver));
          if (viewingThis && onVersionScreen) {
            const saved = versionToScanResult(after, latest);
            if (saved) flow.showSavedResult(saved, latest.versionNumber);
          }
        }
      }
      setCurrentManuscript((open) => {
        if (open?.id && !next.some((m) => m.id === open.id)) {
          setCurrentVersion(null);
          setManuscriptReady(false);
          setFileDetailsNotice("");
          setUploadWizardStep(1);
          setWizardMaxStep(1);
          return null;
        }
        return open;
      });
    },
    [user?.uid]
  );

  async function deleteManuscriptPermanently(manuscript) {
    const title = manuscript?.title || "";
    const titleKey = normalizeTitle(title);
    await deleteManuscriptRequest({
      manuscriptId: manuscript?.serverManuscriptId || manuscript?.id,
      title,
    });
    setManuscripts((list) =>
      list.filter(
        (item) =>
          item.id !== manuscript?.id &&
          item.id !== manuscript?.serverManuscriptId &&
          normalizeTitle(item.title) !== titleKey
      )
    );
    updateScannedLibrary(
      scannedLibraryRef.current.filter(
        (item) => item.id !== manuscript?.id && normalizeTitle(item.title) !== titleKey
      )
    );
  }

  // Stored versions can be trimmed or server-only; fetch the full scan when opened.
  async function resolveSavedResult(manuscript, version) {
    if (!version) return null;
    const scanId = versionScanId(version);
    if ((version.scanResult && !version.trimmed) || !isServerId(scanId)) {
      return versionToScanResult(manuscript, version);
    }
    try {
      const scan = await getComplianceScan(scanId);
      const full = mapComplianceScanToResult(scan, {
        documentId: manuscript?.id,
        documentTitle: manuscript?.title,
        citationStyle: manuscript?.citationStyle,
        versionId: version.versionId || version.scanResult?.versionId,
        documentName: version.scanResult?.documentName,
        cloudinaryUrl: version.scanResult?.cloudinaryUrl,
      });
      const next = attachScanResult(scannedLibraryRef.current, manuscript.id, version.id, full);
      scannedLibraryRef.current = next;
      setScannedLibrary(next);
      void saveScannedManuscripts(next, user?.uid);
      const updated = next.find((m) => m.id === manuscript.id);
      const updatedVersion = updated?.versions?.find((v) => v.id === version.id);
      return versionToScanResult(updated || manuscript, updatedVersion || version);
    } catch (err) {
      const missing = err?.status === 404 || /not found/i.test(String(err?.message || ""));
      if (missing && isServerId(scanId)) {
        void dismissScanIds([scanId], user?.uid);
        const next = removeManuscriptVersion(scannedLibraryRef.current, manuscript.id, version.id);
        scannedLibraryRef.current = next;
        setScannedLibrary(next);
        void saveScannedManuscripts(next, user?.uid);
        return null;
      }
      return versionToScanResult(manuscript, version);
    }
  }

  /** Show a stored version on the Results screen; backfills the document URL for tracing. */
  async function openSavedResult(manuscript, version) {
    const saved = await resolveSavedResult(manuscript, version);
    if (!saved) return false;
    scanFlow.showSavedResult(saved, version?.versionNumber);
    if (saved.cloudinaryUrl || !isServerId(saved.scanId)) return true;
    getScanDocument(saved.scanId)
      .then((doc) => {
        const url = String(doc?.cloudinary_url || "").trim();
        if (!url) return;
        const patch = {
          cloudinaryUrl: url,
          documentName: saved.documentName || doc?.source_filename || "",
          versionId: saved.versionId || doc?.manuscript_version_id || "",
        };
        scanFlow.patchResult(patch);
        updateScannedLibrary(
          scannedLibraryRef.current.map((m) =>
            m.id !== manuscript.id
              ? m
              : {
                  ...m,
                  versions: (m.versions || []).map((v) =>
                    v.id === version.id && v.scanResult
                      ? { ...v, scanResult: { ...v.scanResult, ...patch } }
                      : v
                  ),
                }
          )
        );
      })
      .catch(() => {});
    return true;
  }

  async function onManuscriptUpload({ file, title, manuscriptId }) {
    setError("");

    const resolvedTitle = (title || file.name.replace(/\.(pdf|docx)$/i, "")).trim();
    if (!resolvedTitle) {
      setError("Enter a manuscript title.");
      return false;
    }
    if (!selectedMechanicsId) {
      setError("Select a format mechanics profile before uploading a manuscript.");
      return false;
    }

    if (!manuscriptId) {
      const takenInLibrary = scannedLibraryRef.current.some(
        (m) => normalizeTitle(m.title) === normalizeTitle(resolvedTitle)
      );
      if (takenInLibrary) {
        setError("A manuscript with this title already exists. Choose a unique title.");
        return false;
      }
    }

    setManuscriptBusy(true);
    const sessionId = ++uploadSessionRef.current;

    const libraryEntry = manuscriptId
      ? scannedLibraryRef.current.find((m) => m.id === manuscriptId)
      : null;
    const nextVersionNumber = libraryEntry
      ? Math.max(0, ...(libraryEntry.versions || []).map((v) => Number(v.versionNumber) || 0)) + 1
      : 1;

    const resolveApiManuscriptId = () => {
      if (isServerId(libraryEntry?.serverManuscriptId)) return libraryEntry.serverManuscriptId;
      if (isServerId(manuscriptId)) return manuscriptId;
      const titleKey = normalizeTitle(resolvedTitle);
      const fromApi = manuscriptsRef.current.find(
        (m) => normalizeTitle(m.title) === titleKey && isServerId(m.id)
      );
      return fromApi?.id || "";
    };

    try {
      let apiManuscriptId = resolveApiManuscriptId();
      let created;
      try {
        created = await uploadManuscriptVersion({
          file,
          title: resolvedTitle,
          manuscriptId: apiManuscriptId || undefined,
          mechanicsId: selectedMechanicsId,
        });
      } catch (firstErr) {
        const missingParent =
          firstErr?.status === 404 &&
          apiManuscriptId &&
          /manuscript was not found/i.test(firstErr?.message || "");
        const isConflict =
          firstErr?.status === 409 || /already exists/i.test(firstErr?.message || "");
        if (missingParent) {
          created = await uploadManuscriptVersion({
            file,
            title: resolvedTitle,
            mechanicsId: selectedMechanicsId,
          });
        } else if (isConflict && manuscriptId) {
          const fromApi = await listManuscripts().catch(() => null);
          const apiList = itemsFrom(fromApi, "manuscripts");
          if (apiList.length) setManuscripts(apiList);
          const matched = apiList.find(
            (m) => normalizeTitle(m.title) === normalizeTitle(resolvedTitle) && isServerId(m.id)
          );
          if (!matched?.id) throw firstErr;
          created = await uploadManuscriptVersion({
            file,
            title: resolvedTitle,
            manuscriptId: matched.id,
            mechanicsId: selectedMechanicsId,
          });
        } else {
          throw firstErr;
        }
      }

      if (uploadSessionRef.current !== sessionId) return false;

      const version = created.version || {};
      const resolvedManuscriptId =
        version.manuscript_id ||
        created.manuscript_id ||
        created.created_manuscript?.id ||
        apiManuscriptId;
      if (!isServerId(version.id) || !isServerId(resolvedManuscriptId)) {
        throw new Error("The server did not return a saved manuscript. Please upload again.");
      }

      scanFlow.selectFile(file);
      setCurrentManuscript({
        id: manuscriptId || resolvedManuscriptId,
        title: resolvedTitle,
        serverManuscriptId: resolvedManuscriptId,
      });
      setCurrentVersion({
        ...version,
        manuscript_id: resolvedManuscriptId,
        version_number: version.version_number || nextVersionNumber,
        source_filename: version.source_filename || file.name,
        filename: file.name,
      });
      if (manuscriptId) {
        setScannedLibrary((prev) => {
          const next = prev.map((m) =>
            m.id === manuscriptId || normalizeTitle(m.title) === normalizeTitle(resolvedTitle)
              ? { ...m, serverManuscriptId: resolvedManuscriptId }
              : m
          );
          void saveScannedManuscripts(next, user?.uid);
          return next;
        });
      }
      const data = await listManuscripts();
      if (uploadSessionRef.current !== sessionId) return false;
      setManuscripts(itemsFrom(data, "manuscripts"));
      setManuscriptReady(true);
      advanceUploadWizard(3);
      setFileDetailsNotice("Manuscript uploaded completely and ready to scan.");
      appendNotifications(notificationFromUpload(resolvedTitle, version.version_number || nextVersionNumber));
      return true;
    } catch (err) {
      if (uploadSessionRef.current !== sessionId) return false;
      if (handleGateError(err)) return false;
      setError(err.message || "Could not upload the manuscript. Please try again.");
      setManuscriptReady(false);
      setFileDetailsNotice("");
      setCurrentVersion(null);
      scanFlow.selectFile(null);
      return false;
    } finally {
      if (uploadSessionRef.current === sessionId) setManuscriptBusy(false);
    }
  }

  const uploadTargets = useMemo(
    () =>
      scannedLibrary.map((m) => {
        const versions = Array.isArray(m.versions) ? m.versions : [];
        const maxVer = versions.reduce(
          (max, v) => Math.max(max, Number(v.versionNumber) || 0),
          0
        );
        return {
          id: m.id,
          title: m.title,
          version_count: versions.length,
          current_version_number: maxVer,
          versions,
        };
      }),
    [scannedLibrary]
  );

  const tier = String(subscription?.tier || "free").toLowerCase();
  const {
    used,
    limit,
    remaining,
  } = scanAllowance(subscription, tier);
  const notificationUnread = useMemo(() => unreadCount(notifications), [notifications]);

  const value = useMemo(
    () => ({
      user,
      authReady,
      mechanics,
      selectedMechanicsId,
      setSelectedMechanicsId: (id) => {
        setSelectedMechanicsId(id);
        setCurrentVersion(null);
      },
      manuscripts,
      currentManuscript,
      setCurrentManuscript,
      currentVersion,
      subscription,
      error,
      setError,
      loading,
      mechanicsBusy,
      manuscriptBusy,
      upgradeMessage,
      setUpgradeMessage,
      notifications,
      setNotifications,
      notificationUnread,
      markNotificationsAllRead: () => persistNotifications(markAllReadEntries(notificationsRef.current)),
      markNotificationRead: (id) =>
        persistNotifications(markOneReadEntries(notificationsRef.current, id)),
      deleteNotification: (id) =>
        persistNotifications(removeNotificationEntry(notificationsRef.current, id)),
      tier,
      used,
      limit,
      remaining,
      loadDashboard,
      refreshSubscription,
      applySubscription,
      scannedLibrary,
      updateScannedLibrary,
      deleteManuscriptPermanently,
      openSavedResult,
      resolveSavedResult,
      uploadTargets,
      selectUploadTarget,
      uploadWizardStep,
      wizardMaxStep,
      advanceUploadWizard,
      goToUploadWizardStep,
      resetUploadWizard,
      manuscriptReady,
      setManuscriptReady,
      fileDetailsNotice,
      setFileDetailsNotice,
      uploadCancelKey,
      cancelManuscriptUpload,
      handleBackToDashboard,
      onExtractMechanics,
      onSaveMechanicsProfile,
      onMechanicsUpdateProfile,
      onPreviewManuscript,
      onMechanicsRename,
      onMechanicsDelete,
      onManuscriptUpload,
      scanFlow,
    }),
    [
      user,
      authReady,
      mechanics,
      selectedMechanicsId,
      manuscripts,
      currentManuscript,
      currentVersion,
      subscription,
      error,
      loading,
      mechanicsBusy,
      manuscriptBusy,
      upgradeMessage,
      notifications,
      notificationUnread,
      tier,
      used,
      limit,
      remaining,
      loadDashboard,
      refreshSubscription,
      scannedLibrary,
      updateScannedLibrary,
      uploadTargets,
      uploadWizardStep,
      wizardMaxStep,
      manuscriptReady,
      fileDetailsNotice,
      uploadCancelKey,
      scanFlow,
    ]
  );

  return <AppDataContext.Provider value={value}>{children}</AppDataContext.Provider>;
}

export function useAppData() {
  const ctx = useContext(AppDataContext);
  if (!ctx) throw new Error("useAppData must be used within AppDataProvider");
  return ctx;
}

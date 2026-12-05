import { useEffect, useRef, useState } from "react";
import { Modal, Pressable, StyleSheet, Text, useWindowDimensions, View } from "react-native";
import { useNavigation } from "@react-navigation/native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAppData } from "../../context/AppDataContext";
import { auth } from "../../firebase";
import { signOutUser } from "../../services/auth";
import { colors } from "../../theme";
import { planName } from "../../lib/plans";
import BackToDashboardButton from "../ui/BackToDashboardButton";
import ConfirmDialog from "../ui/ConfirmDialog";
import Sidebar from "./Sidebar";
import NotificationsPanel from "./NotificationsPanel";
import { BellIcon, MenuIcon } from "./icons";

/** Extra gap below the bell so the panel sits under the icon. */
const NOTIF_PANEL_GAP = 14;

/**
 * Dashboard chrome shared by the main screens: the header (menu toggle, plan
 * summary, notifications) and the slide-in sidebar.
 */
export default function AppShell({ active, breadcrumb, title, onBack, backLabel, children }) {
  const navigation = useNavigation();
  const insets = useSafeAreaInsets();
  const { width: screenWidth, height: screenHeight } = useWindowDimensions();
  const [menuOpen, setMenuOpen] = useState(false);
  const [notificationsAnchor, setNotificationsAnchor] = useState(null);
  const [leaveAnalyzingConfirm, setLeaveAnalyzingConfirm] = useState(null);
  const [logoutConfirmOpen, setLogoutConfirmOpen] = useState(false);
  const bellRef = useRef(null);
  const {
    subscription,
    tier,
    remaining,
    limit,
    allowanceWindow,
    notifications,
    notificationUnread,
    markNotificationsAllRead,
    markNotificationRead,
    deleteNotification,
    handleBackToDashboard,
    scanFlow,
    uploadWizardStep,
    manuscriptReady,
    currentVersion,
    resetUploadWizard,
  } = useAppData();

  const isAnalyzing = scanFlow?.step === "analyzing";

  useEffect(() => {
    if (!isAnalyzing) setLeaveAnalyzingConfirm(null);
  }, [isAnalyzing]);

  function requestLeaveWhileAnalyzing(next) {
    if (typeof next !== "function") return;
    if (!isAnalyzing) {
      next();
      return;
    }
    setMenuOpen(false);
    setLeaveAnalyzingConfirm({ run: next });
  }

  function stayOnAnalyzing() {
    setLeaveAnalyzingConfirm(null);
  }

  function confirmStopAnalyzing() {
    const pending = leaveAnalyzingConfirm?.run;
    setLeaveAnalyzingConfirm(null);
    if (scanFlow?.step === "analyzing") {
      handleBackToDashboard();
    }
    pending?.();
  }

  function requestSignOut() {
    setMenuOpen(false);
    setLogoutConfirmOpen(true);
  }

  function confirmLogOut() {
    setLogoutConfirmOpen(false);
    requestLeaveWhileAnalyzing(() => signOutUser(auth));
  }

  const unreadLabel = notificationUnread > 9 ? "9+" : String(notificationUnread);
  const showHeading = Boolean(title);
  const notificationsOpen = Boolean(notificationsAnchor);
  const panelWidth = Math.min(384, screenWidth - 24);
  const panelTop = notificationsAnchor?.top ?? insets.top + 60 + NOTIF_PANEL_GAP;
  const bellFrame = notificationsAnchor?.bell;
  const listMaxHeight = Math.max(
    160,
    Math.min(512, screenHeight * 0.7, screenHeight - panelTop - insets.bottom - 150)
  );

  function closeNotifications() {
    setNotificationsAnchor(null);
  }

  function toggleNotifications() {
    if (notificationsOpen) {
      closeNotifications();
      return;
    }
    // Open immediately so a missed measureInWindow callback cannot block the panel.
    const fallbackTop = insets.top + 60 + NOTIF_PANEL_GAP;
    setNotificationsAnchor({ top: fallbackTop, bell: null });
    bellRef.current?.measureInWindow?.((x, y, w, h) => {
      if (!(Number.isFinite(y) && Number.isFinite(x) && w > 0 && h > 0)) return;
      setNotificationsAnchor({
        top: y + h + NOTIF_PANEL_GAP,
        bell: { x, y, width: w, height: h },
      });
    });
  }

  return (
    <View style={styles.root}>
      <View style={[styles.header, { paddingTop: insets.top + 12 }]}>
        <View style={styles.topRow}>
          <Pressable
            style={styles.menuBtn}
            onPress={() => setMenuOpen(true)}
            accessibilityLabel="Show sidebar"
            hitSlop={4}
          >
            <MenuIcon size={16} />
          </Pressable>

          <View style={styles.headerSpacer} />

          <View style={styles.planWrap}>
            <Text style={styles.plan} numberOfLines={1}>
              {subscription ? `${planName(tier)} plan` : "Loading plan…"}
            </Text>
            <Text style={styles.remaining} numberOfLines={2}>
              {subscription
                ? `${remaining} of ${limit} scans remaining this ${allowanceWindow || "month"}`
                : "Fetching your account…"}
            </Text>
          </View>

          <Pressable
            ref={bellRef}
            style={[styles.bellBtn, notificationsOpen && styles.bellBtnOpen]}
            onPress={toggleNotifications}
            accessibilityState={{ expanded: notificationsOpen }}
            accessibilityLabel={
              notificationsOpen
                ? "Close notifications"
                : notificationUnread
                  ? `Open notifications, ${notificationUnread} unread`
                  : "Open notifications"
            }
            hitSlop={4}
          >
            <BellIcon size={20} color={notificationsOpen ? "#d97706" : "#475569"} />
            {notificationUnread > 0 ? (
              <View style={styles.badge}>
                <Text style={styles.badgeText}>{unreadLabel}</Text>
              </View>
            ) : null}
          </Pressable>
        </View>

        {showHeading ? (
          <View style={styles.heading}>
            {breadcrumb ? <Text style={styles.breadcrumb}>{breadcrumb}</Text> : null}
            <Text style={styles.title}>{title}</Text>
            {onBack ? (
              <BackToDashboardButton
                onPress={onBack}
                label={backLabel || "Back to Dashboard"}
                style={styles.backBtn}
              />
            ) : null}
          </View>
        ) : null}
      </View>

      <View style={styles.body}>{children}</View>

      <Modal
        visible={notificationsOpen}
        transparent
        animationType="fade"
        onRequestClose={closeNotifications}
      >
        <View style={styles.notificationsModal} pointerEvents="box-none">
          <Pressable
            style={StyleSheet.absoluteFill}
            onPress={closeNotifications}
            accessibilityLabel="Close notifications"
          />
          <View style={[styles.popover, { top: panelTop, width: panelWidth }]}>
            <NotificationsPanel
              items={notifications}
              unread={notificationUnread}
              onMarkAllRead={markNotificationsAllRead}
              onMarkRead={markNotificationRead}
              onDelete={deleteNotification}
              maxListHeight={listMaxHeight}
            />
          </View>
          {bellFrame ? (
            <Pressable
              style={[
                styles.bellBtn,
                styles.bellBtnOpen,
                styles.bellBtnModal,
                {
                  left: bellFrame.x,
                  top: bellFrame.y,
                  width: bellFrame.width,
                  height: bellFrame.height,
                },
              ]}
              onPress={closeNotifications}
              accessibilityState={{ expanded: true }}
              accessibilityLabel="Close notifications"
              hitSlop={4}
            >
              <BellIcon size={20} color="#d97706" />
              {notificationUnread > 0 ? (
                <View style={styles.badge}>
                  <Text style={styles.badgeText}>{unreadLabel}</Text>
                </View>
              ) : null}
            </Pressable>
          ) : null}
        </View>
      </Modal>

      <Sidebar
        visible={menuOpen}
        active={active}
        onClose={() => setMenuOpen(false)}
        showComplianceResult={Boolean(scanFlow?.result)}
        onUpload={() => {
          requestLeaveWhileAnalyzing(() => {
            navigation.navigate("Upload", { face: "mechanics" });
          });
        }}
        onAnalyze={() => {
          requestLeaveWhileAnalyzing(() => {
            if (scanFlow.step !== "idle" && scanFlow.step !== "fileSelected") {
              navigation.navigate("Upload", { face: "analyze" });
              return;
            }
            if (uploadWizardStep === 3 && !(manuscriptReady && (currentVersion || scanFlow.file))) {
              resetUploadWizard(1);
            }
            navigation.navigate("Upload", { face: "analyze" });
          });
        }}
        onManuscripts={() => requestLeaveWhileAnalyzing(() => navigation.navigate("Library"))}
        onComplianceResult={() => {
          if (isAnalyzing && scanFlow?.result) {
            setLeaveAnalyzingConfirm(null);
            navigation.navigate("Results");
            return;
          }
          requestLeaveWhileAnalyzing(() => navigation.navigate("Results"));
        }}
        onAccount={() => requestLeaveWhileAnalyzing(() => navigation.navigate("Account"))}
        onSignOut={requestSignOut}
      />

      <ConfirmDialog
        open={logoutConfirmOpen}
        title="Log out"
        message="Are you sure you want to log out?"
        confirmLabel="Yes"
        cancelLabel="No"
        tone="danger"
        onCancel={() => setLogoutConfirmOpen(false)}
        onConfirm={confirmLogOut}
      />

      <ConfirmDialog
        open={Boolean(leaveAnalyzingConfirm)}
        title="Leave while analyzing?"
        message="Your document is still being checked. If you leave now, the analysis will stop and you will need to start it again from the beginning."
        confirmLabel="Stop analyzing"
        cancelLabel="Stay"
        tone="danger"
        onCancel={stayOnAnalyzing}
        onConfirm={confirmStopAnalyzing}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.pageBg },
  body: { flex: 1 },
  header: {
    backgroundColor: colors.card,
    borderBottomWidth: 1,
    borderBottomColor: colors.border,
    paddingHorizontal: 12,
    paddingBottom: 10,
  },
  topRow: { flexDirection: "row", alignItems: "center", gap: 8 },
  menuBtn: {
    width: 34,
    height: 34,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.white,
    alignItems: "center",
    justifyContent: "center",
    shadowColor: "#0f172a",
    shadowOpacity: 0.05,
    shadowRadius: 2,
    shadowOffset: { width: 0, height: 1 },
    elevation: 1,
  },
  headerSpacer: { flex: 1 },
  planWrap: { maxWidth: 150, alignItems: "flex-end" },
  plan: {
    fontSize: 11,
    fontWeight: "600",
    textTransform: "capitalize",
    color: "#334155",
    textAlign: "right",
  },
  remaining: { fontSize: 9, color: colors.muted, textAlign: "right" },
  bellBtn: {
    width: 34,
    height: 34,
    borderRadius: 17,
    backgroundColor: "#f1f5f9",
    alignItems: "center",
    justifyContent: "center",
  },
  bellBtnOpen: { backgroundColor: "#fef3c7" },
  bellBtnModal: {
    position: "absolute",
    zIndex: 40,
  },
  notificationsModal: {
    flex: 1,
  },
  popover: {
    position: "absolute",
    right: 12,
    borderRadius: 16,
    backgroundColor: colors.white,
    shadowColor: "#0f172a",
    shadowOpacity: 0.18,
    shadowRadius: 20,
    shadowOffset: { width: 0, height: 12 },
    elevation: 16,
  },
  badge: {
    position: "absolute",
    top: 0,
    right: 0,
    minWidth: 16,
    height: 16,
    borderRadius: 8,
    paddingHorizontal: 3,
    backgroundColor: "#f43f5e",
    borderWidth: 2,
    borderColor: colors.white,
    alignItems: "center",
    justifyContent: "center",
  },
  badgeText: { fontSize: 9, fontWeight: "700", color: colors.white },
  heading: { marginTop: 8 },
  breadcrumb: {
    fontSize: 9,
    fontWeight: "600",
    letterSpacing: 1,
    textTransform: "uppercase",
    color: colors.muted,
  },
  title: { marginTop: 2, fontSize: 18, fontWeight: "700", letterSpacing: -0.2, color: colors.text },
  backBtn: { marginTop: 4 },
});

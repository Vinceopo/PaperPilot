import { useCallback, useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  BackHandler,
  Platform,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { StatusBar } from "expo-status-bar";
import { WebView } from "react-native-webview";
import PrimaryButton from "./ui/PrimaryButton";
import { PaperPilotMark } from "./shell/PaperPilotLogo";
import { colors, spacing } from "../theme";

const DEFAULT_URL = "https://paperpilotphh.vercel.app";

const BRIDGE_JS = `
(function () {
  function send(type, detail) {
    try {
      if (window.ReactNativeWebView) {
        window.ReactNativeWebView.postMessage(
          JSON.stringify({ type: type, detail: detail || null })
        );
      }
    } catch (e) {}
  }
  window.addEventListener("offline", function () { send("offline"); });
  window.addEventListener("online", function () { send("online"); });
  true;
})();
`;

function normalizeUrl(value) {
  const raw = String(value || "").trim() || DEFAULT_URL;
  return raw.replace(/\/+$/, "");
}

async function probeReachable(url) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    await fetch(url, {
      method: "GET",
      cache: "no-store",
      signal: controller.signal,
      headers: { Accept: "text/html" },
    });
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Full-screen WebView shell that loads the live PaperPilot web app so the
 * Android APK inherits web fixes without a parallel native UI rewrite.
 */
export default function WebAppShell({ url = DEFAULT_URL }) {
  const webRef = useRef(null);
  const baseUrl = normalizeUrl(url);
  const [loading, setLoading] = useState(true);
  const [canGoBack, setCanGoBack] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [error, setError] = useState(null);

  const showError = useCallback((title, message) => {
    setError({ title, message });
    setLoading(false);
  }, []);

  const clearError = useCallback(() => setError(null), []);

  const retry = useCallback(async () => {
    clearError();
    setLoading(true);
    const ok = await probeReachable(baseUrl);
    if (!ok) {
      showError(
        "You're offline",
        "Check your connection, then try again. PaperPilot needs the internet to load."
      );
      return;
    }
    setReloadKey((n) => n + 1);
  }, [baseUrl, clearError, showError]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const ok = await probeReachable(baseUrl);
      if (cancelled) return;
      if (!ok) {
        showError(
          "You're offline",
          "Check your connection, then try again. PaperPilot needs the internet to load."
        );
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [baseUrl, showError, reloadKey]);

  useEffect(() => {
    if (Platform.OS !== "android") return undefined;
    const sub = BackHandler.addEventListener("hardwareBackPress", () => {
      if (error) return false;
      if (canGoBack && webRef.current) {
        webRef.current.goBack();
        return true;
      }
      return false;
    });
    return () => sub.remove();
  }, [canGoBack, error]);

  const onMessage = useCallback(
    (event) => {
      let payload = null;
      try {
        payload = JSON.parse(event?.nativeEvent?.data || "");
      } catch {
        return;
      }
      if (!payload?.type) return;
      if (payload.type === "offline") {
        showError(
          "You're offline",
          "Connection was lost. Reconnect and tap Try again."
        );
        return;
      }
      // online: keep the overlay until the user taps Try again (avoids a half-loaded flash).
    },
    [showError]
  );

  return (
    <SafeAreaView style={styles.root} edges={["top", "left", "right"]}>
      <StatusBar style="dark" />
      <View style={styles.frame}>
        <WebView
          key={reloadKey}
          ref={webRef}
          source={{ uri: baseUrl }}
          style={styles.webview}
          onLoadStart={() => {
            if (!error) setLoading(true);
          }}
          onLoadEnd={() => setLoading(false)}
          onLoadProgress={({ nativeEvent }) => {
            if (nativeEvent.progress >= 1) setLoading(false);
          }}
          onNavigationStateChange={(nav) => {
            setCanGoBack(Boolean(nav.canGoBack));
          }}
          onError={(synthetic) => {
            const desc = synthetic?.nativeEvent?.description || "Page failed to load.";
            showError("Couldn't load PaperPilot", desc);
          }}
          onHttpError={(synthetic) => {
            const status = synthetic?.nativeEvent?.statusCode;
            const failedUrl = String(synthetic?.nativeEvent?.url || "");
            // Ignore subresource failures; only surface main-document HTTP errors.
            const isMain =
              !failedUrl ||
              failedUrl === baseUrl ||
              failedUrl === `${baseUrl}/` ||
              failedUrl.startsWith(`${baseUrl}/?`) ||
              failedUrl.startsWith(`${baseUrl}/#`);
            if (!isMain || !(status >= 400)) return;
            showError(
              "Couldn't load PaperPilot",
              status >= 500
                ? "The server is temporarily unavailable. Please try again in a moment."
                : `The page returned an error (${status}). Please try again.`
            );
          }}
          onMessage={onMessage}
          injectedJavaScript={BRIDGE_JS}
          javaScriptEnabled
          domStorageEnabled
          sharedCookiesEnabled
          thirdPartyCookiesEnabled
          allowsBackForwardNavigationGestures
          setSupportMultipleWindows={false}
          startInLoadingState={false}
          pullToRefreshEnabled={Platform.OS === "android"}
          applicationNameForUserAgent="PaperPilotMobile"
          originWhitelist={["https://*", "http://*"]}
        />

        {loading && !error ? (
          <View style={styles.overlay} pointerEvents="none">
            <PaperPilotMark size={56} />
            <ActivityIndicator color={colors.accent} style={styles.spinner} />
            <Text style={styles.overlayTitle}>Loading PaperPilot…</Text>
          </View>
        ) : null}

        {error ? (
          <View style={styles.overlay}>
            <PaperPilotMark size={56} />
            <Text style={styles.overlayTitle}>{error.title}</Text>
            <Text style={styles.overlayBody}>{error.message}</Text>
            <PrimaryButton title="Try again" onPress={retry} style={styles.retry} />
          </View>
        ) : null}
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  root: {
    flex: 1,
    backgroundColor: colors.pageBg,
  },
  frame: {
    flex: 1,
    position: "relative",
  },
  webview: {
    flex: 1,
    backgroundColor: colors.pageBg,
  },
  overlay: {
    ...StyleSheet.absoluteFillObject,
    backgroundColor: colors.pageBg,
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: spacing.xxl,
    gap: spacing.sm,
  },
  spinner: {
    marginTop: spacing.md,
  },
  overlayTitle: {
    marginTop: spacing.md,
    fontSize: 18,
    fontWeight: "700",
    color: colors.text,
    textAlign: "center",
  },
  overlayBody: {
    fontSize: 14,
    lineHeight: 20,
    color: colors.slate,
    textAlign: "center",
    maxWidth: 320,
  },
  retry: {
    marginTop: spacing.lg,
    maxWidth: 280,
  },
});

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Platform, Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
import { WebView } from "react-native-webview";
import { File, Paths } from "expo-file-system";
import * as FileSystem from "expo-file-system/legacy";
import { colors } from "../../theme";
import { buildDocumentPages, lineMatchesHighlight } from "../../lib/documentPages";
import { loadPdfWorkerSource } from "./loadPdfWorkerSource";
import { buildTraceViewerHtml } from "./traceViewerHtml";

/** Keep inject payloads small so the RN ↔ WebView bridge does not drop chunks. */
const CHUNK = 48 * 1024;
/** If the WebView never posts ready/error, fall back instead of hanging on Opening… */
const READY_TIMEOUT_MS = 25000;

let cachedViewerHtml = null;

const HIT = {
  critical: { bg: "rgba(244, 63, 94, 0.42)", edge: "#e11d48" },
  moderate: { bg: "rgba(249, 115, 22, 0.42)", edge: "#ea580c" },
  minor: { bg: "rgba(251, 191, 36, 0.55)", edge: "#d97706" },
};

function hitPaint(severity) {
  return HIT[String(severity || "").toLowerCase()] || HIT.minor;
}

function kindOf(name, url) {
  const value = String(name || "").toLowerCase();
  if (value.endsWith(".pdf")) return "pdf";
  if (value.endsWith(".docx")) return "docx";
  const link = String(url || "").toLowerCase();
  if (link.includes(".docx") || link.includes("wordprocessingml")) return "docx";
  if (link.includes(".pdf") || link.includes("/pdf/")) return "pdf";
  return link ? "pdf" : "";
}

async function readDocumentBase64({ file, url, name }) {
  if (file?.uri) {
    try {
      return await new File(file.uri).base64();
    } catch {
      // Some Android content/file URIs still need the legacy reader.
      return FileSystem.readAsStringAsync(file.uri, {
        encoding: FileSystem.EncodingType.Base64,
      });
    }
  }
  if (!url) return "";
  const safe = String(name || "document").replace(/[^\w.-]+/g, "_");
  const target = new File(Paths.cache, `trace-${safe}`);
  const downloaded = await File.downloadFileAsync(url, target, { idempotent: true });
  return downloaded.base64();
}

function inject(web, source) {
  web?.injectJavaScript(`${source}; true;`);
}

function yieldBridge() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

function marginSide(text, extras = {}) {
  const explicit = String(extras.margin_side || extras.marginSide || "").toLowerCase();
  if (explicit === "top" || explicit === "bottom" || explicit === "left" || explicit === "right") {
    return explicit;
  }
  const issueType = String(extras.issue_type || extras.issueType || "").toLowerCase();
  const fromType = issueType.match(/^(top|bottom|left|right)_margin$/);
  if (fromType) return fromType[1];
  const value = String(text || "").toLowerCase();
  if (value.includes("right margin")) return "right";
  if (value.includes("left margin")) return "left";
  if (value.includes("top margin")) return "top";
  if (value.includes("bottom margin")) return "bottom";
  return "";
}

function pageRegion(target = {}) {
  const explicit = String(target.page_region || target.pageRegion || "").toLowerCase();
  if (explicit === "top" || explicit === "bottom") return explicit;
  const text = `${target.finding || ""} ${target.recommendation || ""}`.toLowerCase();
  if (/\bbottom\b/.test(text)) return "bottom";
  if (/\btop\b/.test(text)) return "top";
  return "top";
}

function MarginBand({ side, severity }) {
  const paint = hitPaint(severity);
  const base = { position: "absolute", backgroundColor: paint.bg, borderColor: paint.edge, borderWidth: 2 };
  const place =
    side === "right"
      ? { top: 0, right: 0, bottom: 0, width: "7%" }
      : side === "left"
        ? { top: 0, left: 0, bottom: 0, width: "7%" }
        : side === "top"
          ? { top: 0, left: 0, right: 0, height: "7%" }
          : side === "bottom"
            ? { bottom: 0, left: 0, right: 0, height: "7%" }
            : { top: 0, left: 0, right: 0, bottom: 0, backgroundColor: "transparent", borderWidth: 4 };
  return <View pointerEvents="none" style={[base, place]} />;
}

/** Extracted-text pages, used when the original file cannot be rendered. */
function TextTrace({ preview, pageCount, formatChecks, highlight, emptyLabel, fillHeight = false }) {
  const scrollRef = useRef(null);
  const pageOffsets = useRef({});
  const lineOffsets = useRef({});
  const pages = useMemo(
    () => buildDocumentPages({ preview, pageCount, formatChecks }),
    [preview, pageCount, formatChecks]
  );
  const marginTrace = String(highlight?.section || "").toLowerCase() === "margins";
  const paginationBand =
    String(highlight?.section || "").toLowerCase() === "pagination" &&
    !highlight?.bbox &&
    highlight?.line == null;

  useEffect(() => {
    if (!highlight?.page || !scrollRef.current) return;
    const pageY = pageOffsets.current[highlight.page];
    if (typeof pageY !== "number") return;
    const lineY =
      marginTrace || paginationBand ? 0 : lineOffsets.current[`${highlight.page}:${highlight.line}`] || 0;
    scrollRef.current.scrollTo({ y: Math.max(0, pageY + lineY - 80), animated: true });
  }, [highlight, pages.length, marginTrace, paginationBand]);

  if (!pages.length) {
    return (
      <View style={styles.center}>
        <Text style={styles.muted}>
          {emptyLabel || "Document preview will appear when a document URL or upload is available."}
        </Text>
      </View>
    );
  }

  return (
    <ScrollView
      ref={scrollRef}
      nestedScrollEnabled
      style={fillHeight ? styles.textScrollerFill : null}
      contentContainerStyle={styles.textContent}
    >
      {pages.map((page) => {
        const showEdge =
          (marginTrace || paginationBand) && Number(highlight?.page) === page.page;
        return (
          <View
            key={`page-${page.page}`}
            style={styles.textPage}
            onLayout={(e) => {
              pageOffsets.current[page.page] = e.nativeEvent.layout.y;
            }}
          >
            {showEdge ? (
              <MarginBand
                side={
                  marginTrace
                    ? marginSide(highlight.finding, highlight) || pageRegion(highlight)
                    : pageRegion(highlight)
                }
                severity={highlight.severity}
              />
            ) : null}
            <Text style={styles.pageLabel}>Page {page.page}</Text>
            {(page.lines || []).map((line, index) => {
              const lineNum = index + 1;
              const hit =
                !marginTrace &&
                !paginationBand &&
                lineMatchesHighlight(page.page, lineNum, highlight);
              const paint = hit ? hitPaint(highlight.severity) : null;
              return (
                <Text
                  key={`${page.page}-${lineNum}`}
                  onLayout={(e) => {
                    lineOffsets.current[`${page.page}:${lineNum}`] = e.nativeEvent.layout.y;
                  }}
                  style={[
                    styles.lineText,
                    paint ? { backgroundColor: paint.bg, borderColor: paint.edge, borderWidth: 1.5 } : null,
                  ]}
                >
                  {line || " "}
                </Text>
              );
            })}
          </View>
        );
      })}
    </ScrollView>
  );
}

/**
 * Original PDF/DOCX rendered in a WebView (pdf.js / docx-preview) with the
 * selected issue painted and scrolled into view - the web's paged preview.
 */
export default function TraceDocumentViewer({
  file,
  documentUrl,
  documentName,
  preview,
  pageCount,
  formatChecks,
  highlight,
  emptyLabel,
  paged = false,
  fillHeight = false,
  pageCountHint = 0,
  hostHeight = 0,
  onReady,
  onError,
}) {
  const kind = kindOf(file?.name || documentName, file ? "" : documentUrl);
  const canRender = Boolean(kind && (file?.uri || documentUrl));
  const [failed, setFailed] = useState(!canRender);
  const [ready, setReady] = useState(false);
  const [viewerHtml, setViewerHtml] = useState(cachedViewerHtml);
  const [bootError, setBootError] = useState("");
  const [bootKey, setBootKey] = useState(0);
  const [frameHeight, setFrameHeight] = useState(Math.max(0, Math.round(Number(hostHeight) || 0)));
  const webRef = useRef(null);
  const sendingRef = useRef(false);
  const sendIdRef = useRef(0);
  const onReadyRef = useRef(onReady);
  const onErrorRef = useRef(onError);
  onReadyRef.current = onReady;
  onErrorRef.current = onError;

  const retryBoot = useCallback(() => {
    cachedViewerHtml = null;
    setViewerHtml(null);
    setBootError("");
    setFailed(!canRender);
    setReady(false);
    setBootKey((n) => n + 1);
    sendIdRef.current += 1;
  }, [canRender]);

  useEffect(() => {
    const next = Math.max(0, Math.round(Number(hostHeight) || 0));
    setFrameHeight((current) => (Math.abs(current - next) > 1 ? next : current));
  }, [hostHeight]);

  // Load bundled pdf.worker once, then build the WebView HTML (main-thread fake worker).
  useEffect(() => {
    let cancelled = false;
    if (cachedViewerHtml) {
      setViewerHtml(cachedViewerHtml);
      setBootError("");
      return undefined;
    }
    setBootError("");
    setViewerHtml(null);
    (async () => {
      try {
        const workerSource = await loadPdfWorkerSource();
        if (cancelled) return;
        const html = buildTraceViewerHtml(workerSource);
        cachedViewerHtml = html;
        setViewerHtml(html);
      } catch {
        if (cancelled) return;
        setBootError("Could not load the document viewer.");
        onErrorRef.current?.();
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [bootKey]);

  // pageCountHint is configure()-only — do not remount/reset when it arrives later.
  useEffect(() => {
    setFailed(!canRender);
    setReady(false);
    sendIdRef.current += 1;
  }, [canRender, file?.uri, documentUrl, kind, paged, bootKey]);

  useEffect(() => {
    if (!failed) return;
    onReadyRef.current?.({ type: "ready", pages: 0, fallback: true });
  }, [failed, file?.uri, documentUrl]);

  useEffect(() => {
    if (failed || ready || bootError || !viewerHtml) return undefined;
    const timer = setTimeout(() => {
      setFailed(true);
      onErrorRef.current?.();
    }, READY_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [failed, ready, bootError, viewerHtml, file?.uri, documentUrl, bootKey]);

  useEffect(() => {
    if (!ready || !highlight) return;
    inject(webRef.current, `window.PP && PP.trace(${JSON.stringify(highlight)})`);
  }, [ready, highlight]);

  useEffect(() => {
    if (!ready || !webRef.current) return;
    inject(
      webRef.current,
      `window.PP && PP.configure(${JSON.stringify({
        paged: !!paged,
        fillHeight: !!fillHeight,
        pageCountHint: Math.max(0, Math.round(Number(pageCountHint) || Number(pageCount) || 0)),
        hostHeight: Math.max(0, Math.round(Number(frameHeight) || 0)),
      })})`
    );
  }, [ready, paged, fillHeight, pageCountHint, pageCount, frameHeight]);

  async function sendDocument(sendId) {
    if (sendingRef.current) return;
    sendingRef.current = true;
    try {
      const b64 = await readDocumentBase64({ file, url: documentUrl, name: documentName });
      if (sendId !== sendIdRef.current) return;
      const web = webRef.current;
      if (!b64 || !web) throw new Error("empty");
      const config = {
        paged: !!paged,
        fillHeight: !!fillHeight,
        pageCountHint: Math.max(0, Math.round(Number(pageCountHint) || Number(pageCount) || 0)),
        hostHeight: Math.max(0, Math.round(Number(frameHeight) || 0)),
      };
      inject(
        web,
        `(function(){if(!window.PP)throw new Error("pp");PP.configure(${JSON.stringify(
          config
        )});PP.begin(${JSON.stringify(kind)});})()`
      );
      for (let i = 0; i < b64.length; i += CHUNK) {
        if (sendId !== sendIdRef.current) return;
        inject(web, `PP.chunk(${JSON.stringify(b64.slice(i, i + CHUNK))})`);
        await yieldBridge();
      }
      if (sendId !== sendIdRef.current) return;
      inject(web, "PP.end()");
    } catch {
      if (sendId !== sendIdRef.current) return;
      setFailed(true);
      onErrorRef.current?.();
    } finally {
      sendingRef.current = false;
    }
  }

  function onMessage(event) {
    let msg = null;
    try {
      msg = JSON.parse(event.nativeEvent.data);
    } catch {
      return;
    }
    if (msg?.type === "booted") {
      setReady(false);
      const sendId = ++sendIdRef.current;
      void sendDocument(sendId);
    } else if (msg?.type === "ready") {
      setReady(true);
      onReadyRef.current?.(msg);
    } else if (msg?.type === "error") {
      setFailed(true);
      onErrorRef.current?.();
    }
  }

  if (bootError) {
    return (
      <View style={[styles.center, fillHeight ? styles.webWrapFlex : null]}>
        <Text style={styles.muted}>{bootError}</Text>
        <Pressable onPress={retryBoot} style={styles.retryBtn} accessibilityRole="button">
          <Text style={styles.retryText}>Retry</Text>
        </Pressable>
      </View>
    );
  }

  if (!viewerHtml) {
    return (
      <View style={[styles.center, fillHeight ? styles.webWrapFlex : null]}>
        <Text style={styles.muted}>Opening original document…</Text>
      </View>
    );
  }

  if (failed) {
    return (
      <View style={fillHeight ? styles.webWrapFlex : null}>
        <TextTrace
          preview={preview}
          pageCount={pageCount}
          formatChecks={formatChecks}
          highlight={highlight}
          emptyLabel={emptyLabel}
          fillHeight={fillHeight}
        />
        <Pressable onPress={retryBoot} style={styles.retryBtnInline} accessibilityRole="button">
          <Text style={styles.retryText}>Retry original preview</Text>
        </Pressable>
      </View>
    );
  }

  // Explicit pixel height when the host provides one. Avoid flex + height:"100%"
  // inside overflow-clipped parents — on Android that can composite a black surface
  // over the whole results screen.
  const sized = frameHeight > 0;
  const wrapStyle = sized
    ? [styles.webWrap, { height: frameHeight }]
    : [styles.webWrap, styles.webWrapFlex];
  const webStyle = sized
    ? [styles.webSized, { height: frameHeight }]
    : styles.webFlex;

  return (
    <View style={wrapStyle} collapsable={false}>
      <WebView
        key={`trace-web-${bootKey}`}
        ref={webRef}
        source={{ html: viewerHtml, baseUrl: "https://cdn.jsdelivr.net/" }}
        originWhitelist={["*"]}
        onMessage={onMessage}
        onError={() => {
          setFailed(true);
          onErrorRef.current?.();
        }}
        onContentProcessDidTerminate={() => webRef.current?.reload()}
        javaScriptEnabled
        domStorageEnabled
        allowFileAccess
        mixedContentMode="always"
        setSupportMultipleWindows={false}
        scrollEnabled={false}
        bounces={false}
        nestedScrollEnabled
        androidLayerType="software"
        style={webStyle}
        containerStyle={webStyle}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  webWrap: { width: "100%", minHeight: 0, backgroundColor: "#e8ecf1" },
  webWrapFlex: { flex: 1 },
  webSized: { width: "100%", backgroundColor: "#e8ecf1" },
  webFlex: { flex: 1, width: "100%", backgroundColor: "#e8ecf1" },
  center: { flex: 1, alignItems: "center", justifyContent: "center", padding: 20, gap: 12 },
  muted: { fontSize: 12, color: colors.muted, textAlign: "center" },
  retryBtn: {
    marginTop: 4,
    borderRadius: 8,
    backgroundColor: "#059669",
    paddingHorizontal: 14,
    paddingVertical: 9,
  },
  retryBtnInline: {
    alignSelf: "center",
    marginTop: 8,
    marginBottom: 8,
    borderRadius: 8,
    backgroundColor: "#059669",
    paddingHorizontal: 14,
    paddingVertical: 9,
  },
  retryText: { fontSize: 12, fontWeight: "700", color: colors.white },
  textScrollerFill: { flex: 1 },
  textContent: { padding: 12, gap: 16 },
  textPage: {
    position: "relative",
    backgroundColor: colors.white,
    paddingHorizontal: "11%",
    paddingVertical: 28,
    shadowColor: "#0f172a",
    shadowOpacity: 0.12,
    shadowRadius: 12,
    shadowOffset: { width: 0, height: 8 },
    elevation: 3,
  },
  pageLabel: {
    marginBottom: 12,
    fontSize: 10,
    fontWeight: "700",
    letterSpacing: 0.6,
    textTransform: "uppercase",
    color: "#94a3b8",
  },
  lineText: {
    fontSize: 11,
    lineHeight: 19,
    color: "#1a1a1a",
    borderRadius: 2,
    fontFamily: Platform.select({ ios: "Times New Roman", default: "serif" }),
  },
});

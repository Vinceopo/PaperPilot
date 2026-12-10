import { StyleSheet, Text, View } from "react-native";
import { colors } from "../../theme";
import DocumentLoader from "../ui/DocumentLoader";
import TraceDocumentViewer from "./TraceDocumentViewer";

function fileKind(file) {
  const name = String(file?.name || file?.uri || "").toLowerCase();
  const type = String(file?.mimeType || file?.type || "").toLowerCase();
  if (name.endsWith(".pdf") || type.includes("pdf")) return "pdf";
  if (name.endsWith(".docx") || type.includes("wordprocessingml")) return "docx";
  return "";
}

export function isPdfFile(file) {
  return fileKind(file) === "pdf";
}

/** Picked files sometimes lack an extension; the viewer picks its renderer from the name. */
function namedFile(file) {
  if (!file?.uri) return null;
  const kind = fileKind(file);
  const name = String(file.name || "document");
  if (!kind || name.toLowerCase().endsWith(`.${kind}`)) return file;
  return { ...file, name: `${name}.${kind}` };
}

/**
 * Original PDF/DOCX rendered page by page (pdf.js / docx-preview), the same paged,
 * orientation-aware preview as the web upload step. Falls back to extracted text pages.
 */
export default function DocumentPreview({
  file,
  preview,
  emptyLabel = "No preview available yet.",
  paged = false,
  fillHeight = false,
  pageCountHint = 0,
  hostHeight = 0,
  onReady,
  onError,
}) {
  const local = namedFile(file);
  const hint = Math.max(0, Math.round(Number(pageCountHint) || Number(preview?.page_count) || 0));
  // Key on the document identity only — pageCountHint is passed through configure()
  // and must not remount the WebView when a later page count arrives.
  return (
    <TraceDocumentViewer
      key={[local?.uri || preview?.cloudinary_url || "empty", paged ? "paged" : "scroll"].join(":")}
      file={local}
      documentUrl={local ? "" : preview?.cloudinary_url || ""}
      documentName={local?.name || preview?.filename || ""}
      preview={preview}
      pageCount={preview?.page_count}
      emptyLabel={emptyLabel}
      paged={paged}
      fillHeight={fillHeight}
      pageCountHint={hint}
      hostHeight={hostHeight}
      onReady={onReady}
      onError={onError}
    />
  );
}

/** Framed preview card: uppercase label, right-side status, body, optional busy/error overlay and footer. */
export function PreviewPanel({
  label,
  status,
  statusTone = "muted",
  overlayTitle,
  overlayBody,
  errorTitle,
  errorBody,
  onRetry,
  footer,
  height = 460,
  children,
}) {
  const showError = Boolean(errorTitle);
  const showBusy = Boolean(overlayTitle) && !showError;
  return (
    <View style={styles.panel}>
      <View style={styles.panelHead}>
        <Text style={styles.panelLabel}>{label}</Text>
        {status ? (
          <Text
            style={[
              styles.panelStatus,
              statusTone === "accent" && styles.panelStatusAccent,
              statusTone === "error" && styles.panelStatusError,
            ]}
          >
            {status}
          </Text>
        ) : null}
      </View>
      <View
        style={[styles.panelBody, { height }]}
        pointerEvents={showBusy || showError ? "box-none" : "auto"}
      >
        <View
          style={showBusy || showError ? styles.previewLocked : styles.previewFill}
          pointerEvents={showBusy || showError ? "none" : "auto"}
        >
          {children}
        </View>
        {showBusy ? (
          <View style={styles.overlay} pointerEvents="auto">
            <DocumentLoader size={112} />
            <Text style={styles.overlayTitle}>{overlayTitle}</Text>
            {overlayBody ? <Text style={styles.overlayBody}>{overlayBody}</Text> : null}
          </View>
        ) : null}
        {showError ? (
          <View style={styles.overlay} pointerEvents="auto">
            <Text style={styles.overlayTitle}>{errorTitle}</Text>
            {errorBody ? <Text style={styles.overlayBody}>{errorBody}</Text> : null}
            {onRetry ? (
              <Text style={styles.retryLink} onPress={onRetry} accessibilityRole="button">
                Retry
              </Text>
            ) : null}
          </View>
        ) : null}
      </View>
      {footer ? <Text style={styles.panelFooter}>{footer}</Text> : null}
    </View>
  );
}

const styles = StyleSheet.create({
  panel: {
    marginTop: 12,
    overflow: "hidden",
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: "#e8ecf1",
  },
  panelHead: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 8,
    borderBottomWidth: 1,
    borderBottomColor: "rgba(226,232,240,0.8)",
    backgroundColor: colors.pageBg,
    paddingHorizontal: 16,
    paddingVertical: 10,
  },
  panelLabel: {
    fontSize: 10,
    fontWeight: "700",
    letterSpacing: 0.6,
    textTransform: "uppercase",
    color: colors.slate,
  },
  panelStatus: { flexShrink: 1, fontSize: 10, fontWeight: "600", color: colors.muted, textAlign: "right" },
  panelStatusAccent: { color: "#0d9488" },
  panelStatusError: { color: "#be123c" },
  panelBody: { position: "relative", overflow: "hidden", minHeight: 0 },
  previewFill: { flex: 1, minHeight: 0 },
  previewLocked: { flex: 1, minHeight: 0, overflow: "hidden" },
  overlay: {
    ...StyleSheet.absoluteFillObject,
    zIndex: 20,
    alignItems: "center",
    justifyContent: "center",
    gap: 12,
    backgroundColor: "rgba(232, 236, 241, 0.92)",
    paddingHorizontal: 24,
  },
  overlayTitle: { fontSize: 14, fontWeight: "700", color: "#1e293b", textAlign: "center" },
  overlayBody: { maxWidth: 256, fontSize: 11, lineHeight: 17, color: colors.slate, textAlign: "center" },
  retryLink: {
    marginTop: 4,
    fontSize: 13,
    fontWeight: "700",
    color: "#059669",
    textDecorationLine: "underline",
  },
  panelFooter: {
    borderTopWidth: 1,
    borderTopColor: "rgba(226,232,240,0.8)",
    backgroundColor: colors.pageBg,
    paddingHorizontal: 16,
    paddingVertical: 8,
    fontSize: 10,
    color: colors.muted,
  },
});

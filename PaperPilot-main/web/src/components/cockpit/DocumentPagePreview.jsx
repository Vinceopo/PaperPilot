/**
 * Shows the original uploaded PDF/DOCX or its public document URL.
 * Extracted text is a fallback when the source file is not available.
 *
 * `paged` keeps the window exactly one page tall, starting on page 1,
 * and scrolls through every later page. A trace target moves that window
 * to the matching page and line.
 */

import { useEffect, useRef, useState } from "react";
import { renderAsync } from "docx-preview";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import Spinner from "../Spinner.jsx";
import {
  centeredScrollTop,
  clusterLineYs,
  excerptNeedles,
  findPdfWordItem,
  fitPageScale,
  hitPaint,
  isMarginTarget,
  onePageHeight,
  marginRegion,
  marginSide,
  mergeLineRects,
  normalizedIndex,
  normalizeNeedle,
  pageAlign,
  pageRegion,
  pagesByDistance,
  pickBestRects,
  resolveDocxPageIndex,
  resolveIssuePaintPlan,
  resolvePdfMarkY,
  shouldUsePaginationEdge,
  visualLineTarget,
  wordMatchIndexes,
} from "../../lib/documentPreviewLocate.js";

function fileKind(file) {
  const name = String(file?.name || "").toLowerCase();
  const type = String(file?.type || "").toLowerCase();
  if (name.endsWith(".pdf") || type.includes("pdf")) return "pdf";
  if (name.endsWith(".docx") || type.includes("wordprocessingml")) return "docx";
  return "";
}

function urlKind(url) {
  const value = String(url || "").toLowerCase();
  if (value.includes(".pdf") || value.includes("/pdf/")) return "pdf";
  if (value.includes(".docx") || value.includes("wordprocessingml")) return "docx";
  return value ? "pdf" : "";
}

function pagesFromPreview(preview) {
  if (!preview) return [];
  if (Array.isArray(preview.pages) && preview.pages.length) {
    return preview.pages
      .map((page, index) => ({
        pageIndex: page.page_index ?? index,
        text: String(page.text || "").trim(),
      }))
      .filter((page) => page.text);
  }
  const fallback = String(preview.text_preview || preview.extracted_text || "").trim();
  return fallback ? [{ pageIndex: 0, text: fallback }] : [];
}

function pageNumberFromIndex(pageIndex, fallbackIndex) {
  const raw = pageIndex ?? fallbackIndex;
  return Math.max(1, Number(raw) + 1);
}

function sectionPageHeight(page) {
  const styles = getComputedStyle(page);
  const pageWidth = page.offsetWidth || page.scrollWidth || 816;
  const declaredHeight = parseFloat(styles.minHeight) || parseFloat(styles.height) || 0;
  return declaredHeight > 40 ? declaredHeight : pageWidth * (11 / 8.5);
}

/** Split one tall Word section into letter-sized pages by block height. */
function splitOversizedSection(wrapper, page) {
  const pageHeight = sectionPageHeight(page);
  if (page.scrollHeight <= pageHeight * 1.2) return false;
  const kids = [...page.children];
  if (kids.length < 2) return false;
  const heights = kids.map((el) => el.getBoundingClientRect().height || el.offsetHeight || 0);
  if (heights.reduce((sum, value) => sum + value, 0) <= pageHeight * 1.2) return false;

  let current = page;
  let used = 0;
  kids.forEach((child, index) => {
    const height = heights[index];
    if (used > 0 && used + height > pageHeight * 0.98 && height > 8) {
      const next = document.createElement("section");
      next.className = page.className;
      next.style.cssText = page.style.cssText;
      next.style.minHeight = `${Math.round(pageHeight)}px`;
      // Insert after the section we are filling so order stays correct.
      current.after(next);
      current = next;
      used = 0;
    }
    current.appendChild(child);
    used += height;
  });
  return true;
}

/**
 * Revised DOCX files often lose Word's lastRenderedPageBreak markers, so docx-preview
 * emits one (or a few) tall sections. Split every oversized section into letter pages
 * so issue page N maps to preview section N - never clamp page 12 onto page 2.
 */
function paginateOversizedDocxSection(host) {
  const wrapper = host?.querySelector(".docx-wrapper");
  if (!wrapper) return;
  let guard = 0;
  while (guard < 80) {
    guard += 1;
    const sections = [...wrapper.querySelectorAll(":scope > section")];
    const oversized = sections.find((section) => {
      const pageHeight = sectionPageHeight(section);
      return section.scrollHeight > pageHeight * 1.25;
    });
    if (!oversized) break;
    if (!splitOversizedSection(wrapper, oversized)) break;
  }
  [...wrapper.querySelectorAll(":scope > section")].forEach((section, index) => {
    section.dataset.page = String(index + 1);
  });
}

function targetFrom(scrollTarget, highlight) {
  const merged = { ...(highlight || {}), ...(scrollTarget || {}) };
  const section = String(merged.section || "").trim();
  const pagination = String(section).toLowerCase() === "pagination";
  const wordIndexRaw = merged.word_index ?? merged.wordIndex;
  const wordIndex =
    wordIndexRaw != null && wordIndexRaw !== "" && Number.isFinite(Number(wordIndexRaw))
      ? Math.max(0, Math.round(Number(wordIndexRaw)))
      : null;
  const highlightFrom = String(merged.highlight_from || merged.highlightFrom || "").trim();
  const paragraphIndexRaw = merged.paragraph_index ?? merged.paragraphIndex;
  const paragraphIndex =
    paragraphIndexRaw != null && paragraphIndexRaw !== "" && Number.isFinite(Number(paragraphIndexRaw))
      ? Math.max(0, Math.round(Number(paragraphIndexRaw)))
      : null;
  return {
    page: merged.page ?? null,
    // Pagination is page-level - never pin to body line 1 (that over-highlights).
    line: pagination ? null : merged.line ?? null,
    bbox: pagination ? null : merged.bbox || null,
    excerpt: pagination ? "" : String(merged.excerpt || "").trim(),
    severity: merged.severity || "minor",
    finding: String(merged.finding || merged.summary || merged.name || "").trim(),
    section,
    issue_type: String(merged.issue_type || merged.issueType || "").trim(),
    margin_side: merged.margin_side || merged.marginSide || "",
    page_region: merged.page_region || merged.pageRegion || "",
    page_align: merged.page_align || merged.pageAlign || "",
    recommendation: String(merged.recommendation || "").trim(),
    explanation: String(merged.explanation || "").trim(),
    token: merged.token ?? 0,
    // Keep scanner word pins — dropping these forced approximate rematch on large files.
    ...(wordIndex != null ? { word_index: wordIndex, wordIndex } : {}),
    ...(highlightFrom ? { highlight_from: highlightFrom, highlightFrom } : {}),
    ...(paragraphIndex != null ? { paragraph_index: paragraphIndex, paragraphIndex } : {}),
  };
}

function resolveEdgeSide(target) {
  return (
    marginSide(target.finding, target) ||
    marginSide(`${target.finding} ${target.recommendation}`, target) ||
    pageRegion(target)
  );
}

function clearIssueMarks(root) {
  if (!root) return;
  root.querySelectorAll(".pp-issue-hit").forEach((el) => {
    el.classList.remove("pp-issue-hit");
    el.style.removeProperty("--pp-hit-bg");
    el.style.removeProperty("--pp-hit-edge");
  });
  root.querySelectorAll(".pp-issue-margin, .pp-issue-box").forEach((el) => el.remove());
}

function edgeBandStyle(side, align = "") {
  const thick = "7%";
  const chipW = "30%";
  const chipH = "8%";
  // Pagination: small header/footer chip at the expected page-number corner.
  if (align === "left" || align === "right" || align === "center") {
    const style = { height: chipH, width: chipW };
    if (side === "bottom") Object.assign(style, { bottom: 0, top: "auto" });
    else Object.assign(style, { top: 0 });
    if (align === "left") Object.assign(style, { left: 0, right: "auto" });
    else if (align === "right") Object.assign(style, { right: 0, left: "auto" });
    else Object.assign(style, { left: "35%", right: "auto" });
    return style;
  }
  if (side === "right") return { top: 0, right: 0, bottom: 0, width: thick };
  if (side === "left") return { top: 0, left: 0, bottom: 0, width: thick };
  if (side === "top") return { top: 0, left: 0, right: 0, height: thick };
  if (side === "bottom") return { bottom: 0, left: 0, right: 0, height: thick };
  return null;
}

function paintMarginHit(pageEl, side, severity, align = "") {
  if (!pageEl) return;
  const paint = hitPaint(severity);
  const band = document.createElement("div");
  band.className = "pp-issue-margin";
  band.style.setProperty("--pp-hit-bg", paint.bg);
  band.style.setProperty("--pp-hit-edge", paint.edge);
  const style = edgeBandStyle(side, align);
  if (!style) {
    // Unknown side - outline only, never flood the whole page.
    band.style.inset = "0";
    band.style.background = "transparent";
    band.style.boxShadow = `inset 0 0 0 4px ${paint.edge}`;
  } else {
    Object.assign(band.style, style);
  }
  const positioned = getComputedStyle(pageEl).position;
  if (positioned === "static") pageEl.style.position = "relative";
  pageEl.appendChild(band);
}

function IssueMark({ mark }) {
  if (!mark) return null;
  const paint = hitPaint(mark.severity);
  if (mark.kind === "margin" || mark.kind === "pagination") {
    const style = {
      background: paint.bg,
      boxShadow: `inset 0 0 0 2px ${paint.edge}`,
    };
    const band = edgeBandStyle(mark.side, mark.align || "");
    if (band) Object.assign(style, band);
    else Object.assign(style, { inset: 0, background: "transparent", boxShadow: `inset 0 0 0 4px ${paint.edge}` });
    return <div className="pp-issue-margin" style={style} />;
  }
  return (
    <div
      className="pointer-events-none absolute z-[4] rounded-sm"
      style={{
        top: mark.top,
        left: mark.left,
        width: mark.width,
        height: mark.height,
        background: paint.bg,
        boxShadow: `inset 0 0 0 2px ${paint.edge}`,
      }}
    />
  );
}

function scrollMarkIntoView(container, markTop, markHeight) {
  if (!container) return;
  const frame = container.getBoundingClientRect();
  if (frame.top < 0 || frame.top > window.innerHeight * 0.5) {
    container.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  const maxScroll = Math.max(0, container.scrollHeight - container.clientHeight);
  container.scrollTo({
    top: centeredScrollTop({
      markTop,
      markHeight,
      viewHeight: container.clientHeight,
      maxScroll,
    }),
    behavior: "smooth",
  });
}

function scrollToPageRegion(container, pageEl, side) {
  const region = marginRegion(side);
  const pageTop = elementTopIn(container, pageEl);
  const pageHeight = pageEl.getBoundingClientRect().height;
  scrollMarkIntoView(container, pageTop + region.start * pageHeight, region.size * pageHeight);
}

function elementTopIn(container, element, delta = 0) {
  const cRect = container.getBoundingClientRect();
  const tRect = element.getBoundingClientRect();
  return tRect.top - cRect.top + container.scrollTop + delta;
}

/** Reuse blob URLs across remounts so reopening the same File does not reload the PDF. */
const pdfBlobUrlCache = new WeakMap();

function blobUrlForPdfFile(file) {
  if (!file) return "";
  const cached = pdfBlobUrlCache.get(file);
  if (cached) return cached;
  // Use the File/Blob as-is — wrapping in a new Blob can break pdf.js on some browsers.
  const url = URL.createObjectURL(file);
  pdfBlobUrlCache.set(file, url);
  return url;
}

/** Prefer raw bytes for the paged canvas viewer (avoids Chrome’s native PDF iframe). */
async function pdfSourceFromFile(file) {
  if (!file) return null;
  try {
    const buffer = await file.arrayBuffer();
    return new Uint8Array(buffer);
  } catch {
    return blobUrlForPdfFile(file);
  }
}

function PdfFrame({ src, page, frameHeight = 0 }) {
  const iframeRef = useRef(null);
  const base = String(src || "").split("#")[0];
  // Stable src - changing #page= reloads the entire embedded PDF in most browsers.
  const iframeSrc = `${base}#toolbar=1&navpanes=0&scrollbar=1`;
  const height = frameHeight > 40 ? frameHeight : undefined;

  useEffect(() => {
    if (page == null || !base) return;
    const frame = iframeRef.current;
    if (!frame) return;
    try {
      // Prefer in-place hash navigation so the PDF is not fetched again.
      const next = `${base}#page=${page}`;
      if (frame.contentWindow?.location) {
        frame.contentWindow.location.replace(next);
      } else if (frame.src !== next) {
        frame.src = next;
      }
    } catch {
      // Cross-origin blob frames can block contentWindow; hash-only src update is a fallback.
      const next = `${base}#page=${page}`;
      if (frame.getAttribute("src") !== next) frame.setAttribute("src", next);
    }
  }, [base, page]);

  return (
    <div className="w-full" style={height ? { height } : undefined}>
      <iframe
        ref={iframeRef}
        title="Document PDF preview"
        src={iframeSrc}
        className={
          height
            ? "h-full w-full border-0 bg-white"
            : "h-[min(34rem,68vh)] min-h-[22rem] w-full border-0 bg-white"
        }
      />
    </div>
  );
}

function PdfFilePreview({ file, scrollTarget, highlight, paged, fillHeight = false }) {
  const [url, setUrl] = useState(() => (paged ? "" : blobUrlForPdfFile(file)));
  const [pagedSource, setPagedSource] = useState(null);

  useEffect(() => {
    let cancelled = false;
    if (!file) {
      setUrl("");
      setPagedSource(null);
      return undefined;
    }
    if (!paged) {
      setPagedSource(null);
      setUrl(blobUrlForPdfFile(file));
      return undefined;
    }
    // Paged mode must use pdf.js canvases — never the browser PDF iframe/toolbar.
    setUrl("");
    setPagedSource(null);
    void pdfSourceFromFile(file).then((source) => {
      if (!cancelled) setPagedSource(source);
    });
    return () => {
      cancelled = true;
    };
  }, [file, paged]);

  if (paged) {
    if (!pagedSource) {
      return (
        <div className="flex h-48 items-center justify-center gap-2 text-xs text-slate-500">
          <Spinner className="h-4 w-4 text-[#16bfa8]" />
          Opening original PDF…
        </div>
      );
    }
    return (
      <PdfPagedPreview
        source={pagedSource}
        scrollTarget={scrollTarget}
        highlight={highlight}
        allowNativeFallback={false}
        fillHeight={fillHeight}
      />
    );
  }

  if (!url) {
    return (
      <div className="flex h-48 items-center justify-center gap-2 text-xs text-slate-500">
        <Spinner className="h-4 w-4 text-[#16bfa8]" />
        Opening original PDF…
      </div>
    );
  }

  return <PdfFrame src={url} page={scrollTarget?.page ?? highlight?.page} />;
}

function PdfPagedPreview({ source, scrollTarget, highlight, allowNativeFallback = true, fillHeight = false }) {
  const scrollerRef = useRef(null);
  const pdfRef = useRef(null);
  const lineYsRef = useRef(new Map());
  const textItemsRef = useRef(new Map());
  const [pages, setPages] = useState([]);
  const [frameHeight, setFrameHeight] = useState(0);
  const [linesReady, setLinesReady] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const [mark, setMark] = useState(null);

  useEffect(() => {
    let cancelled = false;
    let loadingTask = null;

    async function open() {
      setBusy(true);
      setError("");
      setPages([]);
      setFrameHeight(0);
      setLinesReady(0);
      lineYsRef.current = new Map();
      pdfRef.current = null;
      try {
        const pdfjs = await import("pdfjs-dist");
        pdfjs.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;
        const width = await waitForWidth(scrollerRef.current);
        if (cancelled) return;
        loadingTask = pdfjs.getDocument(
          typeof source === "string" ? { url: source } : { data: source }
        );
        const pdf = await loadingTask.promise;
        if (cancelled) {
          pdf.destroy();
          return;
        }
        pdfRef.current = pdf;
        const specs = [];
        for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber += 1) {
          const page = await pdf.getPage(pageNumber);
          if (cancelled) return;
          const base = page.getViewport({ scale: 1 });
          const scale = Math.max(
            0.2,
            fitPageScale({
              pageWidth: base.width,
              pageHeight: base.height,
              boxWidth: width - 8,
              maxHeight: onePageHeight(window.innerHeight),
              allowUpscale: true,
            })
          );
          const viewport = page.getViewport({ scale });
          // Text metrics power issue highlights; tolerate failures so preview still opens.
          let ys = [];
          const pageItems = [];
          try {
            const text = await page.getTextContent();
            for (const item of text.items || []) {
              if (!item?.str || !String(item.str).trim()) continue;
              const [vx, vy] = viewport.convertToViewportPoint(item.transform[4], item.transform[5]);
              const fontHeight = Math.hypot(item.transform[2], item.transform[3]) * viewport.scale;
              const top = vy - fontHeight;
              ys.push(top);
              // Width from pdf.js when present; else estimate from string length.
              const rawW = Number(item.width);
              const width = Number.isFinite(rawW) && rawW > 0
                ? rawW * viewport.scale
                : Math.max(8, String(item.str).length * fontHeight * 0.5);
              pageItems.push({
                str: item.str,
                left: vx,
                top,
                width,
                height: Math.max(8, fontHeight * 1.15),
              });
            }
          } catch {
            ys = [];
          }
          lineYsRef.current.set(
            pageNumber,
            clusterLineYs(ys, Math.max(2, viewport.height * 0.004))
          );
          textItemsRef.current.set(pageNumber, pageItems);
          specs.push({
            pageNumber,
            width: viewport.width,
            height: viewport.height,
            scale,
          });
          // Show page 1 immediately (one-page-tall frame like Issue Tracing), then append.
          if (pageNumber === 1) {
            setPages([...specs]);
            setFrameHeight(Math.round(viewport.height));
            setLinesReady(1);
            setBusy(false);
          } else if (pageNumber === pdf.numPages || pageNumber % 8 === 0) {
            setPages([...specs]);
            setLinesReady((n) => n + 1);
          }
        }
        if (!specs.length || cancelled) return;
        setPages(specs);
        setFrameHeight((height) => height || Math.round(specs[0].height));
        setLinesReady((n) => n + 1);
        setBusy(false);
      } catch {
        if (!cancelled) {
          setError("preview");
          setBusy(false);
        }
      }
    }

    void open();
    return () => {
      cancelled = true;
      loadingTask?.destroy();
      pdfRef.current?.destroy();
      pdfRef.current = null;
    };
  }, [source]);

  useEffect(() => {
    const pdf = pdfRef.current;
    if (!pdf || !pages.length) return undefined;
    let cancelled = false;
    let paintToken = 0;
    let activeTask = null;

    async function paint({ force = false } = {}) {
      // Background tabs often leave alpha:false canvases black after pdf.js render.
      // Wait until the tab is visible, then paint (and re-paint on return).
      if (document.visibilityState === "hidden") return;
      const token = ++paintToken;
      for (const spec of pages) {
        if (cancelled || token !== paintToken) return;
        if (document.visibilityState === "hidden") return;
        const page = await pdf.getPage(spec.pageNumber);
        if (cancelled || token !== paintToken) return;
        const viewport = page.getViewport({ scale: spec.scale });
        const canvas = scrollerRef.current?.querySelector(
          `canvas[data-canvas="${spec.pageNumber}"]`
        );
        if (!canvas) continue;
        const outputScale = Math.min(window.devicePixelRatio || 1, 2);
        const nextW = Math.floor(viewport.width * outputScale);
        const nextH = Math.floor(viewport.height * outputScale);
        // Incremental pages updates re-run this effect. Re-clearing an already-good
        // opaque canvas flashes black; skip those unless a forced visibility re-paint.
        if (
          !force &&
          canvas.dataset.painted === "1" &&
          canvas.width === nextW &&
          canvas.height === nextH
        ) {
          continue;
        }
        const context = canvas.getContext("2d", { alpha: false });
        canvas.width = nextW;
        canvas.height = nextH;
        canvas.style.width = `${Math.floor(viewport.width)}px`;
        canvas.style.height = `${Math.floor(viewport.height)}px`;
        // alpha:false clears to black — fill white first so a cancelled/aborted
        // render never leaves the Issue Tracing panel stuck on a black page.
        context.fillStyle = "#ffffff";
        context.fillRect(0, 0, canvas.width, canvas.height);
        canvas.dataset.painted = "0";
        const transform =
          outputScale !== 1 ? [outputScale, 0, 0, outputScale, 0, 0] : undefined;
        try {
          activeTask?.cancel?.();
        } catch {
          /* ignore */
        }
        const task = page.render({ canvasContext: context, viewport, transform });
        activeTask = task;
        try {
          await task.promise;
          if (!cancelled && token === paintToken) canvas.dataset.painted = "1";
        } catch {
          if (cancelled || token !== paintToken) return;
        } finally {
          if (activeTask === task) activeTask = null;
        }
      }
    }

    const onVisibility = () => {
      if (document.visibilityState === "visible") void paint({ force: true });
    };
    document.addEventListener("visibilitychange", onVisibility);
    void paint();
    return () => {
      cancelled = true;
      paintToken += 1;
      try {
        activeTask?.cancel?.();
      } catch {
        /* ignore */
      }
      activeTask = null;
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [pages]);

  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller || !pages.length) return;
    const target = targetFrom(scrollTarget, highlight);
    // Never invent page 1 when the issue has no page pin.
    if (target.page == null) return;
    const wanted = Math.round(Number(target.page));
    if (!Number.isFinite(wanted) || wanted < 1) return;
    // Prefer the exact scanner page - do not clamp a high page onto the last sheet.
    let pageNumber = wanted;
    let pageEl = scroller.querySelector(`[data-page="${pageNumber}"]`);
    if (!pageEl && pages.length) {
      // PDF page count should match; if not, stay on the closest existing page only as fallback.
      pageNumber = Math.min(pages.length, wanted);
      pageEl = scroller.querySelector(`[data-page="${pageNumber}"]`);
    }
    if (!pageEl) return;
    const ys = lineYsRef.current.get(pageNumber) || [];
    const bbox = target.bbox;
    const pageHeight = pageEl.clientHeight;
    const pageWidth = pageEl.clientWidth || 1;
    const bboxY =
      bbox && Number.isFinite(Number(bbox.y)) ? Number(bbox.y) * pageHeight : null;
    const paintPlan = resolveIssuePaintPlan(target);
    const indentIssue = paintPlan.indent;
    const wordHighlight = paintPlan.wordHighlight;
    const hasInkBox =
      bbox &&
      Number.isFinite(Number(bbox.x)) &&
      Number.isFinite(Number(bbox.w)) &&
      Number(bbox.w) > 0.015 &&
      Number.isFinite(Number(bbox.y));
    // Prefer scanner ink bbox whenever present (fonts, captions, figures, indent).
    // Line-only Y drifts when pdf.js text rows disagree with PyMuPDF line_index
    // (drawings counted as lines) and paints the wrong cell — e.g. "2 Weeks".
    // Word-level font findings prefer pdf.js text-item boxes over a full-line bbox.
    // Indent always prefers stored first-line/first-word bbox (see resolveIssuePaintPlan).
    const preferBbox = paintPlan.preferBbox || (hasInkBox && !wordHighlight);
    const y =
      preferBbox && bboxY != null
        ? bboxY
        : resolvePdfMarkY({
            line: target.line,
            ys,
            bboxY,
            pageHeight,
            preferBbox,
          });
    if (isMarginTarget(target) || shouldUsePaginationEdge(target)) {
      const side = isMarginTarget(target) ? resolveEdgeSide(target) : pageRegion(target);
      const align = shouldUsePaginationEdge(target) ? pageAlign(target) : "";
      setMark({
        page: pageNumber,
        kind: shouldUsePaginationEdge(target) ? "pagination" : "margin",
        side,
        align,
        severity: target.severity,
      });
      scrollToPageRegion(scroller, pageEl, side);
      return;
    }
    let markHeight;
    // Word-level findings: prefer the scanner word bbox (exact glyph box from ML/API).
    // Only fall back to pdf.js text matching when that bbox is missing.
    if (hasInkBox && wordHighlight) {
      const boxH = Math.max(0.012, Number(bbox.h) || 0.022);
      markHeight = boxH * pageHeight;
      setMark({
        page: pageNumber,
        kind: "box",
        severity: target.severity,
        top: `${Number(bbox.y) * 100}%`,
        left: `${Number(bbox.x) * 100}%`,
        width: `${Math.max(0.02, Number(bbox.w)) * 100}%`,
        height: `${boxH * 100}%`,
      });
      scrollMarkIntoView(scroller, elementTopIn(scroller, pageEl, Number(bbox.y) * pageHeight), markHeight);
      return;
    }
    // Whole-word only: XAI excerpt is the full token (e.g. "Research" or a lone letter)
    // and never a longer soft-wrapped run that merely contains the word.
    const wordItem = wordHighlight
      ? findPdfWordItem(
          textItemsRef.current.get(pageNumber) || [],
          target.excerpt,
          y ?? bboxY,
          target.word_index ?? target.wordIndex
        )
      : null;
    if (wordItem) {
      markHeight = Math.max(12, Number(wordItem.height) || 16);
      setMark({
        page: pageNumber,
        kind: "box",
        severity: target.severity,
        top: `${Number(wordItem.top)}px`,
        left: `${(Number(wordItem.left) / pageWidth) * 100}%`,
        width: `${Math.max(1.2, (Number(wordItem.width) / pageWidth) * 100)}%`,
        height: `${markHeight}px`,
      });
      scrollMarkIntoView(scroller, elementTopIn(scroller, pageEl, Number(wordItem.top)), markHeight);
      return;
    }
    if (hasInkBox) {
      const boxH = Math.max(0.012, Number(bbox.h) || 0.022);
      markHeight = boxH * pageHeight;
      setMark({
        page: pageNumber,
        kind: "box",
        severity: target.severity,
        top: `${Number(bbox.y) * 100}%`,
        left: `${Number(bbox.x) * 100}%`,
        width: `${Math.max(0.02, Number(bbox.w)) * 100}%`,
        height: `${boxH * 100}%`,
      });
    } else if (indentIssue) {
      // Indent without bbox: do not invent a line-based mark.
      setMark(null);
      return;
    } else {
      markHeight = Math.max(16, Math.min(28, pageHeight * 0.028));
      const excerptLen = String(target.excerpt || "").trim().length;
      // Short word excerpts: keep the mark narrow instead of a half-page band.
      const widthPct = excerptLen
        ? wordHighlight
          ? Math.max(6, Math.min(28, 4 + excerptLen * 1.1))
          : Math.max(28, Math.min(68, 18 + excerptLen * 0.9))
        : 56;
      const leftPct = Math.max(8, (100 - widthPct) / 2);
      setMark({
        page: pageNumber,
        kind: "box",
        severity: target.severity,
        top: `${y}px`,
        left: `${leftPct}%`,
        width: `${widthPct}%`,
        height: `${markHeight}px`,
      });
    }
    scrollMarkIntoView(scroller, elementTopIn(scroller, pageEl, y), markHeight);
  }, [scrollTarget, highlight, pages, linesReady, frameHeight]);

  if (error) {
    // Manuscript preview must stay on the tracing-style canvas view — never Chrome’s PDF toolbar.
    if (!allowNativeFallback || typeof source !== "string" || !source) {
      return (
        <p className="rounded-lg bg-white px-4 py-3 text-xs text-rose-500 shadow-sm">
          Could not open the PDF page preview. Try selecting the file again.
        </p>
      );
    }
    return (
      <PdfFrame
        src={source}
        page={scrollTarget?.page ?? highlight?.page}
        frameHeight={frameHeight || Math.round((scrollerRef.current?.clientWidth || 640) * (11 / 8.5))}
      />
    );
  }

  const scrollerHeight = fillHeight
    ? "100%"
    : frameHeight > 40
      ? frameHeight
      : "min(70vh, 36rem)";

  return (
    <div
      ref={scrollerRef}
      className={`pp-scroll relative mx-auto w-full overflow-x-hidden overflow-y-auto overscroll-contain rounded-lg bg-[#e8ecf1]${
        fillHeight ? " h-full max-h-full" : ""
      }`}
      style={{ height: scrollerHeight, ...(fillHeight ? { maxHeight: "100%" } : {}) }}
    >
      {busy && !pages.length ? (
        <div className="flex h-48 items-center justify-center gap-2 text-xs text-slate-500">
          <Spinner className="h-4 w-4 text-[#16bfa8]" />
          Opening original PDF…
        </div>
      ) : null}
      <div className="mx-auto flex w-full flex-col items-center gap-5">
        {pages.map((page) => (
          <div
            key={page.pageNumber}
            data-page={page.pageNumber}
            className="relative bg-white shadow-[0_8px_24px_rgba(15,23,42,0.12)]"
            style={{ width: page.width, height: page.height }}
          >
            <canvas data-canvas={page.pageNumber} className="block" />
            {mark?.page === page.pageNumber ? <IssueMark mark={mark} /> : null}
          </div>
        ))}
      </div>
    </div>
  );
}

function waitForWidth(element) {
  return new Promise((resolve) => {
    let frames = 0;
    let settled = false;
    let timer = 0;
    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        frames = 0;
        requestAnimationFrame(check);
      }
    };
    const finish = (width) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      resolve(width > 40 ? width : 640);
    };
    const check = () => {
      if (settled) return;
      // Hidden tabs throttle rAF and may report 0 width - wait until visible.
      if (document.visibilityState === "hidden") return;
      frames += 1;
      const width = element?.clientWidth || 0;
      if (width > 40 || frames > 30) finish(width);
      else requestAnimationFrame(check);
    };
    document.addEventListener("visibilitychange", onVisibility);
    if (document.visibilityState === "visible") requestAnimationFrame(check);
    // Safety: never hang forever if the tab stays hidden.
    timer = window.setTimeout(() => finish(element?.clientWidth || 0), 120000);
  });
}

function docxBody(section) {
  return section.querySelector(":scope > article") || section;
}

function readDocxBlocks(section) {
  // Include headings/lists - scanner line counts cover those blocks, not only <p>.
  return [...docxBody(section).querySelectorAll("p, h1, h2, h3, h4, h5, h6, li")].map((el) => {
    const style = getComputedStyle(el);
    const fontSize = parseFloat(style.fontSize) || 16;
    const lineHeight =
      style.lineHeight === "normal" ? fontSize * 1.15 : parseFloat(style.lineHeight) || fontSize * 1.15;
    const marginTop = parseFloat(style.marginTop) || 0;
    const marginBottom = parseFloat(style.marginBottom) || 0;
    return {
      el,
      lineHeight,
      height: el.offsetHeight || lineHeight,
      leadingLines: Math.max(0, Math.round(marginTop / Math.max(lineHeight, 1))),
      trailingLines: Math.max(0, Math.round(marginBottom / Math.max(lineHeight, 1))),
    };
  });
}

function contentBox(scroller, rect) {
  const frame = scroller.getBoundingClientRect();
  return {
    top: rect.top - frame.top + scroller.scrollTop,
    left: rect.left - frame.left + scroller.scrollLeft,
    width: rect.width,
    height: rect.height,
  };
}

function rangeToRects(range, scroller) {
  const client = [...range.getClientRects()].filter((r) => r.width > 1 && r.height > 1);
  if (client.length) {
    return mergeLineRects(client.map((r) => contentBox(scroller, r)));
  }
  // Zoom/transform engines sometimes yield empty client rects; use the host element.
  const node = range.startContainer?.nodeType === 1 ? range.startContainer : range.startContainer?.parentElement;
  const el = node?.closest?.("p, h1, h2, h3, h4, h5, h6, li, td, th, div") || node;
  if (!el?.getBoundingClientRect) return [];
  const rect = el.getBoundingClientRect();
  if (rect.width < 2 || rect.height < 2) return [];
  return [contentBox(scroller, rect)];
}

function textRangesIn(section, needle) {
  const ranges = [];
  if (!needle) return ranges;
  docxBody(section)
    .querySelectorAll("p, h1, h2, h3, h4, h5, h6, li, td, th")
    .forEach((paragraph) => {
      const walker = document.createTreeWalker(paragraph, NodeFilter.SHOW_TEXT);
      const nodes = [];
      let raw = "";
      while (walker.nextNode()) {
        const node = walker.currentNode;
        nodes.push({ node, start: raw.length });
        raw += node.nodeValue || "";
      }
      if (!raw.trim()) return;
      const { text, map } = normalizedIndex(raw);
      const locate = (rawIndex, isEnd) => {
        for (let i = nodes.length - 1; i >= 0; i -= 1) {
          const { node, start } = nodes[i];
          const within = isEnd ? rawIndex > start : rawIndex >= start;
          if (within) return [node, Math.min(node.nodeValue.length, rawIndex - start)];
        }
        return [nodes[0].node, 0];
      };
      // Collect every occurrence - adjacent issues often share a short needle.
      // Single-word needles use word boundaries so "Research" never hits "researching"
      // or paints a longer soft-wrapped phrase that merely contains the token.
      const indexes = /\s/.test(needle)
        ? (() => {
            const found = [];
            let searchFrom = 0;
            while (searchFrom < text.length) {
              const index = text.indexOf(needle, searchFrom);
              if (index < 0) break;
              found.push(index);
              searchFrom = index + Math.max(1, needle.length);
            }
            return found;
          })()
        : wordMatchIndexes(text, needle);
      indexes.forEach((index) => {
        if (map[index] == null) return;
        const startRaw = map[index];
        const endRaw = (map[index + needle.length - 1] ?? startRaw) + 1;
        const range = document.createRange();
        const [startNode, startOffset] = locate(startRaw, false);
        const [endNode, endOffset] = locate(endRaw, true);
        range.setStart(startNode, startOffset);
        range.setEnd(endNode, endOffset);
        ranges.push(range);
      });
    });
  return ranges;
}

function lineCountBox(section, line, scroller, { paragraphStart = false } = {}) {
  const blocks = readDocxBlocks(section);
  if (!blocks.length) return null;
  const hit = visualLineTarget(blocks, line || 1);
  let index = hit.index;
  if (index < 0) return null;
  // Prefer a paragraph that still has visible text (never paint a blank spacer).
  const hasText = (block) => Boolean(String(block?.el?.textContent || "").trim());
  if (!hasText(blocks[index])) {
    let found = -1;
    for (let step = 0; step < blocks.length; step += 1) {
      const after = index + step;
      const before = index - step;
      if (after < blocks.length && hasText(blocks[after])) {
        found = after;
        break;
      }
      if (step && before >= 0 && hasText(blocks[before])) {
        found = before;
        break;
      }
    }
    if (found < 0) return null;
    index = found;
  }
  const block = blocks[index];
  const rect = block.el.getBoundingClientRect();
  const scale = block.el.offsetHeight ? rect.height / block.el.offsetHeight : 1;
  const base = contentBox(scroller, rect);
  // Indent / paragraph-start issues must stay on the first visual line, never mid/last.
  const delta = paragraphStart ? 0 : index === hit.index ? hit.delta : 0;
  const top = base.top + Math.max(0, delta) * scale;
  const height = Math.max(12, Math.min(block.lineHeight * scale, base.height || block.lineHeight * scale));
  // Soft-wrapped paragraphs expose one client rect per visual line - paint that
  // ink box instead of the full paragraph width (avoids blank right/side space).
  try {
    const range = document.createRange();
    range.selectNodeContents(block.el);
    const ink = [...range.getClientRects()]
      .filter((box) => box.width > 2 && box.height > 2)
      .map((box) => contentBox(scroller, box));
    if (ink.length) {
      const lineIndex = paragraphStart
        ? 0
        : Math.min(
            ink.length - 1,
            Math.max(0, Math.round(Math.max(0, delta) / Math.max(1, block.lineHeight)))
          );
      const chosen = ink[lineIndex] || ink[0];
      return {
        rects: [{ top: chosen.top, left: chosen.left, width: Math.max(chosen.width, 24), height: Math.max(12, chosen.height) }],
        top: chosen.top,
        height: Math.max(12, chosen.height),
      };
    }
  } catch {
    /* fall through to paragraph band */
  }
  return { rects: [{ top, left: base.left, width: Math.max(base.width, 24), height }], top, height };
}

/**
 * Where an issue really sits in the rendered Word pages.
 * When a scanner line is present, that line always disambiguates excerpt hits
 * so issues on lines 13 / 14 / 15 never collapse onto one highlight.
 * Indentation is paragraph-start only - keep the first-line excerpt, never snap to mid/last.
 */
function locateDocxBox(
  sections,
  pageNumber,
  line,
  excerpt,
  scroller,
  { searchRadius = 2, paragraphStart = false, exactOnly = false } = {}
) {
  const reported = sections[pageNumber - 1];
  const estimate = reported ? lineCountBox(reported, line, scroller, { paragraphStart }) : null;
  const needles = excerptNeedles(excerpt, { paragraphStart, exactOnly });
  const hasLine = line != null && line !== "" && Number.isFinite(Number(line));

  const pack = (rects) => {
    if (!rects?.length) return null;
    if (paragraphStart) {
      const first = rects[0];
      return { rects: [first], top: first.top, height: first.height };
    }
    const last = rects[rects.length - 1];
    return { rects, top: rects[0].top, height: last.top + last.height - rects[0].top };
  };

  const allCandidates = [];
  // Word pins on large DOCX files often drift far from the estimated page —
  // search the whole document so we do not settle on a repeated token nearby.
  const radius = exactOnly
    ? sections.length
    : Math.max(1, Math.min(sections.length, Number(searchRadius) || 2));
  for (const needle of needles) {
    for (const page of pagesByDistance(pageNumber, sections.length, radius)) {
      const ranges = textRangesIn(sections[page - 1], needle);
      if (!ranges.length) continue;
      const candidates = ranges
        .map((range) => rangeToRects(range, scroller))
        .filter((rects) => rects.length);
      for (const rects of candidates) {
        allCandidates.push({ page, rects, needleLen: needle.length });
      }
    }
  }

  // If the reported page is out of sync, search the whole document once.
  if (!allCandidates.length && needles.length && sections.length > radius * 2) {
    for (const needle of needles) {
      for (let page = 1; page <= sections.length; page += 1) {
        const ranges = textRangesIn(sections[page - 1], needle);
        for (const range of ranges) {
          const rects = rangeToRects(range, scroller);
          if (rects.length) allCandidates.push({ page, rects, needleLen: needle.length });
        }
      }
    }
  }

  if (allCandidates.length) {
    // Prefer longer needle matches on the reported page, then disambiguate by line.
    const reportedHits = allCandidates.filter((item) => item.page === pageNumber);
    const pool = reportedHits.length ? reportedHits : allCandidates;
    const maxLen = Math.max(...pool.map((item) => item.needleLen));
    const bestNeedle = pool.filter((item) => item.needleLen === maxLen);
    const best =
      hasLine && estimate && !paragraphStart
        ? pickBestRects(
            bestNeedle.map((item) => item.rects),
            estimate.top
          )
        : bestNeedle[0].rects;
    const boxed = pack(best);
    if (boxed) {
      // Indent: keep the start-of-paragraph excerpt even when the line estimate drifted.
      if (paragraphStart) return boxed;
      // Unique excerpt on this page (e.g. "Figure 3 …") beats a drifted line estimate —
      // later caption issues were snapping to the wrong row when DOCX line indices drifted.
      const uniqueExcerpt =
        bestNeedle.length === 1 ||
        (reportedHits.length > 0 &&
          reportedHits.filter((item) => item.needleLen === maxLen).length === 1);
      if (
        hasLine &&
        estimate &&
        !uniqueExcerpt &&
        Math.abs(boxed.top - estimate.top) > Math.max(28, estimate.height * 2)
      ) {
        return estimate;
      }
      return boxed;
    }
  }
  return estimate;
}

/** Always leave a visible mark on the target page when line/excerpt locate fails. */
function fallbackDocxBox(pageEl, line, scroller, { paragraphStart = false } = {}) {
  if (!pageEl) return null;
  const byLine = lineCountBox(pageEl, line, scroller, { paragraphStart });
  if (byLine) return byLine;
  const body = docxBody(pageEl);
  const rect = body.getBoundingClientRect();
  const base = contentBox(scroller, rect);
  // Thin band near the top of the page body - never flood the whole sheet.
  const height = Math.max(18, Math.min(36, base.height * 0.04 || 24));
  return {
    rects: [{ top: base.top + 8, left: base.left, width: Math.max(base.width, 24), height }],
    top: base.top + 8,
    height,
  };
}

function paintBoxes(scroller, rects, severity) {
  const paint = hitPaint(severity);
  rects.forEach((rect) => {
    const box = document.createElement("div");
    box.className = "pp-issue-box";
    box.style.setProperty("--pp-hit-bg", paint.bg);
    box.style.setProperty("--pp-hit-edge", paint.edge);
    box.style.top = `${rect.top - 2}px`;
    box.style.left = `${rect.left - 3}px`;
    box.style.width = `${rect.width + 6}px`;
    box.style.height = `${rect.height + 4}px`;
    scroller.appendChild(box);
  });
}

function DocxFilePreview({ file, scrollTarget, highlight, paged, pageCountHint = 0, fillHeight = false }) {
  const hostRef = useRef(null);
  const scrollRef = useRef(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [frameHeight, setFrameHeight] = useState(0);
  const [pagesReady, setPagesReady] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let observer;

    async function render() {
        setBusy(true);
        setError("");
        setFrameHeight(0);
        setPagesReady(0);
        try {
        if (!hostRef.current) return;
        hostRef.current.innerHTML = "";
        await renderAsync(file, hostRef.current, undefined, {
          inWrapper: true,
          ignoreWidth: false,
          ignoreHeight: false,
          ignoreFonts: false,
          breakPages: true,
          ignoreLastRenderedPageBreak: false,
          renderHeaders: true,
          renderFooters: true,
          renderFootnotes: true,
          renderEndnotes: true,
          useBase64URL: true,
        });
        if (cancelled || !hostRef.current) return;
        // Let layout settle, then recover pages when Word soft-breaks were stripped on re-save.
        await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        if (cancelled || !hostRef.current) return;
        paginateOversizedDocxSection(hostRef.current);
        // If the scan saw many more pages than docx-preview emitted, split again after paint.
        const hint = Math.max(0, Math.round(Number(pageCountHint) || 0));
        if (hint > 0) {
          const count = hostRef.current.querySelectorAll(".docx-wrapper > section").length;
          if (count > 0 && count < hint * 0.6) {
            paginateOversizedDocxSection(hostRef.current);
          }
        }
        setPagesReady(hostRef.current.querySelectorAll(".docx-wrapper > section").length);

        const fit = () => {
          const host = hostRef.current;
          const wrapper = host?.querySelector(".docx-wrapper");
          const page = host?.querySelector(".docx-wrapper > section");
          if (!wrapper || !page || !host.clientWidth) return;
          // Clear prior scale so measurements are in unscaled layout pixels.
          wrapper.style.zoom = "";
          wrapper.style.transform = "";
          wrapper.style.transformOrigin = "0 0";
          wrapper.style.width = "";
          host.style.height = "";
          const pageWidth = page.offsetWidth || page.scrollWidth;
          const sheetHeight = parseFloat(getComputedStyle(page).minHeight) || 0;
          const pageHeight = sheetHeight > 40 ? sheetHeight : pageWidth * (11 / 8.5);
          const scale = paged
            ? fitPageScale({
                pageWidth,
                pageHeight,
                boxWidth: host.clientWidth,
                maxHeight: onePageHeight(window.innerHeight),
              })
            : Math.min(1, host.clientWidth / Math.max(1, pageWidth));
          // transform (not CSS zoom) keeps getClientRects in on-screen pixels for tracing.
          wrapper.style.transformOrigin = "0 0";
          wrapper.style.width = `${host.clientWidth / Math.max(scale, 0.05)}px`;
          wrapper.style.transform = `scale(${scale})`;
          host.style.height = `${Math.ceil(wrapper.scrollHeight * scale)}px`;
          const sections = host.querySelectorAll(".docx-wrapper > section");
          sections.forEach((section, index) => {
            section.dataset.page = String(index + 1);
          });
          if (paged && pageHeight > 40) {
            const height = Math.round(pageHeight * scale);
            setFrameHeight((current) => (Math.abs(current - height) > 1 ? height : current));
          }
        };
        fit();
        observer = new ResizeObserver(fit);
        observer.observe(hostRef.current);
        onResize = fit;
        window.addEventListener("resize", onResize);
      } catch {
        if (!cancelled) setError("Could not render this Word document as originally laid out.");
      } finally {
        if (!cancelled) setBusy(false);
      }
    }

    let onResize = null;
    void render();
    return () => {
      cancelled = true;
      observer?.disconnect();
      if (onResize) window.removeEventListener("resize", onResize);
    };
  }, [file, paged, pageCountHint]);

  useEffect(() => {
    const root = hostRef.current;
    const scroller = scrollRef.current;
    if (!root || !scroller || busy) return;
    const target = targetFrom(scrollTarget, highlight);
    // Never invent page 1 when the issue has no page pin.
    if (target.page == null) return;
    const sections = [...root.querySelectorAll(".docx-wrapper > section")];
    if (!sections.length) return;
    clearIssueMarks(scroller);
    const resolved = resolveDocxPageIndex(sections, target, pageCountHint || pagesReady);
    if (!resolved) return;
    const { index, pageNumber } = resolved;
    const pageEl = sections[index];
    if (!pageEl) return;

    if (isMarginTarget(target) || shouldUsePaginationEdge(target)) {
      const side = isMarginTarget(target) ? resolveEdgeSide(target) : pageRegion(target);
      // Default pagination chip to the right when mechanics say "top right" or omit align.
      const align = shouldUsePaginationEdge(target)
        ? pageAlign(target) || "right"
        : "";
      paintMarginHit(pageEl, side, target.severity, align);
      if (paged) scrollToPageRegion(scroller, pageEl, side);
      else pageEl.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }

    const searchRadius =
      sections.length < Math.max(8, Number(pageCountHint) || 0) * 0.7 ? sections.length : 3;
    const paintPlan = resolveIssuePaintPlan(target);
    const paragraphStart = paintPlan.paragraphStart;
    const exactOnly = paintPlan.exactOnly;
    const box =
      locateDocxBox(sections, pageNumber, target.line, target.excerpt || target.finding, scroller, {
        searchRadius,
        paragraphStart,
        exactOnly,
      }) || fallbackDocxBox(pageEl, target.line, scroller, { paragraphStart });
    if (!box) return;
    paintBoxes(scroller, box.rects, target.severity);
    if (paged) {
      scrollMarkIntoView(scroller, box.top, box.height);
      return;
    }
    scroller.querySelector(".pp-issue-box")?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [scrollTarget, highlight, busy, frameHeight, paged, pageCountHint, pagesReady]);

  // Single scrollport only (same as PDF paged preview). A wrapper + inner
  // overflow-y-auto pair reintroduced a second scrollbar in Mechanics preview.
  return (
    <div
      ref={scrollRef}
      className={
        paged
          ? `pp-scroll relative mx-auto min-h-[12rem] w-full overflow-x-hidden overflow-y-auto overscroll-contain${
              fillHeight ? " h-full max-h-full min-h-0" : ""
            }`
          : `relative min-h-[12rem]${fillHeight ? " h-full min-h-0" : ""}`
      }
      style={
        paged
          ? {
              height: fillHeight ? "100%" : frameHeight || "70vh",
              ...(fillHeight ? { maxHeight: "100%" } : {}),
            }
          : undefined
      }
    >
      {busy && (
        <div className="absolute inset-0 z-10 flex items-center justify-center gap-2 bg-[#e8ecf1]/80 text-xs text-slate-500">
          <Spinner className="h-4 w-4 text-[#16bfa8]" />
          Opening original document…
        </div>
      )}
      {error ? (
        <p className="rounded-lg bg-white px-4 py-3 text-xs text-rose-500 shadow-sm">{error}</p>
      ) : null}
      <div ref={hostRef} className={paged ? "pp-docx-host pp-docx-host--paged" : "pp-docx-host"} />
    </div>
  );
}

function TextPagesPreview({ pages, scrollTarget, highlight, emptyLabel, paged, fillHeight = false }) {
  const lineRefs = useRef(new Map());
  const scrollerRef = useRef(null);
  const [frameHeight, setFrameHeight] = useState(0);

  useEffect(() => {
    if (!paged) return;
    const page = scrollerRef.current?.querySelector("article[data-page]");
    if (!page) return;
    const height = Math.round(page.getBoundingClientRect().height);
    if (height > 40) setFrameHeight(Math.min(height, onePageHeight(window.innerHeight)));
  }, [paged, pages]);

  useEffect(() => {
    const target = targetFrom(scrollTarget, highlight);
    // Never invent page 1 when the issue has no page pin.
    if (target.page == null) return;
    const key = `${target.page}:${target.line ?? ""}`;
    const node =
      (target.line != null ? lineRefs.current.get(key) : null) ||
      scrollerRef.current?.querySelector(`article[data-page="${target.page}"]`);
    const scroller = scrollerRef.current;
    const pageEl = scroller?.querySelector(`article[data-page="${target.page}"]`);
    if (paged && scroller && pageEl && (isMarginTarget(target) || shouldUsePaginationEdge(target))) {
      const side = isMarginTarget(target) ? resolveEdgeSide(target) : pageRegion(target);
      scrollToPageRegion(scroller, pageEl, side);
      return;
    }
    if (paged && scroller && node) {
      scrollMarkIntoView(scroller, elementTopIn(scroller, node), node.getBoundingClientRect().height);
      return;
    }
    if (node?.scrollIntoView) node.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [scrollTarget, highlight, paged, frameHeight, pages]);

  if (!pages.length) {
    return <p className="px-2 text-center text-xs text-slate-500">{emptyLabel}</p>;
  }

  const traced = targetFrom(scrollTarget, highlight);
  const marginTrace = isMarginTarget(traced);
  const paginationBand = shouldUsePaginationEdge(traced);
  const previewPageNums = pages.map((page, index) => pageNumberFromIndex(page.pageIndex, index));
  // Exact page only - never paint page-99 issues onto page 2.
  const tracedPage =
    traced.page != null && previewPageNums.includes(Number(traced.page))
      ? Number(traced.page)
      : null;
  const articles = pages.map((page, index) => {
    const pageNum = previewPageNums[index];
    const lines = page.text.split(/\n/);
    const showEdge = (marginTrace || paginationBand) && tracedPage === pageNum;
    const edgeSide = marginTrace ? resolveEdgeSide(traced) : pageRegion(traced);
    const edgeAlign = paginationBand ? pageAlign(traced) || "right" : "";
    return (
      <article
        key={`${page.pageIndex}-${index}`}
        data-page={pageNum}
        className="relative mx-auto min-h-[28rem] w-full max-w-[460px] bg-white px-[11%] py-[10%] shadow-[0_8px_24px_rgba(15,23,42,0.12)] ring-1 ring-slate-300/70"
      >
        {showEdge ? (
          <IssueMark
            mark={{
              kind: paginationBand ? "pagination" : "margin",
              side: edgeSide,
              align: edgeAlign,
              severity: traced.severity,
            }}
          />
        ) : null}
        <p className="mb-3 text-[10px] font-bold uppercase tracking-wide text-slate-400">
          Page {pageNum}
        </p>
        <div className="space-y-0.5">
          {lines.map((lineText, lineIdx) => {
            const lineNum = lineIdx + 1;
            const refKey = `${pageNum}:${lineNum}`;
            const lineHit =
              !marginTrace &&
              !paginationBand &&
              tracedPage === pageNum &&
              traced.line === lineNum;
            const paint = lineHit ? hitPaint(traced.severity) : null;
            return (
              <p
                key={refKey}
                ref={(el) => {
                  if (el) lineRefs.current.set(refKey, el);
                  else lineRefs.current.delete(refKey);
                }}
                data-page={pageNum}
                data-line={lineNum}
                className={`whitespace-pre-wrap text-left font-['Times_New_Roman',Georgia,'Times',serif] text-[11px] leading-[1.7] text-[#1a1a1a] sm:text-[12px] ${
                  lineHit ? "pp-issue-hit" : ""
                }`}
                style={
                  paint
                    ? { "--pp-hit-bg": paint.bg, "--pp-hit-edge": paint.edge }
                    : undefined
                }
              >
                {lineText || "\u00a0"}
              </p>
            );
          })}
        </div>
      </article>
    );
  });

  if (paged) {
    return (
      <div
        ref={scrollerRef}
        className={`pp-scroll mx-auto w-full overflow-y-auto overscroll-contain${
          fillHeight ? " h-full max-h-full" : ""
        }`}
        style={{
          height: fillHeight ? "100%" : frameHeight || "70vh",
          ...(fillHeight ? { maxHeight: "100%" } : {}),
        }}
      >
        <div className="flex flex-col gap-5">{articles}</div>
      </div>
    );
  }

  return (
    <div ref={scrollerRef} className="pp-scroll mx-auto flex max-h-[min(34rem,68vh)] w-full max-w-[460px] flex-col gap-5 overflow-y-auto">
      {articles}
    </div>
  );
}

function DocxUrlPreview({ url, name, scrollTarget, highlight, paged, pageCountHint = 0, fillHeight = false }) {
  const [file, setFile] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setFile(null);
    setError("");
    fetch(url)
      .then((res) => {
        if (!res.ok) throw new Error("fetch");
        return res.blob();
      })
      .then((blob) => {
        if (cancelled) return;
        setFile(
          new File([blob], name || "document.docx", {
            type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
          })
        );
      })
      .catch(() => {
        if (!cancelled) setError("Could not open the saved document.");
      });
    return () => {
      cancelled = true;
    };
  }, [url, name]);

  if (error) {
    return <p className="rounded-lg bg-white px-4 py-3 text-xs text-rose-500 shadow-sm">{error}</p>;
  }
  if (!file) {
    return (
      <div className="flex h-48 items-center justify-center gap-2 text-xs text-slate-500">
        <Spinner className="h-4 w-4 text-[#16bfa8]" />
        Opening saved document…
      </div>
    );
  }
  return (
    <DocxFilePreview
      file={file}
      scrollTarget={scrollTarget}
      highlight={highlight}
      paged={paged}
      pageCountHint={pageCountHint}
      fillHeight={fillHeight}
    />
  );
}

function isPresignedUploadUrl(url) {
  // Presigned PUT URLs must never be used as iframe/src or fetch targets for preview.
  // A browser GET against them returns SignatureDoesNotMatch XML.
  return /[?&]X-Amz-Signature=/i.test(String(url || ""));
}

export default function DocumentPagePreview({
  file = null,
  documentUrl = "",
  documentName = "",
  preview,
  scrollTarget = null,
  highlight = null,
  emptyLabel = "No preview available yet.",
  paged = false,
  fillHeight = false,
  loading = false,
  pageCountHint = 0,
}) {
  const safeDocumentUrl = isPresignedUploadUrl(documentUrl) ? "" : documentUrl;
  const kind = fileKind(file) || fileKind({ name: documentName }) || urlKind(safeDocumentUrl);

  if (loading && !file) {
    return (
      <div className="flex h-48 items-center justify-center gap-2 text-xs text-slate-500">
        <Spinner className="h-4 w-4 text-[#16bfa8]" />
        Opening saved document…
      </div>
    );
  }

  if (kind === "pdf" && file) {
    return (
      <PdfFilePreview
        file={file}
        scrollTarget={scrollTarget}
        highlight={highlight}
        paged={paged}
        fillHeight={fillHeight}
      />
    );
  }
  if (kind === "pdf" && safeDocumentUrl) {
    if (paged) {
      return (
        <PdfPagedPreview
          source={safeDocumentUrl}
          scrollTarget={scrollTarget}
          highlight={highlight}
          allowNativeFallback={false}
          fillHeight={fillHeight}
        />
      );
    }
    return <PdfFrame src={safeDocumentUrl} page={scrollTarget?.page ?? highlight?.page} />;
  }
  if (kind === "docx" && file) {
    return (
      <DocxFilePreview
        file={file}
        scrollTarget={scrollTarget}
        highlight={highlight}
        paged={paged}
        pageCountHint={pageCountHint}
        fillHeight={fillHeight}
      />
    );
  }
  if (kind === "docx" && safeDocumentUrl) {
    return (
      <DocxUrlPreview
        url={safeDocumentUrl}
        name={documentName}
        scrollTarget={scrollTarget}
        highlight={highlight}
        paged={paged}
        pageCountHint={pageCountHint}
        fillHeight={fillHeight}
      />
    );
  }

  const pages = pagesFromPreview(preview);
  return (
    <TextPagesPreview
      pages={pages}
      scrollTarget={scrollTarget}
      highlight={highlight}
      emptyLabel={emptyLabel}
      paged={paged}
      fillHeight={fillHeight}
    />
  );
}

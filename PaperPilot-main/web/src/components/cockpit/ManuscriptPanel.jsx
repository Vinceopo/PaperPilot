import { useEffect, useRef, useState } from "react";
import { ChevronDown, TriangleAlert } from "lucide-react";
import { normalizeTitle } from "../../lib/scannedLibrary.js";
import {
  MANUSCRIPT_ACCEPT_ATTRIBUTE,
  MANUSCRIPT_ACCEPTED_EXTENSIONS,
  getFileRejection,
  maxUploadBytesForPlan,
} from "../../lib/uploadLimits.js";
import {
  formatFileSize,
  manuscriptPickerLimitHint,
  namedOversizeFileMessage,
} from "../../lib/formatFileSize.js";
import ConfirmDialog from "../ConfirmDialog.jsx";
import Spinner from "../Spinner.jsx";
import DocumentLoader from "../DocumentLoader.jsx";
import DocumentPagePreview from "./DocumentPagePreview.jsx";
import { ShowStepsRow } from "./UploadJourneyModal.jsx";

function validateFile(file, maxBytes) {
  if (!file) return "Choose a manuscript.";
  const ext = `.${file.name.split(".").pop()?.toLowerCase()}`;
  if (!MANUSCRIPT_ACCEPTED_EXTENSIONS.includes(ext)) return "type";
  if (file.size > maxBytes) return "size";
  return "";
}

function rejectionMessage(rejection, tier, maxBytes) {
  if (!rejection) return "";
  if (rejection.kind === "type") {
    return `'${rejection.name}' isn't a supported file type. Please upload a PDF (${MANUSCRIPT_ACCEPTED_EXTENSIONS.join(", ")}).`;
  }
  return namedOversizeFileMessage(rejection, tier, maxBytes);
}

/**
 * manuscripts - shared library entries from My Manuscripts (same source of truth).
 */
export default function ManuscriptPanel({
  mechanicsSelected = true,
  manuscripts = [],
  onSelectManuscript,
  onUpload,
  onFilePick,
  onPreview,
  uploadCancelKey = 0,
  onCancel,
  onShowSteps,
  busy,
  tier = "free",
}) {
  const maxBytes = maxUploadBytesForPlan(tier);
  const inputRef = useRef(null);
  const dropRef = useRef(null);
  const pulseTimer = useRef(0);
  const previewRequest = useRef(0);
  const pickRequest = useRef(0);
  const [file, setFile] = useState(null);
  const [title, setTitle] = useState("");
  const [manuscriptId, setManuscriptId] = useState("");
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [preview, setPreview] = useState(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [titleOpen, setTitleOpen] = useState(false);
  const [titleMode, setTitleMode] = useState("new");
  const [existingId, setExistingId] = useState("");
  const [titleError, setTitleError] = useState("");
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [pendingUpload, setPendingUpload] = useState(null);
  const [dragOver, setDragOver] = useState(false);
  const [rejection, setRejection] = useState(null);
  const [dropPulse, setDropPulse] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);

  useEffect(() => {
    if (!uploadCancelKey) return;
    setFile(null);
    setSuccess("");
    setError("");
    setTitle("");
    setPreview(null);
    setConfirmOpen(false);
    setPendingUpload(null);
    if (inputRef.current) inputRef.current.value = "";
  }, [uploadCancelKey]);

  async function loadPreview(nextFile) {
    const requestId = ++previewRequest.current;
    if (!nextFile) {
      setPreview(null);
      setPreviewBusy(false);
      return;
    }
    // Arm the DocumentLoader overlay while pdf.js / local page-count work runs.
    setPreviewBusy(true);
    // Browser-local stub so DocumentPagePreview can render the File immediately.
    // No S3 upload / server parse during preview.
    setPreview({
      filename: nextFile.name,
      text_preview: "",
      page_count: 0,
      cloudinary_url: "",
      public_url: "",
    });
    if (!onPreview) {
      if (previewRequest.current === requestId) setPreviewBusy(false);
      return;
    }
    try {
      const data = await onPreview(nextFile);
      if (previewRequest.current !== requestId) return;
      setPreview({
        filename: data?.filename || nextFile.name,
        file_type: data?.file_type,
        text_preview: data?.text_preview || "",
        char_count: data?.char_count || 0,
        page_count: data?.page_count || 0,
        pages: data?.pages || [],
        // Preview must stay local — never attach an upload URL from a legacy server path.
        cloudinary_url: "",
        public_url: "",
      });
    } catch {
      // Keep the local stub; DocumentPagePreview still uses `file`.
    } finally {
      if (previewRequest.current === requestId) setPreviewBusy(false);
    }
  }

  function requestUpload(e) {
    e.preventDefault();
    const issue = validateFile(file, maxBytes);
    if ((issue === "type" || issue === "size") && file) {
      rejectFile(file, issue);
      return;
    }
    setError(issue);
    setSuccess("");
    if (issue) return;
    setManuscriptId("");
    setTitle("");
    setTitleError("");
    setTitleMode("new");
    setExistingId(manuscripts[0]?.id || "");
    setTitleOpen(true);
  }

  function useExistingManuscript(id) {
    const selected = manuscripts.find((item) => item.id === id);
    if (!selected) {
      setTitleError("Choose a manuscript to add this version to.");
      return;
    }
    setManuscriptId(selected.id);
    onSelectManuscript?.(selected.id);
    setTitle("");
    setTitleError("");
    setError("");
    setTitleOpen(false);
    setPendingUpload({
      file,
      title: selected.title,
      manuscriptId: selected.id,
      // Preview is browser-local; S3 upload happens once on confirm.
      documentUrl: "",
    });
    setConfirmOpen(true);
  }

  function submitTitle(event) {
    event.preventDefault();
    if (titleMode === "existing") {
      useExistingManuscript(existingId);
      return;
    }
    const resolvedTitle = title.trim();
    if (!resolvedTitle) {
      setTitleError("Enter a title for a new manuscript.");
      return;
    }
    const match = manuscripts.find(
      (item) => normalizeTitle(item.title) === normalizeTitle(resolvedTitle)
    );
    if (match) {
      setExistingId(match.id);
      setTitleMode("existing");
      setTitleError(
        "That title is already in your library. Continue to save this file as a new version, or enter a different name."
      );
      return;
    }
    setTitleError("");
    setError("");
    setTitleOpen(false);
    setPendingUpload({
      file,
      title: resolvedTitle,
      manuscriptId: "",
      documentUrl: "",
    });
    setConfirmOpen(true);
  }

  async function confirmUpload() {
    if (!pendingUpload) return;
    setConfirmBusy(true);
    try {
      const ok = await onUpload(pendingUpload);
      if (ok) {
        setFile(null);
        setPreview(null);
        if (inputRef.current) inputRef.current.value = "";
        setSuccess("Manuscript uploaded completely.");
        setConfirmOpen(false);
        setPendingUpload(null);
      } else {
        setConfirmOpen(false);
        setPendingUpload(null);
      }
    } finally {
      setConfirmBusy(false);
    }
  }

  const showPreview = Boolean(file);
  const panelBusy = busy || previewBusy || confirmBusy;
  const previewUploading = Boolean(busy || confirmBusy);
  const previewPreparing = Boolean(previewBusy && file && !previewUploading);
  const canPickFile = Boolean(mechanicsSelected && !panelBusy);

  function rejectFile(next, kind) {
    setFile(null);
    setPreview(null);
    setError("");
    setSuccess("");
    onFilePick?.(null);
    if (inputRef.current) inputRef.current.value = "";
    setRejection({ kind, name: next.name, size: next.size });
    setDropPulse(true);
    window.clearTimeout(pulseTimer.current);
    pulseTimer.current = window.setTimeout(() => setDropPulse(false), 1600);
    dropRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    dropRef.current?.focus();
  }

  async function applyFile(next) {
    if (!canPickFile && next) return;
    if (inputRef.current) inputRef.current.value = "";
    const pickId = ++pickRequest.current;
    const issue = next ? await getFileRejection(next, "manuscript", maxBytes) : "";
    if (pickRequest.current !== pickId) return;
    if (issue) {
      rejectFile(next, issue);
      return;
    }
    setFile(next);
    setError("");
    setSuccess("");
    onFilePick?.(next);
    if (next) void loadPreview(next);
    else setPreview(null);
  }

  function chooseAnotherFile() {
    setRejection(null);
    if (canPickFile) inputRef.current?.click();
  }

  function onDropZoneDragOver(e) {
    e.preventDefault();
    e.stopPropagation();
    if (!canPickFile) return;
    setDragOver(true);
  }

  function onDropZoneDragLeave(e) {
    e.preventDefault();
    if (e.currentTarget.contains(e.relatedTarget)) return;
    setDragOver(false);
  }

  function onDropZoneDrop(e) {
    e.preventDefault();
    e.stopPropagation();
    setDragOver(false);
    if (!canPickFile) return;
    const next = e.dataTransfer?.files?.[0] || null;
    if (!next) return;
    void applyFile(next);
  }

  return (
    <section
      className={`pp-panel-pad relative flex w-full flex-col rounded-xl border p-5 shadow-sm transition sm:p-8 md:p-10 ${
        mechanicsSelected
          ? "border-slate-200 bg-white"
          : "border-slate-200 bg-white opacity-50 grayscale"
      }`}
      aria-disabled={!mechanicsSelected}
    >
      <div className="shrink-0">
        <ShowStepsRow step={2} onShowSteps={onShowSteps} />
      </div>
      <h2 className="mt-2 shrink-0 text-2xl font-bold text-[#172033]">Upload Manuscript</h2>
      <p className="mt-2 max-w-3xl shrink-0 text-sm leading-relaxed text-slate-500">
        Upload the manuscript you want to check against the confirmed format guide.
      </p>

      <form onSubmit={requestUpload} className="mt-5 flex flex-col gap-3">
        <div className="flex flex-col gap-4">
          <label
            ref={dropRef}
            tabIndex={-1}
            onDragEnter={onDropZoneDragOver}
            onDragOver={onDropZoneDragOver}
            onDragLeave={onDropZoneDragLeave}
            onDrop={onDropZoneDrop}
            className={`relative flex shrink-0 flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 text-center transition outline-none ${
              showPreview ? "min-h-[6.5rem] py-3" : "min-h-56"
            } ${
              dropPulse
                ? "border-rose-400 bg-rose-50 ring-2 ring-rose-300"
                : dragOver && canPickFile
                ? "cursor-copy border-[#0d9488] bg-[#e7faf6] ring-2 ring-[#16bfa8]/35"
                : canPickFile
                  ? "cursor-pointer border-[#18bda9] bg-[#f7fcfc] hover:bg-[#f0fbf9]"
                  : mechanicsSelected
                    ? "cursor-wait border-[#18bda9] bg-[#f7fcfc]"
                    : "cursor-not-allowed border-slate-300 bg-slate-50"
            }`}
          >
            <>
              {!showPreview && (
                <span className="grid h-11 w-11 place-items-center rounded-full bg-[#dcf7f2] text-3xl font-light text-[#16bfa8]">
                  ↑
                </span>
              )}
              <p className={`text-sm font-bold text-slate-700 ${showPreview ? "" : "mt-3"}`}>
                {dragOver && canPickFile
                  ? "Release to upload"
                  : file
                    ? file.name
                    : "Drop your manuscript here"}
              </p>
              <p className="mt-1.5 text-sm text-slate-500">
                {file
                  ? previewPreparing
                    ? `${formatFileSize(file.size)} · Preparing document preview…`
                    : previewUploading
                      ? `${formatFileSize(file.size)} · Uploading - see progress in the preview`
                      : `${formatFileSize(file.size)} · Confirm Upload when ready`
                  : `Drag & drop or browse · ${manuscriptPickerLimitHint(tier, maxBytes)}`}
              </p>
              <span
                className={`rounded-full border border-[#16bfa8] bg-white px-6 py-2 text-sm font-semibold text-[#109b89] ${
                  showPreview ? "mt-2" : "mt-4"
                }`}
              >
                Browse files
              </span>
            </>
            <input
              ref={inputRef}
              type="file"
              disabled={!canPickFile}
              accept={MANUSCRIPT_ACCEPT_ATTRIBUTE}
              className="sr-only"
              onChange={(e) => {
                const next = e.target.files?.[0] || null;
                void applyFile(next);
              }}
            />
          </label>

          {showPreview && (
            // Cap preview height so Cancel / Upload stay on-screen at 100% zoom.
            // Pages still scroll inside the preview; the page can scroll if needed.
            <div className="relative flex h-[min(28rem,46vh)] min-h-[14rem] flex-col overflow-hidden rounded-xl border border-slate-200 bg-[#e8ecf1]">
              <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200/80 bg-[#f3f5f7] px-4 py-2">
                <p className="text-[10px] font-bold uppercase tracking-wider text-slate-500">
                  Manuscript preview
                </p>
                {previewUploading ? (
                  <span className="text-[10px] font-semibold text-[#0d9488]">Uploading…</span>
                ) : previewPreparing ? (
                  <span className="text-[10px] font-semibold text-[#0d9488]">Preparing…</span>
                ) : preview?.page_count && file?.name?.toLowerCase().endsWith(".pdf") ? (
                  <span className="text-[10px] font-semibold text-slate-400">
                    {preview.page_count} page{preview.page_count === 1 ? "" : "s"} · scroll to read
                  </span>
                ) : (
                  <span className="text-[10px] font-semibold text-slate-400">
                    Original document · scroll to read
                  </span>
                )}
              </div>

              <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden bg-[#e8ecf1] p-3">
                {preview?.error ? (
                  <p className="rounded-lg bg-white px-4 py-3 text-xs text-rose-500 shadow-sm">
                    {preview.error}
                  </p>
                ) : (
                  <div
                    className={
                      previewPreparing || previewUploading
                        ? "pointer-events-none min-h-0 flex-1 overflow-hidden"
                        : "min-h-0 flex-1 overflow-hidden"
                    }
                    aria-hidden={previewPreparing || previewUploading || undefined}
                  >
                    {/* Same paged PDF/DOCX display as Issue Tracing — document only, no highlights/XAI.
                        Only this preview (page stack) scrolls; the outer panel must not. */}
                    <DocumentPagePreview
                      file={file}
                      preview={preview}
                      documentUrl=""
                      documentName={file?.name || preview?.filename || ""}
                      emptyLabel="No manuscript preview available yet."
                      paged
                      fillHeight
                      pageCountHint={preview?.page_count || 0}
                    />
                  </div>
                )}

                {(previewPreparing || previewUploading) && (
                  <div
                    className="absolute inset-0 z-20 flex touch-none flex-col items-center justify-center gap-3 overflow-hidden overscroll-none bg-[#e8ecf1]/88 px-3 backdrop-blur-[2px]"
                    role="status"
                    aria-live="polite"
                  >
                    <DocumentLoader className="h-24 w-24" />
                    <p className="text-sm font-bold text-slate-800">
                      {previewUploading ? "Uploading manuscript…" : "Opening manuscript preview…"}
                    </p>
                    <p className="max-w-[16rem] text-center text-[11px] leading-relaxed text-slate-500">
                      {previewUploading
                        ? "Please wait while your academic document is saved. The upload button unlocks when this finishes."
                        : "Please wait while your academic document is prepared for display."}
                    </p>
                  </div>
                )}
              </div>
              <p className="shrink-0 border-t border-slate-200/80 bg-[#f3f5f7] px-4 py-1.5 text-[10px] text-slate-400">
                {previewUploading
                  ? "Uploading in progress - stay on this page until it completes."
                  : previewPreparing
                    ? "Preparing live preview of your academic document…"
                    : "Live preview — scroll inside to read pages."}
              </p>
            </div>
          )}
        </div>

        <ConfirmDialog
          open={Boolean(error)}
          title="Something went wrong"
          message={error}
          confirmLabel="OK"
          cancelLabel={null}
          tone="danger"
          onConfirm={() => setError("")}
          onCancel={() => setError("")}
        />
        {success && !error && (
          <p className="shrink-0 text-xs font-semibold text-emerald-600" role="status">
            {success}
          </p>
        )}

        <div className="sticky bottom-0 z-10 -mx-8 flex shrink-0 gap-3 border-t border-slate-100 bg-white px-8 pb-1 pt-3 md:-mx-10 md:px-10">
          <button
            type="button"
            onClick={() => {
              if (file) setCancelOpen(true);
              else onCancel?.();
            }}
            disabled={previewUploading}
            className="rounded-lg border border-slate-200 bg-white px-7 py-3 text-sm font-semibold text-slate-600 transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={!mechanicsSelected || !file || panelBusy}
            className="inline-flex flex-1 items-center justify-center gap-2 rounded-lg bg-[#16bfa8] py-3 text-sm font-bold text-white transition hover:bg-[#12ae99] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {previewUploading ? (
              <>
                <Spinner /> Uploading…
              </>
            ) : previewPreparing ? (
              <>
                <Spinner /> Preparing preview…
              </>
            ) : (
              "Upload manuscript"
            )}
          </button>
        </div>
      </form>

      {titleOpen && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-slate-900/40 p-5" role="dialog" aria-modal="true" aria-labelledby="manuscript-title-heading">
          <form onSubmit={submitTitle} className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl">
            <h3 id="manuscript-title-heading" className="text-lg font-bold text-[#172033]">
              Manuscript title
            </h3>
            <p className="mt-1 text-xs leading-relaxed text-slate-500">
              {manuscripts.length
                ? "Save this file as a new version of a title you already have, or give it a new title."
                : "This name must be unique. You can still change the file before you confirm the upload."}
            </p>
            {manuscripts.length > 0 && (
              <div className="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-2">
                <button
                  type="button"
                  onClick={() => {
                    setTitleMode("new");
                    setTitleError("");
                  }}
                  className={`min-h-11 rounded-lg px-3 py-2.5 text-sm font-semibold sm:min-h-0 sm:py-2 sm:text-xs ${
                    titleMode === "new"
                      ? "bg-[#e7f8f5] text-[#0f766e] ring-1 ring-[#16bfa8]"
                      : "bg-slate-50 text-slate-500 hover:bg-slate-100"
                  }`}
                >
                  New title
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setTitleMode("existing");
                    setTitleError("");
                    if (!existingId) setExistingId(manuscripts[0]?.id || "");
                  }}
                  className={`min-h-11 rounded-lg px-3 py-2.5 text-sm font-semibold sm:min-h-0 sm:py-2 sm:text-xs ${
                    titleMode === "existing"
                      ? "bg-[#e7f8f5] text-[#0f766e] ring-1 ring-[#16bfa8]"
                      : "bg-slate-50 text-slate-500 hover:bg-slate-100"
                  }`}
                >
                  Use an existing title
                </button>
              </div>
            )}
            {titleMode === "existing" && manuscripts.length > 0 ? (
              <label className="mt-4 block text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Existing title
                <span className="relative mt-2 block">
                  <select
                    autoFocus
                    value={existingId}
                    onChange={(e) => {
                      setExistingId(e.target.value);
                      setTitleError("");
                    }}
                    className="h-11 w-full appearance-none rounded-lg border border-slate-200 bg-[#f8f9fb] py-2 pl-3 pr-11 text-sm font-medium normal-case tracking-normal text-slate-700 outline-none focus:border-[#16bfa8]"
                  >
                    {manuscripts.map((item) => {
                      const latest = Number(item.current_version_number || 0);
                      const counted = Number(item.version_count ?? item.versions?.length ?? 0);
                      const shown = latest > 0 ? latest : counted;
                      return (
                        <option key={item.id} value={item.id}>
                          {item.title} · v{shown}.0
                        </option>
                      );
                    })}
                  </select>
                  <ChevronDown
                    className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
                    strokeWidth={2}
                    aria-hidden
                  />
                </span>
              </label>
            ) : (
              <input
                autoFocus
                value={title}
                onChange={(e) => {
                  setTitle(e.target.value);
                  setTitleError("");
                }}
                placeholder="Enter a title"
                className="mt-4 h-11 w-full rounded-lg border border-slate-200 bg-[#f8f9fb] px-3 text-sm text-slate-700 outline-none focus:border-[#16bfa8]"
              />
            )}
            {titleError && <p className="mt-3 text-xs text-rose-500">{titleError}</p>}
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setTitleOpen(false)}
                className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                className="rounded-lg bg-[#16bfa8] px-4 py-2 text-xs font-bold text-[#092823] hover:bg-[#12ae99]"
              >
                Continue
              </button>
            </div>
          </form>
        </div>
      )}

      <ConfirmDialog
        open={confirmOpen}
        title={manuscriptId ? "Upload new version?" : "Upload manuscript?"}
        message={
          pendingUpload
            ? `Save “${pendingUpload.file?.name}” as “${pendingUpload.title}” on the server? File Details opens only after the upload finishes.`
            : ""
        }
        confirmLabel={manuscriptId ? "Upload version" : "Upload & continue"}
        busy={confirmBusy || busy}
        onCancel={() => {
          if (confirmBusy) return;
          setConfirmOpen(false);
          setPendingUpload(null);
        }}
        onConfirm={() => void confirmUpload()}
      />
      <ConfirmDialog
        open={cancelOpen}
        title="Go back to the previous step?"
        message="Your selected manuscript will be discarded and you will return to Step 1. Your chosen format stays selected."
        confirmLabel="Cancel and go back"
        cancelLabel="Stay here"
        tone="danger"
        onCancel={() => setCancelOpen(false)}
        onConfirm={() => {
          setCancelOpen(false);
          previewRequest.current += 1;
          onCancel?.();
        }}
      />
      <ConfirmDialog
        open={rejection != null}
        icon={
          <span className="grid h-11 w-11 place-items-center rounded-full bg-amber-50 text-amber-500">
            <TriangleAlert className="h-6 w-6" aria-hidden="true" />
          </span>
        }
        title={rejection?.kind === "type" ? "Unsupported File Type" : "Upload limit reached"}
        message={rejectionMessage(rejection, tier, maxBytes)}
        confirmLabel={rejection?.kind === "type" ? "Choose Another File" : "Choose a smaller file"}
        cancelLabel=""
        onCancel={() => setRejection(null)}
        onConfirm={chooseAnotherFile}
      />
    </section>
  );
}

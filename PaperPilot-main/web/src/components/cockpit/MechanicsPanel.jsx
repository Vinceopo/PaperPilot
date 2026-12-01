import { useRef, useState } from "react";
import FormatMechanicsFields from "./FormatMechanicsFields.jsx";
import DocumentPagePreview from "./DocumentPagePreview.jsx";
import ConfirmDialog from "../ConfirmDialog.jsx";
import Spinner from "../Spinner.jsx";
import DocumentLoader from "../DocumentLoader.jsx";
import {
  emptyMechanicsForm,
  formHasAnyRule,
  formToRulesForPlan,
  rulesToForm,
  sampleMechanicsForm,
} from "../../lib/formatMechanicsForm.js";
import {
  fillEmptyFieldsWithIgnore,
  ignoredFieldsFromForm,
} from "../../lib/mechanicsValidation.js";
import { downloadSampleMechanics } from "../../api.js";
import { maxUploadBytesForPlan } from "../../lib/uploadLimits.js";
import {
  formatFileSize,
  mechanicsPickerLimitHint,
  oversizeFileMessage,
} from "../../lib/formatFileSize.js";

const ACCEPTED = [".pdf", ".docx"];
const MODES = [
  { id: "upload", label: "Upload a New Format" },
  { id: "customize", label: "Customize a New Format" },
];

function validateFile(file, maxBytes) {
  if (!file) return "Choose a mechanics document.";
  const ext = `.${file.name.split(".").pop()?.toLowerCase()}`;
  if (!ACCEPTED.includes(ext)) return "Mechanics must be a PDF or DOCX file.";
  if (file.size > maxBytes) return "oversize";
  return "";
}

/** Friendly notice when the guide said two different things for the same field. */
function conflictNoticeFromExtract(conflicts) {
  if (!Array.isArray(conflicts) || !conflicts.length) return null;
  const messages = conflicts
    .map((item) => (typeof item?.message === "string" ? item.message.trim() : ""))
    .filter(Boolean);
  if (!messages.length) return null;
  return {
    title:
      messages.length === 1
        ? "We noticed conflicting rules"
        : "We noticed a few conflicting rules",
    message: messages.join("\n\n"),
  };
}

export default function MechanicsPanel({
  items,
  onExtract,
  onSaveProfile,
  busy,
  tier = "free",
}) {
  const maxBytes = maxUploadBytesForPlan(tier);
  const inputRef = useRef(null);
  const dropRef = useRef(null);
  const pulseTimer = useRef(0);
  const [mode, setMode] = useState("upload");
  const [file, setFile] = useState(null);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  /** Persistent note under the Browse filename (survives dismissing the error dialog). */
  const [fileStatus, setFileStatus] = useState("");
  const [uploadForm, setUploadForm] = useState(() => emptyMechanicsForm());
  const [customizeForm, setCustomizeForm] = useState(() => sampleMechanicsForm("My Custom Format"));
  const [extractMeta, setExtractMeta] = useState(null);
  const [extracting, setExtracting] = useState(false);
  const [conflictNotice, setConflictNotice] = useState(null);
  const [confirmAction, setConfirmAction] = useState(null);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [sampleBusy, setSampleBusy] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [oversizeBytes, setOversizeBytes] = useState(null);
  const [dropPulse, setDropPulse] = useState(false);

  const form = mode === "upload" ? uploadForm : customizeForm;
  const setForm = mode === "upload" ? setUploadForm : setCustomizeForm;

  function clearUploadDraft() {
    setFile(null);
    setFileStatus("");
    setExtractMeta(null);
    setConflictNotice(null);
    setUploadForm(emptyMechanicsForm());
    if (inputRef.current) inputRef.current.value = "";
  }

  function switchMode(next) {
    if (next === mode) return;
    setMode(next);
    setError("");
    setSuccess("");
    setConflictNotice(null);
    // Keep upload/customize drafts when switching tabs or leaving the page —
    // only Clear draft (or a successful Save) clears them.
  }

  async function onDownloadSample() {
    setError("");
    setSampleBusy(true);
    try {
      await downloadSampleMechanics();
      setSuccess("Sample format mechanics downloaded. Upload it here whenever you’re ready.");
    } catch (err) {
      setError(err.message || "Could not download the sample format guide.");
    } finally {
      setSampleBusy(false);
    }
  }

  function rejectOversize(nextFile) {
    setFile(null);
    setFileStatus("");
    setExtractMeta(null);
    setConflictNotice(null);
    setError("");
    setSuccess("");
    if (inputRef.current) inputRef.current.value = "";
    setOversizeBytes(nextFile.size);
    setDropPulse(true);
    window.clearTimeout(pulseTimer.current);
    pulseTimer.current = window.setTimeout(() => setDropPulse(false), 1600);
    dropRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    dropRef.current?.focus();
  }

  async function runExtract(nextFile) {
    const issue = validateFile(nextFile, maxBytes);
    if (issue === "oversize") {
      rejectOversize(nextFile);
      return;
    }
    setError(issue === "oversize" ? "" : issue);
    setSuccess("");
    setConflictNotice(null);
    const fileChanged = file !== nextFile;
    setFile(nextFile);
    setFileStatus(issue && issue !== "oversize" ? issue : "");
    // Keep the previous preview mounted while a new extract runs so the PDF/DOCX
    // does not unmount and reload from scratch. Clear meta only when switching files.
    if (fileChanged) {
      setExtractMeta(null);
    }
    if (issue || !nextFile) return;
    setExtracting(true);
    try {
      const data = await onExtract(nextFile);
      if (!data) {
        const message = "Could not extract format mechanics from this file.";
        setFile(nextFile);
        setExtractMeta(null);
        setFileStatus(message);
        setError(message);
        return;
      }
      setExtractMeta({
        source_filename: data.source_filename,
        file_type: data.file_type,
        extracted_text: data.extracted_text || "",
        text_preview: data.text_preview || "",
        page_count: data.page_count || (data.pages || []).length || 0,
        pages: Array.isArray(data.pages) ? data.pages : [],
        assist_items: Array.isArray(data.assist_items) ? data.assist_items : [],
        gemini_available: data.gemini_available !== false,
        gemini_used: Boolean(data.gemini_used),
      });
      setFileStatus("");
      // Fill found rules; any field the guide omits becomes IGNORE (excluded from
      // checking, scoring, and Score Breakdown categories — not a pass).
      // Chosen conflict values are already in data.rules, so they stay filled (not ignored).
      setUploadForm(
        fillEmptyFieldsWithIgnore(
          rulesToForm(data.rules || {}, data.name || nextFile.name.replace(/\.(pdf|docx)$/i, ""))
        )
      );
      setSuccess(
        "Format fields filled from your guide. Editing is optional — save to keep this format in List of Uploaded Formats."
      );
      setConflictNotice(conflictNoticeFromExtract(data.conflicts));
    } catch (err) {
      // Keep `file` so Browse / drop zone still shows the filename after rejection
      // (e.g. multi-column layouts). Clear extract meta so Format Fields stay hidden.
      const message = err.message || "Extraction failed.";
      setExtractMeta(null);
      setFile(nextFile);
      setFileStatus(message);
      setError(message);
    } finally {
      setExtracting(false);
    }
  }

  function requestExtract(nextFile) {
    if (!nextFile) return;
    const issue = validateFile(nextFile, maxBytes);
    if (issue === "oversize") {
      rejectOversize(nextFile);
      return;
    }
    // Show the picked file name on Browse / drop zone immediately (kept even if extract fails).
    setFile(nextFile);
    setExtractMeta(null);
    setSuccess("");
    setFileStatus("");
    if (issue) {
      setFileStatus(issue);
      setError(issue);
      return;
    }
    setError("");
    setConfirmAction({
      id: "extract",
      title: "Extract format fields?",
      message: `PaperPilot will analyze “${nextFile.name}” and fill Format Fields from the rules in that guide. Editing afterward is optional — you can save as-is.`,
      confirmLabel: "Extract fields",
      tone: "primary",
      file: nextFile,
    });
  }

  function buildCreatePayload() {
    const name = String(form.name || "").trim();
    if (!name) {
      setError("Enter a profile name before saving.");
      return null;
    }
    if (items.some((item) => item.name.toLowerCase() === name.toLowerCase())) {
      setError("A mechanics document with this name already exists.");
      return null;
    }
    if (!formHasAnyRule(form)) {
      setError("Add at least one format rule before saving.");
      return null;
    }
    return {
      name,
      rules: formToRulesForPlan(form, tier),
      source_filename:
        mode === "upload" && extractMeta?.source_filename
          ? extractMeta.source_filename
          : `${name}.docx`,
      file_type: mode === "upload" && extractMeta?.file_type ? extractMeta.file_type : "docx",
      extracted_text: mode === "upload" ? extractMeta?.extracted_text || "" : "",
      // IGNORE Format Fields (including unset headings) must not become scan rules.
      ignored_fields: ignoredFieldsFromForm(form),
      assist_items:
        mode === "upload" && Array.isArray(extractMeta?.assist_items)
          ? extractMeta.assist_items
          : undefined,
    };
  }

  function requestSaveProfile(e) {
    e?.preventDefault?.();
    setError("");
    setSuccess("");
    const payload = buildCreatePayload();
    if (!payload) return;
    setConfirmAction({
      id: mode === "upload" ? "save-upload-stay" : "save-customize-stay",
      title: "Save this format?",
      message: `“${payload.name}” will be saved to List of Uploaded Formats under Choose a Format & Analyze. You can select it there when you are ready to upload a manuscript and run analysis.`,
      confirmLabel: "Confirm",
      tone: "primary",
      payload,
    });
  }

  async function runConfirmedAction() {
    if (!confirmAction) return;
    setConfirmBusy(true);
    setError("");
    try {
      if (confirmAction.id === "extract") {
        const nextFile = confirmAction.file;
        setConfirmAction(null);
        setConfirmBusy(false);
        await runExtract(nextFile);
        return;
      }
      if (confirmAction.id === "save-upload-stay" || confirmAction.id === "save-customize-stay") {
        try {
          await onSaveProfile(confirmAction.payload);
          if (confirmAction.id === "save-upload-stay") {
            clearUploadDraft();
          } else {
            setCustomizeForm(sampleMechanicsForm("My Custom Format"));
          }
          setSuccess(
            "Saved to List of Uploaded Formats. Open Choose a Format & Analyze to select it and continue."
          );
          setConfirmAction(null);
        } catch (err) {
          setConfirmAction(null);
          setError(err.message || "Could not save format mechanics. Please try again.");
        }
        return;
      }
    } catch (err) {
      setError(err.message || "Action failed.");
    } finally {
      setConfirmBusy(false);
    }
  }

  const showUploadEditor = mode === "upload" && Boolean(extractMeta);
  const showCustomizeEditor = mode === "customize";
  const panelBusy = busy || extracting || sampleBusy;
  const canPickGuide = Boolean(!extracting && !busy);

  function onDropZoneDragOver(e) {
    e.preventDefault();
    e.stopPropagation();
    if (!canPickGuide) return;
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
    if (!canPickGuide) return;
    const next = e.dataTransfer?.files?.[0] || null;
    if (!next) return;
    requestExtract(next);
    if (inputRef.current) inputRef.current.value = "";
  }

  return (
    <section className="relative flex min-h-[calc(100dvh-7.5rem)] w-full flex-col rounded-xl border border-slate-200 bg-white p-8 shadow-sm md:p-10">
      {(busy) && !confirmBusy && (
        <div className="absolute inset-0 z-10 grid place-items-center rounded-xl bg-white/70 backdrop-blur-[1px]">
          <div className="flex flex-col items-center gap-3 text-[#16bfa8]">
            <DocumentLoader className="h-28 w-28" />
            <p className="text-base font-bold text-slate-700">
              Processing…
            </p>
          </div>
        </div>
      )}

      <h2 className="text-2xl font-bold text-[#172033]">Upload Mechanics</h2>
      <p className="mt-2 max-w-3xl text-sm leading-relaxed text-slate-500">
        Upload a format guide or customize fields (not your manuscript). Saved formats appear in{" "}
        <span className="font-semibold text-slate-600">List of Uploaded Formats</span> under Choose a
        Format &amp; Analyze.
      </p>

      <div className="mt-6 flex flex-col gap-3 rounded-xl border border-dashed border-[#18bda9]/60 bg-[#f7fcfc] px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <p className="text-sm font-semibold text-slate-700">Don’t have a format guide yet?</p>
          <p className="mt-1 text-sm leading-relaxed text-slate-500">
            Download the sample DOCX. Keep every section and field label (like Margins and Top). Put a
            real value, or type IGNORE to skip that check - don’t use N/A or delete labels. Then upload
            it here or use Customize.
          </p>
        </div>
        <button
          type="button"
          disabled={panelBusy}
          onClick={() => void onDownloadSample()}
          className="inline-flex h-11 shrink-0 items-center justify-center gap-1.5 rounded-lg border border-[#16bfa8] bg-white px-5 text-sm font-bold text-[#109b89] hover:bg-[#eefbf8] disabled:opacity-40"
        >
          {sampleBusy ? (
            <>
              <Spinner className="h-3.5 w-3.5" /> Downloading…
            </>
          ) : (
            "⬇ Download sample format"
          )}
        </button>
      </div>

      <div className="mt-5 flex flex-wrap gap-1 rounded-xl border border-slate-200 bg-[#f8f9fb] p-1">
        {MODES.map((item) => (
          <button
            key={item.id}
            type="button"
            disabled={panelBusy}
            onClick={() => switchMode(item.id)}
            className={`flex-1 rounded-lg px-3 py-3 text-sm font-bold transition disabled:opacity-40 ${
              mode === item.id
                ? "bg-white text-[#109b89] shadow-sm"
                : "text-slate-500 hover:text-slate-700"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>

      {mode === "upload" && (
        <div
          className={`mt-6 grid gap-4 ${
            showUploadEditor ? "lg:grid-cols-2 lg:items-stretch" : ""
          }`}
        >
          <div className="flex min-h-0 flex-col">
            <label
              ref={dropRef}
              tabIndex={-1}
              onDragEnter={onDropZoneDragOver}
              onDragOver={onDropZoneDragOver}
              onDragLeave={onDropZoneDragLeave}
              onDrop={onDropZoneDrop}
              className={`relative flex min-h-56 flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 text-center outline-none transition ${
                dropPulse
                  ? "border-rose-400 bg-rose-50 ring-2 ring-rose-300"
                  : extracting || busy
                  ? "cursor-wait border-[#18bda9] bg-[#f7fcfc]"
                  : dragOver
                    ? "cursor-copy border-[#0d9488] bg-[#e7faf6] ring-2 ring-[#16bfa8]/35"
                    : "cursor-pointer border-[#18bda9] bg-[#f7fcfc] hover:bg-[#f0fbf9]"
              }`}
            >
              {extracting ? (
                <span className="flex flex-col items-center gap-3 text-[#16bfa8]">
                  <DocumentLoader className="h-24 w-24" />
                  <span className="text-sm font-bold text-slate-700">Extracting format fields…</span>
                </span>
              ) : (
                <>
                  <span className="grid h-11 w-11 place-items-center rounded-full bg-[#dcf7f2] text-3xl font-light text-[#16bfa8]">
                    ↑
                  </span>
                  <span className="mt-3 max-w-full break-all text-sm font-bold text-slate-700">
                    {dragOver
                      ? "Release to upload"
                      : file
                        ? file.name
                        : "Drop your format guide here"}
                  </span>
                  <span className={`mt-2 text-sm ${fileStatus ? "text-rose-600" : "text-slate-500"}`}>
                    {file
                      ? fileStatus
                        ? `${formatFileSize(file.size)} · ${fileStatus}`
                        : `${formatFileSize(file.size)} · Confirm extraction to fill Format Fields beside this panel`
                      : `Drag & drop or browse · ${mechanicsPickerLimitHint(tier, maxBytes)}`}
                  </span>
                  <span className="mt-4 rounded-full border border-[#16bfa8] bg-white px-6 py-2 text-sm font-semibold text-[#109b89]">
                    Browse files
                  </span>
                </>
              )}
              <input
                ref={inputRef}
                type="file"
                disabled={extracting || busy}
                accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                className="sr-only"
                onChange={(e) => {
                  const next = e.target.files?.[0] || null;
                  requestExtract(next);
                  if (inputRef.current) inputRef.current.value = "";
                }}
              />
            </label>
            {extractMeta && !extracting && (
              // One height box, overflow clipped — only DocumentPagePreview scrolls
              // (no outer overflow-y-auto; that caused the double scrollbar).
              <div className="mt-3 flex h-[min(36rem,72vh)] min-h-[20rem] flex-col overflow-hidden rounded-xl border border-slate-200 bg-[#e8ecf1]">
                <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200/80 bg-[#f3f5f7] px-4 py-2.5">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-slate-500">
                    Mechanics preview
                  </p>
                  {file?.name?.toLowerCase().endsWith(".pdf") && extractMeta.page_count ? (
                    <span className="text-[10px] font-semibold text-slate-400">
                      {extractMeta.page_count} page
                      {extractMeta.page_count === 1 ? "" : "s"} · scroll to read
                    </span>
                  ) : (
                    <span className="text-[10px] font-semibold text-slate-400">
                      Original document · scroll to read
                    </span>
                  )}
                </div>
                <div className="min-h-0 flex-1 overflow-hidden bg-white">
                  <DocumentPagePreview
                    file={file}
                    preview={extractMeta}
                    emptyLabel="No mechanics preview available yet."
                    paged
                    fillHeight
                    pageCountHint={extractMeta.page_count || 0}
                  />
                </div>
              </div>
            )}
          </div>

          {showUploadEditor && (
            <div className="flex min-h-0 flex-col lg:h-full">
              <p className="mb-2 shrink-0 text-xs text-slate-500">
                Review (optional) — primary action is to save the extracted fields as-is.
              </p>
              <div className="min-h-0 flex-1">
                <FormatMechanicsFields
                  form={form}
                  onChange={setForm}
                  disabled={busy || extracting}
                  title="Format Fields (from uploaded guide)"
                  tier={tier}
                  fillHeight
                />
              </div>
              {/* assist_items still saved/used on scan; label chips hidden from UI */}
              <div className="mt-3 flex shrink-0 flex-col gap-2 sm:flex-row">
                <button
                  type="button"
                  disabled={busy || extracting}
                  onClick={requestSaveProfile}
                  className="inline-flex h-12 flex-1 items-center justify-center gap-2 rounded-lg bg-[#16bfa8] px-6 text-sm font-bold text-white hover:bg-[#12ae99] disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-400"
                >
                  {busy ? (
                    <>
                      <Spinner /> Saving…
                    </>
                  ) : (
                    "Save"
                  )}
                </button>
                <button
                  type="button"
                  disabled={busy || extracting}
                  onClick={() => {
                    clearUploadDraft();
                    setError("");
                    setSuccess("");
                  }}
                  className="inline-flex h-11 items-center justify-center rounded-lg border border-slate-200 bg-white px-5 text-xs font-semibold text-slate-500 hover:bg-slate-50 disabled:opacity-40"
                >
                  Clear draft
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {showCustomizeEditor && (
        <div className="mt-6 space-y-4">
          <p className="text-xs text-slate-400">
            Starter format rules are loaded below - edit any field to match your requirements, then
            save. The format is stored in List of Uploaded Formats.
          </p>
          <FormatMechanicsFields
            form={form}
            onChange={setForm}
            disabled={busy}
            title="Format Fields"
            tier={tier}
          />
          <button
            type="button"
            disabled={busy}
            onClick={requestSaveProfile}
            className="inline-flex h-12 w-full items-center justify-center gap-2 rounded-lg bg-[#16bfa8] px-6 text-sm font-bold text-white hover:bg-[#12ae99] disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-400"
          >
            {busy ? (
              <>
                <Spinner /> Saving…
              </>
            ) : (
              "Save"
            )}
          </button>
        </div>
      )}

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
        <p className="mt-3 text-xs font-semibold text-emerald-600" role="status">
          {success}
        </p>
      )}

      <ConfirmDialog
        open={Boolean(conflictNotice) && !error && !confirmAction}
        title={conflictNotice?.title || ""}
        message={conflictNotice?.message || ""}
        confirmLabel="Got it"
        cancelLabel={null}
        onConfirm={() => setConflictNotice(null)}
        onCancel={() => setConflictNotice(null)}
      />

      <ConfirmDialog
        open={Boolean(confirmAction)}
        title={confirmAction?.title || ""}
        message={confirmAction?.message || ""}
        confirmLabel={confirmAction?.confirmLabel || "Confirm"}
        tone={confirmAction?.tone || "primary"}
        busy={confirmBusy || busy}
        onCancel={() => {
          if (confirmBusy) return;
          setConfirmAction(null);
        }}
        onConfirm={() => void runConfirmedAction()}
      />
      <ConfirmDialog
        open={oversizeBytes != null}
        title="Upload limit reached"
        message={oversizeFileMessage(oversizeBytes, maxBytes, tier)}
        confirmLabel="Choose a smaller file"
        cancelLabel=""
        onCancel={() => setOversizeBytes(null)}
        onConfirm={() => setOversizeBytes(null)}
      />
    </section>
  );
}

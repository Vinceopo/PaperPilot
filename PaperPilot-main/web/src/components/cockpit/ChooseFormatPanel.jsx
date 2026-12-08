import { useEffect, useMemo, useRef, useState } from "react";
import FormatMechanicsFields from "./FormatMechanicsFields.jsx";
import ConfirmDialog from "../ConfirmDialog.jsx";
import Spinner from "../Spinner.jsx";
import { FilePenLine, Search, Trash2 } from "../icons.jsx";
import {
  FORMAT_TITLE_MAX_LENGTH,
  emptyMechanicsForm,
  formHasAnyRule,
  formToRulesForPlan,
  rulesToForm,
  sampleMechanicsForm,
} from "../../lib/formatMechanicsForm.js";
import {
  applyIgnoredFieldsToForm,
  ignoredFieldsFromForm,
} from "../../lib/mechanicsValidation.js";
import { APP_TIME_ZONE } from "../../lib/timeZone.js";
import { ShowStepsRow } from "./UploadJourneyModal.jsx";

function formFromSaved(item) {
  if (!item) return emptyMechanicsForm();
  const ignored = Array.isArray(item.ignored_fields) ? item.ignored_fields : [];
  const mapped = applyIgnoredFieldsToForm(
    rulesToForm(item.rules || {}, item.name || item.source_filename || ""),
    ignored
  );
  if (!formHasAnyRule(mapped) && !ignored.length) {
    return sampleMechanicsForm(item.name || "Saved Format");
  }
  return mapped;
}

function formatDate(iso) {
  if (!iso) return "—";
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

function snapshotForm(form, tier) {
  return JSON.stringify({
    name: String(form?.name || "").trim(),
    rules: formToRulesForPlan(form, tier),
    ignored_fields: ignoredFieldsFromForm(form),
  });
}

/**
 * Choose a Format & Analyze — List of Uploaded Formats (My Manuscripts-style).
 * Select a saved format, review fields, then continue to manuscript upload.
 */
export default function ChooseFormatPanel({
  items = [],
  selectedId,
  onSelect,
  onUpdateProfile,
  onRename,
  onDelete,
  onContinue,
  onGoUploadMechanics,
  onShowSteps,
  busy,
  tier = "free",
}) {
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState(false);
  const [editName, setEditName] = useState("");
  const [form, setForm] = useState(() => emptyMechanicsForm());
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [confirmAction, setConfirmAction] = useState(null);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [autoSaveNote, setAutoSaveNote] = useState("");

  const baselineRef = useRef("");
  const saveTimerRef = useRef(null);
  const saveGenRef = useRef(0);
  const formRef = useRef(form);
  formRef.current = form;

  const selected = items.find((item) => item.id === selectedId);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter((item) => {
      const name = String(item.name || item.source_filename || "").toLowerCase();
      const source = String(item.source_filename || "").toLowerCase();
      return name.includes(q) || source.includes(q);
    });
  }, [items, query]);

  // Hydrate Format Fields only when the selected format changes — not after auto-save
  // updates the same profile (that would yank edits back to the previous server row).
  useEffect(() => {
    if (saveTimerRef.current) {
      clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    if (!selected) {
      setForm(emptyMechanicsForm());
      baselineRef.current = "";
      setEditing(false);
      setAutoSaveNote("");
      return;
    }
    const next = formFromSaved(selected);
    setForm(next);
    baselineRef.current = snapshotForm(next, tier);
    setEditing(false);
    setAutoSaveNote("");
    setError("");
    setSuccess("");
  }, [selectedId]); // eslint-disable-line react-hooks/exhaustive-deps -- intentional: id only

  function buildUpdatePayload(currentForm = form, { silent = false } = {}) {
    if (!selectedId || !selected) {
      if (!silent) setError("Select a format from the list first.");
      return null;
    }
    const name = String(currentForm.name || "").trim();
    if (!name) {
      if (!silent) setError("Enter a Format Title before continuing.");
      return null;
    }
    if (name.length > FORMAT_TITLE_MAX_LENGTH) {
      if (!silent) {
        setError(`Format Title must be ${FORMAT_TITLE_MAX_LENGTH} characters or fewer.`);
      }
      return null;
    }
    if (
      items.some(
        (item) => item.id !== selectedId && item.name.toLowerCase() === name.toLowerCase()
      )
    ) {
      if (!silent) setError("A format with this Format Title already exists.");
      return null;
    }
    if (!formHasAnyRule(currentForm)) {
      if (!silent) setError("Add at least one format rule before continuing.");
      return null;
    }
    return {
      name,
      rules: formToRulesForPlan(currentForm, tier),
      ignored_fields: ignoredFieldsFromForm(currentForm),
    };
  }

  async function persistForm(currentForm, { quiet = true } = {}) {
    const payload = buildUpdatePayload(currentForm, { silent: quiet });
    if (!payload || !onUpdateProfile) return false;
    const snap = snapshotForm(currentForm, tier);
    if (snap === baselineRef.current) return true;
    const gen = ++saveGenRef.current;
    if (quiet) setAutoSaveNote("Saving edits…");
    try {
      await onUpdateProfile(selectedId, payload, { quiet });
      if (gen !== saveGenRef.current) return true;
      baselineRef.current = snap;
      if (quiet) setAutoSaveNote("Edits saved");
      return true;
    } catch (err) {
      if (gen !== saveGenRef.current) return false;
      if (quiet) {
        setAutoSaveNote("");
        setError(err.message || "Could not auto-save format edits.");
      }
      throw err;
    }
  }

  // Debounced auto-save whenever Format Fields diverge from the last saved snapshot.
  useEffect(() => {
    if (!selectedId || !onUpdateProfile || busy || confirmBusy) return;
    const snap = snapshotForm(form, tier);
    if (!baselineRef.current || snap === baselineRef.current) return;
    if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
    saveTimerRef.current = setTimeout(() => {
      saveTimerRef.current = null;
      void persistForm(formRef.current, { quiet: true }).catch(() => {});
    }, 700);
    return () => {
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
    };
  }, [form, selectedId, tier, busy, confirmBusy, onUpdateProfile]); // eslint-disable-line react-hooks/exhaustive-deps

  function requestContinue(e) {
    e?.preventDefault?.();
    setError("");
    setSuccess("");
    if (saveTimerRef.current) {
      clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const payload = buildUpdatePayload();
    if (!payload) return;
    setConfirmAction({
      id: "continue",
      title: "Continue with this format?",
      message: `Use “${payload.name}” and continue to Upload Manuscript? Any edits to Format Fields are saved automatically.`,
      confirmLabel: "Select & Continue to Analyze",
      tone: "primary",
      payload,
    });
  }

  function requestDelete() {
    if (!selected) return;
    setConfirmAction({
      id: "delete",
      title: "Delete format mechanics?",
      message: `“${selected.name}” will be removed permanently. Manuscripts that used it will keep their files, but this format profile will be gone.`,
      confirmLabel: "Delete",
      tone: "danger",
    });
  }

  function requestRename(e) {
    e.preventDefault();
    if (!editName.trim()) {
      setError("Enter a Format Title.");
      return;
    }
    if (editName.trim().length > FORMAT_TITLE_MAX_LENGTH) {
      setError(`Format Title must be ${FORMAT_TITLE_MAX_LENGTH} characters or fewer.`);
      return;
    }
    if (
      items.some(
        (item) =>
          item.id !== selectedId &&
          item.name.toLowerCase() === editName.trim().toLowerCase()
      )
    ) {
      setError("A format with this Format Title already exists.");
      return;
    }
    setError("");
    setConfirmAction({
      id: "rename",
      title: "Rename format mechanics?",
      message: `Rename “${selected?.name}” to “${editName.trim()}”?`,
      confirmLabel: "Save name",
      tone: "primary",
      name: editName.trim(),
    });
  }

  async function runConfirmedAction() {
    if (!confirmAction) return;
    setConfirmBusy(true);
    setError("");
    try {
      if (confirmAction.id === "continue") {
        try {
          if (!onUpdateProfile) {
            throw new Error("Updating format mechanics is not available.");
          }
          await onUpdateProfile(selectedId, confirmAction.payload);
          baselineRef.current = JSON.stringify({
            name: confirmAction.payload.name,
            rules: confirmAction.payload.rules,
            ignored_fields: confirmAction.payload.ignored_fields,
          });
          setSuccess("Format selected.");
          setAutoSaveNote("");
          setConfirmAction(null);
          onContinue?.();
        } catch (err) {
          setConfirmAction(null);
          setError(err.message || "Could not update format mechanics. Please try again.");
        }
        return;
      }
      if (confirmAction.id === "delete") {
        try {
          const ok = await onDelete(selected.id);
          if (ok !== false) {
            setConfirmAction(null);
            setSuccess("Format mechanics deleted.");
            setForm(emptyMechanicsForm());
            baselineRef.current = "";
          } else {
            setConfirmAction(null);
            setError(
              "Could not delete this format. It may still be linked to a manuscript - try again."
            );
          }
        } catch (err) {
          setConfirmAction(null);
          setError(err.message || "Could not delete format mechanics.");
        }
        return;
      }
      if (confirmAction.id === "rename") {
        const ok = await onRename(selectedId, confirmAction.name);
        if (ok) {
          setEditing(false);
          setForm((current) => {
            const next = { ...current, name: confirmAction.name };
            baselineRef.current = snapshotForm(next, tier);
            return next;
          });
          setSuccess("Format renamed.");
          setConfirmAction(null);
        }
      }
    } catch (err) {
      setError(err.message || "Action failed.");
    } finally {
      setConfirmBusy(false);
    }
  }

  const panelBusy = Boolean(busy);

  if (!items.length) {
    return (
      <section className="pp-panel-pad relative flex min-h-[calc(100dvh-7.5rem)] w-full flex-col rounded-xl border border-slate-200 bg-white p-5 shadow-sm sm:p-8 md:p-10">
        <ShowStepsRow step={1} onShowSteps={onShowSteps} />
        <h2 className="mt-2 text-xl font-bold text-[#172033] sm:text-2xl">Choose a Format &amp; Analyze</h2>
        <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-500">
          Select a saved format from your List of Uploaded Formats, then upload a manuscript to
          analyze.
        </p>

        <div
          className="mt-8 flex flex-1 flex-col items-center justify-center rounded-xl border border-[#16bfa8]/35 bg-[#f4fbfa] px-6 py-14 text-center"
          role="status"
        >
          <div className="grid h-14 w-14 place-items-center rounded-full bg-[#dcf7f2] text-[#109b89]">
            <FilePenLine className="h-7 w-7" strokeWidth={2} />
          </div>
          <p className="mt-5 text-lg font-bold text-[#172033]">No format mechanics yet</p>
          <p className="mt-2 max-w-md text-sm leading-relaxed text-slate-600">
            Upload a format guide or customize a new format under{" "}
            <span className="font-semibold text-[#109b89]">Upload Mechanics</span> first. Once
            saved, it appears here in your List of Uploaded Formats so you can continue with a
            manuscript.
          </p>
          {typeof onGoUploadMechanics === "function" && (
            <button
              type="button"
              onClick={onGoUploadMechanics}
              className="mt-6 inline-flex h-12 items-center justify-center rounded-lg bg-[#16bfa8] px-6 text-sm font-bold text-white hover:bg-[#12ae99]"
            >
              Go to Upload Mechanics
            </button>
          )}
        </div>
      </section>
    );
  }

  return (
    <section className="relative flex min-h-[calc(100dvh-7.5rem)] w-full flex-col">
      {panelBusy && !confirmBusy && (
        <div className="absolute inset-0 z-10 grid place-items-center rounded-xl bg-white/70 backdrop-blur-[1px]">
          <div className="flex flex-col items-center gap-3 text-[#16bfa8]">
            <Spinner className="h-8 w-8" />
            <p className="text-base font-bold text-slate-700">Processing…</p>
          </div>
        </div>
      )}

      <div className="mb-4">
        <ShowStepsRow step={1} onShowSteps={onShowSteps} />
        <h2 className="mt-2 text-xl font-bold text-[#172033] sm:text-2xl">Choose a Format &amp; Analyze</h2>
        <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-500">
          Pick a format from your List of Uploaded Formats, edit fields if needed (edits save
          automatically), then continue to upload your manuscript.
        </p>
      </div>

      <div className="flex shrink-0 flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <label className="relative block w-full max-w-md">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search formats..."
            className="w-full rounded-xl border border-slate-200 bg-white py-2.5 pl-10 pr-3 text-sm text-slate-700 outline-none transition focus:border-[#16bfa8] focus:ring-2 focus:ring-[#16bfa8]/20"
          />
        </label>
        <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">
          {items.length} format{items.length === 1 ? "" : "s"} saved
        </p>
      </div>

      <div className="mt-4 grid min-h-0 flex-1 gap-4 lg:grid-cols-2">
        <div className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
          <div className="flex items-center gap-2 border-b border-slate-100 bg-[#F8FAFC] px-5 py-3">
            <FilePenLine className="h-4 w-4 shrink-0 text-[#109b89]" strokeWidth={2} aria-hidden />
            <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              List of Uploaded Formats
            </h3>
          </div>
          <ul className="divide-y divide-slate-100 overflow-y-auto">
            {filtered.length === 0 ? (
              <li className="px-5 py-10 text-center text-sm text-slate-400">
                No formats match your search.
              </li>
            ) : (
              filtered.map((item) => {
                const active = item.id === selectedId;
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      disabled={panelBusy}
                      onClick={() => {
                        onSelect(item.id);
                        setEditing(false);
                        setError("");
                        setSuccess("");
                      }}
                      className={`flex w-full items-start gap-3 px-5 py-3.5 text-left transition disabled:opacity-40 ${
                        active
                          ? "bg-[#eefbf8] ring-inset ring-1 ring-[#16bfa8]/40"
                          : "hover:bg-slate-50"
                      }`}
                    >
                      <span
                        className={`mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-lg ${
                          active
                            ? "bg-[#16bfa8] text-white"
                            : "bg-slate-100 text-slate-500"
                        }`}
                        aria-hidden
                      >
                        <FilePenLine className="h-4 w-4" strokeWidth={2} />
                      </span>
                      <span className="min-w-0 flex-1 overflow-hidden">
                        <span
                          className="block truncate text-sm font-bold text-[#172033]"
                          title={item.name || item.source_filename || "Untitled format"}
                        >
                          {item.name || item.source_filename || "Untitled format"}
                        </span>
                        <span className="mt-0.5 block text-xs text-slate-400">
                          {item.source_filename
                            ? `${item.source_filename} · `
                            : ""}
                          {formatDate(item.updated_at || item.created_at)}
                        </span>
                      </span>
                      {active && (
                        <span className="shrink-0 rounded-full bg-[#dcf7f2] px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-[#109b89]">
                          Selected
                        </span>
                      )}
                    </button>
                  </li>
                );
              })
            )}
          </ul>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm md:p-6">
          {selected ? (
            <>
              <div className="flex flex-col gap-3 border-b border-slate-100 pb-4 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
                <div className="min-w-0 flex-1 overflow-hidden">
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">
                    Selected format
                  </p>
                  {!editing ? (
                    <p
                      className="mt-1 truncate text-base font-bold text-[#172033] sm:text-lg"
                      title={selected.name || selected.source_filename || ""}
                    >
                      {selected.name || selected.source_filename}
                    </p>
                  ) : (
                    <form onSubmit={requestRename} className="mt-2 flex min-w-0 flex-col gap-2 sm:flex-row sm:items-center">
                      <input
                        autoFocus
                        maxLength={FORMAT_TITLE_MAX_LENGTH}
                        value={editName}
                        disabled={panelBusy}
                        onChange={(e) => setEditName(e.target.value.slice(0, FORMAT_TITLE_MAX_LENGTH))}
                        className="h-11 min-w-0 flex-1 rounded-lg border border-[#16bfa8] bg-white px-3 text-sm text-slate-700 outline-none disabled:opacity-40 sm:h-9"
                        aria-label="Format Title"
                        placeholder="Format Title"
                      />
                      <div className="flex gap-2">
                        <button
                          type="submit"
                          disabled={panelBusy || !editName.trim()}
                          className="min-h-11 flex-1 rounded-lg bg-[#16bfa8] px-3 text-xs font-bold text-white disabled:opacity-40 sm:min-h-0 sm:flex-none"
                        >
                          Save
                        </button>
                        <button
                          type="button"
                          disabled={panelBusy}
                          onClick={() => setEditing(false)}
                          className="min-h-11 flex-1 rounded-lg border border-slate-200 px-3 text-xs font-semibold text-slate-500 disabled:opacity-40 sm:min-h-0 sm:flex-none"
                        >
                          Cancel
                        </button>
                      </div>
                    </form>
                  )}
                </div>
                {!editing && (
                  <div className="flex w-full shrink-0 items-center gap-2 sm:w-auto sm:gap-1 sm:self-center">
                    <button
                      type="button"
                      disabled={panelBusy}
                      onClick={() => {
                        setEditName(String(selected.name || "").slice(0, FORMAT_TITLE_MAX_LENGTH));
                        setEditing(true);
                      }}
                      className="min-h-11 flex-1 rounded-lg px-3 text-sm font-semibold text-[#129c8a] hover:bg-emerald-50 disabled:opacity-40 sm:min-h-0 sm:flex-none sm:rounded-md sm:px-2.5 sm:py-1.5 sm:text-[11px]"
                    >
                      Rename
                    </button>
                    <button
                      type="button"
                      disabled={panelBusy}
                      onClick={requestDelete}
                      className="inline-flex min-h-11 flex-1 items-center justify-center gap-1 rounded-lg px-3 text-sm font-semibold text-rose-500 hover:bg-rose-50 disabled:opacity-40 sm:min-h-0 sm:flex-none sm:rounded-md sm:px-2.5 sm:py-1.5 sm:text-[11px]"
                    >
                      <Trash2 className="h-3.5 w-3.5 sm:h-3 sm:w-3" />
                      Delete
                    </button>
                  </div>
                )}
              </div>

              <div className="mt-4">
                <FormatMechanicsFields
                  form={form}
                  onChange={setForm}
                  disabled={panelBusy}
                  title="Format Fields (from uploaded format)"
                  tier={tier}
                />
              </div>

              {(autoSaveNote || success) && !error && (
                <p className="mt-3 text-xs font-semibold text-emerald-600" role="status">
                  {autoSaveNote || success}
                </p>
              )}

              <div className="mt-4">
                <button
                  type="button"
                  disabled={!selectedId || panelBusy}
                  onClick={requestContinue}
                  className="inline-flex h-12 w-full items-center justify-center gap-2 rounded-lg bg-[#16bfa8] px-4 text-sm font-bold text-white hover:bg-[#12ae99] disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-400"
                >
                  {busy ? (
                    <>
                      <Spinner /> Saving…
                    </>
                  ) : (
                    "Select & Continue to Analyze"
                  )}
                </button>
              </div>
            </>
          ) : (
            <div className="flex h-full min-h-[16rem] flex-col items-center justify-center text-center">
              <p className="text-sm font-semibold text-slate-600">Select a format to continue</p>
              <p className="mt-1 max-w-xs text-xs leading-relaxed text-slate-400">
                Choose an item from the List of Uploaded Formats to review its rules and start
                analysis.
              </p>
            </div>
          )}
        </div>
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
    </section>
  );
}

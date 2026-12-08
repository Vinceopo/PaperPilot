import Spinner from "./Spinner.jsx";

/**
 * In-app confirmation dialog matching PaperPilot modal styling.
 * Replaces browser window.confirm for important actions.
 */
export default function ConfirmDialog({
  open,
  title,
  message,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  tone = "primary", // "primary" | "danger"
  icon = null,
  busy = false,
  onConfirm,
  onCancel,
}) {
  if (!open) return null;

  const confirmClass =
    tone === "danger"
      ? "bg-rose-600 text-white shadow-[0_6px_16px_rgba(225,29,72,0.28)] hover:bg-rose-700 disabled:bg-rose-300 disabled:shadow-none"
      : "bg-[#16bfa8] text-white shadow-[0_6px_16px_rgba(22,191,168,0.28)] hover:bg-[#12ae99] disabled:bg-slate-200 disabled:text-slate-400 disabled:shadow-none";

  const btnBase =
    "inline-flex min-h-11 min-w-[7.5rem] items-center justify-center rounded-lg px-5 py-2.5 text-sm font-semibold leading-snug transition disabled:opacity-40";

  return (
    <div
      className="fixed inset-0 z-[60] grid place-items-end bg-slate-900/50 p-0 backdrop-blur-sm sm:place-items-center sm:p-5"
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
      aria-describedby="confirm-dialog-message"
    >
      <div className="w-full max-w-md rounded-t-xl border border-slate-200 bg-white p-5 pb-[max(1.25rem,env(safe-area-inset-bottom))] shadow-2xl sm:rounded-xl sm:p-6 sm:pb-6">
        {icon ? <div className="mb-3">{icon}</div> : null}
        <h3 id="confirm-dialog-title" className="text-lg font-bold text-[#172033]">
          {title}
        </h3>
        {message ? (
          <p
            id="confirm-dialog-message"
            className="mt-2 whitespace-pre-line text-sm leading-relaxed text-slate-500"
          >
            {message}
          </p>
        ) : null}
        <div className="mt-6 flex flex-col-reverse gap-3 sm:flex-row sm:flex-wrap sm:justify-end">
          {cancelLabel ? (
            <button
              type="button"
              disabled={busy}
              onClick={onCancel}
              className={`${btnBase} w-full border border-slate-200 bg-white text-slate-600 shadow-[0_4px_12px_rgba(15,23,41,0.08)] hover:bg-slate-50 sm:w-auto`}
            >
              {cancelLabel}
            </button>
          ) : null}
          <button
            type="button"
            disabled={busy}
            onClick={onConfirm}
            className={`${btnBase} w-full gap-2 sm:w-auto ${confirmClass}`}
          >
            {busy ? (
              <>
                <Spinner /> Processing…
              </>
            ) : (
              confirmLabel
            )}
          </button>
        </div>
      </div>
    </div>
  );
}

import { useEffect } from "react";
import { AlertTriangle, Trash2, X } from "lucide-react";

interface Props {
  open: boolean;
  title: string;
  description: string;
  hint?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "danger" | "default";
  busy?: boolean;
  onConfirm: () => void | Promise<void>;
  onCancel: () => void;
}

export default function ConfirmDialog({
  open,
  title,
  description,
  hint,
  confirmLabel = "确认删除",
  cancelLabel = "取消",
  tone = "danger",
  busy = false,
  onConfirm,
  onCancel,
}: Props) {
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) {
        e.preventDefault();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, busy, onCancel]);

  if (!open) return null;

  const isDanger = tone === "danger";

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/35 backdrop-blur-[2px] p-4"
      onClick={() => {
        if (!busy) onCancel();
      }}
      role="dialog"
      aria-modal="true"
      aria-labelledby="pd-confirm-title"
    >
      <div
        className="v4-float v4-fade-in w-full max-w-[380px] rounded-2xl p-5 space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3">
          <div
            className="w-9 h-9 rounded-xl flex items-center justify-center shrink-0 mt-0.5"
            style={{
              background: isDanger ? "rgba(244, 63, 94, 0.12)" : "var(--bg-subtle)",
              color: isDanger ? "#e11d48" : "var(--ink-primary)",
            }}
          >
            {isDanger ? <Trash2 className="w-4 h-4" /> : <AlertTriangle className="w-4 h-4" />}
          </div>

          <div className="flex-1 min-w-0">
            <div className="flex items-center justify-between gap-2">
              <h3 id="pd-confirm-title" className="text-[14.5px] font-semibold leading-snug">
                {title}
              </h3>
              <button
                type="button"
                onClick={() => {
                  if (!busy) onCancel();
                }}
                disabled={busy}
                aria-label="关闭"
                className="p-1 -mr-1 rounded-lg opacity-55 hover:opacity-100 cursor-pointer transition-opacity disabled:opacity-30"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="mt-1.5 text-[13px] leading-relaxed break-words" style={{ color: "var(--ink-secondary)" }}>
              {description}
            </p>
            {hint && (
              <p className="mt-1 text-[12px] leading-relaxed" style={{ color: "var(--ink-muted)" }}>
                {hint}
              </p>
            )}
          </div>
        </div>

        <div className="flex items-center justify-end gap-2 pt-1 text-[12.5px]">
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="px-3.5 py-1.5 rounded-xl border cursor-pointer transition-colors pd-row-hover disabled:opacity-45"
            style={{ borderColor: "var(--border-strong)", color: "var(--ink-secondary)" }}
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            autoFocus
            onClick={() => void onConfirm()}
            disabled={busy}
            className={`px-4 py-1.5 rounded-xl font-medium cursor-pointer transition-opacity disabled:opacity-50 ${
              isDanger ? "bg-rose-600 hover:bg-rose-700 text-white" : "pd-btn-primary"
            }`}
          >
            {busy ? "处理中…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

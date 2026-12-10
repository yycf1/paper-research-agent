import { useEffect, useRef, useState } from "react";

/**
 * 轻量对话框：替代 window.prompt / window.confirm。
 * 原生弹窗与整站视觉割裂、会被浏览器拦截器干扰，也不能参与样式主题；
 * 这里沿用既有 modal 结构（modal-mask / modal / modal-head|body|foot）。
 */

export function TextPromptModal({
  title,
  label,
  initial = "",
  confirmText = "确定",
  busy = false,
  onCancel,
  onConfirm,
}: {
  title: string;
  label?: string;
  initial?: string;
  confirmText?: string;
  busy?: boolean;
  onCancel: () => void;
  onConfirm: (value: string) => void;
}) {
  const [value, setValue] = useState(initial);
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    inputRef.current?.focus();
    inputRef.current?.select();
  }, []);
  return (
    <div className="modal-mask" onClick={busy ? undefined : onCancel}>
      <section
        className="modal"
        role="dialog"
        aria-modal="true"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          if (e.key === "Escape" && !busy) onCancel();
        }}
      >
        <div className="modal-head">
          <h2>{title}</h2>
        </div>
        <div className="modal-body">
          {label && <p className="hint">{label}</p>}
          <input
            ref={inputRef}
            type="text"
            value={value}
            maxLength={60}
            disabled={busy}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && value.trim() && !busy) onConfirm(value.trim());
            }}
          />
        </div>
        <div className="modal-foot">
          <button autoFocus disabled={busy} onClick={onCancel}>
            取消
          </button>
          <button
            className="primary"
            disabled={busy || !value.trim()}
            onClick={() => onConfirm(value.trim())}
          >
            {busy ? "处理中…" : confirmText}
          </button>
        </div>
      </section>
    </div>
  );
}

export function ConfirmModal({
  title,
  children,
  confirmText = "确认",
  danger = false,
  busy = false,
  busyText,
  onCancel,
  onConfirm,
}: {
  title: string;
  children?: React.ReactNode;
  confirmText?: string;
  danger?: boolean;
  busy?: boolean;
  busyText?: string;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onCancel();
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [busy, onCancel]);
  return (
    <div className="modal-mask" onClick={busy ? undefined : onCancel}>
      <section
        className="modal"
        role="dialog"
        aria-modal="true"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <h2>{title}</h2>
        </div>
        <div className="modal-body">{children}</div>
        <div className="modal-foot">
          <button autoFocus disabled={busy} onClick={onCancel}>
            取消
          </button>
          <button className={danger ? "danger" : "primary"} disabled={busy} onClick={onConfirm}>
            {busy && busyText ? busyText : confirmText}
          </button>
        </div>
      </section>
    </div>
  );
}

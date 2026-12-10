import { useEffect, useState } from "react";
import { authApi } from "../auth";

/** 改密码：成功后所有会话失效（含当前），所以直接把页面送回登录页。 */
export default function ChangePasswordModal({ onClose }: { onClose: () => void }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  // 与 SettingsModal 对齐：Esc 关闭，弹窗有 dialog 语义
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    if (next.length < 8) {
      setError("新密码至少 8 位");
      return;
    }
    if (next !== confirm) {
      setError("两次输入的新密码不一致");
      return;
    }
    setBusy(true);
    try {
      await authApi.changePassword(current, next);
      // 后端已经吊销了全部会话，留在页面上只会到处 401
      window.location.replace("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "修改失败，请重试");
      setBusy(false);
    }
  };

  return (
    <div className="modal-mask" onClick={onClose}>
      <div
        className="modal"
        style={{ width: 400 }}
        role="dialog"
        aria-modal="true"
        aria-label="修改密码"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <div>
            <div className="settings-title">修改密码</div>
            <div className="hint">改完所有设备都要重新登录</div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="关闭" title="关闭（Esc）">✕</button>
        </div>

        <form className="modal-body" onSubmit={submit}>
          <label className="field">
            <span className="field-label">当前密码</span>
            <input
              type="password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              autoComplete="current-password"
              autoFocus
            />
          </label>
          <label className="field">
            <span className="field-label">新密码（至少 8 位）</span>
            <input
              type="password"
              value={next}
              onChange={(e) => setNext(e.target.value)}
              autoComplete="new-password"
            />
          </label>
          <label className="field">
            <span className="field-label">确认新密码</span>
            <input
              type="password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password"
            />
          </label>
          {error && <div className="auth-error" role="alert">{error}</div>}
          <div className="modal-foot" style={{ padding: "4px 0 0", borderTop: 0 }}>
            <button className="ghost" type="button" onClick={onClose}>取消</button>
            <span className="hint grow" />
            <button className="primary" type="submit" disabled={busy || !current || !next}>
              {busy ? "提交中…" : "确认修改"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

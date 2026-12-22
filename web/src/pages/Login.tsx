import { useState } from "react";
import { authApi } from "../auth";

/** 登录 / 首次初始化。刻意做成工具入口而不是落地页：没有营销文案，没有动效。 */
export default function Login({
  needsSetup,
  onAuthenticated,
}: {
  needsSetup: boolean;
  onAuthenticated: (id: number, workspaceId?: string) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    if (!username.trim()) {
      setError("请输入用户名");
      return;
    }
    if (needsSetup) {
      if (password.length < 8) {
        setError("密码至少 8 位");
        return;
      }
      if (password !== confirm) {
        setError("两次输入的密码不一致");
        return;
      }
    }
    setBusy(true);
    try {
      const { user, workspace_id } = await (needsSetup
        ? authApi.setup(username, password)
        : authApi.login(username, password));
      onAuthenticated(user.id, workspace_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "请求失败，请重试");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-card">
        <aside className="auth-brand">
          <div className="auth-mark">P</div>
          <h1>PaperBench · 个人文献库智能体</h1>
          <p className="auth-sub">多源拓荒 · PDF 原版精读 · 流式分层问答 · 课题成稿</p>
          <ul className="auth-points">
            <li>OpenAlex / arXiv / Europe PMC 并发拓荒与相关性初筛</li>
            <li>高清 PDF 原版渲染、三色划词与页边批注卡片</li>
            <li>统一流式 Agent，点击引用直达原版页码与坐标框高亮</li>
          </ul>
        </aside>

        <form className="auth-form" onSubmit={submit}>
          <h2>{needsSetup ? "初始化管理员账号" : "登录"}</h2>
          <p className="auth-tip">
            {needsSetup
              ? "这是第一次启动，先设置唯一的账号密码。之后在这里登录。"
              : "登录后继续你的研究工作区。"}
          </p>

          <label>
            <span>用户名</span>
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              autoFocus
              maxLength={64}
            />
          </label>

          <label>
            <span>密码</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete={needsSetup ? "new-password" : "current-password"}
              maxLength={256}
            />
          </label>

          {needsSetup && (
            <label>
              <span>确认密码</span>
              <input
                type="password"
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                autoComplete="new-password"
                maxLength={256}
              />
            </label>
          )}

          {error && <div className="auth-error" role="alert">{error}</div>}

          <button className="primary" type="submit" disabled={busy}>
            {busy ? "请稍候…" : needsSetup ? "创建并进入" : "登录"}
          </button>
        </form>
      </div>
      <p className="auth-foot">自托管部署 · 文献与索引都在你自己的服务器上</p>
    </div>
  );
}

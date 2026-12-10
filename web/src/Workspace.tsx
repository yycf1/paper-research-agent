import { useCallback, useEffect, useState } from "react";
import { api, type SettingsView, type StatusSummary } from "./api";
import { authApi } from "./auth";
import Library from "./pages/Library";
import Assistant from "./pages/Assistant";
import Tasks from "./pages/Tasks";
import SettingsModal from "./components/SettingsModal";
import ChangePasswordModal from "./components/ChangePasswordModal";
import NotesPanel from "./components/NotesPanel";
import TaskDock from "./components/TaskDock";
import Icon from "./components/Icon";
import { applyTheme } from "./theme";

type Tab = "library" | "discover" | "assistant" | "notes" | "tasks";
const LABELS: Record<Tab, string> = {
  library: "文献库",
  discover: "发现论文",
  assistant: "研究助手",
  notes: "我的笔记",
  tasks: "任务中心",
};
function readLocation(): { tab: Tab; paper: string | null } {
  const params = new URLSearchParams(location.search);
  const value = params.get("tab");
  return {
    tab:
      value === "chat"
        ? "assistant"
        : value && value in LABELS
          ? (value as Tab)
          : "library",
    paper: params.get("paper"),
  };
}

export default function Workspace({ accountRequired = true }: { accountRequired?: boolean }) {
  const [{ tab, paper }, setLocation] = useState(readLocation);
  const [summary, setSummary] = useState<StatusSummary | null>(null);
  const [settings, setSettings] = useState<SettingsView | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [pwdOpen, setPwdOpen] = useState(false);
  const [agentBusy, setAgentBusy] = useState(false);
  /** 笔记页标题栏的「＋ 写笔记」：计数器自增一次，NotesPanel 收到就打开新编辑器。 */
  const [noteTick, setNoteTick] = useState(0);
  const [groupHost, setGroupHost] = useState<HTMLDivElement | null>(null);
  const [pendingTask, setPendingTask] = useState<{
    task: string;
    anchor: string;
  } | null>(null);
  const [researchScope, setResearchScope] = useState<{
    ids: string[];
    compare: boolean;
    key: number;
  } | null>(null);
  /** 后端不可达时给出显式错误与重试出口，而不是永远停在「正在连接」。 */
  const [connError, setConnError] = useState("");
  /** 研究准备清单第 4 步：是否已经提出过至少一次问题（存在研究对话即算）。 */
  const [askedOnce, setAskedOnce] = useState(false);
  const consumePendingTask = useCallback(() => setPendingTask(null), []);
  const refresh = useCallback(() => {
    api
      .status()
      .then((s) => {
        setSummary(s);
        setConnError("");
      })
      .catch((e) => setConnError(`工作区状态读取失败：${e}`));
  }, []);
  const refreshSettings = useCallback(() => {
    api
      .settings()
      .then((s) => {
        setSettings(s);
        if (!localStorage.getItem("pa-theme") && s.theme) applyTheme(s.theme);
      })
      .catch(() => {});
  }, []);
  useEffect(() => {
    refresh();
    refreshSettings();
  }, [refresh, refreshSettings]);
  // 回到文献库页时刷新一次「是否提问过」：清单第 4 步的打勾不需要实时，
  // 切页时对齐一次已经足够（首次提问发生在研究助手页）。
  useEffect(() => {
    if (tab !== "library") return;
    api.sessions()
      .then(r => setAskedOnce(r.sessions.length > 0))
      .catch(() => {});
  }, [tab]);
  useEffect(() => {
    const onPop = () => setLocation(readLocation());
    addEventListener("popstate", onPop);
    return () => removeEventListener("popstate", onPop);
  }, []);
  const navigate = (next: Tab, id: string | null = null) => {
    const url = new URL(location.href);
    url.searchParams.set("tab", next === "assistant" ? "chat" : next);
    url.searchParams.delete("section");
    if (id) url.searchParams.set("paper", id);
    else url.searchParams.delete("paper");
    history.pushState(null, "", url);
    setLocation({ tab: next, paper: id });
  };
  const openDetail = (id: string | null) => navigate("library", id);
  const startAgent = (task: string, anchor: string) => {
    setPendingTask({ task, anchor });
    navigate("assistant");
  };
  const startResearch = (ids: string[], compare: boolean) => {
    setResearchScope(scope => ({ ids, compare, key: (scope?.key ?? 0) + 1 }));
    navigate("assistant");
  };
  return (
    <div className={`workspace${tab === "assistant" ? " research-workspace" : ""}`}>
      <aside className="workspace-rail">
        <a
          className="workspace-brand"
          href="?tab=library"
          onClick={(e) => {
            e.preventDefault();
            navigate("library");
          }}
        >
          <span className="brand-mark">
            <Icon name="library" size={20} />
          </span>
          <span>
            <strong>Paper Research</strong>
            <small>个人文献库智能体</small>
          </span>
        </a>
        <nav className="workspace-nav" aria-label="主导航">
          {(Object.keys(LABELS) as Tab[]).map((key) => (
            <button
              key={key}
              className={tab === key ? "on" : ""}
              aria-current={tab === key ? "page" : undefined}
              onClick={() => navigate(key)}
            >
              <Icon name={key} />
              <span>{LABELS[key]}</span>
              {key === "assistant" && agentBusy && (
                <span className="run-dot" title="任务进行中" />
              )}
            </button>
          ))}
        </nav>
        <div
          className="rail-groups"
          ref={setGroupHost}
          hidden={tab !== "library" || !!paper}
        />
        <div className="rail-footer">
          <span className="hint">本地研究工作区</span>
          <button onClick={() => setSettingsOpen(true)}>
            <Icon name="settings" />
            设置
            {settings && !settings.has_key && <span className="config-dot" />}
          </button>
        </div>
      </aside>
      <div className="workspace-content">
        <header className="workspace-topbar">
          <span>
            工作区{" "}
            <span className="muted">
              / {paper && tab === "library" ? "论文阅读" : LABELS[tab]}
            </span>
          </span>
          <span className="hint">
            {connError
              ? connError
              : summary
                ? `${summary.total} 条文献记录 · ${summary.vector_chunks} 索引片段`
                : "正在连接工作区…"}
            {connError && (
              <button className="ghost sm" style={{ marginLeft: 8 }} onClick={refresh}>
                重试
              </button>
            )}
          </span>
        </header>
        {settings && !settings.has_key && (
          <div className="setup-notice">
            导入文献后即可整理资料；提取、问答和语义检索需要配置模型。
            <button onClick={() => setSettingsOpen(true)}>配置模型 →</button>
          </div>
        )}
        <main className="workspace-main">
          <div className={`page ${tab === "library" ? "" : "off"}`}>
            <Library
              summary={summary}
              detailId={paper}
              onOpenDetail={openDetail}
              onChanged={refresh}
              onStartAgent={startAgent}
              view="library"
              groupHost={groupHost}
              onDiscover={() => navigate("discover")}
              onResearch={startResearch}
              onboard={{
                hasKey: !!settings?.has_key,
                askedOnce,
                onOpenSettings: () => setSettingsOpen(true),
                onAsk: () => navigate("assistant"),
              }}
            />
          </div>
          <div className={`page ${tab === "discover" ? "" : "off"}`}>
            <Library
              summary={summary}
              detailId={null}
              onOpenDetail={openDetail}
              onChanged={refresh}
              onStartAgent={startAgent}
              view="discover"
              onResearch={startResearch}
            />
          </div>
          <div className={`page ${tab === "assistant" ? "" : "off"}`}>
            <Assistant
              active={tab === "assistant"}
              onAgentBusy={setAgentBusy}
              onOpenDetail={openDetail}
              onLibChanged={refresh}
              pendingTask={pendingTask}
              onConsumePendingTask={consumePendingTask}
              researchScope={researchScope}
              onDiscover={() => navigate("discover")}
              onOpenTasks={() => navigate("tasks")}
            />
          </div>
          <div className={`page ${tab === "notes" ? "" : "off"} notes-page`}>
            <div className="notes-scroll">
              <div className="workspace-heading">
                <div>
                  <span className="eyebrow">MY NOTES</span>
                  <h1>我的笔记</h1>
                </div>
                <div className="heading-actions">
                  <button className="primary" onClick={() => setNoteTick(t => t + 1)}>
                    <Icon name="plus" size={15} />
                    写笔记
                  </button>
                </div>
              </div>
              <NotesPanel newNoteTick={noteTick} onOpenPaper={openDetail} />
            </div>
          </div>
          <div className={`page ${tab === "tasks" ? "" : "off"}`}>
            <Tasks active={tab === "tasks"} onOpenDetail={openDetail} />
          </div>
        </main>
        <TaskDock onOpen={() => navigate("tasks")} />
      </div>
      {settingsOpen && (
        <SettingsModal
          onClose={() => setSettingsOpen(false)}
          onSaved={refreshSettings}
          onOpenChangePassword={accountRequired ? () => { setSettingsOpen(false); setPwdOpen(true); } : undefined}
          onLogout={accountRequired ? () => { void authApi.logout().finally(() => window.location.replace("/")); } : undefined}
        />
      )}
      {pwdOpen && <ChangePasswordModal onClose={() => setPwdOpen(false)} />}
    </div>
  );
}

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, type ChatSession, type ChatMessage, type ChatReply, type SourceRef, type ComparisonReply,
  type AgentTaskState, type AgentStepView, type ChatSearchPreview, type ChatSearchReceipt, type Paper } from "../api";
import Markdown from "../md";
import CitedAnswer from "../components/CitedAnswer";
import CallLedgerView from "../components/CallLedgerView";
import PaperScopePicker from "../components/PaperScopePicker";
import ScopeHealth from "../components/ScopeHealth";
import ComparisonResult from "../components/ComparisonResult";
import ConversationTask from "../components/ConversationTask";
import ConversationSearch from "../components/ConversationSearch";
import Icon from "../components/Icon";
import { MAX_SCOPE_PAPERS } from "../paperScope";

interface Turn {
  role: "user" | "bot"; text: string; notes?: string[]; id?: number;
  sources?: SourceRef[]; telemetry?: ChatReply["telemetry"]; comparison?: ComparisonReply | null;
  taskId?: string; paperIds?: string[] | null; action?: string;
  answerStatus?: string; needsPapers?: boolean; preview?: ChatSearchPreview;
  reproPreview?: ChatReply["repro_preview"];
}
interface Submission {
  message: string; ids: string[] | null; resumeId?: number;
}
interface PendingTurn { submission: Submission; error?: string }
const starters = {
  library: ["当前库中的论文都是哪些研究方向上的？", "RAG 方向上有多少篇论文？"],
  single: ["这篇论文用了什么方法？", "这篇论文如何设计实验？"],
  selected: ["比较所选论文的评估条件。", "这些论文分别采用了哪些方法？"],
};
const answerStatusLabels: Record<string, string> = {
  empty_index: "尚未建立索引", scope_unindexed: "所选资料未索引", no_hits: "没有召回证据",
  low_evidence: "证据不足", refused: "证据不足", empty_response: "模型未返回回答", citation_invalid: "引用校验未通过",
  model_error: "模型调用失败", verification_error: "证据校验失败",
};
const turnsFromHistory = (messages: ChatMessage[]): Turn[] => messages.map(message => ({
  id: message.id, role: message.role === "user" ? "user" : "bot", text: message.content,
  notes: message.notes, sources: message.sources ?? undefined, telemetry: message.details?.telemetry,
  comparison: message.details?.comparison, taskId: message.details?.task_id, paperIds: message.details?.paper_ids,
  action: message.details?.action, answerStatus: message.details?.answer_status,
  needsPapers: message.details?.needs_papers, preview: message.details?.search_preview, reproPreview: message.details?.repro_preview,
}));

const turnFromReply = (reply: ChatReply): Turn => ({
  id: reply.message_id, role: "bot", text: reply.reply, notes: reply.notes, sources: reply.sources,
  telemetry: reply.telemetry, comparison: reply.comparison, taskId: reply.task_id,
  paperIds: reply.paper_ids, action: reply.action, answerStatus: reply.answer_status,
  needsPapers: reply.needs_papers, preview: reply.search_preview, reproPreview: reply.repro_preview,
});
function setSessionUrl(sid: string | null) {
  const u = new URL(window.location.href);
  if (sid) u.searchParams.set("s", sid); else u.searchParams.delete("s");
  window.history.replaceState(null, "", u);
}

function AnswerScope({ ids, papers, onLoadPapers }: {
  ids: string[]; papers: Record<string, Paper>; onLoadPapers: (ids: string[]) => void;
}) {
  return <details className="answer-scope"
    onToggle={event => { if (event.currentTarget.open) onLoadPapers(ids); }}>
    <summary>本轮范围 · {ids.length} 篇论文</summary>
    <ul>{ids.map(id => <li key={id}>{papers[id]?.title ?? "论文记录暂不可用"}</li>)}</ul>
  </details>;
}

function ComparisonEvidence({ result }: { result: ComparisonReply }) {
  const [opened, setOpened] = useState(false);
  return <details className="comparison-evidence"
    onToggle={event => { if (event.currentTarget.open) setOpened(true); }}>
    <summary>查看实验字段与原文</summary>
    {opened && <ComparisonResult result={result} snapshot />}
  </details>;
}

function ConfirmReproduction({ sessionId, messageId, onSubmitted }: {
  sessionId: string; messageId: number; onSubmitted: (taskId: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const confirm = async () => {
    setBusy(true);
    setError("");
    try {
      const receipt = await api.confirmChatReproduction(sessionId, messageId);
      onSubmitted(receipt.task_id);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };
  return <div className="search-candidate-actions">
    <button type="button" className="primary sm" disabled={busy} onClick={() => void confirm()}>
      {busy ? "正在提交…" : "确认启动复现"}
    </button>
    {error && <p role="alert" className="hint">{error}</p>}
  </div>;
}

export default function Assistant({ active, onAgentBusy, onOpenDetail, onLibChanged,
  pendingTask, onConsumePendingTask, researchScope, onDiscover, onOpenTasks }: {
  active: boolean; onAgentBusy: (busy: boolean) => void; onOpenDetail: (id: string) => void;
  onLibChanged: () => void; pendingTask: { task: string; anchor: string } | null;
  onConsumePendingTask: () => void;
  researchScope?: { ids: string[]; compare: boolean; key: number } | null;
  onDiscover: () => void;
  /** 侧栏不再维护第三份任务列表：执行记录与处理任务统一去「任务中心」看。 */
  onOpenTasks: () => void;
}) {
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [paperIds, setPaperIds] = useState<string[] | null>(null);
  const [papers, setPapers] = useState<Record<string, Paper>>({});
  const [picker, setPicker] = useState<{ resumeId?: number; message?: string } | null>(null);
  const [desktop, setDesktop] = useState(() => window.matchMedia("(min-width: 901px)").matches);
  const [historyOpen, setHistoryOpen] = useState(true);
  const [pending, setPending] = useState<PendingTurn | null>(null);
  const [showLatest, setShowLatest] = useState(false);
  const [loadingSession, setLoadingSession] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [tasks, setTasks] = useState<Record<string, AgentTaskState>>({});
  const [taskErrors, setTaskErrors] = useState<Record<string, string>>({});
  const [runningId, setRunningId] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const viewRequest = useRef(0);
  const handledResearch = useRef<number | null>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const historyRef = useRef<HTMLDialogElement>(null);
  const pickerTrigger = useRef<HTMLElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const nearBottom = useRef(true);
  const sending = useRef(false);
  const fetchingPapers = useRef(new Set<string>());

  const busy = !!pending && !pending.error;
  const composerPlaceholder = paperIds?.length ? "询问、比较所选论文，或继续追问…" : "提问、比较论文，或说明要完成的研究任务…";

  const rememberPapers = useCallback((list: Paper[]) => {
    if (list.length) setPapers(current => ({ ...current, ...Object.fromEntries(list.map(p => [p.source_id, p])) }));
  }, []);
  const loadPapers = useCallback((ids: string[]) => {
    for (const id of ids) {
      if (papers[id] || fetchingPapers.current.has(id)) continue;
      fetchingPapers.current.add(id);
      void api.paper(id).then(paper => {
        const index = paper.index_state;
        rememberPapers([{ ...paper, has_index: index?.can_ask ?? paper.has_index,
          index_mode: index?.mode === "fulltext" || index?.mode === "abstract" ? index.mode : paper.index_mode }]);
      }).catch(() => {})
        .finally(() => fetchingPapers.current.delete(id));
    }
  }, [papers, rememberPapers]);
  useEffect(() => { if (paperIds) loadPapers(paperIds); }, [paperIds, loadPapers]);

  const focusInput = () => inputRef.current?.focus({ preventScroll: true });
  const openPicker = (trigger: HTMLElement, resumeId?: number, message?: string) => {
    pickerTrigger.current = trigger;
    setPicker({ resumeId, message });
  };
  const closePicker = () => {
    setPicker(null);
    requestAnimationFrame(() => pickerTrigger.current?.focus({ preventScroll: true }));
  };
  const clearScope = () => {
    setPaperIds(null); setNotice(""); setError("");
    focusInput();
  };
  const applyScope = (ids: string[] | null) => {
    const resumeId = picker?.resumeId;
    const message = picker?.message;
    setPicker(null);
    setPaperIds(ids); setNotice(""); setError("");
    if (resumeId && message) void send({ message, ids, resumeId });
    requestAnimationFrame(focusInput);
  };

  const scrollToLatest = useCallback(() => {
    const box = logRef.current;
    if (box) box.scrollTop = box.scrollHeight;
    nearBottom.current = true;
    setShowLatest(false);
  }, []);

  const refreshSessions = useCallback(async () => {
    try { setSessions((await api.sessions()).sessions); }
    catch (e) { setError(`对话历史加载失败：${e}`); }
  }, []);
  const loadTask = useCallback(async (id: string) => {
    try {
      const task = await api.agentTask(id);
      setTasks(t => ({ ...t, [id]: task }));
      setTaskErrors(t => ({ ...t, [id]: "" }));
      if (task.status === "running" || task.status === "waiting_confirm") setRunningId(current => current ?? id);
    } catch (e) { setTaskErrors(t => ({ ...t, [id]: String(e) })); }
  }, []);
  const openSession = useCallback(async (sid: string | null) => {
    const version = ++viewRequest.current;
    setActiveId(sid); setSessionUrl(sid); setError(""); setNotice("");
    setInput(""); nearBottom.current = true;
    setTurns([]); setPending(null); setShowLatest(false); setPaperIds(null); setLoadingSession(!!sid);
    if (!sid) return;
    try {
      const data = await api.sessionMessages(sid);
      if (version !== viewRequest.current) return;
      setTurns(turnsFromHistory(data.messages)); setPaperIds(data.paper_ids ?? null);
      for (const m of data.messages) if (m.details?.task_id) void loadTask(m.details.task_id);
    } catch (e) { if (version === viewRequest.current) setError(`无法打开对话：${e}`); }
    finally { if (version === viewRequest.current) setLoadingSession(false); }
  }, [loadTask]);
  useEffect(() => {
    void refreshSessions();
    const fromUrl = new URLSearchParams(window.location.search).get("s");
    if (fromUrl) void openSession(fromUrl);
  }, [refreshSessions, openSession]);
  useEffect(() => {
    const desktopMedia = window.matchMedia("(min-width: 901px)");
    const update = () => setDesktop(desktopMedia.matches);
    desktopMedia.addEventListener("change", update);
    return () => desktopMedia.removeEventListener("change", update);
  }, []);
  useEffect(() => {
    if (!active) {
      historyRef.current?.close();
      setPicker(null);
      return;
    }
    // On touch screens, keep the conversation visible until the user chooses to type.
    if (window.matchMedia("(pointer: fine)").matches) focusInput();
    const workspace = logRef.current?.closest<HTMLElement>(".workspace");
    const viewport = window.visualViewport;
    if (!workspace || !viewport) return;
    const updateViewport = () => {
      const keyboard = window.matchMedia("(max-width: 900px)").matches && viewport.scale === 1
        && window.innerHeight - viewport.height > 100;
      if (keyboard) workspace.style.setProperty("--research-viewport-height", `${viewport.height}px`);
      else workspace.style.removeProperty("--research-viewport-height");
    };
    viewport.addEventListener("resize", updateViewport);
    window.addEventListener("resize", updateViewport);
    updateViewport();
    return () => {
      viewport.removeEventListener("resize", updateViewport);
      window.removeEventListener("resize", updateViewport);
      workspace.style.removeProperty("--research-viewport-height");
    };
  }, [active]);
  useEffect(() => { onAgentBusy(runningId !== null); }, [runningId, onAgentBusy]);
  useEffect(() => {
    if (runningId) return;
    const next = Object.values(tasks).find(task =>
      (task.status === "running" || task.status === "waiting_confirm") && !taskErrors[task.id]);
    if (next) setRunningId(next.id);
  }, [runningId, tasks, taskErrors]);
  useLayoutEffect(() => {
    const box = inputRef.current;
    if (!active || !box) return;
    box.style.height = "0px";
    box.style.height = `${box.scrollHeight}px`;
    if (nearBottom.current) scrollToLatest();
  }, [input, busy, active, scrollToLatest]);
  useLayoutEffect(() => {
    if (!active) return;
    if (nearBottom.current) scrollToLatest();
    else setShowLatest(true);
  }, [active, turns, pending, tasks, loadingSession, scrollToLatest]);
  useEffect(() => {
    if (busy || loadingSession) return;
    if (pendingTask) {
      // Receiving a cross-page draft never submits an operation.
      void openSession(null);
      setInput(pendingTask.task);
      setPaperIds([pendingTask.anchor]);
      onConsumePendingTask();
    } else if (researchScope && handledResearch.current !== researchScope.key) {
      handledResearch.current = researchScope.key;
      setPaperIds(researchScope.ids);
      if (researchScope.compare) setInput(current => current || "比较所选论文的实验设置、数据集和指标。");
      setError(""); setNotice("已带入文献库中的选择。");
    }
  }, [pendingTask, researchScope, onConsumePendingTask, openSession, busy, loadingSession]);

  // The live connection follows its task independently of the conversation on screen.
  useEffect(() => {
    if (!runningId) return;
    const id = runningId;
    let closed = false, polling = false, timer: number | undefined;
    const finish = () => {
      setRunningId(current => current === id ? null : current);
      onLibChanged();
    };
    const update = (task: AgentTaskState) => {
      if (closed) return;
      setTasks(t => ({ ...t, [id]: task }));
      if (task.status === "done" || task.status === "error") finish();
    };
    const poll = async () => {
      try {
        const task = await api.agentTask(id); update(task);
        if (!closed && (task.status === "running" || task.status === "waiting_confirm")) timer = window.setTimeout(() => void poll(), 1500);
      } catch (e) {
        if (!closed) { setTaskErrors(t => ({ ...t, [id]: `连接中断，可重新加载记录：${e}` }));
          setRunningId(current => current === id ? null : current); }
      }
    };
    const es = new EventSource(`/api/agent/tasks/${encodeURIComponent(id)}/events`);
    es.onmessage = event => {
      if (closed) return;
      let m: { type: string; state?: Partial<AgentTaskState>; step?: AgentStepView } & Partial<AgentTaskState>;
      try { m = JSON.parse(event.data); } catch { return; }
      if (m.type === "snapshot") update(m as AgentTaskState);
      else if (m.type === "step" && m.step) {
        const step = m.step;
        setTasks(t => t[id] ? { ...t, [id]: { ...t[id], steps: [...(t[id].steps ?? []), step] } } : t);
      } else if (m.type === "status" && m.state) {
        const state = m.state;
        setTasks(t => t[id] ? { ...t, [id]: { ...t[id], ...state, steps: t[id].steps } } : t);
        if (state.status === "done" || state.status === "error") finish();
      } else if (m.type === "end") es.close();
    };
    es.onerror = () => { es.close(); if (!closed && !polling) { polling = true; void poll(); } };
    return () => { closed = true; es.close(); if (timer) window.clearTimeout(timer); };
  }, [runningId, onLibChanged]);

  const removeSession = async (id: string) => {
    try { await api.deleteSession(id); if (id === activeId) await openSession(null); await refreshSessions(); }
    catch (e) { setError(`删除对话失败：${e}`); }
    finally { setDeletingId(null); }
  };
  const send = async (submission: Submission = { message: input.trim(), ids: paperIds }) => {
    const { message, ids, resumeId } = submission;
    if (!message || sending.current || loadingSession) return;
    if (ids !== null && (ids.length < 1 || ids.length > MAX_SCOPE_PAPERS)) {
      setError("请选择 1–6 篇论文，或切换为整个文献库。"); return;
    }
    const request = viewRequest.current;
    sending.current = true;
    setError(""); setNotice(""); setPending({ submission });
    if (!resumeId) nearBottom.current = true;
    try {
      const reply = await api.chat(message, activeId, ids, "auto", resumeId);
      if (request !== viewRequest.current) return;
      const answer = turnFromReply(reply);
      const resolvedIds = reply.paper_ids === undefined ? ids : reply.paper_ids;
      setActiveId(reply.session_id); setSessionUrl(reply.session_id); setPaperIds(resolvedIds);
      setTurns(history => resumeId ? history.map((turn, index) => {
        if (turn.id === resumeId) return answer;
        if (history[index + 1]?.id === resumeId && turn.role === "user") {
          return { ...turn, paperIds: resolvedIds, action: reply.action };
        }
        return turn;
      }) : [...history, { role: "user", text: message, paperIds: resolvedIds, action: reply.action }, answer]);
      if (reply.task_id) void loadTask(reply.task_id);
      setPending(null);
      if (!resumeId) setInput(current => current.trim() === message ? "" : current);
      void refreshSessions();
    } catch (e) {
      if (request === viewRequest.current) setPending({ submission, error: String(e) || "请求未完成" });
      void refreshSessions();
    } finally { sending.current = false; }
  };

  const restoreSubmission = ({ message, ids }: Submission) => {
    setInput(message); setPaperIds(ids);
    setPending(null); setError(""); setNotice(""); focusInput();
  };
  const recordSearchReceipt = (id: number, receipt: ChatSearchReceipt) => {
    setTurns(history => history.map(turn => turn.id === id && turn.preview
      ? { ...turn, preview: { ...turn.preview, receipt } } : turn));
    onLibChanged();
  };
  const decideConfirm = async (id: string, approve: boolean) => {
    setConfirming(true); setError("");
    try {
      await api.agentConfirm(id, approve);
      const task = await api.agentTask(id); setTasks(t => ({ ...t, [id]: task }));
      if (task.status === "done" || task.status === "error") setRunningId(current => current === id ? null : current);
    } catch (e) { setError(`确认操作失败，请重新加载执行记录：${e}`); }
    finally { setConfirming(false); }
  };
  const visibleRunning = runningId && turns.some(t => t.taskId === runningId);
  const selectedTitle = sessions.find(s => s.id === activeId)?.title ?? "新的研究对话";
  const visibleTurns: Turn[] = pending && !pending.submission.resumeId ? [...turns, {
    role: "user", text: pending.submission.message, paperIds: pending.submission.ids,
  }] : turns;
  const selectedPapers = paperIds?.map(id => papers[id]);
  const selectedCount = selectedPapers?.length ?? 0;
  const suggestions = selectedCount === 1 ? starters.single : selectedCount ? starters.selected : starters.library;
  const pendingFeedback = pending && (pending.error ? <>
    <p role="alert">请求失败。{pending.error}</p>
    <div className="pending-actions">
      <button type="button" className="ghost sm" onClick={() => void send(pending.submission)}>重试</button>
      {!pending.submission.resumeId &&
        <button type="button" className="ghost sm" onClick={() => restoreSubmission(pending.submission)}>恢复草稿</button>}
    </div>
  </> : <p role="status"><span className="spin" /> {pending.submission.resumeId ? "正在核对所选论文…" : "正在处理你的请求…"}</p>);

  const historyContent = <div className="session-pane">
    <div className="history-heading">
      <h2 id="research-history-title">对话历史</h2>
      {desktop ? <button type="button" className="ghost sm" title="刷新历史" aria-label="刷新历史"
        onClick={() => void refreshSessions()}><Icon name="refresh" size={15} /></button>
        : <button type="button" className="ghost sm" autoFocus onClick={() => historyRef.current?.close()}>关闭</button>}
    </div>
    <div className="session-list">
      {!desktop && <button type="button" className="ghost sm history-refresh" onClick={() => void refreshSessions()}>刷新历史</button>}
      {!sessions.length && <p className="hint history-empty">暂无研究对话。</p>}
      {sessions.map(session => <div className={`research-session ${session.id === activeId ? "on" : ""} ${deletingId === session.id ? "pending-delete" : ""}`} key={session.id}>
        {deletingId === session.id
          ? <div className="session-confirm" role="group" aria-label={`确认删除对话 ${session.title}`}>
            <span className="s-title" title={session.title}>删除「{session.title}」？</span>
            <span className="session-confirm-actions">
              <button className="danger sm" disabled={busy} onClick={() => void removeSession(session.id)}>删除</button>
              <button className="ghost sm" disabled={busy} onClick={() => setDeletingId(null)}>取消</button>
            </span>
          </div>
          : <>
            <button className="session-open" aria-current={session.id === activeId ? "true" : undefined}
              disabled={busy} onClick={() => { historyRef.current?.close(); void openSession(session.id); }} title={session.title}>
              <span className="s-title">{session.title}</span>
              <span className="s-meta">{session.message_count} 条 · {session.updated_at.slice(5, 16).replace("T", " ")}</span>
            </button>
            <button className="session-delete" disabled={busy} title="删除这条对话"
              aria-label={`删除对话 ${session.title}`} onClick={() => setDeletingId(session.id)}>×</button>
          </>}
      </div>)}
    </div>
    {!desktop && <div className="history-footnote">
      <button className="task-entry" onClick={() => { historyRef.current?.close(); onOpenTasks(); }}>任务中心 ↗</button>
      <button className="task-entry" onClick={() => { historyRef.current?.close(); onDiscover(); }}>发现新论文 ↗</button>
    </div>}
  </div>;

  return <div className="assistant unified-assistant">
    {desktop ? historyOpen && <aside className="research-history-sidebar" id="research-history-sidebar"
      aria-labelledby="research-history-title">{historyContent}</aside> :
      <dialog ref={historyRef} className="research-history" aria-labelledby="research-history-title"
        onClose={() => setDeletingId(null)}
        onClick={event => { if (event.currentTarget === event.target) event.currentTarget.close(); }}>
        {historyContent}
      </dialog>}
    <div className="chat research-chat">
      <header className="research-chat-header">
        <h1 title={selectedTitle}>{selectedTitle}</h1>
        <div className="research-header-actions">
          {desktop ? <button type="button" className="ghost" aria-expanded={historyOpen}
            aria-controls={historyOpen ? "research-history-sidebar" : undefined}
            onClick={() => setHistoryOpen(open => !open)}>{historyOpen ? "收起历史" : "展开历史"}</button>
            : <button type="button" className="ghost" aria-haspopup="dialog" onClick={() => historyRef.current?.showModal()}>历史</button>}
          <button type="button" className="ghost" disabled={busy} onClick={() => { void openSession(null); focusInput(); }}>
            <Icon name="plus" size={14} /> 新对话
          </button>
        </div>
      </header>
      {runningId && !visibleRunning && <div className="research-running" role="status">有一项操作仍在执行
        <button className="ghost sm" onClick={onOpenTasks}>查看任务</button></div>}
      <div className="research-log-region">
        <div className="chat-log research-log" ref={logRef} aria-label="研究对话内容"
          onScroll={event => {
            const box = event.currentTarget;
            nearBottom.current = box.scrollHeight - box.scrollTop - box.clientHeight < 64;
            if (nearBottom.current) setShowLatest(false);
          }}>
          {loadingSession ? <p className="hint research-log-status" role="status">正在恢复对话…</p> : !visibleTurns.length &&
            <div className="research-welcome">
              <h2>{selectedCount ? "询问所选论文" : "从一个研究问题开始"}</h2>
              <div className="research-welcome-actions">
                <button type="button" className="primary" aria-haspopup="dialog"
                  onClick={event => openPicker(event.currentTarget)}>{selectedCount ? "更换论文" : "选论文"}</button>
                {!selectedCount && <button type="button" className="ghost" onClick={focusInput}>向全库提问</button>}
              </div>
              <div className="research-starters">{suggestions.map(prompt =>
                <button type="button" key={prompt} onClick={() => { setInput(prompt); focusInput(); }}>{prompt}</button>)}</div>
            </div>}
          {!loadingSession && visibleTurns.map((turn, i) => turn.role === "user"
            ? <article className="research-turn user" key={i}>
              <div className="question-bubble"><p className="user-question">{turn.text}</p></div>
            </article>
            : <article className={`research-turn bot${turn.comparison ? " comparison" : ""}`} key={turn.id ? `reply-${turn.id}` : i}>
              <div className="turn-heading"><span className="assistant-mark"><Icon name="assistant" size={13} /></span><strong>研究助手</strong>
                {turn.answerStatus && answerStatusLabels[turn.answerStatus] &&
                  <span className="answer-state">{answerStatusLabels[turn.answerStatus]}</span>}
              </div>
              {turn.taskId ? tasks[turn.taskId] && !taskErrors[turn.taskId]
                ? <ConversationTask task={tasks[turn.taskId]} onConfirm={(id, yes) => void decideConfirm(id, yes)} confirming={confirming} />
                : <p className="hint">{taskErrors[turn.taskId] || "正在加载执行记录…"}
                  <button onClick={() => void loadTask(turn.taskId!)}>重新加载记录</button></p>
              : <>
                {turn.sources?.length ? <CitedAnswer text={turn.text} sources={turn.sources} onOpenDetail={onOpenDetail} showSources /> :
                  <Markdown text={turn.comparison && turn.text.startsWith("已整理所选论文的研究目标")
                    ? turn.text.split("\n\n")[0] : turn.text} />}
                {turn.needsPapers && turn.id && <>
                  {pending?.submission.resumeId === turn.id && <div className="pending-turn">{pendingFeedback}</div>}
                  {(!busy || pending?.submission.resumeId !== turn.id) &&
                    <button type="button" className="ghost compare-select" disabled={busy} aria-haspopup="dialog"
                      onClick={event => openPicker(event.currentTarget, turn.id, turns[i - 1]?.text)}>选论文并继续</button>}
                </>}
                {turn.comparison && <ComparisonEvidence result={turn.comparison} />}
                {turn.preview && activeId && turn.id && <ConversationSearch preview={turn.preview} sessionId={activeId}
                  messageId={turn.id} onOpenDetail={onOpenDetail} onSaved={receipt => recordSearchReceipt(turn.id!, receipt)} />}
                {turn.reproPreview && activeId && turn.id && <ConfirmReproduction sessionId={activeId} messageId={turn.id}
                  onSubmitted={taskId => {
                    setTurns(history => history.map(item => item.id === turn.id ? { ...item, taskId } : item));
                    void loadTask(taskId);
                  }} />}
                {!!turn.notes?.length && (turn.preview ? <details className="comparison-evidence">
                  <summary>检索说明</summary>{turn.notes.map((note, j) => <p className="hint" key={j}>{note}</p>)}
                </details> : turn.notes.map((note, j) => <p className="hint" key={j}>{note}</p>))}
                {turn.telemetry && turn.telemetry.call_count > 0 && <CallLedgerView telemetry={turn.telemetry} />}
              </>}
              {!!turn.paperIds?.length && !["search", "save"].includes(turn.action ?? "") &&
                <AnswerScope ids={turn.paperIds} papers={papers} onLoadPapers={loadPapers} />}
            </article>)}
          {pending && !pending.submission.resumeId && <div className="research-turn pending-turn">{pendingFeedback}</div>}
        </div>
        {showLatest && <button className="research-latest" type="button" onClick={scrollToLatest}>↓ 回到最新</button>}
      </div>
      <div className="research-composer">
        {error && <div className="local-error" role="alert">{error}</div>}
        <form onSubmit={event => { event.preventDefault(); void send(); }}>
          <div className="composer-scope">
            <button type="button" className="composer-picker" aria-haspopup="dialog"
              disabled={busy || loadingSession} onClick={event => openPicker(event.currentTarget)}>
              <Icon name="library" size={15} /> {selectedCount ? "更换论文" : "选论文"}
            </button>
            <div className="composer-scope-summary" role="status">
              <span className="composer-scope-label">{selectedCount ? `已选 ${selectedCount} 篇` : "范围 · 全库"}</span>
              {selectedCount > 0 && selectedPapers?.slice(0, 2).map((paper, index) =>
                <span key={paperIds?.[index]} className="composer-scope-paper" title={paper?.title}>
                  {paper?.title ?? "论文记录"}
                </span>
              )}
            </div>
            {selectedCount > 0 && <button type="button" className="ghost composer-scope-reset"
              disabled={busy || loadingSession} onClick={clearScope}>恢复全库</button>}
          </div>
          {notice && <p className="hint composer-notice" role="status">{notice}</p>}
          <ScopeHealth selected={selectedPapers} />
          <div className="composer-input-row">
            <textarea ref={inputRef} aria-label="研究问题" placeholder={composerPlaceholder}
              value={busy && !pending?.submission.resumeId ? "" : input} onChange={event => setInput(event.target.value)}
              rows={2} maxLength={2000} readOnly={busy} disabled={loadingSession} onKeyDown={event => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                  event.preventDefault(); void send();
                }
              }} />
            <button type="submit" className="primary" disabled={busy || loadingSession || !input.trim()}>{busy ? "处理中" : "发送"}</button>
          </div>
        </form>
      </div>
    </div>
    {picker && <PaperScopePicker ids={paperIds} known={papers} compare={!!picker.resumeId}
      onPapers={rememberPapers} onApply={applyScope} onCancel={closePicker} />}
  </div>;
}

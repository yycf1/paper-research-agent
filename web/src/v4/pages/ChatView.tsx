import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  History,
  Loader2,
  Plus,
  Square,
  Trash2,
} from "lucide-react";
import { v4Api } from "../api";
import ChatComparisonCard from "../components/ChatComparisonCard";
import ChatDiscoveryCard from "../components/ChatDiscoveryCard";
import ChatNoteActionCard from "../components/ChatNoteActionCard";
import { ExpiredModelBanner, ModelSwitcherDropdown } from "../components/ModelSwitcher";
import RichMarkdown from "../components/RichMarkdown";
import type {
  AgentStep,
  BBoxRect,
  ChatMessageItem,
  CitationItem,
  DiscoveryResult,
  FavoriteModel,
  ModelErrorInfo,
  NoteActionItem,
  ProjectComparison,
  ReaderJumpTarget,
} from "../types";

function formatStepDuration(ms?: number): string {
  if (!ms || ms <= 0) return "";
  if (ms < 1000) return `${ms}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

interface LiveRun {
  key: string;
  sessionId: string | null;
  title: string;
  messages: ChatMessageItem[];
  streaming: boolean;
  abort: AbortController;
}

interface MergedHistoryItem {
  id: string;
  runKey?: string;
  title: string;
  streaming: boolean;
  persisted: boolean;
}

export default function ChatView({
  projectId,
  projectName,
  paperIds,
  mode = "auto",
  selectedQuote,
  onClearSelectedQuote,
  initialPrompt,
  onConsumeInitialPrompt,
  activeModel,
  models,
  onSwitchModel,
  onOpenSettings,
  onJumpToCitation,
  onOpenNotebook,
  onNotebookMutated,
  onPinAnswerToNotebook,
  onPinMarkdownToNotebook,
  onPapersIngested,
  compact = false,
  visible = true,
  autoLoadLatest = false,
  onStreamingChange,
  onReplyFinished,
}: {
  projectId?: string | null;
  projectName?: string | null;
  paperIds?: string[] | null;
  mode?: "auto" | "reader" | "project";
  selectedQuote?: { paper_id: string; page: number; quote: string; bbox?: BBoxRect[] } | null;
  onClearSelectedQuote?: () => void;
  initialPrompt?: string | null;
  onConsumeInitialPrompt?: () => void;
  activeModel: string;
  models: FavoriteModel[];
  onSwitchModel: (modelId: string) => Promise<void> | void;
  onOpenSettings: () => void;
  onJumpToCitation: (target: ReaderJumpTarget) => void;
  onOpenNotebook?: (notebookId: string) => void;
  onNotebookMutated?: (action: NoteActionItem, undone?: boolean) => void;
  onPinAnswerToNotebook?: (answerText: string) => void;
  onPinMarkdownToNotebook?: (markdown: string, defaultTitle?: string) => void;
  onPapersIngested?: () => void;
  compact?: boolean;
  visible?: boolean;
  autoLoadLatest?: boolean;
  onStreamingChange?: (busy: boolean) => void;
  onReplyFinished?: () => void;
}) {
  const [sessions, setSessions] = useState<Array<{ id: string; title: string; updated_at: string }>>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [activeRunKey, setActiveRunKey] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [messages, setMessages] = useState<ChatMessageItem[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [liveRunsSnapshot, setLiveRunsSnapshot] = useState<
    Array<{ key: string; sessionId: string | null; title: string; streaming: boolean }>
  >([]);
  const [expandedSteps, setExpandedSteps] = useState<Record<string, boolean>>({});
  const [expandedThinking, setExpandedThinking] = useState<Record<string, boolean>>({});
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const runsRef = useRef<Map<string, LiveRun>>(new Map());
  const activeRunKeyRef = useRef<string | null>(null);
  const activeSessionIdRef = useRef<string | null>(null);
  const mountedRef = useRef(true);
  const endRef = useRef<HTMLDivElement>(null);
  const historyRef = useRef<HTMLDivElement>(null);
  const didAutoLoadRef = useRef(false);
  const userStartedFreshRef = useRef(false);
  const onStreamingChangeRef = useRef(onStreamingChange);
  const onReplyFinishedRef = useRef(onReplyFinished);
  const onNotebookMutatedRef = useRef(onNotebookMutated);
  const singlePaperId = paperIds && paperIds.length === 1 ? paperIds[0] : undefined;

  useEffect(() => {
    onStreamingChangeRef.current = onStreamingChange;
    onReplyFinishedRef.current = onReplyFinished;
    onNotebookMutatedRef.current = onNotebookMutated;
  }, [onStreamingChange, onReplyFinished, onNotebookMutated]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const findRunBySessionId = (sid: string | null): LiveRun | undefined => {
    if (!sid) return undefined;
    for (const run of runsRef.current.values()) {
      if (run.sessionId === sid) return run;
    }
    return undefined;
  };

  const refreshLiveSnapshot = useCallback(() => {
    const activeRuns = Array.from(runsRef.current.values()).filter((r) => r.streaming);
    if (mountedRef.current) {
      setLiveRunsSnapshot(
        activeRuns.map((r) => ({ key: r.key, sessionId: r.sessionId, title: r.title, streaming: r.streaming })),
      );
      onStreamingChangeRef.current?.(activeRuns.length > 0);
    }
  }, []);

  const syncActiveFromRun = useCallback((run: LiveRun) => {
    if (!mountedRef.current) return;
    const isViewing =
      activeRunKeyRef.current === run.key ||
      (run.sessionId !== null && activeSessionIdRef.current === run.sessionId);
    if (!isViewing) return;
    activeRunKeyRef.current = run.key;
    setActiveRunKey(run.key);
    if (run.sessionId && activeSessionIdRef.current !== run.sessionId) {
      activeSessionIdRef.current = run.sessionId;
      setSessionId(run.sessionId);
    }
    setMessages([...run.messages]);
    setStreaming(run.streaming);
  }, []);

  const loadSession = useCallback(async (sid: string, runKey?: string) => {
    setHistoryOpen(false);
    const live = (runKey ? runsRef.current.get(runKey) : undefined) || findRunBySessionId(sid);
    if (live && live.streaming) {
      activeRunKeyRef.current = live.key;
      activeSessionIdRef.current = live.sessionId;
      setActiveRunKey(live.key);
      setSessionId(live.sessionId);
      setMessages([...live.messages]);
      setStreaming(true);
      return;
    }
    activeRunKeyRef.current = null;
    activeSessionIdRef.current = sid;
    setActiveRunKey(null);
    setSessionId(sid);
    setStreaming(false);
    const res = await v4Api.getSessionMessages(sid);
    if (!mountedRef.current || activeSessionIdRef.current !== sid) return;
    const mapped: ChatMessageItem[] = (res.messages || []).map((m, idx) => {
      const details = (m.details || {}) as Record<string, unknown>;
      return {
        id: String(m.id || idx),
        role: m.role === "user" ? "user" : "assistant",
        content: String(m.content || ""),
        citations: (m.sources as CitationItem[]) || [],
        steps: (details.steps as AgentStep[]) || [],
        discovery: (details.discovery as DiscoveryResult | null) || null,
        comparison: (details.comparison as ProjectComparison | null) || null,
        note_actions: Array.isArray(details.note_actions) ? (details.note_actions as NoteActionItem[]) : [],
        model: details.model ? String(details.model) : undefined,
        elapsed_ms: typeof details.elapsed_ms === "number" ? details.elapsed_ms : undefined,
        selected_quote: (details.selected_quote as ChatMessageItem["selected_quote"]) || null,
      };
    });
    setMessages(mapped);
  }, []);

  const refreshSessions = useCallback(async () => {
    try {
      const res = await v4Api.listAgentSessions({
        project_id: mode === "reader" ? undefined : projectId || undefined,
        paper_id: mode === "reader" ? singlePaperId : undefined,
      });
      if (!mountedRef.current) return;
      setSessions(res.sessions);
      if (
        autoLoadLatest &&
        !didAutoLoadRef.current &&
        !userStartedFreshRef.current &&
        !initialPrompt &&
        !activeRunKeyRef.current &&
        !activeSessionIdRef.current &&
        res.sessions.length > 0
      ) {
        didAutoLoadRef.current = true;
        await loadSession(res.sessions[0].id);
      }
    } catch {
      // ignore
    }
  }, [projectId, singlePaperId, mode, autoLoadLatest, initialPrompt, loadSession]);

  useEffect(() => {
    const id = window.setTimeout(() => void refreshSessions(), 0);
    return () => window.clearTimeout(id);
  }, [refreshSessions]);

  useEffect(() => {
    const close = (e: MouseEvent) => {
      if (historyRef.current && !historyRef.current.contains(e.target as Node)) setHistoryOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  useEffect(() => {
    if (visible) {
      endRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages.length, streaming, visible]);

  const handleDeleteSession = async (sid: string) => {
    const live = findRunBySessionId(sid);
    if (live) {
      live.abort.abort();
      runsRef.current.delete(live.key);
      refreshLiveSnapshot();
    }
    await v4Api.deleteSession(sid);
    if (activeSessionIdRef.current === sid) {
      activeSessionIdRef.current = null;
      activeRunKeyRef.current = null;
      setActiveRunKey(null);
      setSessionId(null);
      setMessages([]);
      setStreaming(false);
    }
    void refreshSessions();
  };

  const stopActiveRun = () => {
    const run =
      (activeRunKeyRef.current ? runsRef.current.get(activeRunKeyRef.current) : undefined) ||
      findRunBySessionId(activeSessionIdRef.current);
    run?.abort.abort();
  };

  const sendMessage = useCallback(
    async (textOverride?: string, modelOverride?: string) => {
      const prompt = (textOverride ?? input).trim();
      if (!prompt || streaming) return;
      if (!textOverride) setInput("");
      didAutoLoadRef.current = true;

      const quoteSnap = selectedQuote || null;
      if (quoteSnap && onClearSelectedQuote) onClearSelectedQuote();

      const userId = `u_${Date.now()}`;
      const botId = `a_${Date.now() + 1}`;
      const nextMessages: ChatMessageItem[] = [
        ...messages,
        { id: userId, role: "user", content: prompt, selected_quote: quoteSnap },
        { id: botId, role: "assistant", content: "", steps: [], citations: [], streaming: true },
      ];

      const ctrl = new AbortController();
      const activeSid = activeSessionIdRef.current;
      const runKey = activeRunKeyRef.current || `run_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
      const existingTitle = activeSid ? sessions.find((s) => s.id === activeSid)?.title : undefined;
      const run: LiveRun = {
        key: runKey,
        sessionId: activeSid,
        title: existingTitle || prompt.slice(0, 30),
        messages: nextMessages,
        streaming: true,
        abort: ctrl,
      };
      runsRef.current.set(runKey, run);
      activeRunKeyRef.current = runKey;
      setActiveRunKey(runKey);
      setMessages(nextMessages);
      setStreaming(true);
      refreshLiveSnapshot();

      const updateBot = (updater: (m: ChatMessageItem) => ChatMessageItem) => {
        run.messages = run.messages.map((m) => (m.id === botId ? updater(m) : m));
        syncActiveFromRun(run);
      };

      try {
        await v4Api.streamAgent(
          {
            message: prompt,
            session_id: activeSid,
            project_id: projectId || null,
            paper_ids: paperIds && paperIds.length > 0 ? paperIds : null,
            model: modelOverride || activeModel || null,
            mode,
            selected_quote: quoteSnap,
          },
          (ev) => {
            const type = String(ev.type || "");
            if (type === "session" && ev.session_id) {
              run.sessionId = String(ev.session_id);
              syncActiveFromRun(run);
              refreshLiveSnapshot();
            } else if (type === "thinking") {
              const delta = String(ev.delta || "");
              if (delta) updateBot((m) => ({ ...m, thinking: (m.thinking || "") + delta }));
            } else if (type === "token") {
              const delta = String(ev.delta || "");
              updateBot((m) => ({ ...m, content: m.content + delta }));
            } else if (type === "step_start") {
              const step: AgentStep = {
                step_id: String(ev.step_id || Math.random()),
                tool: String(ev.tool || ""),
                label: String(ev.label || "执行中…"),
                status: "running",
              };
              updateBot((m) => ({ ...m, steps: [...(m.steps || []), step] }));
            } else if (type === "step_end" || type === "step_done") {
              const stepId = String(ev.step_id || "");
              const nextStatus = (ev.status as AgentStep["status"]) || "ok";
              const nextLabel = ev.label ? String(ev.label) : "";
              const nextSummary = String(ev.summary || "");
              const nextDuration = Number(ev.duration_ms || 0);
              updateBot((m) => {
                const existing = m.steps || [];
                const found = existing.some((s) => s.step_id === stepId);
                if (!found) {
                  return {
                    ...m,
                    steps: [
                      ...existing,
                      {
                        step_id: stepId || `step-${existing.length}`,
                        tool: String(ev.tool || "system"),
                        label: nextLabel || String(ev.tool || "已完成"),
                        status: nextStatus,
                        summary: nextSummary,
                        duration_ms: nextDuration,
                      },
                    ],
                  };
                }
                return {
                  ...m,
                  steps: existing.map((s) =>
                    s.step_id === stepId
                      ? {
                          ...s,
                          label: nextLabel || s.label,
                          status: nextStatus,
                          summary: nextSummary,
                          duration_ms: nextDuration,
                        }
                      : s,
                  ),
                };
              });
            } else if (type === "citations") {
              const list = (ev.citations as CitationItem[]) || [];
              updateBot((m) => ({ ...m, citations: list }));
            } else if (type === "discovery") {
              updateBot((m) => ({ ...m, discovery: (ev.discovery as DiscoveryResult) || null }));
            } else if (type === "comparison") {
              updateBot((m) => ({ ...m, comparison: (ev.comparison as ProjectComparison) || null }));
            } else if (type === "note_action" && ev.action) {
              const act = ev.action as NoteActionItem;
              updateBot((m) => {
                const prev = m.note_actions || [];
                if (prev.some((x) => x.id === act.id)) return m;
                return { ...m, note_actions: [...prev, act] };
              });
              onNotebookMutatedRef.current?.(act, false);
            } else if (type === "model_error") {
              const info: ModelErrorInfo = {
                code: String(ev.code || "upstream_error"),
                model: String(ev.model || activeModel),
                message: String(ev.message || "模型请求失败"),
                fallback_models: (ev.fallback_models as FavoriteModel[]) || [],
              };
              run.streaming = false;
              updateBot((m) => ({ ...m, streaming: false, model_error: info }));
              refreshLiveSnapshot();
            } else if (type === "done") {
              run.streaming = false;
              if (ev.session_id) run.sessionId = String(ev.session_id);
              const finalSteps = Array.isArray(ev.steps) ? (ev.steps as AgentStep[]) : null;
              updateBot((m) => ({
                ...m,
                streaming: false,
                content: m.content || String(ev.answer || ""),
                steps: finalSteps && finalSteps.length > 0 ? finalSteps : m.steps,
                citations: (ev.citations as CitationItem[]) || m.citations,
                discovery: (ev.discovery as DiscoveryResult | null) ?? m.discovery,
                comparison: (ev.comparison as ProjectComparison | null) ?? m.comparison,
                note_actions:
                  Array.isArray(ev.note_actions) && ev.note_actions.length > 0
                    ? (ev.note_actions as NoteActionItem[])
                    : m.note_actions,
                model: ev.model ? String(ev.model) : m.model,
                elapsed_ms: typeof ev.elapsed_ms === "number" ? ev.elapsed_ms : m.elapsed_ms,
              }));
              runsRef.current.delete(runKey);
              refreshLiveSnapshot();
              if (mountedRef.current) {
                void refreshSessions();
                onReplyFinishedRef.current?.();
              }
            }
          },
          ctrl.signal,
        );
      } catch (err) {
        run.streaming = false;
        const finalizeSteps = (steps?: AgentStep[]) =>
          (steps || []).map((s) => (s.status === "running" ? { ...s, status: "degraded" as const } : s));
        if ((err as Error)?.name === "AbortError") {
          updateBot((m) => ({ ...m, streaming: false, steps: finalizeSteps(m.steps) }));
        } else {
          updateBot((m) => ({
            ...m,
            streaming: false,
            steps: finalizeSteps(m.steps),
            content: m.content || `请求出错：${err instanceof Error ? err.message : "未知错误"}`,
          }));
        }
        runsRef.current.delete(runKey);
        refreshLiveSnapshot();
        if (mountedRef.current) void refreshSessions();
      } finally {
        if (run.streaming) {
          run.streaming = false;
          syncActiveFromRun(run);
          runsRef.current.delete(runKey);
          refreshLiveSnapshot();
          if (mountedRef.current) void refreshSessions();
        }
      }
    },
    [
      input,
      streaming,
      messages,
      sessions,
      selectedQuote,
      onClearSelectedQuote,
      projectId,
      paperIds,
      activeModel,
      mode,
      refreshLiveSnapshot,
      syncActiveFromRun,
      refreshSessions,
    ],
  );

  useEffect(() => {
    if (initialPrompt && !streaming) {
      const q = initialPrompt;
      onConsumeInitialPrompt?.();
      const id = window.setTimeout(() => void sendMessage(q), 40);
      return () => window.clearTimeout(id);
    }
  }, [initialPrompt, streaming, onConsumeInitialPrompt, sendMessage]);

  const handleCopy = (id: string, text: string) => {
    void navigator.clipboard?.writeText(text);
    setCopiedId(id);
    window.setTimeout(() => setCopiedId((cur) => (cur === id ? null : cur)), 1600);
  };

  const scopeBadge =
    mode === "reader"
      ? "当前论文"
      : paperIds && paperIds.length > 0
        ? `已选 ${paperIds.length} 篇`
        : projectName
          ? projectName
          : "全部文献";

  // 合并后台仍在生成中的会话 + 已落库历史会话，确保切「新对话」后仍可从历史里无缝切回查看
  const mergedHistory: MergedHistoryItem[] = [];
  const seenIds = new Set<string>();
  for (const r of liveRunsSnapshot) {
    const id = r.sessionId || r.key;
    seenIds.add(id);
    mergedHistory.push({
      id,
      runKey: r.key,
      title: r.title,
      streaming: r.streaming,
      persisted: Boolean(r.sessionId && sessions.some((s) => s.id === r.sessionId)),
    });
  }
  for (const s of sessions) {
    if (seenIds.has(s.id)) continue;
    seenIds.add(s.id);
    mergedHistory.push({
      id: s.id,
      title: s.title,
      streaming: false,
      persisted: true,
    });
  }

  const activeSessionTitle =
    mergedHistory.find((s) => s.id === sessionId || (s.runKey && s.runKey === activeRunKey))?.title ||
    "新对话";

  return (
    <div className="flex flex-col h-full min-h-0 overflow-hidden">
      {/* 顶栏（全屏与阅读器紧凑模式均保留历史切换与新对话） */}
      <header
        className={`${compact ? "h-10 px-3" : "h-12 px-6"} border-b flex items-center justify-between gap-2 shrink-0`}
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div className="flex items-center gap-2 min-w-0">
          <div ref={historyRef} className="relative min-w-0">
            <button
              type="button"
              onClick={() => setHistoryOpen((v) => !v)}
              className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-lg font-medium pd-row-hover cursor-pointer ${
                compact ? "text-xs max-w-[205px]" : "text-sm max-w-[260px]"
              }`}
            >
              <History className="w-3.5 h-3.5 shrink-0 opacity-60" />
              <span className="truncate">
                {sessionId || streaming
                  ? activeSessionTitle
                  : mergedHistory.length > 0
                    ? `历史对话 (${mergedHistory.length})`
                    : "新对话"}
              </span>
              {liveRunsSnapshot.some((r) => r.streaming && r.sessionId !== sessionId && r.key !== activeRunKey) && (
                <Loader2 className="w-3 h-3 animate-spin shrink-0" style={{ color: "var(--accent)" }} />
              )}
              <ChevronDown className="w-3.5 h-3.5 shrink-0 opacity-50" />
            </button>

            {historyOpen && (
              <div
                className={`v4-float v4-fade-in absolute left-0 mt-1.5 rounded-xl p-1.5 z-40 ${
                  compact ? "w-64" : "w-72"
                }`}
              >
                <div className="px-2.5 py-1 text-[11px]" style={{ color: "var(--ink-muted)" }}>
                  {mode === "reader" ? "本篇历史对话" : "最近对话"}
                </div>
                <div className="max-h-64 overflow-y-auto space-y-0.5">
                  {mergedHistory.length === 0 ? (
                    <div className="px-2.5 py-4 text-center text-xs" style={{ color: "var(--ink-muted)" }}>
                      暂无历史对话
                    </div>
                  ) : (
                    mergedHistory.map((s) => {
                      const isCurrent =
                        (s.runKey && s.runKey === activeRunKey) || (sessionId !== null && s.id === sessionId);
                      return (
                        <div
                          key={s.runKey || s.id}
                          onClick={() => void loadSession(s.id, s.runKey)}
                          className="group flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg text-xs pd-row-hover cursor-pointer"
                          style={{ background: isCurrent ? "var(--bg-active)" : undefined }}
                        >
                          <div className="flex items-center gap-1.5 min-w-0 flex-1">
                            {s.streaming && (
                              <Loader2 className="w-3 h-3 animate-spin shrink-0" style={{ color: "var(--accent)" }} />
                            )}
                            <span className="truncate">{s.title}</span>
                          </div>
                          {s.persisted && !s.streaming && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleDeleteSession(s.id);
                              }}
                              className="opacity-0 group-hover:opacity-75 hover:opacity-100 p-0.5 text-rose-500 cursor-pointer"
                            >
                              <Trash2 className="w-3 h-3" />
                            </button>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            )}
          </div>

          {!compact && (
            <span
              className="text-xs px-2 py-0.5 rounded-md shrink-0"
              style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
            >
              {scopeBadge}
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={() => {
            // 不中断上一条仍在后台生成的对话：让它继续生成完并留在历史里，随时可切回
            userStartedFreshRef.current = true;
            didAutoLoadRef.current = true;
            activeRunKeyRef.current = null;
            activeSessionIdRef.current = null;
            setActiveRunKey(null);
            setSessionId(null);
            setMessages([]);
            setStreaming(false);
          }}
          className={`inline-flex items-center gap-1 rounded-lg border text-xs cursor-pointer pd-row-hover shrink-0 whitespace-nowrap ${
            compact ? "px-2 py-1" : "px-2.5 py-1"
          }`}
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <Plus className="w-3.5 h-3.5" />
          新对话
        </button>
      </header>

      {/* 对话流 */}
      <div className={`flex-1 overflow-y-auto ${compact ? "px-3.5 py-4" : "px-6 py-8"}`}>
        <div className={`${compact ? "space-y-4" : "max-w-2xl mx-auto space-y-7"}`}>
          {messages.length === 0 ? (
            <div className={compact ? "py-10 text-center space-y-3" : "py-20 text-center space-y-5"}>
              <div className={compact ? "text-xs" : "text-lg font-semibold tracking-tight"} style={{ color: compact ? "var(--ink-muted)" : "var(--ink-primary)" }}>
                {mode === "reader" ? "关于当前论文提问" : "向文献库提问"}
              </div>
              <div className={`flex flex-wrap justify-center gap-2 ${compact ? "px-1" : ""}`}>
                {(mode === "reader"
                  ? ["这篇论文的核心方法和结论是什么？", "实验数据集与评估指标有哪些？", "帮我把这篇论文整理成一篇精读笔记"]
                  : [
                      "总结所选文献的核心方法和主要结论",
                      "对比各篇论文的实验设计与评估指标",
                      "帮我整理一篇带表格的研究笔记",
                    ]
                ).map((q) => (
                  <button
                    key={q}
                    type="button"
                    onClick={() => void sendMessage(q)}
                    className="px-3 py-1.5 rounded-xl border text-xs cursor-pointer pd-row-hover transition-colors"
                    style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)", background: "var(--bg-surface)" }}
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((m, idx) => (
              <div key={m.id} className="v4-fade-in">
                {m.role === "user" ? (
                  <div className="flex flex-col items-end gap-1.5">
                    {m.selected_quote && (
                      <div
                        className="max-w-[85%] text-[11px] px-3 py-1.5 rounded-xl border-l-2 italic line-clamp-2"
                        style={{
                          background: "var(--bg-subtle)",
                          borderColor: "var(--accent)",
                          color: "var(--ink-secondary)",
                        }}
                      >
                        “{m.selected_quote.quote}” · p.{m.selected_quote.page}
                      </div>
                    )}
                    <div
                      className={`max-w-[82%] rounded-2xl px-4 py-2.5 leading-relaxed ${compact ? "text-xs" : "text-sm"}`}
                      style={{ background: "var(--bg-subtle)" }}
                    >
                      {m.content}
                    </div>
                  </div>
                ) : (
                  <div className="space-y-2.5">
                    {/* 极简折叠工具步骤（仅调用了工具时显示） */}
                    {m.steps && m.steps.length > 0 && (
                      <div>
                        <button
                          type="button"
                          onClick={() => setExpandedSteps((p) => ({ ...p, [m.id]: !p[m.id] }))}
                          className="inline-flex items-center gap-1.5 text-xs cursor-pointer"
                          style={{ color: "var(--ink-muted)" }}
                        >
                          {m.streaming && m.steps.some((s) => s.status === "running") ? (
                            <Loader2 className="w-3 h-3 animate-spin" />
                          ) : expandedSteps[m.id] ? (
                            <ChevronDown className="w-3 h-3" />
                          ) : (
                            <ChevronRight className="w-3 h-3" />
                          )}
                          <span>
                            {m.streaming && m.steps.some((s) => s.status === "running")
                              ? m.steps[m.steps.length - 1].label
                              : `已执行 ${m.steps.length} 步`}
                          </span>
                        </button>
                        {expandedSteps[m.id] && (
                          <div className="mt-1.5 pl-4 space-y-1 text-xs" style={{ color: "var(--ink-muted)" }}>
                            {m.steps.map((s) => {
                              const dur = formatStepDuration(s.duration_ms);
                              const dotColor =
                                s.status === "running"
                                  ? "var(--accent)"
                                  : s.status === "ok"
                                    ? "#10b981"
                                    : s.status === "degraded"
                                      ? "#f59e0b"
                                      : "#f43f5e";
                              return (
                                <div key={s.step_id} className="flex items-start gap-1.5 leading-snug">
                                  <span
                                    className="w-1.5 h-1.5 rounded-full mt-1.5 shrink-0"
                                    style={{ background: dotColor }}
                                  />
                                  <span className="min-w-0">
                                    {s.label}
                                    {s.summary ? ` · ${s.summary}` : ""}
                                    {dur ? <span className="ml-1.5 opacity-65 tabular-nums">{dur}</span> : null}
                                  </span>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}

                    {/* 可选折叠推理过程（仅模型输出 thinking 时显示） */}
                    {m.thinking && (
                      <div>
                        <button
                          type="button"
                          onClick={() => setExpandedThinking((p) => ({ ...p, [m.id]: !p[m.id] }))}
                          className="inline-flex items-center gap-1.5 text-xs cursor-pointer"
                          style={{ color: "var(--ink-muted)" }}
                        >
                          {expandedThinking[m.id] ? (
                            <ChevronDown className="w-3 h-3" />
                          ) : (
                            <ChevronRight className="w-3 h-3" />
                          )}
                          <span>思考过程</span>
                        </button>
                        {expandedThinking[m.id] && (
                          <div
                            className="mt-1.5 pl-3 border-l-2 text-xs whitespace-pre-wrap leading-relaxed"
                            style={{ borderColor: "var(--border-strong)", color: "var(--ink-muted)" }}
                          >
                            {m.thinking}
                          </div>
                        )}
                      </div>
                    )}

                    {/* 正文流式内容 */}
                    {m.content ? (
                      <RichMarkdown
                        content={m.content}
                        citations={m.citations || []}
                        className={compact ? "v4-prose-compact" : ""}
                        onCiteClick={(c) => {
                          if (c.kind === "notebook" && c.notebook_id && onOpenNotebook) {
                            onOpenNotebook(c.notebook_id);
                            return;
                          }
                          onJumpToCitation({
                            paperId: c.paper_id,
                            paperTitle: c.title,
                            page: c.page,
                            quote: c.quote,
                            bbox: c.bbox,
                            projectId,
                            nonce: Date.now(),
                          });
                        }}
                      />
                    ) : m.streaming && !m.model_error && !m.comparison && !m.discovery && !(m.note_actions && m.note_actions.length > 0) ? (
                      <div className="inline-flex items-center gap-1.5 text-xs" style={{ color: "var(--ink-muted)" }}>
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        思考中…
                      </div>
                    ) : null}

                    {/* 结构化跨篇对比表卡片 */}
                    {m.comparison && (
                      <ChatComparisonCard
                        comparison={m.comparison}
                        projectId={projectId}
                        compact={compact}
                        onJumpToCitation={onJumpToCitation}
                        onPinToNotebook={onPinMarkdownToNotebook || onPinAnswerToNotebook}
                      />
                    )}

                    {/* 外部检索候选论文卡片（支持原地一键入库） */}
                    {m.discovery && m.discovery.candidates && m.discovery.candidates.length > 0 && (
                      <ChatDiscoveryCard
                        discovery={m.discovery}
                        projectId={projectId}
                        projectName={projectName}
                        onPapersIngested={onPapersIngested}
                      />
                    )}

                    {/* Agent 笔记撰写/修改行动卡片（打开笔记 + 一键撤销） */}
                    {m.note_actions && m.note_actions.length > 0 && (
                      <div className="space-y-2">
                        {m.note_actions.map((act) => (
                          <ChatNoteActionCard
                            key={act.id}
                            action={act}
                            compact={compact}
                            onOpenNotebook={onOpenNotebook}
                            onUndone={(undoneAct) => onNotebookMutatedRef.current?.(undoneAct, true)}
                          />
                        ))}
                      </div>
                    )}

                    {/* 过期 / 额度不足拦截 */}
                    {m.model_error && (
                      <ExpiredModelBanner
                        error={m.model_error}
                        onSwitchAndRetry={async (nextM) => {
                          await onSwitchModel(nextM);
                          const prevUser = messages
                            .slice(0, idx)
                            .reverse()
                            .find((x) => x.role === "user");
                          if (prevUser) void sendMessage(prevUser.content, nextM);
                        }}
                        onOpenSettings={onOpenSettings}
                      />
                    )}

                    {/* 回答底部轻动作：存入研究笔记 / 复制 */}
                    {!m.streaming && m.content && !m.model_error && (
                      <div className="flex items-center gap-2 pt-0.5 text-xs" style={{ color: "var(--ink-muted)" }}>
                        {onPinAnswerToNotebook && (
                          <button
                            type="button"
                            onClick={() => onPinAnswerToNotebook(m.content)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border pd-row-hover cursor-pointer"
                            style={{ borderColor: "var(--border-subtle)" }}
                          >
                            <Plus className="w-3 h-3" />
                            存入研究笔记
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => handleCopy(m.id, m.content)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg pd-row-hover cursor-pointer"
                        >
                          {copiedId === m.id ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                          {copiedId === m.id ? "已复制" : "复制"}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))
          )}
          <div ref={endRef} />
        </div>
      </div>

      {/* 底部输入框 */}
      <div className={compact ? "p-3 border-t shrink-0" : "px-6 pb-5 pt-1 shrink-0"} style={{ borderColor: "var(--border-subtle)" }}>
        <div className={compact ? "space-y-2" : "max-w-2xl mx-auto"}>
          {selectedQuote && (
            <div
              className="mb-2 flex items-start justify-between gap-2 px-3 py-1.5 rounded-xl text-xs"
              style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
            >
              <span className="line-clamp-2 italic">“{selectedQuote.quote}” (p.{selectedQuote.page})</span>
              {onClearSelectedQuote && (
                <button type="button" onClick={onClearSelectedQuote} className="opacity-60 hover:opacity-100 cursor-pointer">
                  ×
                </button>
              )}
            </div>
          )}

          <div
            className={`rounded-2xl ${compact ? "border px-3 py-2" : "v4-float px-4 py-3"}`}
            style={compact ? { background: "var(--bg-surface)", borderColor: "var(--border-strong)" } : undefined}
          >
            <textarea
              rows={compact ? 1 : 2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void sendMessage();
                }
              }}
              placeholder={mode === "reader" ? "输入关于当前论文的问题…" : "输入问题…"}
              className={`w-full bg-transparent outline-none resize-none ${compact ? "text-xs" : "text-sm"}`}
            />
            <div className="mt-1.5 flex items-center justify-between gap-2">
              <ModelSwitcherDropdown
                activeModel={activeModel}
                models={models}
                onSelect={(m) => void onSwitchModel(m)}
                onOpenSettings={onOpenSettings}
                compact
                align="left"
                dropUp
              />
              {streaming ? (
                <button
                  type="button"
                  onClick={stopActiveRun}
                  className="w-7 h-7 rounded-lg bg-rose-500 text-white flex items-center justify-center cursor-pointer"
                  title="停止"
                >
                  <Square className="w-3 h-3 fill-current" />
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => void sendMessage()}
                  disabled={!input.trim()}
                  className="pd-btn-primary w-7 h-7 rounded-lg flex items-center justify-center"
                  title="发送"
                >
                  <ArrowUp className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

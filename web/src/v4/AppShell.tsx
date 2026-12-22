import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  BookOpen,
  FileText,
  Library as LibraryIcon,
  Loader2,
  MessageSquare,
  Moon,
  Pencil,
  Plus,
  Search,
  Settings,
  Sun,
  Trash2,
  X,
} from "lucide-react";
import { v4Api } from "./api";
import { appendQuoteToMarkdown } from "./notebookBlocks";
import ConfirmDialog from "./components/ConfirmDialog";
import PdfFetchModal from "./components/PdfFetchModal";
import PdfReaderView from "./components/PdfReaderView";
import ChatView from "./pages/ChatView";
import LibraryView from "./pages/LibraryView";
import NotebookView from "./pages/NotebookView";
import SearchView from "./pages/SearchView";
import SettingsView from "./pages/SettingsView";
import type {
  BackgroundJob,
  BBoxRect,
  HighlightColor,
  NoteActionItem,
  NotebookDoc,
  PaperItem,
  ProjectSummary,
  ReaderJumpTarget,
  SettingsData,
  WorkbenchData,
} from "./types";

type NavKey = "library" | "chat" | "notes" | "search" | "settings";

const PROJECT_COLORS = ["#f59e0b", "#0ea5e9", "#10b981", "#8b5cf6", "#ec4899", "#64748b"];

export default function AppShell() {
  const queryClient = useQueryClient();
  const [nav, setNav] = useState<NavKey>("library");
  const [activeProjectId, setActiveProjectId] = useState<string | null>(null);
  const [selectedPaperIds, setSelectedPaperIds] = useState<string[]>([]);
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null);

  const [workbench, setWorkbench] = useState<WorkbenchData | null>(null);
  const [settings, setSettings] = useState<SettingsData | null>(null);
  const [notebooks, setNotebooks] = useState<NotebookDoc[]>([]);
  const [activeNotebookId, setActiveNotebookId] = useState<string | null>(null);
  const notebooksRef = useRef<NotebookDoc[]>([]);
  const activeNotebookIdRef = useRef<string | null>(null);
  const [notesExternalRev, setNotesExternalRev] = useState(0);
  const [readerNotebookExternalRev, setReaderNotebookExternalRev] = useState(0);

  useEffect(() => {
    notebooksRef.current = notebooks;
  }, [notebooks]);
  useEffect(() => {
    activeNotebookIdRef.current = activeNotebookId;
  }, [activeNotebookId]);

  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = localStorage.getItem("pa-v4-theme");
    return saved === "dark" ? "dark" : "light";
  });

  const [readerTarget, setReaderTarget] = useState<ReaderJumpTarget | null>(null);
  const [readerMinimized, setReaderMinimized] = useState(false);
  const [minimizedReaderMeta, setMinimizedReaderMeta] = useState<{ title: string; page: number } | null>(null);
  const [peerPapers, setPeerPapers] = useState<PaperItem[]>([]);

  // 新建 / 编辑课题弹窗
  const [projModalOpen, setProjModalOpen] = useState(false);
  const [editingProj, setEditingProj] = useState<ProjectSummary | null>(null);
  const [projName, setProjName] = useState("");
  const [projColor, setProjColor] = useState(PROJECT_COLORS[0]);
  const [deleteProjTarget, setDeleteProjTarget] = useState<ProjectSummary | null>(null);
  const [deletingProj, setDeletingProj] = useState(false);

  const [toast, setToast] = useState("");
  const toastTimerRef = useRef<number | null>(null);
  const [jobsDoneTick, setJobsDoneTick] = useState(0);
  const prevRunningCountRef = useRef(0);
  const [mainChatStreaming, setMainChatStreaming] = useState(false);
  const [searchBusy, setSearchBusy] = useState(false);
  const [searchResultCount, setSearchResultCount] = useState(0);
  const [fetchModal, setFetchModal] = useState<{
    open: boolean;
    tab: "select" | "progress";
    jobId: string | null;
    unassignedOnly: boolean;
  }>({ open: false, tab: "select", jobId: null, unassignedOnly: false });

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => setToast(""), 2400);
  }, []);

  const applyTheme = useCallback((next: "light" | "dark") => {
    setTheme(next);
    document.documentElement.dataset.theme = next;
    localStorage.setItem("pa-v4-theme", next);
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  const refreshWorkbench = useCallback(async () => {
    try {
      const data = await v4Api.workbench();
      setWorkbench(data);
    } catch {
      // ignore transient offline
    }
  }, []);

  const selectNotebook = useCallback((id: string | null) => {
    activeNotebookIdRef.current = id;
    setActiveNotebookId(id);
  }, []);

  const upsertNotebookState = useCallback(
    (
      updated: NotebookDoc,
      opts?: { select?: boolean; syncNotes?: boolean; syncReader?: boolean },
    ) => {
      const nextList = [updated, ...notebooksRef.current.filter((n) => n.id !== updated.id)];
      notebooksRef.current = nextList;
      setNotebooks(nextList);
      if (opts?.select) {
        activeNotebookIdRef.current = updated.id;
        setActiveNotebookId(updated.id);
      }
      if (opts?.syncNotes) setNotesExternalRev((v) => v + 1);
      if (opts?.syncReader) setReaderNotebookExternalRev((v) => v + 1);
    },
    [],
  );

  const removeNotebookState = useCallback(
    (deletedId: string, opts?: { syncNotes?: boolean; syncReader?: boolean }) => {
      const remaining = notebooksRef.current.filter((n) => n.id !== deletedId);
      notebooksRef.current = remaining;
      setNotebooks(remaining);
      if (activeNotebookIdRef.current === deletedId) {
        const nextId = remaining[0]?.id || null;
        activeNotebookIdRef.current = nextId;
        setActiveNotebookId(nextId);
      }
      if (opts?.syncNotes) setNotesExternalRev((v) => v + 1);
      if (opts?.syncReader) setReaderNotebookExternalRev((v) => v + 1);
      void refreshWorkbench();
    },
    [refreshWorkbench],
  );

  const refreshNotebooks = useCallback(async () => {
    try {
      const res = await v4Api.listNotebooks();
      notebooksRef.current = res.notebooks;
      setNotebooks(res.notebooks);
      const cur = activeNotebookIdRef.current;
      const next = cur && res.notebooks.some((n) => n.id === cur) ? cur : res.notebooks[0]?.id || null;
      activeNotebookIdRef.current = next;
      setActiveNotebookId(next);
    } catch {
      // ignore
    }
  }, []);

  const refreshSettings = useCallback(async () => {
    try {
      const s = await v4Api.getSettings();
      setSettings(s);
      if (s.theme === "dark" || s.theme === "light") applyTheme(s.theme);
    } catch {
      // ignore
    }
  }, [applyTheme]);

  useEffect(() => {
    const id = window.setTimeout(() => {
      void refreshWorkbench();
      void refreshSettings();
      void refreshNotebooks();
    }, 0);
    return () => window.clearTimeout(id);
  }, [refreshWorkbench, refreshSettings, refreshNotebooks]);

  // 后台下载/建索引轮询，完成后静默刷新文献状态
  const runningJobs: BackgroundJob[] = (workbench?.active_jobs || []).filter((j) => j.status === "running");
  const runningFetchJob =
    runningJobs.find((j) => j.kind === "fast_index" || j.kind === "download_papers") || null;
  const hasRecentFetchJobs = (workbench?.active_jobs || []).some(
    (j) => j.kind === "fast_index" || j.kind === "download_papers",
  );
  useEffect(() => {
    if (prevRunningCountRef.current > runningJobs.length) {
      queueMicrotask(() => setJobsDoneTick((n) => n + 1));
    }
    prevRunningCountRef.current = runningJobs.length;
  }, [runningJobs.length]);

  useEffect(() => {
    if (runningJobs.length === 0) return;
    const timer = window.setInterval(() => {
      void refreshWorkbench();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [runningJobs.length, refreshWorkbench]);

  const handleSwitchModel = async (modelId: string) => {
    const res = await v4Api.switchActiveModel(modelId);
    setSettings((prev) =>
      prev
        ? {
            ...prev,
            model: res.model,
            llm: { ...prev.llm, model: res.model, models: res.models },
          }
        : prev,
    );
  };

  // 将一条 PDF 摘录或 AI 回答一键写入当前研究笔记文档（无文档时自动创建）
  const handleInsertIntoNotebook = useCallback(
    async (item: {
      paperId?: string;
      title: string;
      page?: number;
      color?: HighlightColor;
      quote: string;
      note?: string;
      sourceLabel?: string;
      bbox?: BBoxRect[];
    }) => {
      const latestList = notebooksRef.current;
      const latestActiveId = activeNotebookIdRef.current;
      const current = latestList.find((n) => n.id === latestActiveId) || latestList[0] || null;
      const nextContent = appendQuoteToMarkdown(current?.content || "", item);
      const nextTitle = current?.title || (activeProjectId ? projectsNameOf(workbench?.projects, activeProjectId) + " 笔记" : "研究笔记");
      const res = await v4Api.saveNotebook({
        id: current?.id || null,
        title: nextTitle,
        content: nextContent,
        project_id: current ? current.project_id : activeProjectId,
        paper_id: current?.paper_id || null,
      });
      upsertNotebookState(res.notebook, { select: true, syncNotes: true, syncReader: true });
      void refreshWorkbench();
      showToast(`已插入「${res.notebook.title}」`);
      return res.notebook;
    },
    [activeProjectId, workbench?.projects, upsertNotebookState, refreshWorkbench, showToast],
  );

  // 将标准 Markdown（如跨篇对比表）直接追加写入当前研究笔记（不包 :::quote，让编辑器渲染为真实表格）
  const handleAppendMarkdownToNotebook = useCallback(
    async (markdown: string, defaultTitle?: string) => {
      const latestList = notebooksRef.current;
      const latestActiveId = activeNotebookIdRef.current;
      const current = latestList.find((n) => n.id === latestActiveId) || latestList[0] || null;
      const base = (current?.content || "").trimEnd();
      const nextContent = base ? `${base}\n\n${markdown.trim()}\n` : `${markdown.trim()}\n`;
      const nextTitle =
        current?.title ||
        defaultTitle ||
        (activeProjectId ? projectsNameOf(workbench?.projects, activeProjectId) + " 笔记" : "研究笔记");
      const res = await v4Api.saveNotebook({
        id: current?.id || null,
        title: nextTitle,
        content: nextContent,
        project_id: current ? current.project_id : activeProjectId,
        paper_id: current?.paper_id || null,
      });
      upsertNotebookState(res.notebook, { select: true, syncNotes: true, syncReader: true });
      void refreshWorkbench();
      showToast(`已存入「${res.notebook.title}」`);
      return res.notebook;
    },
    [activeProjectId, workbench?.projects, upsertNotebookState, refreshWorkbench, showToast],
  );

  const handleOpenReader = async (target: ReaderJumpTarget) => {
    const pid = target.projectId ?? activeProjectId;
    setReaderMinimized(false);
    setMinimizedReaderMeta(null);
    setReaderTarget({ ...target, projectId: pid, nonce: target.nonce || Date.now() });
    if (pid) {
      try {
        const detail = await v4Api.getProject(pid);
        setPeerPapers(detail.papers);
      } catch {
        setPeerPapers([]);
      }
    } else {
      setPeerPapers([]);
    }
  };

  const handleNotebookMutated = useCallback(
    (action: NoteActionItem, undone = false) => {
      if (!undone && action.notebook) {
        upsertNotebookState(action.notebook, {
          select: !activeNotebookIdRef.current,
          syncNotes: true,
          syncReader: true,
        });
      } else if (undone && action.op === "create") {
        removeNotebookState(action.notebook_id, { syncNotes: true, syncReader: true });
      } else if (undone && action.op === "update" && typeof action.previous_content === "string") {
        const nextList = notebooksRef.current.map((x) =>
          x.id === action.notebook_id
            ? { ...x, title: action.previous_title || x.title, content: action.previous_content! }
            : x,
        );
        notebooksRef.current = nextList;
        setNotebooks(nextList);
        setNotesExternalRev((v) => v + 1);
        setReaderNotebookExternalRev((v) => v + 1);
      } else {
        setNotesExternalRev((v) => v + 1);
        setReaderNotebookExternalRev((v) => v + 1);
      }
      void refreshNotebooks();
      void refreshWorkbench();
      if (undone) {
        showToast(action.op === "create" ? "已撤销新建笔记" : "已恢复修改前的笔记");
      } else {
        showToast(action.op === "create" ? `已新建笔记《${action.title}》` : `已更新笔记《${action.title}》`);
      }
    },
    [upsertNotebookState, removeNotebookState, refreshNotebooks, refreshWorkbench, showToast],
  );

  const openCreateProject = () => {
    setEditingProj(null);
    setProjName("");
    setProjColor(PROJECT_COLORS[(workbench?.projects.length || 0) % PROJECT_COLORS.length]);
    setProjModalOpen(true);
  };

  const openEditProject = (p: ProjectSummary) => {
    setEditingProj(p);
    setProjName(p.name);
    setProjColor(p.color || PROJECT_COLORS[0]);
    setProjModalOpen(true);
  };

  const handleSaveProject = async () => {
    const clean = projName.trim();
    if (!clean) return;
    if (editingProj) {
      await v4Api.updateProject(editingProj.id, { name: clean, color: projColor });
      showToast("已更新课题");
    } else {
      const res = await v4Api.createProject(clean, "", projColor);
      setActiveProjectId(res.project.id);
      setNav("library");
      showToast("已新建课题");
    }
    setProjModalOpen(false);
    await refreshWorkbench();
  };

  const handleDeleteProject = (p: ProjectSummary) => {
    setDeleteProjTarget(p);
  };

  const confirmDeleteProject = async () => {
    if (!deleteProjTarget || deletingProj) return;
    const p = deleteProjTarget;
    setDeletingProj(true);
    try {
      await v4Api.deleteProject(p.id);
      if (activeProjectId === p.id) setActiveProjectId(null);
      setDeleteProjTarget(null);
      void queryClient.invalidateQueries({ queryKey: ["v4-library"] });
      await refreshWorkbench();
      showToast("已删除课题");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除失败");
    } finally {
      setDeletingProj(false);
    }
  };

  const handleQuickAskFromLibrary = (prompt: string) => {
    setPendingPrompt(prompt);
    setNav("chat");
  };

  const projects = workbench?.projects || [];
  const activeProject = projects.find((p) => p.id === activeProjectId) || null;
  const activeModel = settings?.llm.model || settings?.model || "";
  const favoriteModels = settings?.llm.models || [];

  return (
    <div className="flex h-full w-full overflow-hidden relative" style={{ background: "var(--bg-canvas)" }}>
      {/* 全局轻提示 */}
      {toast && (
        <div className="v4-fade-in fixed top-4 right-6 z-[60] px-3.5 py-2 rounded-xl text-xs font-medium pd-btn-primary shadow-lg pointer-events-none">
          {toast}
        </div>
      )}

      {/* 全屏沉浸阅读器浮层（最小化时保留 PDF / 滚动位置 / 问答状态，返回 0ms 原位恢复） */}
      {readerTarget && (
        <div
          className={readerMinimized ? "hidden" : "fixed inset-0 z-40"}
          style={{ background: "var(--bg-canvas)" }}
        >
          <PdfReaderView
            jumpTarget={readerTarget}
            peerPapers={peerPapers}
            notebooks={notebooks}
            activeNotebookId={activeNotebookId}
            notebookExternalSyncRev={readerNotebookExternalRev}
            onSelectNotebook={selectNotebook}
            onNotebooksChanged={(updated, opts) => {
              upsertNotebookState(updated, { select: Boolean(opts?.select), syncNotes: true });
            }}
            onNotebookDeleted={(deletedId) => {
              removeNotebookState(deletedId, { syncNotes: true });
            }}
            onNotebookMutated={handleNotebookMutated}
            onInsertToNotebook={handleInsertIntoNotebook}
            onOpenFullscreenNotes={(nbId, meta) => {
              if (nbId) selectNotebook(nbId);
              setMinimizedReaderMeta(meta || { title: readerTarget.paperTitle || readerTarget.paperId, page: readerTarget.page || 1 });
              setReaderMinimized(true);
              setNav("notes");
            }}
            activeModel={activeModel}
            models={favoriteModels}
            onSwitchModel={handleSwitchModel}
            onOpenSettings={() => {
              setMinimizedReaderMeta({
                title: readerTarget.paperTitle || readerTarget.paperId,
                page: readerTarget.page || 1,
              });
              setReaderMinimized(true);
              setNav("settings");
            }}
            onBack={() => {
              setReaderTarget(null);
              setReaderMinimized(false);
              setMinimizedReaderMeta(null);
              void refreshWorkbench();
              void refreshNotebooks();
            }}
            onSelectPaper={(next) => void handleOpenReader(next)}
            onShowToast={showToast}
          />
        </div>
      )}

      {/* 左侧极简导航栏（Claude / Linear 风格） */}
      <aside
        className="w-56 shrink-0 border-r flex flex-col px-3 py-3.5 select-none"
        style={{ background: "var(--bg-sidebar)", borderColor: "var(--border-subtle)" }}
      >
        <div className="px-2 pb-4 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div
              className="w-7 h-7 rounded-lg flex items-center justify-center"
              style={{ background: "var(--btn-primary)", color: "var(--btn-primary-ink)" }}
            >
              <BookOpen className="w-4 h-4" />
            </div>
            <span className="font-semibold text-sm tracking-tight">PaperDesk</span>
          </div>
          {runningJobs.length > 0 && (
            <button
              type="button"
              onClick={() =>
                setFetchModal({
                  open: true,
                  tab: "progress",
                  jobId: runningFetchJob?.id || null,
                  unassignedOnly: false,
                })
              }
              className="inline-flex items-center gap-1 p-1 rounded-md pd-row-hover cursor-pointer"
              style={{ color: "var(--accent)" }}
              title="点击查看后台获取进度"
              aria-label="查看后台获取进度"
            >
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            </button>
          )}
        </div>

        {/* 4 个一级入口 */}
        <nav className="space-y-0.5">
          <button
            type="button"
            onClick={() => {
              setActiveProjectId(null);
              setNav("library");
            }}
            className={`pd-nav-btn ${nav === "library" && !activeProjectId ? "is-active" : ""}`}
          >
            <LibraryIcon className="w-4 h-4 shrink-0" />
            <span className="flex-1 text-left">文献库</span>
            {workbench?.stats.total_papers !== undefined && (
              <span className="text-xs opacity-55 tabular-nums">{workbench.stats.total_papers}</span>
            )}
          </button>

          <button
            type="button"
            onClick={() => setNav("chat")}
            className={`pd-nav-btn ${nav === "chat" ? "is-active" : ""}`}
          >
            <MessageSquare className="w-4 h-4 shrink-0" />
            <span className="flex-1 text-left">对话问答</span>
            {mainChatStreaming && (
              <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" style={{ color: "var(--accent)" }} />
            )}
          </button>

          <button
            type="button"
            onClick={() => setNav("notes")}
            className={`pd-nav-btn ${nav === "notes" ? "is-active" : ""}`}
          >
            <FileText className="w-4 h-4 shrink-0" />
            <span className="flex-1 text-left">研究笔记</span>
            <span className="text-xs opacity-55 tabular-nums">{notebooks.length}</span>
          </button>

          <button
            type="button"
            onClick={() => setNav("search")}
            className={`pd-nav-btn ${nav === "search" ? "is-active" : ""}`}
          >
            <Search className="w-4 h-4 shrink-0" />
            <span className="flex-1 text-left">文献检索</span>
            {searchBusy ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" style={{ color: "var(--accent)" }} />
            ) : searchResultCount > 0 ? (
              <span className="text-xs opacity-55 tabular-nums">{searchResultCount}</span>
            ) : null}
          </button>
        </nav>

        {/* 课题分组 */}
        <div className="mt-6 mb-1.5 px-2.5 flex items-center justify-between text-xs" style={{ color: "var(--ink-muted)" }}>
          <span>课题分组</span>
          <button
            type="button"
            onClick={openCreateProject}
            className="p-0.5 rounded pd-row-hover cursor-pointer"
            title="新建课题"
          >
            <Plus className="w-3.5 h-3.5" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto space-y-0.5 pr-0.5">
          {projects.map((p) => {
            const active = nav === "library" && activeProjectId === p.id;
            return (
              <div
                key={p.id}
                onClick={() => {
                  setActiveProjectId(p.id);
                  setSelectedPaperIds([]);
                  setNav("library");
                }}
                className={`group pd-nav-btn ${active ? "is-active" : ""}`}
              >
                <span className="w-2 h-2 rounded-full shrink-0" style={{ background: p.color || "#f59e0b" }} />
                <span className="truncate flex-1 text-left">{p.name}</span>
                <span className="text-xs opacity-50 tabular-nums group-hover:hidden">{p.paper_count}</span>
                <span className="hidden group-hover:inline-flex items-center gap-0.5 shrink-0">
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      openEditProject(p);
                    }}
                    className="p-0.5 rounded hover:opacity-100 opacity-65 cursor-pointer"
                    title="重命名"
                  >
                    <Pencil className="w-3 h-3" />
                  </button>
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      void handleDeleteProject(p);
                    }}
                    className="p-0.5 rounded text-rose-500 opacity-75 hover:opacity-100 cursor-pointer"
                    title="删除课题"
                  >
                    <Trash2 className="w-3 h-3" />
                  </button>
                </span>
              </div>
            );
          })}
        </div>

        {/* 后台 PDF 获取实时进度快捷入口（切页不丢失） */}
        {runningFetchJob && (
          <button
            type="button"
            onClick={() =>
              setFetchModal({
                open: true,
                tab: "progress",
                jobId: runningFetchJob.id,
                unassignedOnly: false,
              })
            }
            className="mb-2 w-full rounded-xl border px-2.5 py-2 text-left text-xs cursor-pointer pd-row-hover space-y-1.5"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
            title="点击查看逐篇 PDF 获取进度"
          >
            <div className="flex items-center justify-between gap-1.5">
              <span className="inline-flex items-center gap-1.5 font-medium truncate" style={{ color: "var(--accent)" }}>
                <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" />
                <span className="truncate">获取 PDF</span>
              </span>
              <span className="text-[11px] tabular-nums shrink-0" style={{ color: "var(--ink-secondary)" }}>
                {runningFetchJob.result?.completed || 0}/{runningFetchJob.result?.total || 0}
              </span>
            </div>
            <div className="w-full h-1 rounded-full overflow-hidden" style={{ background: "var(--bg-subtle)" }}>
              <div
                className="h-full rounded-full transition-[width] duration-300"
                style={{
                  width: `${
                    (runningFetchJob.result?.total || 0) > 0
                      ? Math.min(
                          100,
                          Math.round(
                            ((runningFetchJob.result?.completed || 0) / (runningFetchJob.result?.total || 1)) * 100,
                          ),
                        )
                      : 0
                  }%`,
                  background: "var(--accent)",
                }}
              />
            </div>
          </button>
        )}

        {/* 挂起阅读器快捷返回条 */}
        {readerTarget && readerMinimized && (
          <div
            className="mb-2 rounded-xl border px-2.5 py-2 flex items-center gap-1.5 text-xs"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
          >
            <button
              type="button"
              onClick={() => setReaderMinimized(false)}
              className="flex-1 min-w-0 flex items-center gap-1.5 text-left cursor-pointer hover:underline"
              style={{ color: "var(--accent)" }}
              title={`返回阅读《${minimizedReaderMeta?.title || readerTarget.paperTitle || readerTarget.paperId}》`}
            >
              <ArrowLeft className="w-3.5 h-3.5 shrink-0" />
              <span className="truncate font-medium">
                返回阅读 · {minimizedReaderMeta?.title || readerTarget.paperTitle || "当前论文"}
              </span>
            </button>
            <button
              type="button"
              onClick={() => {
                setReaderTarget(null);
                setReaderMinimized(false);
                setMinimizedReaderMeta(null);
              }}
              className="p-0.5 rounded opacity-55 hover:opacity-100 cursor-pointer shrink-0"
              title="关闭阅读挂起"
            >
              <X className="w-3 h-3" />
            </button>
          </div>
        )}

        {/* 底部设置与浅/深色切换 */}
        <div className="pt-2 border-t flex items-center gap-1" style={{ borderColor: "var(--border-subtle)" }}>
          <button
            type="button"
            onClick={() => setNav("settings")}
            className={`pd-nav-btn flex-1 ${nav === "settings" ? "is-active" : ""}`}
          >
            <Settings className="w-4 h-4 shrink-0" />
            <span className="flex-1 text-left">设置</span>
          </button>
          <button
            type="button"
            onClick={() => {
              const next = theme === "light" ? "dark" : "light";
              applyTheme(next);
              v4Api.saveSettings({ theme: next }).catch(() => {});
            }}
            className="p-2 rounded-lg pd-row-hover cursor-pointer"
            style={{ color: "var(--ink-secondary)" }}
            title={theme === "light" ? "深色模式" : "浅色模式"}
          >
            {theme === "light" ? <Moon className="w-4 h-4" /> : <Sun className="w-4 h-4" />}
          </button>
        </div>
      </aside>

      {/* 右侧主内容区 */}
      <main className="flex-1 min-w-0 h-full overflow-hidden">
        {nav === "library" && (
          <LibraryView
            projects={projects}
            activeProject={activeProject}
            selectedIds={selectedPaperIds}
            onSelectedIdsChange={setSelectedPaperIds}
            onClearProject={() => setActiveProjectId(null)}
            activeModel={activeModel}
            models={favoriteModels}
            jobsDoneTick={jobsDoneTick}
            runningFetchJob={runningFetchJob}
            hasRecentFetchJobs={hasRecentFetchJobs}
            onOpenFetchCenter={(opts) =>
              setFetchModal({
                open: true,
                tab: opts.tab,
                jobId: opts.jobId || null,
                unassignedOnly: Boolean(opts.unassignedOnly),
              })
            }
            onSwitchModel={handleSwitchModel}
            onOpenSettings={() => setNav("settings")}
            onOpenReader={(t) => void handleOpenReader(t)}
            onQuickAsk={handleQuickAskFromLibrary}
            onLibraryChanged={() => void refreshWorkbench()}
            onShowToast={showToast}
          />
        )}

        {/* 对话问答保活渲染：切去文献库/研究笔记时流式生成不断线 */}
        <div className={nav === "chat" ? "h-full" : "hidden"}>
          <ChatView
            projectId={activeProjectId}
            projectName={activeProject?.name || null}
            paperIds={selectedPaperIds.length > 0 ? selectedPaperIds : null}
            initialPrompt={pendingPrompt}
            onConsumeInitialPrompt={() => setPendingPrompt(null)}
            visible={nav === "chat" && !readerTarget}
            onStreamingChange={setMainChatStreaming}
            activeModel={activeModel}
            models={favoriteModels}
            onSwitchModel={handleSwitchModel}
            onOpenSettings={() => setNav("settings")}
            onJumpToCitation={(t) => void handleOpenReader(t)}
            onOpenNotebook={(nbId) => {
              selectNotebook(nbId);
              setNav("notes");
            }}
            onNotebookMutated={handleNotebookMutated}
            onPinAnswerToNotebook={(answerText) =>
              void handleAppendMarkdownToNotebook(
                `> 来自对话问答${activeProject?.name ? ` · ${activeProject.name}` : ""}\n\n${answerText.trim()}`,
                activeProject?.name ? `${activeProject.name} 笔记` : "对话提炼",
              )
            }
            onPinMarkdownToNotebook={(md, defaultTitle) =>
              void handleAppendMarkdownToNotebook(md, defaultTitle)
            }
            onPapersIngested={() => {
              void queryClient.invalidateQueries({ queryKey: ["v4-library"] });
              void refreshWorkbench();
            }}
          />
        </div>

        {nav === "notes" && (
          <NotebookView
            notebooks={notebooks}
            activeNotebookId={activeNotebookId}
            externalSyncRev={notesExternalRev}
            onSelectNotebook={selectNotebook}
            onNotebookUpdated={(nb, opts) => {
              upsertNotebookState(nb, { select: Boolean(opts?.select), syncReader: true });
            }}
            onNotebookDeleted={(deletedId) => {
              removeNotebookState(deletedId, { syncReader: true });
            }}
            projects={projects}
            activeProjectId={activeProjectId}
            activeModel={activeModel}
            models={favoriteModels}
            onSwitchModel={handleSwitchModel}
            onOpenSettings={() => setNav("settings")}
            onOpenReader={(t) => void handleOpenReader(t)}
            returnReader={
              readerTarget && readerMinimized
                ? {
                    title: minimizedReaderMeta?.title || readerTarget.paperTitle || readerTarget.paperId,
                    page: minimizedReaderMeta?.page || readerTarget.page || 1,
                    onReturn: () => setReaderMinimized(false),
                  }
                : null
            }
            onShowToast={showToast}
          />
        )}

        {/* 文献检索保活渲染：检索期间切去文献库/阅读/笔记照常后台运行，结果不丢失 */}
        <div className={nav === "search" ? "h-full" : "hidden"}>
          <SearchView
            projects={projects}
            defaultProjectId={activeProjectId}
            settingsSources={settings?.sources}
            activeModel={activeModel}
            models={favoriteModels}
            visible={nav === "search" && !readerTarget}
            onSearchingChange={setSearchBusy}
            onResultCountChange={setSearchResultCount}
            onSwitchModel={handleSwitchModel}
            onOpenSettings={() => setNav("settings")}
            onIngested={() => {
              void queryClient.invalidateQueries({ queryKey: ["v4-library"] });
              void refreshWorkbench();
            }}
            onShowToast={showToast}
          />
        </div>

        {nav === "settings" && (
          <SettingsView
            settings={settings}
            theme={theme}
            onSaved={(next) => {
              setSettings(next);
              showToast("设置已保存");
            }}
            onThemeChange={applyTheme}
            onShowToast={showToast}
          />
        )}
      </main>

      {/* 新建 / 编辑课题分组弹窗 */}
      {projModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-[2px] p-4"
          onClick={() => setProjModalOpen(false)}
        >
          <div
            className="v4-float v4-fade-in w-full max-w-sm rounded-2xl p-5 space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">{editingProj ? "编辑课题" : "新建课题"}</h3>
              <button type="button" onClick={() => setProjModalOpen(false)} className="p-1 opacity-60 cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="space-y-3 text-xs">
              <div>
                <label className="block mb-1" style={{ color: "var(--ink-secondary)" }}>
                  名称
                </label>
                <input
                  autoFocus
                  value={projName}
                  onChange={(e) => setProjName(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && void handleSaveProject()}
                  placeholder="输入课题名称"
                  className="w-full px-3 py-2 rounded-xl border outline-none"
                  style={{ background: "var(--bg-canvas)", borderColor: "var(--border-strong)" }}
                />
              </div>
              <div>
                <label className="block mb-1.5" style={{ color: "var(--ink-secondary)" }}>
                  标记色
                </label>
                <div className="flex items-center gap-2">
                  {PROJECT_COLORS.map((c) => (
                    <button
                      key={c}
                      type="button"
                      onClick={() => setProjColor(c)}
                      className={`w-5 h-5 rounded-full cursor-pointer transition-transform ${
                        projColor === c ? "scale-125 ring-2 ring-offset-2 ring-zinc-500" : ""
                      }`}
                      style={{ background: c }}
                    />
                  ))}
                </div>
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-1 text-xs">
              <button
                type="button"
                onClick={() => setProjModalOpen(false)}
                className="px-3.5 py-1.5 rounded-xl border cursor-pointer"
                style={{ borderColor: "var(--border-strong)" }}
              >
                取消
              </button>
              <button
                type="button"
                onClick={() => void handleSaveProject()}
                disabled={!projName.trim()}
                className="pd-btn-primary px-4 py-1.5 rounded-xl font-medium"
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}

      {fetchModal.open && (
        <PdfFetchModal
          initialTab={fetchModal.tab}
          initialJobId={fetchModal.jobId}
          projectId={activeProjectId}
          projectName={activeProject?.name || null}
          unassignedOnly={fetchModal.unassignedOnly}
          onClose={() => setFetchModal((prev) => ({ ...prev, open: false }))}
          onLibraryChanged={() => {
            void queryClient.invalidateQueries({ queryKey: ["v4-library"] });
            void refreshWorkbench();
          }}
          onPapersDeleted={(deletedIds) => {
            const removed = new Set(deletedIds);
            setSelectedPaperIds((prev) => prev.filter((id) => !removed.has(id)));
          }}
          onOpenReader={(t) => void handleOpenReader(t)}
          onShowToast={showToast}
        />
      )}

      <ConfirmDialog
        open={Boolean(deleteProjTarget)}
        title="删除课题"
        description={`确认删除课题「${deleteProjTarget?.name || ""}」吗？`}
        hint="课题内的文献与研究笔记仍会保留。"
        confirmLabel="确认删除"
        busy={deletingProj}
        onConfirm={confirmDeleteProject}
        onCancel={() => setDeleteProjTarget(null)}
      />
    </div>
  );
}

function projectsNameOf(projects: ProjectSummary[] | undefined, id: string): string {
  return projects?.find((p) => p.id === id)?.name || "课题";
}

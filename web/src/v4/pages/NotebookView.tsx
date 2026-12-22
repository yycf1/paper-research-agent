import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  Download,
  Loader2,
  PanelLeft,
  PanelRight,
  Plus,
  Search,
  Sparkles,
  Square,
  Trash2,
  Undo2,
  X,
} from "lucide-react";
import { v4Api } from "../api";
import ConfirmDialog from "../components/ConfirmDialog";
import { ExpiredModelBanner } from "../components/ModelSwitcher";
import NotebookEditor, { type NotebookEditorHandle } from "../components/NotebookEditor";
import { stripInlineMarkdown } from "../notebookMarkdown";
import type {
  FavoriteModel,
  HighlightColor,
  MarginCard,
  ModelErrorInfo,
  NotebookDoc,
  ProjectSummary,
  ReaderJumpTarget,
} from "../types";

const DOT_COLOR: Record<HighlightColor, string> = {
  yellow: "#eab308",
  blue: "#0ea5e9",
  red: "#f43f5e",
};

function shortDate(iso: string): string {
  if (!iso) return "";
  return iso.slice(0, 10);
}

interface PendingNotebookSave {
  targetId: string | null;
  title: string;
  content: string;
  projectId: string | null;
  paperId: string | null;
  seq: number;
}

export default function NotebookView({
  notebooks,
  activeNotebookId,
  externalSyncRev = 0,
  onSelectNotebook,
  onNotebookUpdated,
  onNotebookDeleted,
  projects,
  activeProjectId,
  activeModel,
  models,
  onSwitchModel,
  onOpenSettings,
  onOpenReader,
  returnReader,
  onShowToast,
}: {
  notebooks: NotebookDoc[];
  activeNotebookId: string | null;
  externalSyncRev?: number;
  onSelectNotebook: (id: string | null) => void;
  onNotebookUpdated: (nb: NotebookDoc, opts?: { select?: boolean }) => void;
  onNotebookDeleted: (deletedId: string) => void;
  projects: ProjectSummary[];
  activeProjectId: string | null;
  activeModel: string;
  models: FavoriteModel[];
  onSwitchModel: (modelId: string) => Promise<void> | void;
  onOpenSettings: () => void;
  onOpenReader: (target: ReaderJumpTarget) => void;
  returnReader?: { title: string; page: number; onReturn: () => void } | null;
  onShowToast: (msg: string) => void;
}) {
  const activeDoc = notebooks.find((n) => n.id === activeNotebookId) || notebooks[0] || null;
  const activeDocId = activeDoc?.id || null;

  const [draft, setDraft] = useState<{
    docId: string | null;
    extRev: number;
    title: string;
    content: string;
    projectId: string;
  }>(() => ({
    docId: activeDocId,
    extRev: externalSyncRev,
    title: activeDoc?.title || "未命名笔记",
    content: activeDoc?.content || "",
    projectId: activeDoc?.project_id || activeProjectId || "",
  }));
  const [adoptedNewId, setAdoptedNewId] = useState<string | null>(null);
  const [newEpoch, setNewEpoch] = useState(0);
  const [creating, setCreating] = useState(false);

  const draftMatchesCurrent = draft.docId === activeDocId && draft.extRev === externalSyncRev;
  const title = draftMatchesCurrent ? draft.title : activeDoc?.title || "未命名笔记";
  const content = draftMatchesCurrent ? draft.content : activeDoc?.content || "";
  const projectId = draftMatchesCurrent ? draft.projectId : activeDoc?.project_id || activeProjectId || "";
  const editorMountKey =
    activeDocId === null || activeDocId === adoptedNewId ? `new-${newEpoch}` : activeDocId;

  const [leftListOpen, setLeftListOpen] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(true);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved">("idle");
  const [wordCount, setWordCount] = useState(0);
  const [polishing, setPolishing] = useState(false);
  const [aiPanelOpen, setAiPanelOpen] = useState(false);
  const [aiInstruction, setAiInstruction] = useState("");
  const [aiMode, setAiMode] = useState<"replace" | "append">("append");
  const [undoSnapshot, setUndoSnapshot] = useState<{ docId: string | null; content: string } | null>(null);
  const [exporting, setExporting] = useState(false);
  const [modelError, setModelError] = useState<ModelErrorInfo | null>(null);
  const [localSyncRev, setLocalSyncRev] = useState(0);
  const [deleteTarget, setDeleteTarget] = useState<NotebookDoc | null>(null);
  const [deleting, setDeleting] = useState(false);
  const aiPanelRef = useRef<HTMLDivElement>(null);

  // 右侧「PDF 高亮素材库」状态
  const [clips, setClips] = useState<MarginCard[]>([]);
  const [clipQuery, setClipQuery] = useState("");
  const [loadingClips, setLoadingClips] = useState(false);

  const editorHandleRef = useRef<NotebookEditorHandle | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const pendingSaveRef = useRef<PendingNotebookSave | null>(null);
  const saveSeqRef = useRef(0);
  const lastAppliedSeqByIdRef = useRef<Map<string, number>>(new Map());
  const deletedIdsRef = useRef<Set<string>>(new Set());
  const inFlightCreateRef = useRef<Promise<NotebookDoc | null> | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const activeDocIdRef = useRef<string | null>(activeDocId);
  const externalSyncRevRef = useRef<number>(externalSyncRev);

  useEffect(() => {
    activeDocIdRef.current = activeDocId;
  }, [activeDocId]);
  useEffect(() => {
    externalSyncRevRef.current = externalSyncRev;
  }, [externalSyncRev]);

  const loadClips = useCallback(async () => {
    setLoadingClips(true);
    try {
      const res = await v4Api.listAnnotations({ q: clipQuery.trim() || undefined });
      setClips(res.cards);
    } finally {
      setLoadingClips(false);
    }
  }, [clipQuery]);

  useEffect(() => {
    const id = window.setTimeout(() => void loadClips(), 120);
    return () => window.clearTimeout(id);
  }, [loadClips]);

  const persistSnapshot = useCallback(
    async (snap: PendingNotebookSave): Promise<NotebookDoc | null> => {
      if (snap.targetId && deletedIdsRef.current.has(snap.targetId)) {
        setSaveState("idle");
        return null;
      }

      let effectiveId = snap.targetId;
      if (effectiveId === null && inFlightCreateRef.current) {
        const created = await inFlightCreateRef.current;
        if (created) effectiveId = created.id;
      }

      if (effectiveId && deletedIdsRef.current.has(effectiveId)) {
        setSaveState("idle");
        return null;
      }

      setSaveState("saving");
      const runSave = async (): Promise<NotebookDoc | null> => {
        try {
          const res = await v4Api.saveNotebook({
            id: effectiveId,
            title: snap.title.trim() || "未命名笔记",
            content: snap.content,
            project_id: snap.projectId || null,
            paper_id: snap.paperId || null,
          });
          const saved = res.notebook;
          if (deletedIdsRef.current.has(saved.id)) {
            void v4Api.deleteNotebook(saved.id).catch(() => {});
            return null;
          }
          const prevSeq = lastAppliedSeqByIdRef.current.get(saved.id) ?? 0;
          if (snap.seq < prevSeq) return saved;
          lastAppliedSeqByIdRef.current.set(saved.id, snap.seq);

          const createdFromEmpty = effectiveId === null;
          if (createdFromEmpty) {
            if (pendingSaveRef.current && pendingSaveRef.current.targetId === null) {
              pendingSaveRef.current = { ...pendingSaveRef.current, targetId: saved.id };
            }
            if (activeDocIdRef.current === null) {
              setAdoptedNewId(saved.id);
              setDraft((prev) => (prev.docId === null ? { ...prev, docId: saved.id } : prev));
            }
          }
          onNotebookUpdated(saved, { select: createdFromEmpty && activeDocIdRef.current === null });
          if (saveSeqRef.current === snap.seq && !pendingSaveRef.current) {
            setSaveState("saved");
          }
          return saved;
        } catch {
          if (saveSeqRef.current === snap.seq) setSaveState("idle");
          return null;
        }
      };

      const promise = runSave();
      if (effectiveId === null) {
        inFlightCreateRef.current = promise;
        void promise.finally(() => {
          if (inFlightCreateRef.current === promise) inFlightCreateRef.current = null;
        });
      }
      return promise;
    },
    [onNotebookUpdated],
  );

  const flushPendingSave = useCallback(async (): Promise<NotebookDoc | null> => {
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const pending = pendingSaveRef.current;
    if (!pending) return null;
    pendingSaveRef.current = null;
    return persistSnapshot(pending);
  }, [persistSnapshot]);

  const flushSaveRef = useRef(flushPendingSave);
  useEffect(() => {
    flushSaveRef.current = flushPendingSave;
  }, [flushPendingSave]);

  useEffect(() => {
    return () => {
      void flushSaveRef.current();
      abortRef.current?.abort();
    };
  }, []);

  const persistNow = useCallback(
    async (
      targetId: string | null,
      nextTitle: string,
      nextContent: string,
      nextProjId: string,
      paperId: string | null,
    ) => {
      if (saveTimerRef.current) {
        window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      pendingSaveRef.current = null;
      const seq = ++saveSeqRef.current;
      return persistSnapshot({
        targetId,
        title: nextTitle,
        content: nextContent,
        projectId: nextProjId || null,
        paperId,
        seq,
      });
    },
    [persistSnapshot],
  );

  const scheduleSave = useCallback(
    (nextTitle: string, nextContent: string, nextProjId: string) => {
      const targetId = activeDoc?.id || null;
      const seq = ++saveSeqRef.current;
      setDraft({
        docId: targetId,
        extRev: externalSyncRevRef.current,
        title: nextTitle,
        content: nextContent,
        projectId: nextProjId,
      });
      pendingSaveRef.current = {
        targetId,
        title: nextTitle,
        content: nextContent,
        projectId: nextProjId || null,
        paperId: activeDoc?.paper_id || null,
        seq,
      };
      if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
      setSaveState("saving");
      saveTimerRef.current = window.setTimeout(() => {
        saveTimerRef.current = null;
        void flushPendingSave();
      }, 650);
    },
    [activeDoc, flushPendingSave],
  );

  const handleSelectNotebookDoc = async (nextId: string) => {
    if (nextId === activeDocId) return;
    abortRef.current?.abort();
    await flushPendingSave();
    setAdoptedNewId(null);
    setSaveState("idle");
    setUndoSnapshot(null);
    setModelError(null);
    onSelectNotebook(nextId);
  };

  const handleNewNotebook = async () => {
    if (creating) return;
    setCreating(true);
    try {
      abortRef.current?.abort();
      await flushPendingSave();
      const res = await v4Api.saveNotebook({
        id: null,
        title: "未命名笔记",
        content: "",
        project_id: activeProjectId || null,
      });
      setAdoptedNewId(null);
      setDraft({
        docId: res.notebook.id,
        extRev: externalSyncRevRef.current,
        title: res.notebook.title,
        content: "",
        projectId: res.notebook.project_id || "",
      });
      setSaveState("idle");
      setUndoSnapshot(null);
      setModelError(null);
      onNotebookUpdated(res.notebook, { select: true });
      onShowToast("已新建笔记");
    } finally {
      setCreating(false);
    }
  };

  const handleDeleteNotebook = (nb: NotebookDoc) => {
    setDeleteTarget(nb);
  };

  const confirmDeleteNotebook = async () => {
    if (!deleteTarget || deleting) return;
    const nb = deleteTarget;
    setDeleting(true);
    deletedIdsRef.current.add(nb.id);
    if (pendingSaveRef.current?.targetId === nb.id) {
      if (saveTimerRef.current) {
        window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      pendingSaveRef.current = null;
      saveSeqRef.current += 1;
      setSaveState("idle");
    }
    try {
      if (activeDocIdRef.current === nb.id) {
        abortRef.current?.abort();
      }
      await v4Api.deleteNotebook(nb.id);
      if (activeDocIdRef.current === nb.id) {
        setAdoptedNewId(null);
        setNewEpoch((n) => n + 1);
        setSaveState("idle");
        setUndoSnapshot(null);
        setModelError(null);
      }
      setDeleteTarget(null);
      onNotebookDeleted(nb.id);
      onShowToast("已删除笔记");
    } catch (err) {
      deletedIdsRef.current.delete(nb.id);
      onShowToast(err instanceof Error ? err.message : "删除失败");
    } finally {
      setDeleting(false);
    }
  };

  const handleInsertClip = (card: MarginCard) => {
    editorHandleRef.current?.insertPaperQuote({
      paperId: card.paper_id,
      title: card.paper_title || card.paper_id,
      page: card.page || 1,
      color: card.color,
      quote: card.quote || card.note,
      note: card.quote ? card.note : "",
      bbox: card.bbox,
    });
    onShowToast("已插入正文");
  };

  useEffect(() => {
    if (!aiPanelOpen) return;
    const onDown = (e: MouseEvent) => {
      if (aiPanelRef.current && !aiPanelRef.current.contains(e.target as Node)) {
        setAiPanelOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setAiPanelOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [aiPanelOpen]);

  const handleAiWrite = async (opts?: {
    instruction?: string;
    mode?: "replace" | "append";
    modelOverride?: string;
  }) => {
    if (polishing) return;
    const hasContent = Boolean(content.trim());
    const instruction = (opts?.instruction ?? aiInstruction).trim();
    const effectiveMode: "replace" | "append" = hasContent ? (opts?.mode ?? aiMode) : "replace";
    if (!hasContent && !instruction && (!title.trim() || title.trim() === "未命名笔记")) {
      onShowToast("请先输入写作要求或填写笔记标题");
      return;
    }

    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    pendingSaveRef.current = null;

    const targetDocId = activeDocId;
    const targetTitle = title;
    const targetProjectId = projectId;
    const targetPaperId = activeDoc?.paper_id || null;

    setAiPanelOpen(false);
    setModelError(null);
    setPolishing(true);
    const snapshot = content;
    const basePrefix = effectiveMode === "append" && snapshot.trim() ? `${snapshot.trimEnd()}\n\n` : "";
    let streamed = "";
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const updateDraftContent = (nextContent: string) => {
      if (activeDocIdRef.current !== targetDocId) return;
      setDraft({
        docId: targetDocId,
        extRev: externalSyncRevRef.current,
        title: targetTitle,
        content: nextContent,
        projectId: targetProjectId,
      });
      setLocalSyncRev((v) => v + 1);
    };
    try {
      await v4Api.streamPolishNotebook(
        {
          title: targetTitle,
          content: snapshot,
          instruction,
          mode: effectiveMode,
          project_id: targetProjectId || null,
          model: opts?.modelOverride || activeModel || null,
        },
        (ev) => {
          if (ev.type === "token") {
            streamed += String(ev.delta || "");
            updateDraftContent(basePrefix + streamed);
          } else if (ev.type === "model_error") {
            updateDraftContent(snapshot);
            setModelError({
              code: String(ev.code || "upstream_error"),
              model: String(ev.model || activeModel),
              message: String(ev.message || "模型不可用"),
              fallback_models: (ev.fallback_models as FavoriteModel[]) || [],
            });
          } else if (ev.type === "done") {
            const finalChunk =
              typeof ev.final_content === "string" && ev.final_content.trim() ? ev.final_content : streamed;
            if (finalChunk.trim()) {
              const merged = basePrefix + finalChunk.trim() + "\n";
              updateDraftContent(merged);
              if (activeDocIdRef.current === targetDocId) {
                setUndoSnapshot({ docId: targetDocId, content: snapshot });
                setAiInstruction("");
              }
              void persistNow(targetDocId, targetTitle, merged, targetProjectId, targetPaperId);
              onShowToast(
                effectiveMode === "append" ? "已追加 AI 撰写内容" : hasContent ? "已完成 AI 改写" : "已生成研究笔记草稿",
              );
            }
          }
        },
        ctrl.signal,
      );
    } catch (err) {
      if ((err as Error)?.name !== "AbortError") {
        updateDraftContent(snapshot);
        onShowToast(err instanceof Error ? err.message : "AI 撰写失败");
      }
    } finally {
      setPolishing(false);
      abortRef.current = null;
    }
  };

  const handleUndoAiWrite = () => {
    if (!undoSnapshot || undoSnapshot.docId !== activeDocId) return;
    const restored = undoSnapshot.content;
    setDraft({
      docId: activeDocId,
      extRev: externalSyncRevRef.current,
      title,
      content: restored,
      projectId,
    });
    setLocalSyncRev((v) => v + 1);
    setUndoSnapshot(null);
    void persistNow(activeDocId, title, restored, projectId, activeDoc?.paper_id || null);
    onShowToast("已撤销上次 AI 改写");
  };

  const handleExportMd = async () => {
    setExporting(true);
    try {
      await v4Api.exportNotebook(title || "研究笔记", content, "md");
      onShowToast("已导出 Markdown (.md)");
    } finally {
      setExporting(false);
    }
  };

  const fallbackAwareError = modelError
    ? {
        ...modelError,
        fallback_models:
          modelError.fallback_models.length > 0
            ? modelError.fallback_models
            : models.filter((m) => m.id !== modelError.model),
      }
    : null;

  const editorHeaderSlot = (
    <>
      {fallbackAwareError && (
        <ExpiredModelBanner
          error={fallbackAwareError}
          onSwitchAndRetry={async (nextM) => {
            await onSwitchModel(nextM);
            void handleAiWrite({ modelOverride: nextM });
          }}
          onOpenSettings={onOpenSettings}
        />
      )}

      <input
        value={title}
        onChange={(e) => {
          scheduleSave(e.target.value, content, projectId);
        }}
        placeholder="输入笔记标题…"
        className="w-full text-[26px] font-bold bg-transparent outline-none tracking-tight leading-snug pd-text-cursor"
      />

      {projects.length > 0 && (
        <div className="flex items-center gap-2 text-xs pb-1" style={{ color: "var(--ink-muted)" }}>
          <span>所属课题</span>
          <select
            value={projectId}
            onChange={(e) => {
              scheduleSave(title, content, e.target.value);
            }}
            className="px-2 py-0.5 rounded-lg border bg-transparent outline-none text-xs"
            style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
          >
            <option value="">不归属课题</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </div>
      )}
    </>
  );

  return (
    <div className="flex h-full min-h-0 overflow-hidden">
      {/* 左：可折叠笔记文档列表 */}
      {leftListOpen && (
        <aside
          className="w-56 shrink-0 border-r flex flex-col py-4 px-2.5"
          style={{ borderColor: "var(--border-subtle)", background: "var(--bg-canvas)" }}
        >
          {returnReader && (
            <button
              type="button"
              onClick={() => void flushPendingSave().finally(() => returnReader.onReturn())}
              className="mb-3 px-2.5 py-2 rounded-xl border flex items-center gap-1.5 text-xs font-medium text-left cursor-pointer pd-row-hover"
              style={{
                background: "var(--bg-surface)",
                borderColor: "var(--border-strong)",
                color: "var(--accent)",
              }}
              title={`返回阅读《${returnReader.title}》第 ${returnReader.page} 页`}
            >
              <ArrowLeft className="w-3.5 h-3.5 shrink-0" />
              <span className="truncate flex-1">返回阅读《{returnReader.title}》</span>
              <span className="text-[10px] opacity-70 shrink-0">p.{returnReader.page}</span>
            </button>
          )}

          <div className="px-2 pb-3 flex items-center justify-between">
            <span className="text-xs font-medium" style={{ color: "var(--ink-muted)" }}>
              笔记文档
            </span>
            <button
              type="button"
              onClick={() => void handleNewNotebook()}
              className="inline-flex items-center gap-1 text-xs px-2 py-1 rounded-lg pd-row-hover cursor-pointer"
              style={{ background: "var(--bg-subtle)" }}
            >
              <Plus className="w-3.5 h-3.5" />
              新建
            </button>
          </div>

          <div className="flex-1 overflow-y-auto space-y-1">
            {notebooks.length === 0 ? (
              <div className="px-2 py-8 text-center text-xs space-y-2" style={{ color: "var(--ink-muted)" }}>
                <div>暂无笔记文档</div>
                <button
                  type="button"
                  onClick={() => void handleNewNotebook()}
                  className="underline cursor-pointer"
                  style={{ color: "var(--accent)" }}
                >
                  新建第一篇笔记
                </button>
              </div>
            ) : (
              notebooks.map((nb) => {
                const active = nb.id === activeDocId;
                return (
                  <div
                    key={nb.id}
                    onClick={() => void handleSelectNotebookDoc(nb.id)}
                    className="group flex items-start justify-between gap-1.5 px-3 py-2 rounded-xl cursor-pointer pd-row-hover"
                    style={{
                      background: active ? "var(--bg-active)" : undefined,
                      color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
                    }}
                  >
                    <div className="min-w-0 flex-1">
                      <div className={`text-[13px] truncate ${active ? "font-medium" : ""}`}>{nb.title}</div>
                      <div className="text-[11px] truncate mt-0.5" style={{ color: "var(--ink-muted)" }}>
                        {nb.project_name ? `${nb.project_name} · ` : ""}
                        {shortDate(nb.updated_at)}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleDeleteNotebook(nb);
                      }}
                      className="opacity-0 group-hover:opacity-75 hover:opacity-100 p-1 text-rose-500 cursor-pointer shrink-0"
                      title="删除"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </aside>
      )}

      {/* 中：Tiptap 富文本纸面编辑器（Row 1 文档操作 + Row 2 固定排版工具条 + 正文纸面） */}
      <div className="flex-1 min-w-0 flex flex-col" style={{ background: "var(--bg-surface)" }}>
        <header
          className="h-12 px-4 sm:px-5 border-b flex items-center justify-between gap-3 text-xs shrink-0 whitespace-nowrap"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => setLeftListOpen((v) => !v)}
              className="p-1.5 rounded-lg pd-row-hover cursor-pointer shrink-0"
              style={{
                color: "var(--ink-secondary)",
                background: leftListOpen ? "var(--bg-subtle)" : undefined,
              }}
              title={leftListOpen ? "收起笔记列表" : "展开笔记列表"}
            >
              <PanelLeft className="w-3.5 h-3.5" />
            </button>

            {!leftListOpen && returnReader && (
              <button
                type="button"
                onClick={() => void flushPendingSave().finally(() => returnReader.onReturn())}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border cursor-pointer pd-row-hover max-w-[180px]"
                style={{ borderColor: "var(--border-subtle)", color: "var(--accent)" }}
                title={`返回阅读《${returnReader.title}》第 ${returnReader.page} 页`}
              >
                <ArrowLeft className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">返回阅读</span>
              </button>
            )}

            <span className="text-[11px] tabular-nums shrink-0 truncate" style={{ color: "var(--ink-muted)" }}>
              {saveState === "saving" ? "保存中…" : saveState === "saved" ? "已保存" : `${wordCount} 字`}
            </span>
            {saveState !== "idle" && wordCount > 0 && (
              <span className="hidden xl:inline text-[11px] tabular-nums shrink-0" style={{ color: "var(--ink-muted)" }}>
                · {wordCount} 字
              </span>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {undoSnapshot && undoSnapshot.docId === activeDocId && !polishing && (
              <button
                type="button"
                onClick={handleUndoAiWrite}
                className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg border pd-row-hover cursor-pointer"
                style={{ borderColor: "var(--border-strong)", color: "var(--ink-secondary)" }}
                title="恢复到 AI 改写之前的内容"
              >
                <Undo2 className="w-3.5 h-3.5" />
                撤销改写
              </button>
            )}

            {polishing ? (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-rose-500 text-white cursor-pointer"
              >
                <Square className="w-3 h-3 fill-current" />
                停止生成
              </button>
            ) : (
              <div ref={aiPanelRef} className="relative">
                <button
                  type="button"
                  onClick={() => setAiPanelOpen((v) => !v)}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg pd-row-hover cursor-pointer"
                  style={{
                    background: aiPanelOpen ? "var(--bg-active)" : "var(--bg-subtle)",
                    color: "var(--ink-primary)",
                  }}
                >
                  <Sparkles className="w-3.5 h-3.5" />
                  AI 写作
                </button>

                {aiPanelOpen && (
                  <div className="v4-float v4-fade-in absolute right-0 mt-2 w-[360px] rounded-2xl p-4 z-40 space-y-3 whitespace-normal">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[13px] font-semibold">AI 写作</span>
                      <button
                        type="button"
                        onClick={() => setAiPanelOpen(false)}
                        className="p-1 opacity-55 hover:opacity-100 cursor-pointer"
                        aria-label="关闭"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    </div>

                    <textarea
                      autoFocus
                      rows={3}
                      value={aiInstruction}
                      onChange={(e) => setAiInstruction(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.shiftKey) {
                          e.preventDefault();
                          void handleAiWrite();
                        }
                      }}
                      placeholder={
                        content.trim()
                          ? "输入写作或修改要求（如：补充方法对比表、提炼核心结论、润色逻辑）…"
                          : "描述想写的笔记主题与结构（如：整理一份文献检索评估协议调研笔记提纲）…"
                      }
                      className="w-full px-3 py-2 rounded-xl border text-xs leading-relaxed outline-none resize-none"
                      style={{ background: "var(--bg-canvas)", borderColor: "var(--border-strong)" }}
                    />

                    <div className="flex flex-wrap gap-1.5">
                      {(content.trim()
                        ? [
                            {
                              label: "润色全文",
                              mode: "replace" as const,
                              prompt: "理顺全文逻辑、优化 Markdown 标题层级与学术表达，完整保留原文摘录与出处",
                            },
                            {
                              label: "整理表格与要点",
                              mode: "append" as const,
                              prompt: "基于上文内容在末尾补充一张 Markdown 核心要点/方法对比表格，并列出 3 条待进一步验证的待办清单",
                            },
                            {
                              label: "补充局限与反思",
                              mode: "append" as const,
                              prompt: "结合上文研究记录，在末尾补充「关键局限与后续研究问题」小节",
                            },
                          ]
                        : [
                            {
                              label: "单篇精读模板",
                              mode: "replace" as const,
                              prompt: "根据当前标题与课题信息，起草一份包含研究问题、核心方法、实验设置、主要结论与待验证问题的 Markdown 精读笔记",
                            },
                            {
                              label: "文献综述提纲",
                              mode: "replace" as const,
                              prompt: "根据当前标题与课题文献，起草一份结构化的 Markdown 文献综述笔记与对比表格框架",
                            },
                          ]
                      ).map((preset) => (
                        <button
                          key={preset.label}
                          type="button"
                          onClick={() => void handleAiWrite({ instruction: preset.prompt, mode: preset.mode })}
                          className="px-2.5 py-1 rounded-lg border text-[11px] cursor-pointer pd-row-hover"
                          style={{
                            borderColor: "var(--border-subtle)",
                            color: "var(--ink-secondary)",
                            background: "var(--bg-canvas)",
                          }}
                        >
                          {preset.label}
                        </button>
                      ))}
                    </div>

                    <div className="flex items-center justify-between gap-2 pt-1">
                      {content.trim() ? (
                        <div className="pd-seg-wrap text-[11px]">
                          <button
                            type="button"
                            onClick={() => setAiMode("append")}
                            className="px-2 py-1 rounded-md cursor-pointer transition-colors"
                            style={{
                              background: aiMode === "append" ? "var(--bg-surface)" : "transparent",
                              color: aiMode === "append" ? "var(--ink-primary)" : "var(--ink-muted)",
                            }}
                          >
                            末尾续写
                          </button>
                          <button
                            type="button"
                            onClick={() => setAiMode("replace")}
                            className="px-2 py-1 rounded-md cursor-pointer transition-colors"
                            style={{
                              background: aiMode === "replace" ? "var(--bg-surface)" : "transparent",
                              color: aiMode === "replace" ? "var(--ink-primary)" : "var(--ink-muted)",
                            }}
                          >
                            全文改写
                          </button>
                        </div>
                      ) : (
                        <span className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                          Markdown 排版起草
                        </span>
                      )}

                      <button
                        type="button"
                        onClick={() => void handleAiWrite()}
                        className="pd-btn-primary px-3.5 py-1.5 rounded-lg font-medium text-xs"
                      >
                        开始撰写
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}

            <button
              type="button"
              onClick={() => setDrawerOpen((v) => !v)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border cursor-pointer pd-row-hover"
              style={{
                borderColor: "var(--border-subtle)",
                background: drawerOpen ? "var(--bg-subtle)" : undefined,
              }}
            >
              <PanelRight className="w-3.5 h-3.5" />
              摘录素材 ({clips.length})
            </button>

            <button
              type="button"
              disabled={exporting}
              onClick={() => void handleExportMd()}
              className="pd-btn-primary inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-medium"
            >
              {exporting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
              导出 MD
            </button>
          </div>
        </header>

        <NotebookEditor
          key={editorMountKey}
          docId={activeDocId || "new"}
          content={content}
          externalSyncKey={`${externalSyncRev}:${localSyncRev}`}
          onChange={(next) => {
            scheduleSave(title, next, projectId);
          }}
          onOpenReader={onOpenReader}
          projectId={projectId || null}
          headerSlot={editorHeaderSlot}
          onWordCountChange={setWordCount}
          editorRef={editorHandleRef}
        />
      </div>

      {/* 右：可折叠「PDF 高亮素材库」（一键插入可点击回溯原文的摘录卡片） */}
      {drawerOpen && (
        <aside
          className="w-72 shrink-0 border-l flex flex-col"
          style={{ borderColor: "var(--border-subtle)", background: "var(--bg-sidebar)" }}
        >
          <div className="p-3.5 border-b space-y-2.5" style={{ borderColor: "var(--border-subtle)" }}>
            <div className="flex items-center justify-between text-xs">
              <span className="font-medium">PDF 高亮素材</span>
              <span style={{ color: "var(--ink-muted)" }}>点击插入正文</span>
            </div>
            <div
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border"
              style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
            >
              <Search className="w-3.5 h-3.5 shrink-0" style={{ color: "var(--ink-muted)" }} />
              <input
                value={clipQuery}
                onChange={(e) => setClipQuery(e.target.value)}
                placeholder="筛选摘录…"
                className="w-full bg-transparent text-xs outline-none"
              />
            </div>
          </div>

          <div className="flex-1 overflow-y-auto p-3 space-y-2.5 text-xs">
            {loadingClips ? (
              <div className="py-10 flex justify-center">
                <Loader2 className="w-4 h-4 animate-spin opacity-50" />
              </div>
            ) : clips.length === 0 ? (
              <div className="py-10 text-center leading-relaxed" style={{ color: "var(--ink-muted)" }}>
                在阅读论文时划选文字做高亮，摘录会自动出现在这里。
              </div>
            ) : (
              clips.map((c) => {
                const cleanNote = stripInlineMarkdown(c.note || "");
                return (
                  <div key={c.id} className="v4-surface rounded-xl p-3 space-y-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 min-w-0" style={{ color: "var(--ink-muted)" }}>
                        <span
                          className="w-2 h-2 rounded-full shrink-0"
                          style={{ background: DOT_COLOR[c.color] || DOT_COLOR.yellow }}
                        />
                        <span className="truncate">{c.paper_title || c.paper_id}</span>
                        <span className="shrink-0">· p.{c.page}</span>
                      </span>
                      <button
                        type="button"
                        onClick={() => handleInsertClip(c)}
                        className="shrink-0 font-medium hover:underline cursor-pointer"
                        style={{ color: "var(--accent)" }}
                      >
                        + 插入
                      </button>
                    </div>
                    {c.quote && <div className="text-[12.5px] leading-relaxed line-clamp-3">“{c.quote}”</div>}
                    {cleanNote && (
                      <div className="line-clamp-2" style={{ color: "var(--ink-secondary)" }}>
                        {cleanNote}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </aside>
      )}

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="删除笔记"
        description={`确认删除笔记「${deleteTarget?.title || "未命名笔记"}」吗？`}
        hint="删除后无法恢复。"
        confirmLabel="确认删除"
        busy={deleting}
        onConfirm={confirmDeleteNotebook}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}

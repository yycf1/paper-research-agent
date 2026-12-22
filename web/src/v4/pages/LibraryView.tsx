import { useEffect, useMemo, useRef, useState } from "react";
import { keepPreviousData, useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUp,
  Check,
  Download,
  ExternalLink,
  FolderMinus,
  FolderPlus,
  Loader2,
  Minus,
  Search,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { v4Api } from "../api";
import ConfirmDialog from "../components/ConfirmDialog";
import { ModelSwitcherDropdown } from "../components/ModelSwitcher";
import { getPaperOfficialLink } from "../paperLinks";
import type {
  BackgroundJob,
  FavoriteModel,
  LibraryCounts,
  LibrarySortKey,
  PaperItem,
  ProjectSummary,
  ReaderJumpTarget,
} from "../types";

type PdfFilterKey = "all" | "with_pdf" | "abstract_only";

const SORT_OPTIONS: Array<{ value: LibrarySortKey; label: string }> = [
  { value: "pdf_first", label: "有全文优先" },
  { value: "added_desc", label: "最近添加" },
  { value: "year_desc", label: "年份最新" },
  { value: "citations_desc", label: "引用最高" },
];

export default function LibraryView({
  projects,
  activeProject,
  selectedIds,
  onSelectedIdsChange,
  onClearProject,
  activeModel,
  models,
  jobsDoneTick,
  runningFetchJob = null,
  hasRecentFetchJobs = false,
  onOpenFetchCenter,
  onSwitchModel,
  onOpenSettings,
  onOpenReader,
  onQuickAsk,
  onLibraryChanged,
  onShowToast,
}: {
  projects: ProjectSummary[];
  activeProject: ProjectSummary | null;
  selectedIds: string[];
  onSelectedIdsChange: (next: string[]) => void;
  onClearProject: () => void;
  activeModel: string;
  models: FavoriteModel[];
  jobsDoneTick: number;
  runningFetchJob?: BackgroundJob | null;
  hasRecentFetchJobs?: boolean;
  onOpenFetchCenter?: (opts: {
    tab: "select" | "progress";
    jobId?: string | null;
    unassignedOnly?: boolean;
  }) => void;
  onSwitchModel: (modelId: string) => Promise<void> | void;
  onOpenSettings: () => void;
  onOpenReader: (target: ReaderJumpTarget) => void;
  onQuickAsk: (prompt: string) => void;
  onLibraryChanged: () => void;
  onShowToast: (msg: string) => void;
}) {
  const queryClient = useQueryClient();
  const [q, setQ] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [pdfFilter, setPdfFilter] = useState<PdfFilterKey>("all");
  const [unassignedOnly, setUnassignedOnly] = useState(false);
  const [sort, setSort] = useState<LibrarySortKey>("pdf_first");

  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [busyPaperId, setBusyPaperId] = useState<string | null>(null);
  const [batchFetching, setBatchFetching] = useState(false);
  const [targetProjId, setTargetProjId] = useState("");
  const [askText, setAskText] = useState("");

  const [deleteTarget, setDeleteTarget] = useState<PaperItem | null>(null);
  const [batchDeleteOpen, setBatchDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const prevJobsTickRef = useRef(jobsDoneTick);
  const lastClickedIdRef = useRef<string | null>(null);

  const PAGE_SIZE = 80;
  const activeProjectId = activeProject?.id || null;
  const effectiveUnassigned = !activeProjectId && unassignedOnly;
  const effectiveTargetProj = targetProjId || projects[0]?.id || "";
  const hasPdfParam =
    pdfFilter === "with_pdf" ? true : pdfFilter === "abstract_only" ? false : undefined;

  // 首次挂载 0ms 立即查缓存/拉列表，仅搜索输入变化时轻防抖
  useEffect(() => {
    const clean = q.trim();
    if (clean === debouncedQ) return;
    const t = window.setTimeout(() => setDebouncedQ(clean), clean ? 180 : 0);
    return () => window.clearTimeout(t);
  }, [q, debouncedQ]);

  const { data, isPending, isFetchingNextPage, hasNextPage, fetchNextPage } = useInfiniteQuery({
    queryKey: [
      "v4-library",
      activeProjectId || "all",
      debouncedQ,
      pdfFilter,
      effectiveUnassigned ? "unassigned" : "any",
      sort,
    ],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      v4Api.listAllLibrary({
        q: debouncedQ || undefined,
        project_id: activeProjectId || undefined,
        has_pdf: hasPdfParam,
        unassigned: effectiveUnassigned || undefined,
        sort,
        include_index: false,
        limit: PAGE_SIZE,
        offset: pageParam,
      }),
    getNextPageParam: (lastPage, allPages) => {
      const loaded = allPages.reduce((sum, page) => sum + page.papers.length, 0);
      return loaded < lastPage.total ? loaded : undefined;
    },
    staleTime: 60_000,
    gcTime: 10 * 60_000,
    placeholderData: keepPreviousData,
  });

  const papers = useMemo(() => {
    const seen = new Set<string>();
    const out: PaperItem[] = [];
    for (const page of data?.pages || []) {
      for (const item of page.papers) {
        if (!seen.has(item.source_id)) {
          seen.add(item.source_id);
          out.push(item);
        }
      }
    }
    return out;
  }, [data]);

  const latestPage = data?.pages[data.pages.length - 1];
  const total = latestPage?.total ?? papers.length;
  const serverCounts: LibraryCounts | null = latestPage?.counts ?? null;
  const backendOutdated = Boolean(latestPage && !latestPage.counts);
  const counts: LibraryCounts = serverCounts ?? {
    all: pdfFilter === "all" ? total : 0,
    with_pdf: pdfFilter === "with_pdf" ? total : 0,
    abstract_only: pdfFilter === "abstract_only" ? total : 0,
    retryable: 0,
    unassigned: 0,
  };
  const loading = isPending && papers.length === 0;
  const loadingMore = isFetchingNextPage;

  const formatApiError = (err: unknown, fallback: string) => {
    const status = (err as { status?: number } | null)?.status;
    if (status === 405 || status === 404) {
      return "该功能需要新版本后端接口，请先重启启动演示.ps1 后刷新页面";
    }
    return err instanceof Error ? err.message : fallback;
  };

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const visibleSelectedCount = useMemo(
    () => papers.reduce((acc, p) => acc + (selectedSet.has(p.source_id) ? 1 : 0), 0),
    [papers, selectedSet],
  );
  const allVisibleSelected = papers.length > 0 && visibleSelectedCount === papers.length;
  const someVisibleSelected = visibleSelectedCount > 0 && !allVisibleSelected;

  const retryableSelectedIds = useMemo(
    () =>
      papers
        .filter((p) => selectedSet.has(p.source_id) && !p.has_local_file && (p.pdf_urls?.length ?? 0) > 0)
        .map((p) => p.source_id),
    [papers, selectedSet],
  );

  const invalidateLibrary = async () => {
    await queryClient.invalidateQueries({ queryKey: ["v4-library"] });
  };

  useEffect(() => {
    if (prevJobsTickRef.current !== jobsDoneTick) {
      prevJobsTickRef.current = jobsDoneTick;
      void queryClient.invalidateQueries({ queryKey: ["v4-library"] });
    }
  }, [jobsDoneTick, queryClient]);

  const handleLoadMore = async () => {
    if (loadingMore || !hasNextPage) return;
    await fetchNextPage();
  };

  const handleUpload = async (files: FileList | File[]) => {
    const arr = Array.from(files).filter((f) => /\.(pdf|docx)$/i.test(f.name));
    if (arr.length === 0) return;
    setUploading(true);
    try {
      for (const f of arr) {
        await v4Api.uploadPaper(f, activeProjectId);
      }
      await invalidateLibrary();
      onLibraryChanged();
      onShowToast(`已上传 ${arr.length} 篇文献`);
    } finally {
      setUploading(false);
    }
  };

  const handleAttachPdf = async (sid: string, file: File) => {
    setBusyPaperId(sid);
    try {
      await v4Api.attachFulltext(sid, file);
      await v4Api.fastIndexPaper(sid).catch(() => {});
      await invalidateLibrary();
      onLibraryChanged();
      onShowToast("已补传 PDF，正在自动建索引");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "补传失败");
    } finally {
      setBusyPaperId(null);
    }
  };

  const handleSingleRetryFetch = async (sid: string) => {
    setBusyPaperId(sid);
    try {
      await v4Api.fastIndexPaper(sid);
      await invalidateLibrary();
      onLibraryChanged();
      onShowToast("已提交后台获取 PDF");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "提交获取失败");
    } finally {
      setBusyPaperId(null);
    }
  };

  const handleBatchFetch = async (paperIds?: string[]) => {
    if (batchFetching) return;
    setBatchFetching(true);
    try {
      const res = await v4Api.batchFetchPdfs(
        paperIds
          ? { paper_ids: paperIds, project_id: activeProjectId }
          : { project_id: activeProjectId, unassigned: effectiveUnassigned, max_count: 50 },
      );
      if (res.submitted === 0) {
        onShowToast("当前没有可自动下载链接的文献，可通过「原文」链接手动下载后补传");
        return;
      }
      await invalidateLibrary();
      onLibraryChanged();
      if (onOpenFetchCenter) {
        onOpenFetchCenter({
          tab: "progress",
          jobId: res.job?.id || null,
          unassignedOnly: effectiveUnassigned,
        });
      }
      onShowToast(`已提交后台获取 ${res.submitted} 篇 PDF`);
    } catch (err) {
      onShowToast(formatApiError(err, "批量获取提交失败"));
    } finally {
      setBatchFetching(false);
    }
  };

  const handleAssignToProject = async () => {
    if (!effectiveTargetProj || selectedIds.length === 0) return;
    const res = await v4Api.addPapersToProject(effectiveTargetProj, selectedIds, false);
    const name = projects.find((p) => p.id === effectiveTargetProj)?.name || "课题";
    onSelectedIdsChange([]);
    await invalidateLibrary();
    onLibraryChanged();
    onShowToast(`已加入「${name}」（${res.added} 篇）`);
  };

  const handleBatchRemoveFromProject = async () => {
    if (!activeProjectId || selectedIds.length === 0) return;
    try {
      const res = await v4Api.batchRemovePapersFromProject(activeProjectId, selectedIds);
      onSelectedIdsChange([]);
      await invalidateLibrary();
      onLibraryChanged();
      onShowToast(`已从当前课题移出 ${res.removed} 篇`);
    } catch (err) {
      onShowToast(formatApiError(err, "批量移出课题失败"));
    }
  };

  const handleRemoveOrDelete = async (p: PaperItem) => {
    if (activeProjectId) {
      await v4Api.removePaperFromProject(activeProjectId, p.source_id);
      onSelectedIdsChange(selectedIds.filter((id) => id !== p.source_id));
      await invalidateLibrary();
      onLibraryChanged();
      onShowToast("已移出课题");
      return;
    }
    setDeleteTarget(p);
  };

  const confirmDeletePaper = async () => {
    if (!deleteTarget || deleting) return;
    const p = deleteTarget;
    setDeleting(true);
    try {
      await v4Api.deletePaper(p.source_id);
      onSelectedIdsChange(selectedIds.filter((id) => id !== p.source_id));
      setDeleteTarget(null);
      await invalidateLibrary();
      onLibraryChanged();
      onShowToast("已删除文献");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "删除失败");
    } finally {
      setDeleting(false);
    }
  };

  const confirmBatchDelete = async () => {
    if (selectedIds.length === 0 || deleting) return;
    setDeleting(true);
    try {
      const res = await v4Api.batchDeletePapers(selectedIds);
      const removedCount = res.deleted.length + res.pending_cleanup.length;
      onSelectedIdsChange([]);
      setBatchDeleteOpen(false);
      await invalidateLibrary();
      onLibraryChanged();
      onShowToast(
        res.failed.length > 0
          ? `已删除 ${removedCount} 篇（${res.failed.length} 篇失败）`
          : `已删除 ${removedCount} 篇文献`,
      );
    } catch (err) {
      onShowToast(formatApiError(err, "批量删除失败"));
    } finally {
      setDeleting(false);
    }
  };

  const handleToggleSelect = (sid: string, shiftKey: boolean) => {
    if (shiftKey && lastClickedIdRef.current) {
      const anchorIdx = papers.findIndex((p) => p.source_id === lastClickedIdRef.current);
      const curIdx = papers.findIndex((p) => p.source_id === sid);
      if (anchorIdx !== -1 && curIdx !== -1) {
        const [start, end] = anchorIdx < curIdx ? [anchorIdx, curIdx] : [curIdx, anchorIdx];
        const rangeIds = papers.slice(start, end + 1).map((p) => p.source_id);
        const shouldSelect = !selectedSet.has(sid);
        const nextSet = new Set(selectedIds);
        for (const id of rangeIds) {
          if (shouldSelect) nextSet.add(id);
          else nextSet.delete(id);
        }
        onSelectedIdsChange(Array.from(nextSet));
        lastClickedIdRef.current = sid;
        return;
      }
    }
    lastClickedIdRef.current = sid;
    onSelectedIdsChange(
      selectedSet.has(sid) ? selectedIds.filter((x) => x !== sid) : [...selectedIds, sid],
    );
  };

  const handleToggleSelectAllVisible = () => {
    if (papers.length === 0) return;
    if (allVisibleSelected) {
      const visibleIds = new Set(papers.map((p) => p.source_id));
      onSelectedIdsChange(selectedIds.filter((id) => !visibleIds.has(id)));
    } else {
      const merged = new Set(selectedIds);
      for (const p of papers) merged.add(p.source_id);
      onSelectedIdsChange(Array.from(merged));
    }
  };

  const openPaperReader = (p: PaperItem) => {
    onOpenReader({
      paperId: p.source_id,
      page: 1,
      projectId: activeProjectId,
      paperTitle: p.title,
      hasLocalPdf: p.has_local_file && p.local_file_type === "pdf",
      nonce: Date.now(),
    });
  };

  const submitQuickAsk = () => {
    const clean = askText.trim();
    if (!clean) return;
    setAskText("");
    onQuickAsk(clean);
  };

  const scopeLabel =
    selectedIds.length > 0
      ? `已选 ${selectedIds.length} 篇`
      : activeProject
        ? `${activeProject.name} (${total})`
        : `全部文献 (${total})`;

  return (
    <div
      className={`flex flex-col h-full min-h-0 overflow-hidden transition-colors ${
        dragOver ? "ring-2 ring-inset ring-zinc-400" : ""
      }`}
      onDragOver={(e) => {
        e.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragOver(false);
        if (e.dataTransfer.files?.length) void handleUpload(e.dataTransfer.files);
      }}
    >
      {/* 极简顶栏 */}
      <header className="px-8 pt-6 pb-3.5 flex flex-wrap items-center justify-between gap-4 shrink-0">
        <div className="flex items-baseline gap-2.5 min-w-0">
          {activeProject && (
            <span
              className="w-2.5 h-2.5 rounded-full shrink-0 self-center"
              style={{ background: activeProject.color || "#f59e0b" }}
            />
          )}
          <h1 className="text-lg font-semibold tracking-tight truncate">
            {activeProject ? activeProject.name : "全部文献"}
          </h1>
          <span className="text-xs tabular-nums" style={{ color: "var(--ink-muted)" }}>
            {total}
          </span>
          {activeProject && (
            <button
              type="button"
              onClick={onClearProject}
              className="text-xs hover:underline cursor-pointer ml-1"
              style={{ color: "var(--accent)" }}
            >
              全部文献
            </button>
          )}
        </div>

        <div className="flex items-center gap-2.5">
          <div
            className="flex items-center gap-2 px-3 py-1.5 rounded-xl border w-64"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
          >
            <Search className="w-3.5 h-3.5 shrink-0" style={{ color: "var(--ink-muted)" }} />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="搜索标题、作者或 DOI…"
              className="w-full bg-transparent text-xs outline-none"
            />
            {q && (
              <button
                type="button"
                onClick={() => setQ("")}
                className="opacity-50 hover:opacity-100 cursor-pointer"
                aria-label="清空搜索"
              >
                <X className="w-3 h-3" />
              </button>
            )}
          </div>

          <label className="pd-btn-primary inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-xs font-medium">
            {uploading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
            上传 PDF
            <input
              type="file"
              multiple
              accept=".pdf,.docx"
              className="hidden"
              onChange={(e) => e.target.files && void handleUpload(e.target.files)}
            />
          </label>
        </div>
      </header>

      {/* 极简筛选、收件箱过滤与排序条 */}
      <div className="px-6 pb-3 shrink-0">
        <div className="max-w-4xl mx-auto flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            {/* 对齐下方左侧勾选列的“全选当前已加载”热区 */}
            <button
              type="button"
              onClick={handleToggleSelectAllVisible}
              disabled={papers.length === 0}
              className="w-11 h-7 flex items-center justify-center rounded-lg pd-row-hover cursor-pointer disabled:opacity-35"
              title={allVisibleSelected ? "取消全选当前列表" : "全选当前已加载文献（支持 Shift 连选）"}
              aria-label={allVisibleSelected ? "取消全选" : "全选当前列表"}
            >
              <span
                className="w-4 h-4 rounded-[5px] border flex items-center justify-center transition-colors"
                style={{
                  borderColor:
                    allVisibleSelected || someVisibleSelected ? "var(--btn-primary)" : "var(--border-strong)",
                  background:
                    allVisibleSelected || someVisibleSelected ? "var(--btn-primary)" : "var(--bg-surface)",
                  color:
                    allVisibleSelected || someVisibleSelected ? "var(--btn-primary-ink)" : "transparent",
                }}
              >
                {allVisibleSelected ? (
                  <Check className="w-3 h-3 stroke-[2.5]" />
                ) : someVisibleSelected ? (
                  <Minus className="w-3 h-3 stroke-[2.5]" />
                ) : null}
              </span>
            </button>

            <div className="pd-seg-wrap">
              {(
                [
                  { key: "all", label: "全部", count: serverCounts ? counts.all : pdfFilter === "all" ? total : null },
                  {
                    key: "with_pdf",
                    label: "有全文",
                    count: serverCounts ? counts.with_pdf : pdfFilter === "with_pdf" ? total : null,
                  },
                  {
                    key: "abstract_only",
                    label: "仅摘要",
                    count: serverCounts ? counts.abstract_only : pdfFilter === "abstract_only" ? total : null,
                  },
                ] as const
              ).map((item) => (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => {
                    setPdfFilter(item.key);
                    lastClickedIdRef.current = null;
                  }}
                  className={`pd-seg-btn inline-flex items-center gap-1 ${pdfFilter === item.key ? "is-active" : ""}`}
                >
                  <span>{item.label}</span>
                  {item.count !== null && <span className="text-[11px] opacity-60 tabular-nums">{item.count}</span>}
                </button>
              ))}
            </div>

            {!activeProjectId && (counts.unassigned > 0 || unassignedOnly) && (
              <button
                type="button"
                onClick={() => {
                  setUnassignedOnly((v) => !v);
                  lastClickedIdRef.current = null;
                }}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover transition-colors"
                style={{
                  borderColor: unassignedOnly ? "var(--border-strong)" : "var(--border-subtle)",
                  background: unassignedOnly ? "var(--bg-active)" : "transparent",
                  color: unassignedOnly ? "var(--ink-primary)" : "var(--ink-secondary)",
                }}
                title="仅查看尚未归入任何课题的文献，便于统一整理"
              >
                <span>未归课题</span>
                <span className="text-[11px] opacity-65 tabular-nums">{counts.unassigned}</span>
              </button>
            )}

            {counts.retryable > 0 && pdfFilter !== "with_pdf" && (
              <button
                type="button"
                disabled={batchFetching}
                onClick={() => {
                  if (onOpenFetchCenter) {
                    onOpenFetchCenter({ tab: "select", unassignedOnly: effectiveUnassigned });
                  } else {
                    void handleBatchFetch();
                  }
                }}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover disabled:opacity-50"
                style={{
                  borderColor: "var(--border-subtle)",
                  color: "var(--accent)",
                  background: "var(--bg-surface)",
                }}
                title="查看可自动获取 PDF 的文献并自主勾选下载"
              >
                <Download className="w-3 h-3" />
                <span>自动获取 PDF ({counts.retryable})</span>
              </button>
            )}

            {onOpenFetchCenter && (runningFetchJob || hasRecentFetchJobs) && (
              <button
                type="button"
                onClick={() =>
                  onOpenFetchCenter({
                    tab: "progress",
                    jobId: runningFetchJob?.id || null,
                    unassignedOnly: effectiveUnassigned,
                  })
                }
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover"
                style={{
                  borderColor: runningFetchJob ? "var(--border-strong)" : "var(--border-subtle)",
                  color: runningFetchJob ? "var(--accent)" : "var(--ink-secondary)",
                  background: runningFetchJob ? "var(--bg-active)" : "transparent",
                }}
                title="查看后台 PDF 获取实时进度与逐篇结果"
              >
                {runningFetchJob && <Loader2 className="w-3 h-3 animate-spin" />}
                <span>
                  {runningFetchJob
                    ? `获取进度 ${runningFetchJob.result?.completed || 0}/${runningFetchJob.result?.total || 0}`
                    : "获取进度"}
                </span>
              </button>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as LibrarySortKey)}
              aria-label="排序方式"
              className="px-2.5 py-1 rounded-lg border bg-transparent outline-none text-xs cursor-pointer"
              style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
            >
              {SORT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {/* 若旧版后端进程尚未重启，给出直白提示避免筛选计数或批量接口误导 */}
      {backendOutdated && (
        <div className="px-6 pb-2.5 shrink-0">
          <div
            className="max-w-4xl mx-auto rounded-xl border px-3.5 py-2 text-xs flex items-center justify-between gap-2"
            style={{
              background: "rgba(245, 158, 11, 0.08)",
              borderColor: "rgba(245, 158, 11, 0.28)",
              color: "var(--ink-primary)",
            }}
          >
            <span>
              当前运行的仍是旧版后端进程，请重启 <code className="px-1 py-0.5 rounded bg-black/5">.\启动演示.ps1</code>{" "}
              并刷新页面，以启用完整计数、未归课题筛选与批量获取 PDF / 批量删除功能。
            </span>
          </div>
        </div>
      )}

      {/* 勾选论文后的批量管理操作条 */}
      {selectedIds.length > 0 && (
        <div className="px-6 pb-3 shrink-0">
          <div
            className="max-w-4xl mx-auto rounded-xl px-3.5 py-2 flex flex-wrap items-center justify-between gap-2 text-xs v4-fade-in"
            style={{ background: "var(--bg-subtle)" }}
          >
            <div className="flex items-center gap-2.5">
              <span>
                已选 <strong>{selectedIds.length}</strong> 篇
              </span>
              {!allVisibleSelected && papers.length > 0 && (
                <button
                  type="button"
                  onClick={handleToggleSelectAllVisible}
                  className="hover:underline cursor-pointer"
                  style={{ color: "var(--accent)" }}
                >
                  全选当前 {papers.length} 篇
                </button>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {projects.length > 0 && (
                <>
                  <select
                    value={effectiveTargetProj}
                    onChange={(e) => setTargetProjId(e.target.value)}
                    aria-label="目标课题"
                    className="px-2 py-1 rounded-lg border text-xs outline-none"
                    style={{ background: "var(--bg-surface)", borderColor: "var(--border-strong)" }}
                  >
                    {projects.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={() => void handleAssignToProject()}
                    className="pd-btn-primary inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs font-medium"
                  >
                    <FolderPlus className="w-3.5 h-3.5" />
                    加入课题
                  </button>
                </>
              )}

              {activeProjectId && (
                <button
                  type="button"
                  onClick={() => void handleBatchRemoveFromProject()}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover"
                  style={{ borderColor: "var(--border-strong)", background: "var(--bg-surface)" }}
                >
                  <FolderMinus className="w-3.5 h-3.5" />
                  移出课题
                </button>
              )}

              {retryableSelectedIds.length > 0 && (
                <button
                  type="button"
                  disabled={batchFetching}
                  onClick={() => void handleBatchFetch(retryableSelectedIds)}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover disabled:opacity-50"
                  style={{
                    borderColor: "var(--border-strong)",
                    background: "var(--bg-surface)",
                    color: "var(--accent)",
                  }}
                >
                  {batchFetching ? <Loader2 className="w-3 h-3 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
                  获取 PDF ({retryableSelectedIds.length})
                </button>
              )}

              <button
                type="button"
                onClick={() => setBatchDeleteOpen(true)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 cursor-pointer"
              >
                <Trash2 className="w-3.5 h-3.5" />
                批量删除
              </button>

              <button
                type="button"
                onClick={() => onSelectedIdsChange([])}
                className="px-2 py-1 rounded-lg pd-row-hover cursor-pointer"
                style={{ color: "var(--ink-secondary)" }}
              >
                取消
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 清爽无网格线文献列表（左侧独立勾选热区 + 中部点击进入阅读 + 右侧原文链接/补传/操作） */}
      <div className="flex-1 overflow-y-auto px-6">
        <div className="max-w-4xl mx-auto pb-4 space-y-0.5">
          {loading ? (
            <div className="py-16 flex items-center justify-center gap-2 text-xs" style={{ color: "var(--ink-muted)" }}>
              <Loader2 className="w-4 h-4 animate-spin" />
              正在加载…
            </div>
          ) : papers.length === 0 ? (
            <div className="py-20 text-center space-y-2">
              <div className="text-sm font-medium" style={{ color: "var(--ink-secondary)" }}>
                {q || pdfFilter !== "all" || effectiveUnassigned ? "当前筛选条件下暂无文献" : "暂无文献"}
              </div>
              <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                {q || pdfFilter !== "all" || effectiveUnassigned
                  ? "尝试切换筛选条件或清空搜索关键词"
                  : "拖入本地 PDF，或点击右上角「上传 PDF」"}
              </p>
            </div>
          ) : (
            papers.map((p) => {
              const checked = selectedSet.has(p.source_id);
              const busy = busyPaperId === p.source_id;
              const isIndexing = p.readiness?.state === "indexing" && p.readiness?.label === "索引中";
              const canRetry = !p.has_local_file && (p.pdf_urls?.length ?? 0) > 0;
              const officialLink = getPaperOfficialLink(p);
              const statusText = isIndexing
                ? "处理中"
                : p.has_local_file
                  ? "PDF"
                  : canRetry
                    ? "可获取"
                    : "仅摘要";
              const authorsText =
                p.authors.length > 0
                  ? p.authors.slice(0, 3).join(", ") + (p.authors.length > 3 ? " et al." : "")
                  : "";

              return (
                <div
                  key={p.source_id}
                  className="group flex items-stretch rounded-xl pd-row-hover transition-colors"
                  style={{ background: checked ? "var(--bg-active)" : undefined }}
                >
                  {/* 独立宽幅左侧勾选热区：整高 44px 宽，绝不会误触进入论文阅读页 */}
                  <button
                    type="button"
                    onClick={(e) => handleToggleSelect(p.source_id, e.shiftKey)}
                    aria-label={checked ? `取消选择 ${p.title}` : `选择 ${p.title}`}
                    aria-pressed={checked}
                    title="勾选（按住 Shift 可连续多选）"
                    className="w-11 shrink-0 flex items-center justify-center rounded-l-xl cursor-pointer select-none"
                  >
                    <span
                      className="w-4 h-4 rounded-[5px] border flex items-center justify-center transition-colors"
                      style={{
                        borderColor: checked ? "var(--btn-primary)" : "var(--border-strong)",
                        background: checked ? "var(--btn-primary)" : "var(--bg-surface)",
                        color: checked ? "var(--btn-primary-ink)" : "transparent",
                      }}
                    >
                      {checked && <Check className="w-3 h-3 stroke-[2.5]" />}
                    </span>
                  </button>

                  {/* 中部标题与元信息：仅点击此区域才打开论文阅读器 */}
                  <div
                    role="button"
                    tabIndex={0}
                    onClick={() => openPaperReader(p)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        openPaperReader(p);
                      }
                    }}
                    className="flex-1 min-w-0 py-3 pr-2 cursor-pointer text-left"
                  >
                    <div
                      className="text-[13.5px] font-medium truncate leading-snug"
                      style={{ color: p.has_local_file ? "var(--ink-primary)" : "var(--ink-secondary)" }}
                    >
                      {p.title}
                    </div>
                    <div
                      className="text-xs mt-0.5 flex flex-wrap items-center gap-1.5 truncate"
                      style={{ color: "var(--ink-muted)" }}
                    >
                      {authorsText && <span className="truncate max-w-[240px]">{authorsText}</span>}
                      {p.year && <span>· {p.year}</span>}
                      {typeof p.citations === "number" && p.citations > 0 && (
                        <span className="tabular-nums">· {p.citations} 引用</span>
                      )}
                      {!activeProject &&
                        (p.projects || []).slice(0, 2).map((proj) => (
                          <span key={proj.id} className="inline-flex items-center gap-1">
                            ·
                            <span className="w-1.5 h-1.5 rounded-full" style={{ background: proj.color }} />
                            <span>{proj.name}</span>
                          </span>
                        ))}
                    </div>
                  </div>

                  {/* 右侧操作区与状态徽标（永不误触进阅读页） */}
                  <div className="flex items-center gap-1.5 pr-3 shrink-0">
                    {/* 仅摘要文献默认展示直达官方原文页链接，方便自行下载后补传 */}
                    {!p.has_local_file && officialLink && (
                      <a
                        href={officialLink.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] opacity-75 group-hover:opacity-100 pd-row-hover transition-opacity"
                        style={{
                          background: "var(--bg-surface)",
                          borderColor: "var(--border-subtle)",
                          color: "var(--accent)",
                        }}
                        title={`打开${officialLink.label}，下载 PDF 后可点击「补传」`}
                      >
                        <ExternalLink className="w-3 h-3" />
                        <span>原文</span>
                      </a>
                    )}

                    {/* 悬停轻操作 */}
                    <div className="hidden group-hover:flex items-center gap-1">
                      {p.has_local_file && officialLink && (
                        <a
                          href={officialLink.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] pd-row-hover"
                          style={{
                            background: "var(--bg-surface)",
                            borderColor: "var(--border-subtle)",
                            color: "var(--ink-secondary)",
                          }}
                          title={`打开${officialLink.label}`}
                        >
                          <ExternalLink className="w-3 h-3" />
                          原文
                        </a>
                      )}
                      {canRetry && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleSingleRetryFetch(p.source_id)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] cursor-pointer pd-row-hover disabled:opacity-50"
                          style={{
                            background: "var(--bg-surface)",
                            borderColor: "var(--border-subtle)",
                            color: "var(--accent)",
                          }}
                          title="尝试后台自动下载开放 PDF"
                        >
                          {busy ? <Loader2 className="w-3 h-3 animate-spin" /> : <Download className="w-3 h-3" />}
                          获取
                        </button>
                      )}
                      {!p.has_local_file && (
                        <label
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] cursor-pointer pd-row-hover"
                          style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                          title="上传本地已下载的 PDF 补全此文献"
                        >
                          {busy ? <Loader2 className="w-3 h-3 animate-spin" /> : <Upload className="w-3 h-3" />}
                          补传
                          <input
                            type="file"
                            accept=".pdf"
                            className="hidden"
                            onChange={(e) => {
                              const f = e.target.files?.[0];
                              if (f) void handleAttachPdf(p.source_id, f);
                              e.target.value = "";
                            }}
                          />
                        </label>
                      )}
                      <button
                        type="button"
                        onClick={() => void handleRemoveOrDelete(p)}
                        className="p-1.5 rounded-lg hover:bg-rose-500/10 text-rose-500 cursor-pointer"
                        title={activeProjectId ? "移出当前课题" : "删除文献"}
                        aria-label={activeProjectId ? `移出课题 ${p.title}` : `删除文献 ${p.title}`}
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>

                    <span
                      className="text-[11px] px-2 py-0.5 rounded-md shrink-0"
                      style={
                        p.has_local_file
                          ? { background: "rgba(16, 185, 129, 0.12)", color: "#059669" }
                          : canRetry
                            ? { background: "rgba(14, 165, 233, 0.12)", color: "#0284c7" }
                            : { background: "var(--bg-subtle)", color: "var(--ink-muted)" }
                      }
                      title={
                        canRetry
                          ? "存在开放获取 PDF 链接，可点击「获取」自动重试或点击「原文」手动下载"
                          : undefined
                      }
                    >
                      {statusText}
                    </span>
                  </div>
                </div>
              );
            })
          )}

          {!loading && papers.length > 0 && papers.length < total && (
            <div className="pt-4 pb-2 flex justify-center">
              <button
                type="button"
                disabled={loadingMore}
                onClick={() => void handleLoadMore()}
                className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl border text-xs cursor-pointer pd-row-hover disabled:opacity-50"
                style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
              >
                {loadingMore && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                加载更多（{papers.length} / {total}）
              </button>
            </div>
          )}
        </div>
      </div>

      {/* 底部 Claude / ChatGPT 式悬浮对话输入栏 */}
      <div className="px-6 pb-5 pt-2 shrink-0">
        <div className="max-w-2xl mx-auto rounded-2xl v4-float px-4 py-3">
          <input
            value={askText}
            onChange={(e) => setAskText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submitQuickAsk();
              }
            }}
            placeholder="向文献库提问…"
            className="w-full bg-transparent text-sm outline-none"
          />
          <div className="mt-2.5 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs">
              <span
                className="px-2.5 py-1 rounded-lg font-medium"
                style={{ background: "var(--bg-subtle)", color: "var(--ink-primary)" }}
              >
                {scopeLabel}
              </span>
              <ModelSwitcherDropdown
                activeModel={activeModel}
                models={models}
                onSelect={(m) => void onSwitchModel(m)}
                onOpenSettings={onOpenSettings}
                compact
                align="left"
                dropUp
              />
            </div>

            <button
              type="button"
              onClick={submitQuickAsk}
              disabled={!askText.trim()}
              className="pd-btn-primary w-7 h-7 rounded-lg flex items-center justify-center"
              title="发送"
            >
              <ArrowUp className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="删除文献"
        description={`确认删除《${deleteTarget?.title || ""}》吗？`}
        hint="将同时清理本地文件与检索索引，删除后无法恢复。"
        confirmLabel="确认删除"
        busy={deleting}
        onConfirm={confirmDeletePaper}
        onCancel={() => setDeleteTarget(null)}
      />

      <ConfirmDialog
        open={batchDeleteOpen}
        title="批量删除文献"
        description={`确认永久删除已选中的 ${selectedIds.length} 篇文献吗？`}
        hint="将同时清理本地文件、课题关联与检索索引，删除后无法恢复。"
        confirmLabel={`删除 ${selectedIds.length} 篇`}
        busy={deleting}
        onConfirm={confirmBatchDelete}
        onCancel={() => setBatchDeleteOpen(false)}
      />
    </div>
  );
}

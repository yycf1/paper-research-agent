import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  BookOpen,
  Check,
  CheckCircle2,
  Clock,
  Download,
  ExternalLink,
  Loader2,
  Minus,
  PauseCircle,
  RefreshCw,
  Search,
  Square,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { v4Api } from "../api";
import { getPaperOfficialLink } from "../paperLinks";
import ConfirmDialog from "./ConfirmDialog";
import type {
  BackgroundJob,
  BackgroundJobItem,
  FetchCandidateCounts,
  FetchCandidateItem,
  ReaderJumpTarget,
} from "../types";

type ModalTab = "select" | "progress";
type BucketFilter = "all" | "recommended" | "restricted";
type ProgressItemFilter = "all" | "active" | "done" | "failed";

function extractHost(urls?: string[]): string {
  const first = urls?.[0];
  if (!first) return "";
  try {
    return new URL(first).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

function candidateReasonBadge(item: FetchCandidateItem): {
  label: string;
  bg: string;
  color: string;
} {
  if (item.bucket === "fresh") {
    return { label: "未尝试", bg: "rgba(14, 165, 233, 0.12)", color: "#0284c7" };
  }
  const code = item.error_code || "";
  if (code === "network") {
    return { label: "上次超时", bg: "rgba(245, 158, 11, 0.14)", color: "#b45309" };
  }
  if (code === "rate_limited") {
    return { label: "上次限流", bg: "rgba(245, 158, 11, 0.14)", color: "#b45309" };
  }
  if (code === "source_error" || code === "metadata_unavailable") {
    return { label: "源站波动", bg: "rgba(245, 158, 11, 0.14)", color: "#b45309" };
  }
  if (code === "access_denied" || code === "authorization") {
    return { label: "需订阅/认证", bg: "var(--bg-subtle)", color: "var(--ink-muted)" };
  }
  if (code === "non_pdf" || code === "invalid_pdf") {
    return { label: "返回非 PDF", bg: "var(--bg-subtle)", color: "var(--ink-muted)" };
  }
  if (code === "not_found") {
    return { label: "链接失效", bg: "var(--bg-subtle)", color: "var(--ink-muted)" };
  }
  return { label: "上次失败", bg: "var(--bg-subtle)", color: "var(--ink-muted)" };
}

function formatJobTimestamp(ts?: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function jobStatusMeta(job: BackgroundJob): { label: string; bg: string; color: string } {
  if (job.status === "running") {
    return job.result?.cancel_requested
      ? { label: "正在停止…", bg: "rgba(245, 158, 11, 0.14)", color: "#b45309" }
      : { label: "获取中", bg: "rgba(14, 165, 233, 0.12)", color: "#0284c7" };
  }
  if (job.status === "done") {
    return { label: "已完成", bg: "rgba(16, 185, 129, 0.12)", color: "#059669" };
  }
  if (job.status === "cancelled") {
    return { label: "已停止", bg: "var(--bg-subtle)", color: "var(--ink-secondary)" };
  }
  if (job.status === "interrupted") {
    return { label: "已中断", bg: "rgba(245, 158, 11, 0.14)", color: "#b45309" };
  }
  return { label: "异常", bg: "rgba(244, 63, 94, 0.12)", color: "#e11d48" };
}

export default function PdfFetchModal({
  initialTab,
  initialJobId = null,
  projectId = null,
  projectName = null,
  unassignedOnly = false,
  onClose,
  onLibraryChanged,
  onPapersDeleted,
  onOpenReader,
  onShowToast,
}: {
  initialTab: ModalTab;
  initialJobId?: string | null;
  projectId?: string | null;
  projectName?: string | null;
  unassignedOnly?: boolean;
  onClose: () => void;
  onLibraryChanged: () => void;
  onPapersDeleted?: (deletedIds: string[]) => void;
  onOpenReader?: (target: ReaderJumpTarget) => void;
  onShowToast: (msg: string) => void;
}) {
  const [tab, setTab] = useState<ModalTab>(initialTab);

  // 候选列表状态（自主勾选）
  const [candidates, setCandidates] = useState<FetchCandidateItem[]>([]);
  const [candidateCounts, setCandidateCounts] = useState<FetchCandidateCounts>({
    total: 0,
    fresh: 0,
    transient: 0,
    restricted: 0,
  });
  const [loadingCandidates, setLoadingCandidates] = useState(true);
  const [bucketFilter, setBucketFilter] = useState<BucketFilter>("all");
  const [searchQ, setSearchQ] = useState("");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [attachingSid, setAttachingSid] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<{ source_id: string; title: string } | null>(null);
  const [batchDeleteOpen, setBatchDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const lastClickedIdRef = useRef<string | null>(null);

  // 进度与任务历史状态
  const [jobs, setJobs] = useState<BackgroundJob[]>([]);
  const [loadingJobs, setLoadingJobs] = useState(true);
  const [activeJobId, setActiveJobId] = useState<string | null>(initialJobId);
  const [itemFilter, setItemFilter] = useState<ProgressItemFilter>("all");
  const [cancellingJobId, setCancellingJobId] = useState<string | null>(null);
  const prevRunningIdsRef = useRef<string>("");
  const prevCompletedSumRef = useRef<number>(0);

  const loadCandidates = useCallback(async () => {
    try {
      const res = await v4Api.listFetchCandidates({
        project_id: projectId || undefined,
        unassigned: !projectId && unassignedOnly ? true : undefined,
      });
      setCandidates(res.papers);
      setCandidateCounts(res.counts);
      setSelectedIds((prev) => {
        const valid = new Set(res.papers.map((p) => p.source_id));
        return prev.filter((id) => valid.has(id));
      });
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "加载可获取文献列表失败");
    } finally {
      setLoadingCandidates(false);
    }
  }, [projectId, unassignedOnly, onShowToast]);

  const loadJobs = useCallback(async () => {
    try {
      const res = await v4Api.listJobs(12);
      setJobs(res.jobs);
      setActiveJobId((prev) => {
        if (prev && res.jobs.some((j) => j.id === prev)) return prev;
        return res.jobs[0]?.id || null;
      });
      const runningIds = res.jobs
        .filter((j) => j.status === "running")
        .map((j) => j.id)
        .join(",");
      const completedSum = res.jobs.reduce((acc, j) => acc + (j.result?.completed || 0), 0);
      if (
        (prevRunningIdsRef.current && prevRunningIdsRef.current !== runningIds) ||
        (prevCompletedSumRef.current > 0 && completedSum > prevCompletedSumRef.current)
      ) {
        onLibraryChanged();
        void loadCandidates();
      }
      prevRunningIdsRef.current = runningIds;
      prevCompletedSumRef.current = completedSum;
    } catch {
      // ignore transient error during polling
    } finally {
      setLoadingJobs(false);
    }
  }, [loadCandidates, onLibraryChanged]);

  useEffect(() => {
    const id = window.setTimeout(() => {
      void loadCandidates();
      void loadJobs();
    }, 0);
    return () => window.clearTimeout(id);
  }, [loadCandidates, loadJobs]);

  const runningJob = useMemo(() => jobs.find((j) => j.status === "running") || null, [jobs]);
  const hasRunningJob = Boolean(runningJob);

  useEffect(() => {
    if (!hasRunningJob) return;
    const timer = window.setInterval(() => {
      void loadJobs();
    }, 1500);
    return () => window.clearInterval(timer);
  }, [hasRunningJob, loadJobs]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !deleteTarget && !batchDeleteOpen) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, deleteTarget, batchDeleteOpen]);

  const recommendedCount = candidateCounts.fresh + candidateCounts.transient;

  const bucketCandidates = useMemo(() => {
    return candidates.filter((p) => {
      if (bucketFilter === "recommended") return p.bucket !== "restricted";
      if (bucketFilter === "restricted") return p.bucket === "restricted";
      return true;
    });
  }, [candidates, bucketFilter]);

  const filteredCandidates = useMemo(() => {
    const needle = searchQ.trim().toLowerCase();
    if (!needle) return bucketCandidates;
    return bucketCandidates.filter((p) => {
      const host = extractHost(p.pdf_urls).toLowerCase();
      return (
        p.title.toLowerCase().includes(needle) ||
        (p.doi || "").toLowerCase().includes(needle) ||
        host.includes(needle) ||
        p.authors.some((a) => a.toLowerCase().includes(needle))
      );
    });
  }, [bucketCandidates, searchQ]);

  const bucketCandidateIdSet = useMemo(
    () => new Set(bucketCandidates.map((p) => p.source_id)),
    [bucketCandidates],
  );
  const activeSelectedIds = useMemo(
    () => selectedIds.filter((id) => bucketCandidateIdSet.has(id)),
    [selectedIds, bucketCandidateIdSet],
  );
  const selectedSet = useMemo(() => new Set(activeSelectedIds), [activeSelectedIds]);
  const visibleSelectedCount = useMemo(
    () => filteredCandidates.reduce((acc, p) => acc + (selectedSet.has(p.source_id) ? 1 : 0), 0),
    [filteredCandidates, selectedSet],
  );
  const allVisibleSelected = filteredCandidates.length > 0 && visibleSelectedCount === filteredCandidates.length;
  const someVisibleSelected = visibleSelectedCount > 0 && !allVisibleSelected;

  const visibleRecommendedIds = useMemo(
    () => filteredCandidates.filter((p) => p.bucket !== "restricted").map((p) => p.source_id),
    [filteredCandidates],
  );
  const visibleRestrictedIds = useMemo(
    () => filteredCandidates.filter((p) => p.bucket === "restricted").map((p) => p.source_id),
    [filteredCandidates],
  );

  const selectedRestrictedCount = useMemo(
    () =>
      bucketCandidates.reduce(
        (acc, p) => acc + (selectedSet.has(p.source_id) && p.bucket === "restricted" ? 1 : 0),
        0,
      ),
    [bucketCandidates, selectedSet],
  );

  const handleBucketFilterChange = (next: BucketFilter) => {
    if (next === bucketFilter) return;
    setBucketFilter(next);
    setSelectedIds([]);
    lastClickedIdRef.current = null;
  };

  const toggleSelect = (sid: string, shiftKey: boolean) => {
    if (shiftKey && lastClickedIdRef.current) {
      const anchorIdx = filteredCandidates.findIndex((p) => p.source_id === lastClickedIdRef.current);
      const curIdx = filteredCandidates.findIndex((p) => p.source_id === sid);
      if (anchorIdx !== -1 && curIdx !== -1) {
        const [start, end] = anchorIdx < curIdx ? [anchorIdx, curIdx] : [curIdx, anchorIdx];
        const rangeIds = filteredCandidates.slice(start, end + 1).map((p) => p.source_id);
        const shouldSelect = !selectedSet.has(sid);
        const next = new Set(activeSelectedIds);
        for (const id of rangeIds) {
          if (shouldSelect) next.add(id);
          else next.delete(id);
        }
        setSelectedIds(Array.from(next));
        lastClickedIdRef.current = sid;
        return;
      }
    }
    lastClickedIdRef.current = sid;
    setSelectedIds(
      selectedSet.has(sid) ? activeSelectedIds.filter((x) => x !== sid) : [...activeSelectedIds, sid],
    );
  };

  const toggleSelectAllVisible = () => {
    if (filteredCandidates.length === 0) return;
    if (allVisibleSelected) {
      const vis = new Set(filteredCandidates.map((p) => p.source_id));
      setSelectedIds(activeSelectedIds.filter((id) => !vis.has(id)));
    } else {
      const next = new Set(activeSelectedIds);
      for (const p of filteredCandidates) next.add(p.source_id);
      setSelectedIds(Array.from(next));
    }
  };

  const selectRecommendedOnly = () => {
    setSelectedIds(visibleRecommendedIds);
    lastClickedIdRef.current = null;
  };

  const selectRestrictedOnly = () => {
    setSelectedIds(visibleRestrictedIds);
    lastClickedIdRef.current = null;
  };

  const confirmDeleteSinglePaper = async () => {
    if (!deleteTarget || deleting) return;
    const target = deleteTarget;
    setDeleting(true);
    try {
      await v4Api.deletePaper(target.source_id);
      setSelectedIds((prev) => prev.filter((id) => id !== target.source_id));
      setDeleteTarget(null);
      onPapersDeleted?.([target.source_id]);
      await Promise.all([loadCandidates(), loadJobs()]);
      onLibraryChanged();
      onShowToast("已删除文献");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "删除文献失败");
    } finally {
      setDeleting(false);
    }
  };

  const confirmBatchDeletePapers = async () => {
    if (activeSelectedIds.length === 0 || deleting) return;
    const targetIds = [...activeSelectedIds];
    setDeleting(true);
    try {
      const res = await v4Api.batchDeletePapers(targetIds);
      const removedIds = [...res.deleted, ...res.pending_cleanup];
      const removedSet = new Set(removedIds);
      setSelectedIds((prev) => prev.filter((id) => !removedSet.has(id)));
      setBatchDeleteOpen(false);
      if (removedIds.length > 0) onPapersDeleted?.(removedIds);
      await Promise.all([loadCandidates(), loadJobs()]);
      onLibraryChanged();
      onShowToast(
        res.failed.length > 0
          ? `已删除 ${removedIds.length} 篇（${res.failed.length} 篇失败）`
          : `已删除 ${removedIds.length} 篇文献`,
      );
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "批量删除失败");
    } finally {
      setDeleting(false);
    }
  };

  const startFetchForIds = async (paperIds: string[]) => {
    if (paperIds.length === 0 || submitting) return;
    setSubmitting(true);
    try {
      const res = await v4Api.batchFetchPdfs({
        paper_ids: paperIds,
        project_id: projectId,
      });
      if (res.submitted === 0) {
        onShowToast("所选文献暂无可自动下载的开放链接，可通过「原文」手动下载后补传");
        return;
      }
      setSelectedIds([]);
      if (res.job?.id) {
        setActiveJobId(res.job.id);
      }
      setItemFilter("all");
      setTab("progress");
      await loadJobs();
      onLibraryChanged();
      onShowToast(`已开始获取 ${res.submitted} 篇 PDF`);
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "提交获取任务失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleAttachInlinePdf = async (sid: string, file: File) => {
    setAttachingSid(sid);
    try {
      await v4Api.attachFulltext(sid, file);
      await v4Api.fastIndexPaper(sid).catch(() => {});
      await Promise.all([loadCandidates(), loadJobs()]);
      onLibraryChanged();
      onShowToast("已补传 PDF，正在自动建索引");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "补传失败");
    } finally {
      setAttachingSid(null);
    }
  };

  const handleCancelJob = async (jobId: string) => {
    if (cancellingJobId) return;
    setCancellingJobId(jobId);
    try {
      await v4Api.cancelJob(jobId);
      await loadJobs();
      onShowToast("已请求停止，当前篇处理完后将停止剩余队列");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "停止任务失败");
    } finally {
      setCancellingJobId(null);
    }
  };

  const handleDeleteJob = async (jobId: string) => {
    try {
      await v4Api.deleteJob(jobId);
      await loadJobs();
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "清理记录失败");
    }
  };

  const activeJob = useMemo(
    () => jobs.find((j) => j.id === activeJobId) || jobs[0] || null,
    [jobs, activeJobId],
  );

  const activeJobItems: BackgroundJobItem[] = useMemo(
    () => activeJob?.result?.items || [],
    [activeJob],
  );

  const activeJobStats = useMemo(() => {
    const total = activeJob?.result?.total || activeJobItems.length;
    let done = 0;
    let failed = 0;
    let running = 0;
    let pending = 0;
    let cancelled = 0;
    for (const it of activeJobItems) {
      if (it.status === "done" || it.has_local_file) done += 1;
      else if (it.status === "running") running += 1;
      else if (it.status === "pending") pending += 1;
      else if (it.status === "cancelled" || it.status === "interrupted") cancelled += 1;
      else failed += 1;
    }
    const completed = activeJob?.result?.completed ?? done + failed;
    const pct = total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : 0;
    return { total, completed, done, failed, running, pending, cancelled, pct };
  }, [activeJob, activeJobItems]);

  const retryableJobItemIds = useMemo(
    () =>
      activeJobItems
        .filter(
          (it) =>
            it.in_library !== false &&
            !it.has_local_file &&
            it.status !== "running" &&
            it.status !== "pending" &&
            (it.pdf_urls?.length ?? 0) > 0,
        )
        .map((it) => it.source_id),
    [activeJobItems],
  );

  const filteredJobItems = useMemo(() => {
    return activeJobItems.filter((it) => {
      const effectiveDone = it.status === "done" || Boolean(it.has_local_file);
      if (itemFilter === "active") return it.status === "running" || it.status === "pending";
      if (itemFilter === "done") return effectiveDone;
      if (itemFilter === "failed") return !effectiveDone && it.status !== "running" && it.status !== "pending";
      return true;
    });
  }, [activeJobItems, itemFilter]);

  const scopeText = projectName ? projectName : unassignedOnly ? "未归课题" : "全部文献";

  return (
    <>
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 backdrop-blur-[1px] p-4"
        onClick={onClose}
      >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="PDF 获取中心"
        className="w-full max-w-4xl h-[82vh] max-h-[760px] rounded-2xl v4-float v4-fade-in flex flex-col overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* 顶栏：标题 + 双标签切换 + 关闭 */}
        <header
          className="px-5 py-3.5 border-b flex flex-wrap items-center justify-between gap-3 shrink-0"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <div className="flex items-center gap-2.5 min-w-0">
            <h2 className="text-sm font-semibold tracking-tight">PDF 获取中心</h2>
            <span
              className="text-[11px] px-2 py-0.5 rounded-md truncate max-w-[180px]"
              style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
            >
              {scopeText}
            </span>
          </div>

          <div className="flex items-center gap-2.5">
            <div className="pd-seg-wrap">
              <button
                type="button"
                onClick={() => setTab("select")}
                className={`pd-seg-btn inline-flex items-center gap-1 ${tab === "select" ? "is-active" : ""}`}
              >
                <span>可获取列表</span>
                <span className="text-[11px] opacity-60 tabular-nums">{candidateCounts.total}</span>
              </button>
              <button
                type="button"
                onClick={() => setTab("progress")}
                className={`pd-seg-btn inline-flex items-center gap-1.5 ${tab === "progress" ? "is-active" : ""}`}
              >
                {runningJob && (
                  <Loader2 className="w-3 h-3 animate-spin" style={{ color: "var(--accent)" }} />
                )}
                <span>获取进度</span>
                {runningJob && (
                  <span className="text-[11px] tabular-nums" style={{ color: "var(--accent)" }}>
                    {runningJob.result?.completed || 0}/{runningJob.result?.total || 0}
                  </span>
                )}
              </button>
            </div>

            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg pd-row-hover cursor-pointer"
              style={{ color: "var(--ink-secondary)" }}
              aria-label="关闭"
              title={runningJob ? "关闭窗口（后台仍会继续获取）" : "关闭"}
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </header>

        {/* 标签 1：自主挑选可自动获取 PDF 的文献 */}
        {tab === "select" ? (
          <>
            <div
              className="px-5 py-3 border-b space-y-2.5 shrink-0"
              style={{ borderColor: "var(--border-subtle)" }}
            >
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex flex-wrap items-center gap-1.5">
                  {(
                    [
                      { key: "all", label: "全部可获取", count: candidateCounts.total },
                      { key: "recommended", label: "建议尝试", count: recommendedCount },
                      { key: "restricted", label: "上次受限/非 PDF", count: candidateCounts.restricted },
                    ] as const
                  ).map((f) => {
                    const active = bucketFilter === f.key;
                    return (
                      <button
                        key={f.key}
                        type="button"
                        onClick={() => handleBucketFilterChange(f.key)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover transition-colors"
                        style={{
                          borderColor: active ? "var(--border-strong)" : "var(--border-subtle)",
                          background: active ? "var(--bg-active)" : "transparent",
                          color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
                        }}
                      >
                        <span>{f.label}</span>
                        <span className="text-[11px] opacity-65 tabular-nums">{f.count}</span>
                      </button>
                    );
                  })}
                </div>

                <div
                  className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg border w-56"
                  style={{ background: "var(--bg-canvas)", borderColor: "var(--border-subtle)" }}
                >
                  <Search className="w-3.5 h-3.5 shrink-0" style={{ color: "var(--ink-muted)" }} />
                  <input
                    value={searchQ}
                    onChange={(e) => setSearchQ(e.target.value)}
                    placeholder="筛选标题、作者或域名…"
                    className="w-full bg-transparent text-xs outline-none"
                  />
                  {searchQ && (
                    <button
                      type="button"
                      onClick={() => setSearchQ("")}
                      className="opacity-55 hover:opacity-100 cursor-pointer"
                      aria-label="清空"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={toggleSelectAllVisible}
                    disabled={filteredCandidates.length === 0}
                    className="inline-flex items-center gap-2 px-1.5 py-1 rounded-lg pd-row-hover cursor-pointer disabled:opacity-40"
                    style={{ color: "var(--ink-secondary)" }}
                  >
                    <span
                      className="w-4 h-4 rounded-[5px] border flex items-center justify-center transition-colors"
                      style={{
                        borderColor:
                          allVisibleSelected || someVisibleSelected
                            ? "var(--btn-primary)"
                            : "var(--border-strong)",
                        background:
                          allVisibleSelected || someVisibleSelected
                            ? "var(--btn-primary)"
                            : "var(--bg-surface)",
                        color:
                          allVisibleSelected || someVisibleSelected
                            ? "var(--btn-primary-ink)"
                            : "transparent",
                      }}
                    >
                      {allVisibleSelected ? (
                        <Check className="w-3 h-3 stroke-[2.5]" />
                      ) : someVisibleSelected ? (
                        <Minus className="w-3 h-3 stroke-[2.5]" />
                      ) : null}
                    </span>
                    <span>{allVisibleSelected ? "取消全选当前" : `全选当前 (${filteredCandidates.length})`}</span>
                  </button>

                  {bucketFilter === "all" && visibleRecommendedIds.length > 0 && (
                    <button
                      type="button"
                      onClick={selectRecommendedOnly}
                      className="px-2 py-1 rounded-lg pd-row-hover cursor-pointer"
                      style={{ color: "var(--accent)" }}
                    >
                      仅选建议尝试 ({visibleRecommendedIds.length})
                    </button>
                  )}

                  {bucketFilter === "all" && visibleRestrictedIds.length > 0 && (
                    <button
                      type="button"
                      onClick={selectRestrictedOnly}
                      className="px-2 py-1 rounded-lg pd-row-hover cursor-pointer"
                      style={{ color: "var(--ink-secondary)" }}
                      title="一键勾选上次被拒或返回非 PDF 的文献，便于统一清理或手动核查"
                    >
                      仅选受限 ({visibleRestrictedIds.length})
                    </button>
                  )}

                  {activeSelectedIds.length > 0 && (
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedIds([]);
                        lastClickedIdRef.current = null;
                      }}
                      className="px-2 py-1 rounded-lg pd-row-hover cursor-pointer"
                      style={{ color: "var(--ink-muted)" }}
                    >
                      清空已选
                    </button>
                  )}
                </div>

                <span className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                  按住 Shift 可连续勾选 · 需订阅文献可直接点「原文」下载后补传
                </span>
              </div>
            </div>

            {/* 候选文献列表 */}
            <div className="flex-1 overflow-y-auto px-3 py-2 space-y-0.5">
              {loadingCandidates ? (
                <div className="py-16 flex items-center justify-center gap-2 text-xs" style={{ color: "var(--ink-muted)" }}>
                  <Loader2 className="w-4 h-4 animate-spin" />
                  正在加载可获取列表…
                </div>
              ) : filteredCandidates.length === 0 ? (
                <div className="py-16 text-center space-y-1.5 text-xs" style={{ color: "var(--ink-muted)" }}>
                  <div className="text-sm font-medium" style={{ color: "var(--ink-secondary)" }}>
                    {candidates.length === 0 ? "当前范围内暂无待获取的开放链接文献" : "当前筛选条件下暂无文献"}
                  </div>
                  <div>其余仅摘要文献可在列表右侧点击「原文」前往官方页面下载后补传。</div>
                </div>
              ) : (
                filteredCandidates.map((p) => {
                  const checked = selectedSet.has(p.source_id);
                  const host = extractHost(p.pdf_urls);
                  const badge = candidateReasonBadge(p);
                  const officialLink = getPaperOfficialLink(p);
                  const busy = attachingSid === p.source_id;
                  const authorsText =
                    p.authors.length > 0
                      ? p.authors.slice(0, 2).join(", ") + (p.authors.length > 2 ? " et al." : "")
                      : "";

                  return (
                    <div
                      key={p.source_id}
                      className="group flex items-stretch rounded-xl pd-row-hover transition-colors"
                      style={{ background: checked ? "var(--bg-active)" : undefined }}
                    >
                      <button
                        type="button"
                        onClick={(e) => toggleSelect(p.source_id, e.shiftKey)}
                        aria-label={checked ? `取消选择 ${p.title}` : `选择 ${p.title}`}
                        aria-pressed={checked}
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

                      <div
                        onClick={(e) => toggleSelect(p.source_id, e.shiftKey)}
                        className="flex-1 min-w-0 py-2.5 pr-2 cursor-pointer"
                      >
                        <div className="text-[13px] font-medium truncate leading-snug" title={p.title}>
                          {p.title}
                        </div>
                        <div
                          className="text-[11.5px] mt-0.5 flex flex-wrap items-center gap-1.5"
                          style={{ color: "var(--ink-muted)" }}
                        >
                          {authorsText && <span className="truncate max-w-[200px]">{authorsText}</span>}
                          {p.year && <span>· {p.year}</span>}
                          {typeof p.citations === "number" && p.citations > 0 && (
                            <span className="tabular-nums">· {p.citations} 引用</span>
                          )}
                          {host && (
                            <span
                              className="px-1.5 py-0.2 rounded text-[10.5px]"
                              style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
                            >
                              {host}
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-1.5 pr-3 shrink-0">
                        <span
                          className="text-[11px] px-2 py-0.5 rounded-md shrink-0"
                          style={{ background: badge.bg, color: badge.color }}
                          title={p.error || p.manual_reason || undefined}
                        >
                          {badge.label}
                        </span>

                        {officialLink && (
                          <a
                            href={officialLink.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            onClick={(e) => e.stopPropagation()}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] pd-row-hover"
                            style={{
                              background: "var(--bg-surface)",
                              borderColor: "var(--border-subtle)",
                              color: "var(--accent)",
                            }}
                            title={`打开${officialLink.label}手动下载`}
                          >
                            <ExternalLink className="w-3 h-3" />
                            原文
                          </a>
                        )}

                        <label
                          onClick={(e) => e.stopPropagation()}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] cursor-pointer pd-row-hover"
                          style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                          title="上传已下载的本地 PDF"
                        >
                          {busy ? <Loader2 className="w-3 h-3 animate-spin" /> : <Upload className="w-3 h-3" />}
                          补传
                          <input
                            type="file"
                            accept=".pdf"
                            className="hidden"
                            onChange={(e) => {
                              const f = e.target.files?.[0];
                              if (f) void handleAttachInlinePdf(p.source_id, f);
                              e.target.value = "";
                            }}
                          />
                        </label>

                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setDeleteTarget({ source_id: p.source_id, title: p.title });
                          }}
                          className="p-1.5 rounded-lg text-rose-500 opacity-50 group-hover:opacity-100 hover:bg-rose-500/10 cursor-pointer transition-opacity"
                          title="从文献库删除这篇论文"
                          aria-label={`删除文献 ${p.title}`}
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>
                  );
                })
              )}
            </div>

            {/* 底栏：确认开始获取所选论文 */}
            <footer
              className="px-5 py-3 border-t flex flex-wrap items-center justify-between gap-3 shrink-0 text-xs"
              style={{ borderColor: "var(--border-subtle)", background: "var(--bg-surface)" }}
            >
              <div className="flex flex-wrap items-center gap-2" style={{ color: "var(--ink-secondary)" }}>
                <span>
                  已选 <strong className="tabular-nums">{activeSelectedIds.length}</strong> 篇
                </span>
                {selectedRestrictedCount > 0 && (
                  <span className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                    （含 {selectedRestrictedCount} 篇上次受限/非 PDF，若仍无法自动下载可在进度页点「原文」补传）
                  </span>
                )}
              </div>

              <div className="flex items-center gap-2">
                {activeSelectedIds.length > 0 && (
                  <button
                    type="button"
                    disabled={deleting || submitting}
                    onClick={() => setBatchDeleteOpen(true)}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 cursor-pointer disabled:opacity-45"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    删除所选 ({activeSelectedIds.length})
                  </button>
                )}
                <button
                  type="button"
                  onClick={onClose}
                  className="px-3 py-1.5 rounded-xl border cursor-pointer pd-row-hover"
                  style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
                >
                  关闭
                </button>
                <button
                  type="button"
                  disabled={activeSelectedIds.length === 0 || submitting || deleting}
                  onClick={() => void startFetchForIds(activeSelectedIds)}
                  className="pd-btn-primary inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl font-medium disabled:opacity-45"
                >
                  {submitting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
                  开始获取所选 PDF ({activeSelectedIds.length})
                </button>
              </div>
            </footer>
          </>
        ) : (
          /* 标签 2：实时逐篇获取进度与历史记录 */
          <>
            {jobs.length > 1 && (
              <div
                className="px-5 py-2.5 border-b flex items-center gap-1.5 overflow-x-auto shrink-0 text-xs"
                style={{ borderColor: "var(--border-subtle)" }}
              >
                {jobs.map((j) => {
                  const active = j.id === activeJob?.id;
                  const jTotal = j.result?.total || j.result?.items?.length || 0;
                  const jDone = j.result?.completed || 0;
                  const st = jobStatusMeta(j);
                  return (
                    <div
                      key={j.id}
                      onClick={() => setActiveJobId(j.id)}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border cursor-pointer shrink-0 pd-row-hover"
                      style={{
                        borderColor: active ? "var(--border-strong)" : "var(--border-subtle)",
                        background: active ? "var(--bg-active)" : "transparent",
                      }}
                    >
                      {j.status === "running" && (
                        <Loader2 className="w-3 h-3 animate-spin" style={{ color: "var(--accent)" }} />
                      )}
                      <span className="tabular-nums">
                        {formatJobTimestamp(j.started_at) || "任务"} · {jDone}/{jTotal}
                      </span>
                      <span
                        className="text-[10px] px-1.5 py-0.2 rounded"
                        style={{ background: st.bg, color: st.color }}
                      >
                        {st.label}
                      </span>
                      {j.status !== "running" && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleDeleteJob(j.id);
                          }}
                          className="p-0.5 rounded opacity-45 hover:opacity-100 hover:text-rose-500 cursor-pointer"
                          title="清理该条记录"
                          aria-label="清理记录"
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {loadingJobs && !activeJob ? (
              <div className="flex-1 flex items-center justify-center gap-2 text-xs" style={{ color: "var(--ink-muted)" }}>
                <Loader2 className="w-4 h-4 animate-spin" />
                正在加载获取进度…
              </div>
            ) : !activeJob ? (
              <div className="flex-1 flex flex-col items-center justify-center gap-3 text-xs" style={{ color: "var(--ink-muted)" }}>
                <div className="text-sm font-medium" style={{ color: "var(--ink-secondary)" }}>
                  暂无 PDF 获取任务记录
                </div>
                <button
                  type="button"
                  onClick={() => setTab("select")}
                  className="pd-btn-primary inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl font-medium"
                >
                  <Download className="w-3.5 h-3.5" />
                  去选择需要获取的论文
                </button>
              </div>
            ) : (
              <>
                {/* 当前任务总览与进度条 */}
                <div
                  className="px-5 py-3.5 border-b space-y-2.5 shrink-0"
                  style={{ borderColor: "var(--border-subtle)" }}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      {(() => {
                        const st = jobStatusMeta(activeJob);
                        return (
                          <span
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-medium"
                            style={{ background: st.bg, color: st.color }}
                          >
                            {activeJob.status === "running" && <Loader2 className="w-3 h-3 animate-spin" />}
                            {st.label}
                          </span>
                        );
                      })()}
                      <span className="tabular-nums font-medium">
                        进度 {activeJobStats.completed} / {activeJobStats.total}（{activeJobStats.pct}%）
                      </span>
                      <span className="tabular-nums" style={{ color: "#059669" }}>
                        已获取 {activeJobStats.done}
                      </span>
                      {activeJobStats.failed > 0 && (
                        <span className="tabular-nums" style={{ color: "#b45309" }}>
                          未获取到 {activeJobStats.failed}
                        </span>
                      )}
                      {activeJobStats.cancelled > 0 && (
                        <span className="tabular-nums" style={{ color: "var(--ink-muted)" }}>
                          已停止 {activeJobStats.cancelled}
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      {activeJob.status === "running" ? (
                        <button
                          type="button"
                          disabled={Boolean(activeJob.result?.cancel_requested) || cancellingJobId === activeJob.id}
                          onClick={() => void handleCancelJob(activeJob.id)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 cursor-pointer disabled:opacity-50"
                        >
                          <Square className="w-3 h-3 fill-current" />
                          {activeJob.result?.cancel_requested ? "正在停止…" : "停止剩余任务"}
                        </button>
                      ) : (
                        <>
                          {retryableJobItemIds.length > 0 && (
                            <button
                              type="button"
                              disabled={submitting}
                              onClick={() => void startFetchForIds(retryableJobItemIds)}
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover disabled:opacity-50"
                              style={{
                                borderColor: "var(--border-strong)",
                                color: "var(--accent)",
                                background: "var(--bg-surface)",
                              }}
                            >
                              <RefreshCw className="w-3 h-3" />
                              重试未成功项 ({retryableJobItemIds.length})
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => void handleDeleteJob(activeJob.id)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg pd-row-hover cursor-pointer"
                            style={{ color: "var(--ink-muted)" }}
                            title="清理此条任务记录"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                            清理
                          </button>
                        </>
                      )}
                    </div>
                  </div>

                  {/* 进度条 */}
                  <div className="w-full h-1.5 rounded-full overflow-hidden" style={{ background: "var(--bg-subtle)" }}>
                    <div
                      className="h-full rounded-full transition-[width] duration-300"
                      style={{
                        width: `${activeJobStats.pct}%`,
                        background:
                          activeJob.status === "done" && activeJobStats.failed === 0
                            ? "#10b981"
                            : "var(--accent)",
                      }}
                    />
                  </div>

                  {/* 逐篇状态筛选 */}
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs pt-0.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {(
                        [
                          { key: "all", label: "全部", count: activeJobItems.length },
                          {
                            key: "active",
                            label: "进行中与等待",
                            count: activeJobStats.running + activeJobStats.pending,
                          },
                          { key: "done", label: "已获取 PDF", count: activeJobStats.done },
                          {
                            key: "failed",
                            label: "未获取到",
                            count: activeJobStats.failed + activeJobStats.cancelled,
                          },
                        ] as const
                      ).map((f) => {
                        const active = itemFilter === f.key;
                        return (
                          <button
                            key={f.key}
                            type="button"
                            onClick={() => setItemFilter(f.key)}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md cursor-pointer pd-row-hover"
                            style={{
                              background: active ? "var(--bg-active)" : undefined,
                              color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
                            }}
                          >
                            <span>{f.label}</span>
                            <span className="text-[11px] opacity-60 tabular-nums">{f.count}</span>
                          </button>
                        );
                      })}
                    </div>

                    {activeJob.status === "running" && (
                      <span className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                        关闭弹窗后后台仍会继续，可在左下角随时回到进度页
                      </span>
                    )}
                  </div>
                </div>

                {/* 逐篇进度清单 */}
                <div className="flex-1 overflow-y-auto px-4 py-2 space-y-1">
                  {filteredJobItems.length === 0 ? (
                    <div className="py-14 text-center text-xs" style={{ color: "var(--ink-muted)" }}>
                      当前状态下暂无文献
                    </div>
                  ) : (
                    filteredJobItems.map((it) => {
                      const hasFile = Boolean(it.has_local_file);
                      const isDone = it.status === "done" || hasFile;
                      const isRunning = it.status === "running";
                      const isPending = it.status === "pending";
                      const isStopped = it.status === "cancelled" || it.status === "interrupted";
                      const officialLink = getPaperOfficialLink({
                        source: "",
                        source_id: it.source_id,
                        doi: it.doi,
                        landing_page: it.landing_page,
                        pdf_urls: it.pdf_urls,
                      });
                      const busy = attachingSid === it.source_id;

                      return (
                        <div
                          key={it.source_id}
                          className="flex items-center gap-3 px-3 py-2.5 rounded-xl border transition-colors"
                          style={{
                            borderColor: isRunning ? "var(--border-strong)" : "transparent",
                            background: isRunning ? "var(--bg-subtle)" : undefined,
                          }}
                        >
                          <div className="shrink-0">
                            {isRunning ? (
                              <Loader2 className="w-4 h-4 animate-spin" style={{ color: "var(--accent)" }} />
                            ) : isDone ? (
                              <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                            ) : isPending ? (
                              <Clock className="w-4 h-4 opacity-40" />
                            ) : isStopped ? (
                              <PauseCircle className="w-4 h-4 opacity-50" />
                            ) : (
                              <AlertCircle className="w-4 h-4 text-amber-500" />
                            )}
                          </div>

                          <div className="min-w-0 flex-1">
                            <div className="text-[13px] font-medium truncate leading-snug" title={it.title || it.source_id}>
                              {it.title || it.source_id}
                            </div>
                            <div
                              className="text-[11.5px] mt-0.5 flex flex-wrap items-center gap-2 truncate"
                              style={{ color: isRunning ? "var(--accent)" : "var(--ink-muted)" }}
                              title={it.detail || ""}
                            >
                              <span className="truncate">
                                {hasFile && it.status !== "done"
                                  ? "已手动补传本地 PDF"
                                  : it.detail || (isPending ? "等待排队" : "")}
                              </span>
                              {typeof it.elapsed_ms === "number" && it.elapsed_ms > 0 && (
                                <span className="tabular-nums shrink-0 opacity-75">
                                  {(it.elapsed_ms / 1000).toFixed(1)}s
                                </span>
                              )}
                            </div>
                          </div>

                          <div className="flex items-center gap-1.5 shrink-0">
                            {it.in_library === false ? (
                              <span
                                className="text-[11px] px-2 py-0.5 rounded-md"
                                style={{ background: "var(--bg-subtle)", color: "var(--ink-muted)" }}
                              >
                                已删除
                              </span>
                            ) : hasFile ? (
                              onOpenReader ? (
                                <button
                                  type="button"
                                  onClick={() => {
                                    onClose();
                                    onOpenReader({
                                      paperId: it.source_id,
                                      page: 1,
                                      projectId,
                                      paperTitle: it.title || it.source_id,
                                      hasLocalPdf: true,
                                      nonce: Date.now(),
                                    });
                                  }}
                                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-[11px] cursor-pointer pd-row-hover"
                                  style={{
                                    borderColor: "var(--border-subtle)",
                                    color: "#059669",
                                    background: "rgba(16, 185, 129, 0.08)",
                                  }}
                                >
                                  <BookOpen className="w-3 h-3" />
                                  阅读 PDF
                                </button>
                              ) : (
                                <span
                                  className="text-[11px] px-2 py-0.5 rounded-md"
                                  style={{ background: "rgba(16, 185, 129, 0.12)", color: "#059669" }}
                                >
                                  已获取
                                </span>
                              )
                            ) : (
                              <>
                                {officialLink && (
                                  <a
                                    href={officialLink.url}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] pd-row-hover"
                                    style={{
                                      background: "var(--bg-surface)",
                                      borderColor: "var(--border-subtle)",
                                      color: "var(--accent)",
                                    }}
                                    title={`打开${officialLink.label}手动下载`}
                                  >
                                    <ExternalLink className="w-3 h-3" />
                                    原文
                                  </a>
                                )}
                                <label
                                  className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] cursor-pointer pd-row-hover"
                                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                                  title="手动下载后上传补全此文献"
                                >
                                  {busy ? <Loader2 className="w-3 h-3 animate-spin" /> : <Upload className="w-3 h-3" />}
                                  补传
                                  <input
                                    type="file"
                                    accept=".pdf"
                                    className="hidden"
                                    onChange={(e) => {
                                      const f = e.target.files?.[0];
                                      if (f) void handleAttachInlinePdf(it.source_id, f);
                                      e.target.value = "";
                                    }}
                                  />
                                </label>
                                {!isRunning && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setDeleteTarget({ source_id: it.source_id, title: it.title || it.source_id })
                                    }
                                    className="p-1.5 rounded-lg text-rose-500 opacity-55 hover:opacity-100 hover:bg-rose-500/10 cursor-pointer transition-opacity"
                                    title="从文献库删除这篇论文"
                                    aria-label={`删除文献 ${it.title || it.source_id}`}
                                  >
                                    <Trash2 className="w-3.5 h-3.5" />
                                  </button>
                                )}
                              </>
                            )}
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              </>
            )}
          </>
        )}
      </div>
    </div>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="删除文献"
        description={`确认删除《${deleteTarget?.title || ""}》吗？`}
        hint="将同时清理本地文件、课题关联与检索索引，删除后无法恢复。"
        confirmLabel="确认删除"
        busy={deleting}
        onConfirm={confirmDeleteSinglePaper}
        onCancel={() => setDeleteTarget(null)}
      />

      <ConfirmDialog
        open={batchDeleteOpen}
        title="批量删除文献"
        description={`确认永久删除已选中的 ${activeSelectedIds.length} 篇文献吗？`}
        hint="将同时清理本地文件、课题关联与检索索引，删除后无法恢复。"
        confirmLabel={`删除 ${activeSelectedIds.length} 篇`}
        busy={deleting}
        onConfirm={confirmBatchDeletePapers}
        onCancel={() => setBatchDeleteOpen(false)}
      />
    </>
  );
}

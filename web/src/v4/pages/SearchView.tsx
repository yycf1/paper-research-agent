import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronUp,
  Compass,
  ExternalLink,
  Filter,
  Flame,
  Loader2,
  Minus,
  Plus,
  Search,
  SlidersHorizontal,
  Sparkles,
  Square,
  X,
  Zap,
} from "lucide-react";
import { v4Api } from "../api";
import { ACADEMIC_PORTAL_GROUPS, buildPortalUrl } from "../academicPortals";
import { ExpiredModelBanner, ModelSwitcherDropdown } from "../components/ModelSwitcher";
import { getPaperOfficialLink } from "../paperLinks";
import type {
  DiscoverFieldKey,
  DiscoverMode,
  DiscoverSortKey,
  DiscoveryCandidate,
  DiscoverySourceStatus,
  FavoriteModel,
  ModelErrorInfo,
  ProjectSummary,
  SettingsData,
} from "../types";

const SOURCE_OPTIONS: Array<{
  key: keyof SettingsData["sources"];
  label: string;
  desc: string;
}> = [
  { key: "openalex", label: "OpenAlex", desc: "开放学术图谱（含中文期刊与近年被引）" },
  { key: "semanticscholar", label: "Semantic Scholar", desc: "全学科检索，含高影响力引用与 OA PDF" },
  { key: "crossref", label: "Crossref", desc: "DOI 期刊与会议题录（含中文期刊）" },
  { key: "dblp", label: "DBLP", desc: "计算机领域会议与期刊题录" },
  { key: "arxiv", label: "arXiv", desc: "预印本库（提供 PDF）" },
  { key: "huggingface", label: "HF Papers", desc: "AI 领域近期论文（含社区点赞与 arXiv PDF）" },
  { key: "europepmc", label: "Europe PMC", desc: "生物医学与生命科学文献库" },
  { key: "core", label: "CORE", desc: "开放获取 PDF 文献库（建议配置 API Key）" },
];

const SOURCE_LABEL_MAP: Record<string, string> = Object.fromEntries(
  SOURCE_OPTIONS.map((s) => [s.key, s.label]),
);

const SORT_OPTIONS: Array<{ value: DiscoverSortKey; label: string; aiOnly?: boolean }> = [
  { value: "relevance", label: "综合相关" },
  { value: "citations", label: "引用数" },
  { value: "hot", label: "近期热度" },
  { value: "newest", label: "发表时间" },
  { value: "pdf_first", label: "有 PDF 优先" },
  { value: "ai_score", label: "AI 评分", aiOnly: true },
];

const PER_SOURCE_OPTIONS = [15, 25, 40] as const;

function sortCandidatesClient(items: DiscoveryCandidate[], sort: DiscoverSortKey): DiscoveryCandidate[] {
  const arr = [...items];
  if (sort === "citations") {
    return arr.sort(
      (a, b) =>
        (b.citations ?? -1) - (a.citations ?? -1) ||
        (b.hot_score ?? 0) - (a.hot_score ?? 0) ||
        (b.year ?? 0) - (a.year ?? 0),
    );
  }
  if (sort === "hot") {
    return arr.sort(
      (a, b) =>
        (b.hot_score ?? 0) - (a.hot_score ?? 0) ||
        (b.citations ?? -1) - (a.citations ?? -1) ||
        (b.year ?? 0) - (a.year ?? 0),
    );
  }
  if (sort === "newest") {
    return arr.sort(
      (a, b) =>
        (b.year ?? 0) - (a.year ?? 0) ||
        (b.hot_score ?? 0) - (a.hot_score ?? 0) ||
        (b.citations ?? -1) - (a.citations ?? -1),
    );
  }
  if (sort === "pdf_first") {
    return arr.sort(
      (a, b) =>
        (b.has_pdf ? 1 : 0) - (a.has_pdf ? 1 : 0) ||
        (b.citations ?? -1) - (a.citations ?? -1),
    );
  }
  if (sort === "ai_score") {
    return arr.sort(
      (a, b) =>
        (b.ai_scored ? 1 : 0) - (a.ai_scored ? 1 : 0) ||
        (b.score ?? 0) - (a.score ?? 0) ||
        (b.hot_score ?? 0) - (a.hot_score ?? 0),
    );
  }
  return arr;
}

function mergeCandidatesAppend(
  prev: DiscoveryCandidate[],
  incoming: DiscoveryCandidate[],
): DiscoveryCandidate[] {
  const byId = new Map<string, DiscoveryCandidate>();
  const byDoi = new Map<string, string>();
  const out: DiscoveryCandidate[] = [];
  for (const item of prev) {
    byId.set(item.source_id, item);
    if (item.doi) byDoi.set(item.doi.toLowerCase(), item.source_id);
    out.push(item);
  }
  for (const item of incoming) {
    const doiKey = item.doi ? item.doi.toLowerCase() : "";
    const existingId = byId.has(item.source_id)
      ? item.source_id
      : doiKey && byDoi.has(doiKey)
        ? byDoi.get(doiKey)!
        : null;
    if (!existingId) {
      byId.set(item.source_id, item);
      if (doiKey) byDoi.set(doiKey, item.source_id);
      out.push(item);
    }
  }
  return out;
}

function hotnessBadgeText(c: DiscoveryCandidate): string | null {
  if ((c.upvotes ?? 0) > 0) return `点赞 ${c.upvotes}`;
  if ((c.influential_citations ?? 0) > 0) return `高影响被引 ${c.influential_citations}`;
  if ((c.recent_citations ?? 0) > 0) return `近两年被引 ${c.recent_citations}`;
  if ((c.citation_velocity ?? 0) >= 5) return `年均被引 ${c.citation_velocity}`;
  return null;
}

export default function SearchView({
  projects,
  defaultProjectId,
  settingsSources,
  activeModel,
  models,
  visible = true,
  onSearchingChange,
  onResultCountChange,
  onSwitchModel,
  onOpenSettings,
  onIngested,
  onShowToast,
}: {
  projects: ProjectSummary[];
  defaultProjectId: string | null;
  settingsSources?: SettingsData["sources"] | null;
  activeModel: string;
  models: FavoriteModel[];
  visible?: boolean;
  onSearchingChange?: (busy: boolean) => void;
  onResultCountChange?: (count: number) => void;
  onSwitchModel: (modelId: string) => Promise<void> | void;
  onOpenSettings: () => void;
  onIngested: () => void;
  onShowToast: (msg: string) => void;
}) {
  // 查询参数状态
  const [mode, setMode] = useState<DiscoverMode>("fast");
  const [query, setQuery] = useState("");
  const [yearFrom, setYearFrom] = useState("");
  const [yearTo, setYearTo] = useState("");
  const [author, setAuthor] = useState("");
  const [field, setField] = useState<DiscoverFieldKey>("all");
  const [sort, setSort] = useState<DiscoverSortKey>("relevance");
  const [perSource, setPerSource] = useState<number>(25);
  const [oaOnly, setOaOnly] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [targetProjectId, setTargetProjectId] = useState<string>(defaultProjectId || "");
  const userPickedProjectRef = useRef(false);
  const [autoDownloadPdf, setAutoDownloadPdf] = useState(true);
  const [selectedSources, setSelectedSources] = useState<string[]>([
    "openalex",
    "semanticscholar",
    "crossref",
    "dblp",
    "arxiv",
    "huggingface",
    "europepmc",
  ]);
  const userTouchedSourcesRef = useRef(false);

  // 搜索过程与结果状态
  const [searching, setSearching] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [aiScoring, setAiScoring] = useState(false);
  const [hasSearched, setHasSearched] = useState(false);
  const [lastExecutedQuery, setLastExecutedQuery] = useState("");
  const [currentPage, setCurrentPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [statusLine, setStatusLine] = useState("");
  const [aiQueries, setAiQueries] = useState<string[]>([]);
  const [aiFocus, setAiFocus] = useState("");
  const [sourceStatus, setSourceStatus] = useState<Record<string, DiscoverySourceStatus>>({});
  const [candidates, setCandidates] = useState<DiscoveryCandidate[]>([]);
  const [addedIds, setAddedIds] = useState<Record<string, boolean>>({});
  const [addingId, setAddingId] = useState<string | null>(null);
  const [batchAdding, setBatchAdding] = useState(false);
  const [modelError, setModelError] = useState<ModelErrorInfo | null>(null);

  // 结果内二次过滤 & 多选 & 展开摘要 & 常用站点折叠
  const [resultFilterQ, setResultFilterQ] = useState("");
  const [resultSourceFilter, setResultSourceFilter] = useState<string>("all");
  const [minCitations, setMinCitations] = useState<number>(0);
  const [hideInLibrary, setHideInLibrary] = useState(false);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [expandedAbstracts, setExpandedAbstracts] = useState<Record<string, boolean>>({});
  const [showPortalsDrawer, setShowPortalsDrawer] = useState(false);

  const abortRef = useRef<AbortController | null>(null);
  const lastClickedIdRef = useRef<string | null>(null);
  const visibleRef = useRef(visible);

  useEffect(() => {
    visibleRef.current = visible;
  }, [visible]);

  useEffect(() => {
    if (userPickedProjectRef.current) return;
    const id = window.setTimeout(() => setTargetProjectId(defaultProjectId || ""), 0);
    return () => window.clearTimeout(id);
  }, [defaultProjectId]);

  useEffect(() => {
    if (!settingsSources || userTouchedSourcesRef.current) return;
    const enabled = SOURCE_OPTIONS.filter((s) => settingsSources[s.key]).map((s) => s.key);
    if (enabled.length > 0) {
      const id = window.setTimeout(() => setSelectedSources(enabled), 0);
      return () => window.clearTimeout(id);
    }
  }, [settingsSources]);

  useEffect(() => {
    onSearchingChange?.(searching || loadingMore || aiScoring);
  }, [searching, loadingMore, aiScoring, onSearchingChange]);

  useEffect(() => {
    onResultCountChange?.(candidates.length);
  }, [candidates.length, onResultCountChange]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const toggleSourceOption = (srcKey: string) => {
    userTouchedSourcesRef.current = true;
    setSelectedSources((prev) => {
      if (prev.includes(srcKey)) {
        if (prev.length <= 1) {
          onShowToast("至少保留一个检索数据源");
          return prev;
        }
        return prev.filter((x) => x !== srcKey);
      }
      return [...prev, srcKey];
    });
  };

  const runSearch = useCallback(
    async (opts?: {
      queryOverride?: string;
      modeOverride?: DiscoverMode;
      modelOverride?: string;
      page?: number;
      append?: boolean;
    }) => {
      const clean = (opts?.queryOverride ?? query).trim();
      const effMode = opts?.modeOverride ?? mode;
      const targetPage = opts?.page ?? 1;
      const isAppend = Boolean(opts?.append && targetPage > 1);
      if (!clean || searching || loadingMore) return;

      if (opts?.queryOverride !== undefined && !isAppend) setQuery(clean);
      if (opts?.modeOverride !== undefined && !isAppend) setMode(effMode);

      setHasSearched(true);
      setLastExecutedQuery(clean);
      setModelError(null);
      if (isAppend) {
        setLoadingMore(true);
        setStatusLine(`正在加载第 ${targetPage} 页更多论文…`);
      } else {
        setSearching(true);
        setCurrentPage(1);
        setHasMore(false);
        setSourceStatus({});
        setCandidates([]);
        setSelectedIds([]);
        setAiQueries([]);
        setAiFocus("");
        setResultSourceFilter("all");
        setStatusLine(effMode === "ai" ? "正在生成检索式…" : "正在检索…");
        setShowPortalsDrawer(false);
      }

      const ctrl = new AbortController();
      abortRef.current = ctrl;
      let latestCount = 0;

      try {
        await v4Api.streamDiscover(
          {
            query: clean,
            project_id: targetProjectId || null,
            sources: selectedSources,
            year_from: yearFrom.trim() ? Number(yearFrom) : null,
            year_to: yearTo.trim() ? Number(yearTo) : null,
            author: author.trim() || null,
            field,
            sort: sort === "ai_score" ? "relevance" : sort,
            mode: effMode,
            page: targetPage,
            max_per_source: perSource,
            max_total: effMode === "fast" ? Math.min(250, perSource * 6) : 120,
            oa_only: oaOnly,
            model: opts?.modelOverride || activeModel || null,
          },
          (ev) => {
            const type = String(ev.type || "");
            if (type === "stage" || type === "step_start" || type === "step_end") {
              if (ev.label) setStatusLine(String(ev.label));
              if (ev.step_id === "decompose" && Array.isArray(ev.queries)) {
                setAiQueries(ev.queries.map(String));
                if (ev.focus) setAiFocus(String(ev.focus));
              }
            } else if (type === "source_status") {
              const st = ev as unknown as DiscoverySourceStatus;
              setSourceStatus((prev) => ({ ...prev, [st.source]: st }));
            } else if (type === "candidates_batch") {
              const batch = (ev.candidates as DiscoveryCandidate[]) || [];
              if (!isAppend && batch.length > 0) {
                setCandidates(batch);
                latestCount = batch.length;
              }
            } else if (type === "model_error") {
              setModelError({
                code: String(ev.code || "upstream_error"),
                model: String(ev.model || activeModel),
                message: String(ev.message || "模型暂不可用，已使用基础排序返回结果"),
                fallback_models: (ev.fallback_models as FavoriteModel[]) || [],
              });
            } else if (type === "done") {
              const list = (ev.candidates as DiscoveryCandidate[]) || [];
              if (effMode === "ai") {
                if (Array.isArray(ev.queries)) setAiQueries(ev.queries.map(String));
                if (ev.focus) setAiFocus(String(ev.focus));
              } else {
                setAiQueries([]);
                setAiFocus("");
              }
              setCurrentPage(Number(ev.page || targetPage));
              setHasMore(Boolean(ev.has_more));
              if (isAppend) {
                setCandidates((prev) => {
                  const merged = mergeCandidatesAppend(prev, list);
                  latestCount = merged.length;
                  return merged;
                });
                setStatusLine(
                  list.length > 0 ? `已追加加载第 ${targetPage} 页结果` : "已加载全部可用结果",
                );
              } else {
                setCandidates(list);
                latestCount = list.length;
                if (effMode === "ai" && list.some((x) => x.ai_scored)) {
                  setSort("ai_score");
                }
                const elapsedSec = ev.elapsed_ms ? `（${(Number(ev.elapsed_ms) / 1000).toFixed(1)}s）` : "";
                setStatusLine(
                  list.length > 0 ? `共找到 ${list.length} 篇去重论文${elapsedSec}` : "未找到匹配论文，可尝试放宽年份或切换关键词",
                );
              }
            }
          },
          ctrl.signal,
        );
        if (!visibleRef.current && latestCount > 0) {
          onShowToast(`文献检索完成，共找到 ${latestCount} 篇`);
        }
      } catch (err) {
        if ((err as Error)?.name !== "AbortError") {
          setStatusLine(err instanceof Error ? err.message : "检索失败");
        } else {
          setStatusLine((prev) => (prev ? `${prev}（已停止）` : "已停止检索"));
        }
      } finally {
        setSearching(false);
        setLoadingMore(false);
        abortRef.current = null;
      }
    },
    [
      query,
      mode,
      searching,
      loadingMore,
      targetProjectId,
      selectedSources,
      yearFrom,
      yearTo,
      author,
      field,
      sort,
      perSource,
      oaOnly,
      activeModel,
      onShowToast,
    ],
  );

  const hasAiScores = useMemo(() => candidates.some((c) => c.ai_scored), [candidates]);

  const availableResultSources = useMemo(() => {
    const counts = new Map<string, number>();
    for (const c of candidates) {
      const srcs = c.matched_sources && c.matched_sources.length > 0 ? c.matched_sources : [c.source];
      for (const s of srcs) {
        counts.set(s, (counts.get(s) || 0) + 1);
      }
    }
    return Array.from(counts.entries()).sort((a, b) => b[1] - a[1]);
  }, [candidates]);

  const displayedCandidates = useMemo(() => {
    const needle = resultFilterQ.trim().toLowerCase();
    const filtered = candidates.filter((c) => {
      if (hideInLibrary && (addedIds[c.source_id] || Boolean(c.duplicate_of))) return false;
      if (minCitations > 0 && (c.citations ?? 0) < minCitations) return false;
      if (resultSourceFilter !== "all") {
        const srcs = c.matched_sources && c.matched_sources.length > 0 ? c.matched_sources : [c.source];
        if (!srcs.includes(resultSourceFilter)) return false;
      }
      if (!needle) return true;
      return (
        c.title.toLowerCase().includes(needle) ||
        (c.venue || "").toLowerCase().includes(needle) ||
        (c.abstract || "").toLowerCase().includes(needle) ||
        c.authors.some((a) => a.toLowerCase().includes(needle))
      );
    });
    return sortCandidatesClient(filtered, sort);
  }, [candidates, hideInLibrary, addedIds, minCitations, resultSourceFilter, resultFilterQ, sort]);

  const selectableDisplayed = useMemo(
    () => displayedCandidates.filter((c) => !addedIds[c.source_id] && !c.duplicate_of),
    [displayedCandidates, addedIds],
  );

  const selectableIdSet = useMemo(
    () => new Set(selectableDisplayed.map((c) => c.source_id)),
    [selectableDisplayed],
  );
  const activeSelectedIds = useMemo(
    () => selectedIds.filter((id) => selectableIdSet.has(id)),
    [selectedIds, selectableIdSet],
  );
  const selectedSet = useMemo(() => new Set(activeSelectedIds), [activeSelectedIds]);
  const allSelectableSelected =
    selectableDisplayed.length > 0 && activeSelectedIds.length === selectableDisplayed.length;
  const someSelectableSelected =
    activeSelectedIds.length > 0 && !allSelectableSelected;

  const toggleSelectRow = (sid: string, shiftKey: boolean) => {
    if (!selectableIdSet.has(sid)) return;
    if (shiftKey && lastClickedIdRef.current) {
      const anchorIdx = selectableDisplayed.findIndex((c) => c.source_id === lastClickedIdRef.current);
      const curIdx = selectableDisplayed.findIndex((c) => c.source_id === sid);
      if (anchorIdx !== -1 && curIdx !== -1) {
        const [start, end] = anchorIdx < curIdx ? [anchorIdx, curIdx] : [curIdx, anchorIdx];
        const rangeIds = selectableDisplayed.slice(start, end + 1).map((c) => c.source_id);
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
      selectedSet.has(sid) ? activeSelectedIds.filter((id) => id !== sid) : [...activeSelectedIds, sid],
    );
  };

  const toggleSelectAllVisible = () => {
    if (selectableDisplayed.length === 0) return;
    if (allSelectableSelected) {
      setSelectedIds([]);
    } else {
      setSelectedIds(selectableDisplayed.map((c) => c.source_id));
    }
  };

  const handleAddSingle = async (c: DiscoveryCandidate) => {
    if (addingId || addedIds[c.source_id] || c.duplicate_of) return;
    setAddingId(c.source_id);
    try {
      await v4Api.ingestToLibrary([c], targetProjectId || null, autoDownloadPdf);
      setAddedIds((prev) => ({ ...prev, [c.source_id]: true }));
      setSelectedIds((prev) => prev.filter((id) => id !== c.source_id));
      onIngested();
      onShowToast(autoDownloadPdf ? "已加入文献库并提交后台获取 PDF" : "已加入文献库");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "加入文献库失败");
    } finally {
      setAddingId(null);
    }
  };

  const handleBatchAdd = async () => {
    if (batchAdding || activeSelectedIds.length === 0) return;
    const toIngest = displayedCandidates.filter((c) => selectedSet.has(c.source_id));
    if (toIngest.length === 0) return;
    setBatchAdding(true);
    try {
      const res = await v4Api.ingestToLibrary(toIngest, targetProjectId || null, autoDownloadPdf);
      setAddedIds((prev) => {
        const next = { ...prev };
        for (const c of toIngest) next[c.source_id] = true;
        return next;
      });
      setSelectedIds([]);
      onIngested();
      const targetName = projects.find((p) => p.id === targetProjectId)?.name || "文献库";
      onShowToast(
        autoDownloadPdf
          ? `已批量加入 ${res.ingested} 篇至「${targetName}」，后台自动获取 PDF 中`
          : `已批量加入 ${res.ingested} 篇至「${targetName}」`,
      );
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "批量加入失败");
    } finally {
      setBatchAdding(false);
    }
  };

  const handleOnDemandAiScreen = async (modelOverride?: string) => {
    if (aiScoring || displayedCandidates.length === 0) return;
    const batch = displayedCandidates.slice(0, 24);
    setAiScoring(true);
    setModelError(null);
    try {
      const res = await v4Api.scoreDiscoverCandidates({
        query: lastExecutedQuery || query.trim() || "学术论文筛选",
        candidates: batch.map((c) => ({
          source_id: c.source_id,
          source: c.source,
          title: c.title,
          abstract: c.abstract,
          year: c.year,
          citations: c.citations,
          venue: c.venue || "",
          pdf_urls: c.pdf_urls,
        })),
        model: modelOverride || activeModel || null,
      });
      if (res.model_error) {
        setModelError(res.model_error);
      }
      setCandidates((prev) =>
        prev.map((c) => {
          const hit = res.scores[c.source_id];
          if (!hit) return c;
          return {
            ...c,
            score: hit.score,
            reason: hit.reason,
            ai_scored: hit.ai_scored,
          };
        }),
      );
      if (res.scored_count > 0) {
        setSort("ai_score");
        onShowToast(`已完成 ${res.scored_count} 篇论文的 AI 评分`);
      }
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "AI 评分失败");
    } finally {
      setAiScoring(false);
    }
  };

  const hasCjkQuery = /[\u4e00-\u9fff]/.test(query);
  const showPortalLanding = !hasSearched && candidates.length === 0;
  const portalsVisible = showPortalLanding || showPortalsDrawer;
  const degradedSourceStatuses = useMemo(
    () => Object.values(sourceStatus).filter((s) => s.status === "degraded"),
    [sourceStatus],
  );
  const queryPreview = useMemo(() => {
    const clean = query.trim();
    return clean.length > 24 ? `${clean.slice(0, 24)}…` : clean;
  }, [query]);

  return (
    <div className="flex flex-col h-full min-h-0 overflow-hidden">
      {/* 顶部检索工作区 */}
      <div
        className="px-6 pt-6 pb-4 shrink-0 border-b"
        style={{ borderColor: hasSearched ? "var(--border-subtle)" : "transparent" }}
      >
        <div className="max-w-5xl mx-auto space-y-3">
          {/* 标题 + 双模式切换 + 外链导航入口 + 模型切换 */}
          <div className="flex flex-wrap items-center justify-between gap-2.5">
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="text-lg font-semibold tracking-tight">文献检索</h1>
              <div className="pd-seg-wrap">
                <button
                  type="button"
                  onClick={() => setMode("fast")}
                  className={`pd-seg-btn inline-flex items-center gap-1 ${mode === "fast" ? "is-active" : ""}`}
                  title="多源并发检索，支持排序、筛选与分页"
                >
                  <Zap className="w-3 h-3" />
                  关键词检索
                </button>
                <button
                  type="button"
                  onClick={() => setMode("ai")}
                  className={`pd-seg-btn inline-flex items-center gap-1 ${mode === "ai" ? "is-active" : ""}`}
                  title="由 AI 拆解检索式，并补充相关性评分与推荐理由"
                >
                  <Sparkles className="w-3 h-3" />
                  AI 检索
                </button>
              </div>
            </div>

            <div className="flex items-center gap-2">
              {hasSearched && (
                <button
                  type="button"
                  onClick={() => setShowPortalsDrawer((v) => !v)}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl border text-xs cursor-pointer pd-row-hover"
                  style={{
                    borderColor: showPortalsDrawer ? "var(--border-strong)" : "var(--border-subtle)",
                    background: showPortalsDrawer ? "var(--bg-active)" : "var(--bg-surface)",
                    color: "var(--ink-secondary)",
                  }}
                >
                  <Compass className="w-3.5 h-3.5" />
                  学术网站
                  {showPortalsDrawer ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                </button>
              )}
              <ModelSwitcherDropdown
                activeModel={activeModel}
                models={models}
                onSelect={(m) => void onSwitchModel(m)}
                onOpenSettings={onOpenSettings}
                compact
              />
            </div>
          </div>

          {/* 主搜索栏 */}
          <div
            className="flex items-center gap-2 rounded-2xl v4-surface px-4 py-2.5"
            style={{ boxShadow: "var(--shadow-card)" }}
          >
            <Search className="w-4 h-4 shrink-0" style={{ color: "var(--ink-muted)" }} />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void runSearch()}
              placeholder={
                mode === "fast"
                  ? "输入关键词、论文标题或 DOI…"
                  : "输入研究问题，由 AI 自动拆解检索式…"
              }
              className="flex-1 bg-transparent text-sm outline-none"
            />
            {query && !searching && (
              <button
                type="button"
                onClick={() => setQuery("")}
                className="p-1 rounded-md opacity-50 hover:opacity-100 cursor-pointer"
                aria-label="清空检索词"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
            {searching || loadingMore ? (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                className="inline-flex items-center gap-1 px-3.5 py-1.5 rounded-xl bg-rose-500 text-white text-xs font-medium cursor-pointer shrink-0"
              >
                <Square className="w-3 h-3 fill-current" />
                停止
              </button>
            ) : (
              <button
                type="button"
                onClick={() => void runSearch()}
                disabled={!query.trim()}
                className="pd-btn-primary inline-flex items-center gap-1 px-4 py-1.5 rounded-xl text-xs font-medium shrink-0"
              >
                {mode === "ai" ? <Sparkles className="w-3.5 h-3.5" /> : <Search className="w-3.5 h-3.5" />}
                {mode === "ai" ? "AI 检索" : "检索"}
              </button>
            )}
          </div>

          {/* 检索条件栏 */}
          <div className="flex flex-wrap items-center gap-x-3.5 gap-y-2 text-xs" style={{ color: "var(--ink-secondary)" }}>
            <label className="inline-flex items-center gap-1.5">
              <span>排序</span>
              <select
                value={sort}
                onChange={(e) => setSort(e.target.value as DiscoverSortKey)}
                className="px-2 py-1 rounded-lg border outline-none text-xs"
                style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
              >
                {SORT_OPTIONS.filter((o) => !o.aiOnly || hasAiScores).map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            </label>

            <label className="inline-flex items-center gap-1">
              <span>年份</span>
              <input
                type="number"
                value={yearFrom}
                onChange={(e) => setYearFrom(e.target.value)}
                placeholder="如 2020"
                className="w-20 px-2 py-1 rounded-lg border outline-none text-xs"
                style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
              />
              <span className="opacity-50">-</span>
              <input
                type="number"
                value={yearTo}
                onChange={(e) => setYearTo(e.target.value)}
                placeholder="止"
                className="w-16 px-2 py-1 rounded-lg border outline-none text-xs"
                style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
              />
            </label>

            <label className="inline-flex items-center gap-1.5">
              <span>每源</span>
              <select
                value={perSource}
                onChange={(e) => setPerSource(Number(e.target.value))}
                className="px-2 py-1 rounded-lg border outline-none text-xs"
                style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
              >
                {PER_SOURCE_OPTIONS.map((n) => (
                  <option key={n} value={n}>
                    {n} 篇
                  </option>
                ))}
              </select>
            </label>

            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={oaOnly}
                onChange={(e) => setOaOnly(e.target.checked)}
                className="accent-zinc-800 dark:accent-zinc-200"
              />
              <span>只看有 PDF</span>
            </label>

            {projects.length > 0 && (
              <label className="inline-flex items-center gap-1.5">
                <span>加入至</span>
                <select
                  value={targetProjectId}
                  onChange={(e) => {
                    userPickedProjectRef.current = true;
                    setTargetProjectId(e.target.value);
                  }}
                  className="px-2 py-1 rounded-lg border outline-none text-xs"
                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                >
                  <option value="">全部文献库</option>
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </label>
            )}

            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg pd-row-hover cursor-pointer"
              style={{ color: showAdvanced || author || field !== "all" ? "var(--accent)" : "var(--ink-muted)" }}
            >
              <SlidersHorizontal className="w-3 h-3" />
              高级条件
            </button>
          </div>

          {/* 可展开高级条件（作者 + 检索字段） */}
          {showAdvanced && (
            <div
              className="flex flex-wrap items-center gap-3 px-3 py-2 rounded-xl border text-xs v4-fade-in"
              style={{ background: "var(--bg-subtle)", borderColor: "var(--border-subtle)" }}
            >
              <label className="inline-flex items-center gap-1.5">
                <span style={{ color: "var(--ink-secondary)" }}>限定字段</span>
                <select
                  value={field}
                  onChange={(e) => setField(e.target.value as DiscoverFieldKey)}
                  className="px-2 py-1 rounded-lg border outline-none text-xs"
                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                >
                  <option value="all">全文与题录</option>
                  <option value="title">仅标题</option>
                  <option value="abstract">仅摘要</option>
                </select>
              </label>
              <label className="inline-flex items-center gap-1.5">
                <span style={{ color: "var(--ink-secondary)" }}>作者</span>
                <input
                  value={author}
                  onChange={(e) => setAuthor(e.target.value)}
                  placeholder="例如 Huajun Chen"
                  className="w-44 px-2 py-1 rounded-lg border outline-none text-xs"
                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                />
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={autoDownloadPdf}
                  onChange={(e) => setAutoDownloadPdf(e.target.checked)}
                  className="accent-zinc-800 dark:accent-zinc-200"
                />
                <span>入库后自动后台获取 PDF</span>
              </label>
            </div>
          )}

          {/* 数据源选择与实时状态条 */}
          <div className="flex flex-wrap items-center gap-1.5 text-[11.5px]">
            <span className="text-[11px] mr-0.5" style={{ color: "var(--ink-muted)" }}>
              数据源：
            </span>
            {SOURCE_OPTIONS.map((src) => {
              const enabled = selectedSources.includes(src.key);
              const st = sourceStatus[src.key];
              const isDegraded = st?.status === "degraded";
              const isBusy = st?.status === "searching" || st?.status === "retrying";
              const tooltip = st?.detail ? `${src.label}：${st.detail}` : src.desc;
              return (
                <button
                  key={src.key}
                  type="button"
                  onClick={() => toggleSourceOption(src.key)}
                  title={tooltip}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg border cursor-pointer transition-colors"
                  style={{
                    borderColor: isDegraded
                      ? "rgba(245, 158, 11, 0.45)"
                      : enabled
                        ? "var(--border-strong)"
                        : "var(--border-subtle)",
                    background: isDegraded
                      ? "rgba(245, 158, 11, 0.08)"
                      : enabled
                        ? "var(--bg-surface)"
                        : "transparent",
                    color: isDegraded
                      ? "#b45309"
                      : enabled
                        ? "var(--ink-primary)"
                        : "var(--ink-muted)",
                    opacity: enabled ? 1 : 0.6,
                  }}
                >
                  {isBusy ? (
                    <Loader2 className="w-3 h-3 animate-spin" style={{ color: "var(--accent)" }} />
                  ) : isDegraded ? (
                    <AlertCircle className="w-3 h-3 text-amber-500" />
                  ) : enabled ? (
                    <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                  ) : (
                    <span className="w-1.5 h-1.5 rounded-full bg-zinc-400/50" />
                  )}
                  <span>{src.label}</span>
                  {st && !isBusy && (
                    <span className="opacity-70 tabular-nums">
                      {isDegraded ? "跳过" : st.hits}
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          {/* 实时状态行 + AI 拆解检索式展示 */}
          {(statusLine || aiQueries.length > 0 || (mode === "fast" && hasCjkQuery && !searching)) && (
            <div className="space-y-1.5 text-xs">
              {statusLine && (
                <div className="flex flex-wrap items-center gap-2" style={{ color: "var(--ink-muted)" }}>
                  {(searching || loadingMore || aiScoring) && (
                    <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" style={{ color: "var(--accent)" }} />
                  )}
                  <span>{statusLine}</span>
                  {(searching || loadingMore) && (
                    <span className="text-[11px] opacity-75">· 后台检索中，可切换其他页面</span>
                  )}
                </div>
              )}

              {degradedSourceStatuses.length > 0 && !searching && (
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]" style={{ color: "#b45309" }}>
                  <span>
                    已跳过不可用源：
                    {degradedSourceStatuses.map((s) => `${s.label}（${s.detail}）`).join("；")}
                  </span>
                  <button
                    type="button"
                    onClick={onOpenSettings}
                    className="underline cursor-pointer shrink-0"
                    style={{ color: "var(--accent)" }}
                  >
                    前往设置
                  </button>
                </div>
              )}

              {aiQueries.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]" style={{ color: "var(--ink-secondary)" }}>
                  <span style={{ color: "var(--ink-muted)" }}>检索式：</span>
                  {aiQueries.map((qText) => (
                    <button
                      key={qText}
                      type="button"
                      onClick={() => void runSearch({ queryOverride: qText, modeOverride: "fast" })}
                      className="px-2 py-0.5 rounded-md border pd-row-hover cursor-pointer"
                      style={{ borderColor: "var(--border-subtle)", background: "var(--bg-surface)" }}
                      title="使用此检索式检索"
                    >
                      {qText}
                    </button>
                  ))}
                  {aiFocus && <span className="opacity-70">· {aiFocus}</span>}
                </div>
              )}

              {mode === "fast" && hasCjkQuery && !searching && (
                <div className="flex flex-wrap items-center gap-2 text-[11px]" style={{ color: "var(--ink-muted)" }}>
                  <span>
                    中文关键词仅检索支持中文的数据源；如需同时检索英文文献，可切换
                  </span>
                  <button
                    type="button"
                    onClick={() => void runSearch({ modeOverride: "ai" })}
                    className="underline cursor-pointer"
                    style={{ color: "var(--accent)" }}
                  >
                    AI 检索
                  </button>
                  <span>或使用下方学术网站。</span>
                </div>
              )}
            </div>
          )}

          {modelError && (
            <ExpiredModelBanner
              error={modelError}
              onSwitchAndRetry={async (nextM) => {
                await onSwitchModel(nextM);
                if (candidates.length > 0 && mode === "fast") {
                  void handleOnDemandAiScreen(nextM);
                } else {
                  void runSearch({ modelOverride: nextM });
                }
              }}
              onOpenSettings={onOpenSettings}
            />
          )}
        </div>
      </div>

      {/* 结果主体区（滚动容器） */}
      <div className="flex-1 overflow-y-auto px-6 pb-6">
        <div className="max-w-5xl mx-auto space-y-3 pt-3">
          {/* 常用学术网站快捷入口 */}
          {portalsVisible && (
            <section
              className="v4-surface rounded-2xl p-4 space-y-3.5"
              aria-label="常用学术网站"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Compass className="w-4 h-4" style={{ color: "var(--accent)" }} />
                  <h2 className="text-xs font-semibold">常用学术网站</h2>
                </div>
                <span className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                  {queryPreview
                    ? `点击将携带「${queryPreview}」前往对应网站检索`
                    : "输入检索词后点击可带词跳转，留空则打开首页"}
                </span>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {ACADEMIC_PORTAL_GROUPS.map((group) => (
                  <div
                    key={group.id}
                    className="rounded-xl border p-3 space-y-2"
                    style={{ borderColor: "var(--border-subtle)", background: "var(--bg-canvas)" }}
                  >
                    <div className="text-[11px] font-medium" style={{ color: "var(--ink-secondary)" }}>
                      {group.label}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {group.items.map((site) => (
                        <a
                          key={site.id}
                          href={buildPortalUrl(site, query)}
                          target="_blank"
                          rel="noopener noreferrer"
                          title={`${site.name}：${site.desc}`}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-xs pd-row-hover transition-colors"
                          style={{
                            borderColor: "var(--border-subtle)",
                            background: "var(--bg-surface)",
                            color: "var(--ink-primary)",
                          }}
                        >
                          <span>{site.name}</span>
                          <ExternalLink className="w-3 h-3 opacity-45" />
                        </a>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* 结果二次筛选、批量勾选与按需 AI 初筛工具条 */}
          {candidates.length > 0 && (
            <div
              className="sticky top-0 z-10 -mx-1 px-1 pt-2 pb-1"
              style={{ background: "var(--bg-canvas)" }}
            >
            <div
              className="rounded-2xl border px-3.5 py-2.5 space-y-2"
              style={{
                background: "var(--bg-surface)",
                borderColor: "var(--border-subtle)",
                boxShadow: "var(--shadow-card)",
              }}
            >
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={toggleSelectAllVisible}
                    disabled={selectableDisplayed.length === 0}
                    className="inline-flex items-center gap-2 px-1.5 py-1 rounded-lg pd-row-hover cursor-pointer disabled:opacity-40"
                    style={{ color: "var(--ink-secondary)" }}
                  >
                    <span
                      className="w-4 h-4 rounded-[5px] border flex items-center justify-center transition-colors"
                      style={{
                        borderColor:
                          allSelectableSelected || someSelectableSelected
                            ? "var(--btn-primary)"
                            : "var(--border-strong)",
                        background:
                          allSelectableSelected || someSelectableSelected
                            ? "var(--btn-primary)"
                            : "var(--bg-surface)",
                        color:
                          allSelectableSelected || someSelectableSelected
                            ? "var(--btn-primary-ink)"
                            : "transparent",
                      }}
                    >
                      {allSelectableSelected ? (
                        <Check className="w-3 h-3 stroke-[2.5]" />
                      ) : someSelectableSelected ? (
                        <Minus className="w-3 h-3 stroke-[2.5]" />
                      ) : null}
                    </span>
                    <span>
                      {allSelectableSelected
                        ? "取消全选"
                        : `全选未入库 (${selectableDisplayed.length})`}
                    </span>
                  </button>

                  {/* 二次过滤：按来源 / 最低引用 / 隐藏已在库 */}
                  <div className="inline-flex items-center gap-1.5" style={{ color: "var(--ink-secondary)" }}>
                    <Filter className="w-3 h-3 opacity-60" />
                    <select
                      value={resultSourceFilter}
                      onChange={(e) => setResultSourceFilter(e.target.value)}
                      className="px-2 py-0.5 rounded-lg border outline-none text-xs"
                      style={{ background: "var(--bg-canvas)", borderColor: "var(--border-subtle)" }}
                    >
                      <option value="all">全部来源 ({candidates.length})</option>
                      {availableResultSources.map(([srcKey, cnt]) => (
                        <option key={srcKey} value={srcKey}>
                          {SOURCE_LABEL_MAP[srcKey] || srcKey} ({cnt})
                        </option>
                      ))}
                    </select>

                    <select
                      value={minCitations}
                      onChange={(e) => setMinCitations(Number(e.target.value))}
                      className="px-2 py-0.5 rounded-lg border outline-none text-xs"
                      style={{ background: "var(--bg-canvas)", borderColor: "var(--border-subtle)" }}
                    >
                      <option value={0}>引用不限</option>
                      <option value={10}>被引 ≥ 10</option>
                      <option value={50}>被引 ≥ 50</option>
                      <option value={100}>被引 ≥ 100</option>
                      <option value={500}>被引 ≥ 500</option>
                    </select>

                    <label className="inline-flex items-center gap-1 cursor-pointer pl-1">
                      <input
                        type="checkbox"
                        checked={hideInLibrary}
                        onChange={(e) => setHideInLibrary(e.target.checked)}
                        className="accent-zinc-800 dark:accent-zinc-200"
                      />
                      <span>隐藏已在库</span>
                    </label>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <div
                    className="flex items-center gap-1 px-2 py-1 rounded-lg border w-44"
                    style={{ background: "var(--bg-canvas)", borderColor: "var(--border-subtle)" }}
                  >
                    <Search className="w-3 h-3 shrink-0 opacity-50" />
                    <input
                      value={resultFilterQ}
                      onChange={(e) => setResultFilterQ(e.target.value)}
                      placeholder="结果内筛选…"
                      className="w-full bg-transparent text-xs outline-none"
                    />
                    {resultFilterQ && (
                      <button
                        type="button"
                        onClick={() => setResultFilterQ("")}
                        className="opacity-50 hover:opacity-100 cursor-pointer"
                      >
                        <X className="w-3 h-3" />
                      </button>
                    )}
                  </div>

                  {!searching && (
                    <button
                      type="button"
                      disabled={aiScoring || displayedCandidates.length === 0}
                      onClick={() => void handleOnDemandAiScreen()}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-xs cursor-pointer pd-row-hover disabled:opacity-45"
                      style={{
                        borderColor: "var(--border-strong)",
                        color: "var(--accent)",
                        background: "var(--bg-surface)",
                      }}
                      title="使用 AI 为当前前 24 篇生成相关性评分与推荐理由"
                    >
                      {aiScoring ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <Sparkles className="w-3 h-3" />
                      )}
                      {aiScoring ? "评分中…" : hasAiScores ? "重新评分" : "AI 评分"}
                    </button>
                  )}
                </div>
              </div>

              {/* 批量勾选操作栏 */}
              {activeSelectedIds.length > 0 && (
                <div
                  className="pt-2 border-t flex flex-wrap items-center justify-between gap-2 text-xs"
                  style={{ borderColor: "var(--border-subtle)" }}
                >
                  <div className="flex items-center gap-3" style={{ color: "var(--ink-secondary)" }}>
                    <span>
                      已选 <strong className="tabular-nums">{activeSelectedIds.length}</strong> 篇
                      <span className="opacity-65 ml-1.5">（按住 Shift 可连续勾选）</span>
                    </span>
                    <button
                      type="button"
                      onClick={() => setSelectedIds([])}
                      className="opacity-70 hover:opacity-100 underline cursor-pointer"
                    >
                      清空选择
                    </button>
                  </div>

                  <button
                    type="button"
                    disabled={batchAdding}
                    onClick={() => void handleBatchAdd()}
                    className="pd-btn-primary inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-xs font-medium disabled:opacity-50"
                  >
                    {batchAdding ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                    批量加入{targetProjectId ? `「${projects.find((p) => p.id === targetProjectId)?.name || "课题"}」` : "文献库"} (
                    {activeSelectedIds.length})
                  </button>
                </div>
              )}
            </div>
            </div>
          )}

          {/* 论文结果列表 */}
          {searching && candidates.length === 0 ? (
            <div className="py-16 flex flex-col items-center justify-center gap-2 text-xs" style={{ color: "var(--ink-muted)" }}>
              <Loader2 className="w-5 h-5 animate-spin" style={{ color: "var(--accent)" }} />
              <div>{statusLine || "正在检索…"}</div>
              <div className="text-[11px] opacity-75">结果将按数据源陆续显示</div>
            </div>
          ) : hasSearched && !searching && displayedCandidates.length === 0 ? (
            <div className="py-14 text-center space-y-2 text-xs" style={{ color: "var(--ink-muted)" }}>
              <div className="text-sm font-medium" style={{ color: "var(--ink-secondary)" }}>
                {candidates.length > 0 ? "当前筛选条件下暂无结果" : "未找到匹配的论文"}
              </div>
              <div>
                {candidates.length > 0
                  ? "可放宽最低引用数或切换来源筛选查看全部结果。"
                  : "可精简关键词、放宽年份限制，或通过上方「学术网站」前往外部检索。"}
              </div>
            </div>
          ) : (
            <div className="space-y-2">
              {displayedCandidates.map((c) => {
                const added = addedIds[c.source_id] || Boolean(c.duplicate_of);
                const busy = addingId === c.source_id;
                const checked = !added && selectedSet.has(c.source_id);
                const officialLink = getPaperOfficialLink(c);
                const hotLabel = hotnessBadgeText(c);
                const expanded = Boolean(expandedAbstracts[c.source_id]);
                const srcs = c.matched_sources && c.matched_sources.length > 0 ? c.matched_sources : [c.source];

                return (
                  <div
                    key={c.source_id}
                    className="v4-surface rounded-2xl flex items-stretch transition-colors"
                    style={{
                      background: checked ? "var(--bg-active)" : undefined,
                      borderColor: checked ? "var(--border-strong)" : undefined,
                    }}
                  >
                    {/* 左侧 44px 独立宽大勾选区 */}
                    <button
                      type="button"
                      disabled={added}
                      onClick={(e) => toggleSelectRow(c.source_id, e.shiftKey)}
                      aria-label={added ? "已在文献库" : checked ? `取消选择 ${c.title}` : `选择 ${c.title}`}
                      aria-pressed={checked}
                      className="w-11 shrink-0 flex items-start justify-center pt-4 rounded-l-2xl cursor-pointer disabled:cursor-default select-none"
                    >
                      <span
                        className="w-4 h-4 rounded-[5px] border flex items-center justify-center transition-colors"
                        style={{
                          borderColor: added
                            ? "var(--border-subtle)"
                            : checked
                              ? "var(--btn-primary)"
                              : "var(--border-strong)",
                          background: added
                            ? "var(--bg-subtle)"
                            : checked
                              ? "var(--btn-primary)"
                              : "var(--bg-surface)",
                          color: added
                            ? "var(--ink-muted)"
                            : checked
                              ? "var(--btn-primary-ink)"
                              : "transparent",
                        }}
                      >
                        {(checked || added) && <Check className="w-3 h-3 stroke-[2.5]" />}
                      </span>
                    </button>

                    {/* 中间内容区 */}
                    <div className="min-w-0 flex-1 py-3.5 pr-3 space-y-1.5">
                      <div className="flex flex-wrap items-start gap-2">
                        <h3 className="text-sm font-medium leading-snug">{c.title}</h3>
                        {c.ai_scored && c.score > 0 && (
                          <span
                            className="inline-flex items-center gap-0.5 text-[11px] font-medium px-1.5 py-0.5 rounded-md shrink-0 tabular-nums"
                            style={{ background: "rgba(14, 165, 233, 0.12)", color: "#0284c7" }}
                          >
                            <Sparkles className="w-2.5 h-2.5" />
                            {c.score}/10
                          </span>
                        )}
                      </div>

                      <div className="text-xs flex flex-wrap items-center gap-1.5" style={{ color: "var(--ink-muted)" }}>
                        {c.authors.length > 0 && (
                          <span>
                            {c.authors.slice(0, 3).join(", ")}
                            {c.authors.length > 3 ? " et al." : ""}
                          </span>
                        )}
                        {c.year && <span className="tabular-nums">· {c.year}</span>}
                        {c.venue && (
                          <span
                            className="px-1.5 py-0.2 rounded text-[11px] truncate max-w-[240px]"
                            style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
                            title={c.venue}
                          >
                            {c.venue}
                          </span>
                        )}
                        {c.citations !== null && c.citations !== undefined && (
                          <span className="tabular-nums font-medium" style={{ color: "var(--ink-secondary)" }}>
                            · 被引 {c.citations.toLocaleString()}
                          </span>
                        )}
                        {hotLabel && (
                          <span
                            className="inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded text-[11px] tabular-nums"
                            style={{ background: "rgba(245, 158, 11, 0.12)", color: "#b45309" }}
                          >
                            <Flame className="w-2.5 h-2.5" />
                            {hotLabel}
                          </span>
                        )}
                        <span
                          className="px-1.5 py-0.2 rounded text-[11px]"
                          style={{
                            background: c.has_pdf ? "rgba(16, 185, 129, 0.12)" : "var(--bg-subtle)",
                            color: c.has_pdf ? "#059669" : "var(--ink-muted)",
                          }}
                        >
                          {c.has_pdf ? "有 PDF" : "仅摘要"}
                        </span>
                        <span className="text-[11px] opacity-75">
                          · {srcs.map((s) => SOURCE_LABEL_MAP[s] || s).join(" + ")}
                        </span>
                      </div>

                      {c.reason && (
                        <div
                          className="text-xs leading-relaxed px-2.5 py-1.5 rounded-lg"
                          style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
                        >
                          {c.ai_scored && <span className="font-medium mr-1" style={{ color: "var(--accent)" }}>AI 推荐：</span>}
                          {c.reason}
                        </div>
                      )}

                      {c.abstract && (
                        <div className="space-y-0.5">
                          <p
                            className={`text-xs leading-relaxed ${expanded ? "" : "line-clamp-2"}`}
                            style={{ color: "var(--ink-secondary)" }}
                          >
                            {c.abstract}
                          </p>
                          {c.abstract.length > 180 && (
                            <button
                              type="button"
                              onClick={() =>
                                setExpandedAbstracts((prev) => ({
                                  ...prev,
                                  [c.source_id]: !prev[c.source_id],
                                }))
                              }
                              className="text-[11px] cursor-pointer hover:underline"
                              style={{ color: "var(--accent)" }}
                            >
                              {expanded ? "收起摘要" : "展开摘要"}
                            </button>
                          )}
                        </div>
                      )}
                    </div>

                    {/* 右侧操作区：原文直达 + 入库 */}
                    <div className="shrink-0 flex flex-col items-end justify-start gap-2 py-3.5 pr-4">
                      <button
                        type="button"
                        disabled={added || busy}
                        onClick={() => void handleAddSingle(c)}
                        className={`inline-flex items-center gap-1 px-3 py-1.5 rounded-xl text-xs font-medium cursor-pointer disabled:opacity-55 ${
                          added ? "border" : "pd-btn-primary"
                        }`}
                        style={added ? { borderColor: "var(--border-subtle)", color: "var(--ink-muted)" } : undefined}
                      >
                        {busy ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : added ? (
                          <Check className="w-3.5 h-3.5" />
                        ) : (
                          <Plus className="w-3.5 h-3.5" />
                        )}
                        {added ? "已在库" : "加入文献库"}
                      </button>

                      {officialLink && (
                        <a
                          href={officialLink.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-[11px] pd-row-hover"
                          style={{
                            borderColor: "var(--border-subtle)",
                            background: "var(--bg-surface)",
                            color: "var(--accent)",
                          }}
                          title={`打开${officialLink.label}`}
                        >
                          <ExternalLink className="w-3 h-3" />
                          原文
                        </a>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* 加载更多分页按钮 */}
          {!searching && hasMore && candidates.length > 0 && (
            <div className="pt-2 pb-6 flex justify-center">
              <button
                type="button"
                disabled={loadingMore}
                onClick={() =>
                  void runSearch({
                    queryOverride:
                      mode === "ai" && aiQueries.length > 0 ? aiQueries[0] : lastExecutedQuery || query,
                    page: currentPage + 1,
                    append: true,
                  })
                }
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border text-xs font-medium cursor-pointer pd-row-hover disabled:opacity-50"
                style={{
                  borderColor: "var(--border-strong)",
                  background: "var(--bg-surface)",
                  color: "var(--ink-primary)",
                }}
              >
                {loadingMore && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                {loadingMore ? `正在加载第 ${currentPage + 1} 页…` : `加载更多（第 ${currentPage} 页 · 已加载 ${candidates.length} 篇）`}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

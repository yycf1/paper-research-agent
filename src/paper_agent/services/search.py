"""检索编排服务：查询优化 → 多源检索 → 结果校验 → 跨源去重 →（可选）入库。

M10 起拆成两层，Web 端支持「先预览再挑选入库」：
- search_sources：只检索与校验，对照账本标记重复，不写库；
- ingest_papers：把选中的候选入库，可附分组标签（tag）；
- search_and_ingest：两层组合（全自动模式），CLI/对话助手沿用。
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass, field, replace

from paper_agent.services.intent import optimize_query
from paper_agent.library import Library, PaperRecord
from paper_agent.models import Paper, normalize_title
from paper_agent.tools import SOURCE_MODULES, ToolResult, filter_valid_papers, search_source_tool

# 主题优化是 LLM 调用，实测偶发抖动到几十秒。给个硬上限：
# 超时就按原词直搜，不能让一次模型抖动把首屏拖死。
OPTIMIZE_TIMEOUT = 10.0
_optimize_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="query-optimize")

# 多源预取的总时间预算：任何单个源卡住都不能拖死整个首屏。
# 正常单源 1~3s；arXiv 最坏（connect 3s ×3 + 退避 0.5s ×2）约 10s，10s 能兜住。
PREFETCH_BUDGET = 10.0
# 多源同时检索时 arXiv 单独的时间上限。它一旦进入丢包期会把本该 2 秒出结果的
# 多源检索拖到 10 秒，所以只给它 6s（够两次连接尝试），失败就让其它源先出。
ARXIV_SHARED_BUDGET = 6.0



def _safe_optimize(query: str) -> dict:
    """带超时的查询优化；任何失败/超时都降级为「原样直搜」。"""
    future = _optimize_pool.submit(optimize_query, query)
    try:
        return future.result(timeout=OPTIMIZE_TIMEOUT)
    except Exception:
        future.cancel()
        return {"topics": [query.strip()], "year_from": None, "max_results": None, "optimized": False}


@dataclass
class Candidate:
    """一条检索候选。duplicate_of 非空表示库内已有（含同 DOI/同题）。"""

    paper: Paper
    duplicate_of: str | None = None


@dataclass
class PreviewResult:
    """检索预览（未写库）。degraded_sources：本次不可用的源名 → 原因。"""

    candidates: list[Candidate] = field(default_factory=list)
    total_hits: int = 0
    notes: list[str] = field(default_factory=list)
    plan: dict = field(default_factory=dict)
    source_hits: dict[str, int] = field(default_factory=dict)  # 源名 → 候选数（跨子查询累计）
    degraded_sources: dict[str, str] = field(default_factory=dict)  # 源名 → 故障原因（M15）


@dataclass
class SearchOutcome:
    """全自动检索入库的结果（search_sources + ingest_papers 的组合输出）。"""

    new_papers: list[PaperRecord] = field(default_factory=list)
    total_hits: int = 0
    notes: list[str] = field(default_factory=list)
    plan: dict = field(default_factory=dict)
    source_hits: dict[str, int] = field(default_factory=dict)


@dataclass
class IngestResult:
    new_papers: list[PaperRecord] = field(default_factory=list)
    duplicates: int = 0
    selected_ids: list[str] = field(default_factory=list)


def search_sources(
    query: str,
    *,
    lib: Library,
    cfg: dict,
    sources: str | list[str] = "openalex,europepmc,arxiv",
    max_results: int = 10,
    year_from: int | None = None,
    raw: bool = False,
    field: str = "all",
    author: str | None = None,
    sort: str = "relevance",
    min_citations: int | None = None,
    oa_only: bool = False,
    year_to: int | None = None,
) -> PreviewResult:
    """执行多源检索与校验，对照账本标记重复；不写库。未知数据源抛 ValueError。

    高级检索条件（M13）：field/author/sort/year_to 透传各源；min_citations 与
    oa_only 为跨源统一语义的后过滤（引用数未知按 0 计、全文以 pdf_urls 非空为准），
    不依赖单源能力，保证「同一条件在所有源上含义一致」。
    """
    if field not in ("all", "title", "abstract"):
        raise ValueError(f"非法匹配范围：{field}（all/title/abstract）")
    if sort not in ("relevance", "citations", "newest"):
        raise ValueError(f"非法排序：{sort}（relevance/citations/newest）")
    if min_citations is not None and min_citations < 0:
        raise ValueError("最低引用数不能为负")
    if year_from and year_to and year_from > year_to:
        raise ValueError(f"年份区间为空：{year_from} > {year_to}")
    if isinstance(sources, str):
        names = [s.strip().lower() for s in sources.split(",")]
    else:
        names = [s.strip().lower() for s in sources]
    names = [n for n in names if n]
    unknown = [n for n in names if n not in SOURCE_MODULES]
    if unknown:
        raise ValueError(f"未知数据源：{', '.join(unknown)}（可用：{', '.join(SOURCE_MODULES)}）")

    proxy = cfg.get("proxy", "") or ""
    source_cfg = cfg.get("sources", {}) or {}

    if raw:
        plan = {"topics": [query], "year_from": year_from, "max_results": None, "optimized": False}
    else:
        plan = _safe_optimize(query)
    eff_year = year_from or plan.get("year_from")
    eff_max = plan.get("max_results") or max_results

    result = PreviewResult(plan=plan)
    active_filters: list[str] = []
    if author:
        active_filters.append(f"作者 {author}")
    if field != "all":
        active_filters.append({"title": "仅标题", "abstract": "仅摘要"}[field])
    if min_citations:
        active_filters.append(f"最低被引 {min_citations}")
    if oa_only:
        active_filters.append("来源提供全文候选链接（尚未验证可下载）")
    if year_to:
        active_filters.append(f"年份 ≤ {year_to}")
    if active_filters:
        result.notes.append("过滤条件：" + " · ".join(active_filters))
    trimmed = 0

    seen: dict[str, str] = {}  # 去重键（doi 或归一化标题）→ 本次检索内的代表 id
    rendered: set[str] = set()  # 已渲染候选的代表 id（库内已有条目按其账本 id 计）

    def _post_filter(papers: list[Paper]) -> list[Paper]:
        """跨源统一后过滤：最低引用数 + 仅全文。返回过滤后的列表。"""
        nonlocal trimmed
        if min_citations is None and not oa_only:
            return papers
        kept = [
            p for p in papers
            if (min_citations is None or (p.citations or 0) >= min_citations)
            and (not oa_only or bool(p.pdf_urls))
        ]
        trimmed += len(papers) - len(kept)
        return kept

    # 查询词 × 数据源 全并行预取。3 个主题 × 3 个源串行要跑 9 次 HTTP，
    # 首屏能被拖到十几秒；这里只并发网络请求，去重与账本写入仍在主线程
    # 按「查询词外层、数据源内层」的固定顺序做，结果与串行版一致。
    prefetched: dict[tuple[str, str], ToolResult] = {}

    def _fetch_one(keyword: str | list[str], name: str) -> ToolResult:
        email = (source_cfg.get(name) or {}).get("email", "") or ""
        try:
            return search_source_tool(
                name, query=keyword, max_results=eff_max, year_from=eff_year,
                proxy=proxy, email=email,
                field=field, author=author, sort=sort,
                year_to=year_to, oa_only=oa_only,
            )
        except Exception as exc:  # 单源异常不能拖垮整轮检索
            return ToolResult(tool="search_papers", status="degraded",
                              error=f"{type(exc).__name__}: {exc}"[:200])

    def _prefetch(topics: list[str]) -> None:
        """查询词 × 数据源 全并行预取。

        两个关键取舍：
        1. arXiv 官方限速 1 req/3s，且对突发并发连接会静默丢包（表现为 connect
           超时）。所以它的多个检索词合并成一次 OR 请求，而不是每个词各打一次；
        2. 整体有 PREFETCH_BUDGET 预算，超时未返回的源按「本次不可用」降级，
           慢源不能把首屏拖死。
        """
        enabled = [n for n in names if (source_cfg.get(n) or {}).get("enabled", True)]
        if not enabled:
            return
        merged_arxiv = len(topics) > 1 and "arxiv" in enabled

        keys: list[tuple[str, str]] = []
        for topic in topics:
            for name in enabled:
                if merged_arxiv and name == "arxiv":
                    continue
                keys.append((topic, name))

        pool = ThreadPoolExecutor(max_workers=min(8, len(keys) + 1))
        try:
            futures = {k: pool.submit(_fetch_one, k[0], k[1]) for k in keys}
            arxiv_future = (
                pool.submit(_fetch_one, list(topics), "arxiv") if merged_arxiv else None
            )
            started = time.monotonic()

            def _settle(target: dict, key, source: str, future) -> None:
                budget = (
                    ARXIV_SHARED_BUDGET
                    if source == "arxiv" and len(enabled) > 1
                    else PREFETCH_BUDGET
                )
                remain = started + budget - time.monotonic()
                try:
                    target[key] = future.result(timeout=max(0.5, remain))
                except FuturesTimeout:
                    target[key] = ToolResult(
                        tool="search_papers", status="degraded",
                        error=f"{source} 响应超时（超过 {budget:.0f}s 预算），已跳过",
                    )

            for key, future in futures.items():
                _settle(prefetched, key, key[1], future)
            if arxiv_future is not None:
                holder: dict = {}
                _settle(holder, (topics[0], "arxiv"), "arxiv", arxiv_future)
                merged = holder[(topics[0], "arxiv")]
                prefetched[(topics[0], "arxiv")] = merged
                # 合并结果已含全部检索词的命中，其余词位补空结果占位，
                # 避免同一批论文被按词重复计一次 source_hits。
                for t in topics[1:]:
                    prefetched[(t, "arxiv")] = ToolResult(
                        tool="search_papers", status="ok", data=[]
                    )
        finally:
            # 不等待超时线程：它们会在自身 connect/read 超时后自然结束
            pool.shutdown(wait=False, cancel_futures=True)

    def _search_one(keyword: str) -> int:
        """对单个查询词跑全部源并就地去重，返回各源返回的候选总数。"""
        hits = 0
        for name in names:
            if not (source_cfg.get(name) or {}).get("enabled", True):
                result.notes.append(f"{name}：已在 config.yaml 停用，跳过")
                continue
            tool_result = prefetched.pop((keyword, name), None) or _fetch_one(keyword, name)
            if tool_result.status == "fatal":
                result.notes.append(f"{name}：{tool_result.error}")
                result.degraded_sources[name] = tool_result.error
                continue
            if tool_result.status != "ok":
                error = tool_result.error.lower()
                if name == "openalex" and any(s in error for s in ("429", "401", "403", "预算", "认证")):
                    hint = "检查 .env 中的 OPENALEX_API_KEY 及账号用量；预算耗尽需等待重置或调整额度"
                elif "429" in error:
                    hint = "来源限流，请稍后重试"
                elif any(s in error for s in ("401", "403")):
                    hint = "来源拒绝访问，请核对授权或使用其他来源"
                else:
                    hint = "可在 config.yaml 配置 proxy" if name == "arxiv" else "请检查网络或代理"
                result.notes.append(f"{name} 不可用（{tool_result.error}），已跳过——{hint}")
                result.degraded_sources[name] = tool_result.error
                continue
            papers, issues = filter_valid_papers(tool_result.data)
            result.notes.extend(f"结果校验拦截：{issue}" for issue in issues)
            papers = _post_filter(papers)
            hits += len(papers)
            result.source_hits[name] = result.source_hits.get(name, 0) + len(papers)
            for p in papers:
                dup_id = _duplicate_of(lib, seen, p)
                rep = dup_id or p.source_id
                if rep in rendered:
                    # 同一论文（同 DOI/同题/同 sid）不重复渲染：否则预览里
                    # 一次出现为「新候选」、一次出现为「库内已有」，互相矛盾
                    continue
                rendered.add(rep)
                result.candidates.append(Candidate(paper=p, duplicate_of=dup_id))
                if p.doi:
                    seen[f"doi:{p.doi}"] = rep
                seen[f"t:{normalize_title(p.title)}"] = rep
        return hits

    _prefetch(list(plan["topics"]))
    for topic in plan["topics"]:
        result.total_hits += _search_one(topic)

    # 优化后的检索词全军覆没 → 回退原始词重搜一轮。
    # 本轮已降级的源不参与回退：只勾了单个源（比如 arXiv）时，已经知道它超时/熔断，
    # 再打一遍只是把同样的等待重复给用户，体感上就是全流程凭空翻倍。
    if result.total_hits == 0 and plan.get("optimized"):
        usable = [n for n in names if n not in result.degraded_sources]
        if usable:
            result.notes.append("优化后的检索词没有结果，回退原始词重搜")
            names[:] = usable
            _prefetch([query])
            result.total_hits = _search_one(query)
        else:
            result.notes.append("所有数据源本轮均不可用，跳过回退重搜")
    if trimmed:
        result.notes.append(f"已按过滤条件剔除 {trimmed} 条不符合的结果")
    return result


def ingest_papers(
    papers: list[Paper],
    *,
    lib: Library,
    tag: str | None = None,
    commit: bool = True,
) -> IngestResult:
    """把选中的候选入库；再次对照账本去重（预览与入库之间库可能已变化）。"""
    out = IngestResult()
    for p in papers:
        duplicate_id = lib.find_duplicate(p)
        if duplicate_id and duplicate_id != p.source_id:
            p = replace(p, source_id=duplicate_id)
        is_new = lib.upsert_paper(p, tag=tag, commit=commit)
        if p.source_id not in out.selected_ids:
            out.selected_ids.append(p.source_id)
        if is_new:
            rec = lib.get(p.source_id)
            if rec:
                out.new_papers.append(rec)
        else:
            out.duplicates += 1
    return out


def search_and_ingest(
    query: str,
    *,
    lib: Library,
    cfg: dict,
    sources: str | list[str] = "openalex,europepmc,arxiv",
    max_results: int = 10,
    year_from: int | None = None,
    raw: bool = False,
    tag: str | None = None,
    field: str = "all",
    author: str | None = None,
    sort: str = "relevance",
    min_citations: int | None = None,
    oa_only: bool = False,
    year_to: int | None = None,
) -> SearchOutcome:
    """全自动模式：检索全部候选并全部入库（CLI `pa search` / 对话助手用）。"""
    preview = search_sources(
        query, lib=lib, cfg=cfg, sources=sources,
        max_results=max_results, year_from=year_from, raw=raw,
        field=field, author=author, sort=sort,
        min_citations=min_citations, oa_only=oa_only, year_to=year_to,
    )
    ingest = ingest_papers(
        [c.paper for c in preview.candidates],  # 重复项也传：upsert 幂等合并元数据
        lib=lib, tag=tag or query,
    )
    return SearchOutcome(
        new_papers=ingest.new_papers,
        total_hits=preview.total_hits,
        notes=preview.notes,
        plan=preview.plan,
        source_hits=preview.source_hits,
    )


def _duplicate_of(lib: Library, seen: dict[str, str], p: Paper) -> str | None:
    """先用本次会话的内存索引去重，再查账本（跨命令重复检索也不重复入库）。"""
    if p.doi and seen.get(f"doi:{p.doi}"):
        return seen[f"doi:{p.doi}"]
    tkey = f"t:{normalize_title(p.title)}"
    if seen.get(tkey):
        return seen[tkey]
    return lib.find_duplicate(p)

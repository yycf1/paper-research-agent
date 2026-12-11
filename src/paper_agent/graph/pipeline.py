"""LangGraph 一键流水线：search → select → download → parse → analyze → index。

设计对应 PLAN §9 M4：
- 断点续跑：不引入重型 checkpoint——每个阶段围绕 library.db 的状态决定
  「跳过还是执行」，各阶段独立提交，任何一步中断后重跑即从断点继续；
- 无人值守选文：年份过滤 + 按引用数取 top-N + 下载预算上限（config.yaml
  的 pipeline 节，CLI 可覆盖）；
- 状态转移规则统一在 services/lifecycle（此前本文件持有第二份规则副本）；
  这里的 run_* 只做「批处理策略」——目标筛选、预算、计数/警告聚合，
  阶段函数仍是普通函数，可脱离图直接测试/复用。
"""

from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from paper_agent import paths
from paper_agent import sources as source_registry
from paper_agent.config import load_config
from paper_agent.download import safe_dirname
from paper_agent.library import Library
from paper_agent.llm import chat, parse_json_reply
from paper_agent.services import lifecycle
from paper_agent.services.download_policy import cooldown_remaining
from paper_agent.sources import SourceUnavailable


class PipelineState(TypedDict):
    query: str
    params: dict  # max_per_source / top_n / year_from / download_budget
    stats: dict   # 各阶段计数
    notes: list[str]  # 降级与警告
    selected: list[str]  # 本轮选中的 source_id


def _default_params(cfg: dict) -> dict:
    p = cfg.get("pipeline", {}) or {}
    return {
        "max_per_source": 10,
        "top_n": p.get("top_n", 5),
        "year_from": p.get("year_from"),
        "download_budget": p.get("download_budget", 10),
    }


# ---------------------------------------------------------------------------
# 阶段 1：检索 + 无人值守选文
# ---------------------------------------------------------------------------


def run_search(
    lib: Library, cfg: dict, params: dict, *, query: str
) -> tuple[dict, list[str], list[str]]:
    """多源 raw 直搜合并去重入库（无人值守：不做查询优化），返回 (计数, 警告, 新入库 id)。"""
    proxy = cfg.get("proxy", "") or ""
    counts = {"searched": 0, "new": 0}
    notes: list[str] = []
    new_ids: list[str] = []
    for name, module in source_registry.enabled_source_modules(cfg).items():
        try:
            if name == "openalex":
                email = ((cfg.get("sources") or {}).get("openalex") or {}).get("email", "") or ""
                papers = module.search(query, params["max_per_source"], params.get("year_from"), proxy=proxy, email=email)
            else:
                papers = module.search(query, params["max_per_source"], params.get("year_from"), proxy=proxy)
        except SourceUnavailable as exc:
            notes.append(f"{name} 不可用，已降级跳过（{str(exc)[:60]}）")
            continue
        counts["searched"] += len(papers)
        for p in papers:
            if lib.find_duplicate(p):
                continue
            lib.upsert_paper(p, tag=query)  # 分组标签：哪次主题检索带进来的
            new_ids.append(p.source_id)
            counts["new"] += 1
    return counts, notes, new_ids


_SELECT_PROMPT = """你是论文选文助手。研究主题：{query}

候选论文（id | 标题 | 摘要截断）：
{papers}

为每篇论文打相关分 0-10（≥6 = 与主题相关）。只依据标题和摘要判断，不要编造。
只输出一个 JSON 对象：{{"scores": [{{"id": "论文id", "score": 7, "reason": "一句话理由"}}]}}
每篇论文都要有 reason。"""


def _relevance_scores(query: str, candidates: list, *, chat_fn) -> dict[str, tuple[int, str]]:
    """LLM 对候选论文打相关分，返回 {source_id: (score, reason)}；任何失败抛异常由上层降级。"""
    lines = []
    for r in candidates[:30]:
        abstract = (r.paper.abstract or "")[:200]
        lines.append(f"[{r.paper.source_id}] {r.paper.title} | {abstract}")
    reply, _usage = chat_fn(
        [{"role": "user", "content": _SELECT_PROMPT.format(query=query, papers="\n".join(lines))}],
        max_tokens=2000,
        temperature=0.0,
        thinking=False,  # 打分是简单任务，禁用思考防 tokens 被思考吃光
    )
    data = parse_json_reply(reply)
    known = {r.paper.source_id for r in candidates}
    scores: dict[str, tuple[int, str]] = {}
    for item in data.get("scores", []):
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "")
        if sid not in known:
            continue
        score = item.get("score")
        if not isinstance(score, (int, float)):
            continue
        score = max(0, min(10, int(score)))
        reason = str(item.get("reason") or "").strip()
        scores[sid] = (score, reason)
    return scores


def select_papers(lib: Library, params: dict, *, query: str = "", chat_fn=chat) -> tuple[list[str], str]:
    """无人值守选文：相关性预筛（LLM 可用时）→ 按（引用数↓, 年份↓）取 top_n。

    返回 (选中的 source_id 列表, 一句话选文理由)。预筛失败/候选不足时退化为
    纯引用数排序——打不上分的候选保守保留，宁可多读不可漏读。
    不改变落选论文的状态（留在库里可手动处理）。
    """
    year_from = params.get("year_from")
    top_n = params["top_n"]
    candidates = [
        r for r in lib.list(status="discovered")
        if year_from is None or (r.paper.year or 0) >= year_from
    ]
    candidates.sort(key=lambda r: (r.paper.citations or 0, r.paper.year or 0), reverse=True)

    if len(candidates) <= top_n:
        return (
            [r.paper.source_id for r in candidates],
            f"候选 {len(candidates)} 篇未超过 top_n={top_n}，全部保留",
        )

    filtered_note = ""
    if query:
        try:
            scores = _relevance_scores(query, candidates, chat_fn=chat_fn)
            relevant = [r for r in candidates if scores.get(r.paper.source_id, (10, ""))[0] >= 6]
            if relevant:
                reasons = [
                    reason for r in relevant
                    if (reason := scores.get(r.paper.source_id, (0, ""))[1])
                ]
                example = "；".join(reasons[:2])
                filtered_note = (
                    f"相关性预筛 {len(candidates)}→{len(relevant)} 篇"
                    + (f"（如：{example}）" if example else "")
                )
                candidates = relevant
        except Exception:
            filtered_note = "相关性预筛不可用（LLM 失败），按引用数直接选"

    selected = [r.paper.source_id for r in candidates[:top_n]]
    reason = filtered_note or "按引用数直接选"
    reason += f"，按引用数取前 {top_n} 篇"
    return selected, reason


# ---------------------------------------------------------------------------
# 阶段 2~5：批处理策略（单篇规则在 lifecycle）
# ---------------------------------------------------------------------------


def run_download(lib: Library, cfg: dict, params: dict, *, selected: list[str]) -> tuple[dict, list[str]]:
    """下载 selected 中 discovered 且有 OA 链接的论文（受预算限制）。

    预算结余回填：selected 全是「仅摘要」时预算会白白浪费——按引用数从
    库内其余 discovered 且有 OA 链接的论文继续下载，直到预算用完。
    冷却中的论文（上次失败距今不足退避时间）跳过且不消耗预算——无人值守
    批跑不该对死地址反复烧请求；显式重试走 Web 任务记录或 CLI 指定 id。
    """
    counts = {"downloaded": 0, "download_failed": 0, "abstract_only": 0, "cooldown_skipped": 0}
    notes: list[str] = []
    budget = params.get("download_budget") or 0

    def _try(rec) -> bool:
        """下载一篇；返回是否消耗了预算（无 OA 链接不消耗）。"""
        nonlocal budget
        if not rec.paper.pdf_urls:
            return False
        if budget <= 0:
            return False
        budget -= 1
        result = lifecycle.stage_download(rec.paper.source_id, cfg, lib)
        if result.status == "ok":
            counts["downloaded"] += 1
        else:
            counts["download_failed"] += 1
        return True

    budget_exhausted = False
    for sid in selected:
        rec = lib.get(sid)
        if rec is None or rec.status != "discovered":
            continue  # 已下载/已处理：断点续跑跳过
        if not rec.paper.pdf_urls:
            counts["abstract_only"] += 1
            continue
        if cooldown_remaining(rec).total_seconds() > 0:
            counts["cooldown_skipped"] += 1
            continue
        if not _try(rec):
            budget_exhausted = True
            break
    # 结余回填：其余 discovered 且有 OA 链接的，按引用数继续
    if budget > 0:
        remaining = [r for r in lib.list(status="discovered") if r.paper.pdf_urls and r.paper.source_id not in selected]
        remaining.sort(key=lambda r: (r.paper.citations or 0, r.paper.year or 0), reverse=True)
        filled = 0
        for rec in remaining:
            if budget <= 0:
                break
            if cooldown_remaining(rec).total_seconds() > 0:
                counts["cooldown_skipped"] += 1
                continue
            if _try(rec):
                filled += 1
        if filled:
            notes.append(f"选中论文多为仅摘要，预算结余回填下载了 {filled} 篇其余高引论文")
    if counts["cooldown_skipped"]:
        notes.append(f"{counts['cooldown_skipped']} 篇处于失败冷却期，本轮跳过未消耗预算（可在 Web 任务记录显式重试）")
    if budget_exhausted:
        notes.append("下载预算耗尽，剩余论文未尝试（可调大 pipeline.download_budget）")
    return counts, notes


def run_parse(lib: Library, cfg: dict) -> tuple[dict, list[str]]:
    """解析批处理：全生命周期扫描，过期产物自动重解析（规则在 lifecycle.stage_parse）。"""
    counts = {"parsed": 0, "parse_failed": 0}
    notes: list[str] = []
    targets = (lib.list(status="downloaded") + lib.list(status="parsed")
               + lib.list(status="analyzed") + lib.list(status="indexed"))
    for rec in targets:
        result = lifecycle.stage_parse(rec.paper.source_id, cfg, lib)
        if result.status == "ok":
            counts["parsed"] += 1
        elif result.status == "failed":
            counts["parse_failed"] += 1
            notes.append(f"{rec.paper.title[:36]}… {result.detail}")
    return counts, notes


def run_analyze(lib: Library, cfg: dict) -> tuple[dict, list[str]]:
    """知识提取批处理：parsed → analyzed（规则/修复路径在 lifecycle.stage_analyze）。

    LLM 配置缺失（RuntimeError）属环境问题，直接放弃本阶段而不是逐篇撞墙。
    """
    counts = {"analyzed": 0, "analyze_failed": 0, "analyze_tokens": 0, "report_repaired": 0}
    notes: list[str] = []
    targets = lib.list(status="parsed") + lib.list(status="analyzed") + lib.list(status="indexed")
    if not targets:
        return counts, notes
    try:
        lifecycle.chat([{"role": "user", "content": "OK"}], max_tokens=8)
    except RuntimeError as exc:
        return counts, [f"知识提取跳过：{exc}"]
    except Exception as exc:
        return counts, [f"知识提取跳过：LLM 平台不可达（{str(exc)[:80]}）"]
    for rec in targets:
        sid = rec.paper.source_id
        try:
            result = lifecycle.stage_analyze(sid, cfg, lib)
        except RuntimeError as exc:
            return counts, notes + [f"知识提取中止：{exc}"]
        if result.status == "ok":
            counts["analyzed"] += 1
            counts["analyze_tokens"] += result.tokens
            if result.repaired:
                counts["report_repaired"] += 1
                notes.append(f"{sid} 复用已有 experiment.json，仅重生成报告")
        elif result.status == "failed":
            counts["analyze_failed"] += 1
            notes.append(f"{rec.paper.title[:36]}… {result.detail}")
    return counts, notes


def run_index(lib: Library, cfg: dict, *, selected: list[str]) -> tuple[dict, list[str]]:
    """全文索引 parsed/analyzed 状态论文；本轮选中但无全文的论文补摘要块。

    状态语义：indexed 严格表示「分析 + 索引都完成」（规则在 lifecycle.stage_index）。
    parsed（含分析失败带 error）论文照样入索引保证 RAG 可检索，但保持 parsed——
    `pa analyze` 的重试扫描仍能找到它们，错误痕迹也不被抹掉。
    """
    counts = {"indexed": 0, "index_chunks": 0, "abstract_indexed": 0}
    notes: list[str] = []
    store = lifecycle.VectorStore(paths.vector_dir(cfg))
    for rec in lib.list(status="parsed") + lib.list(status="analyzed") + lib.list(status="indexed"):
        sid = rec.paper.source_id
        if not (paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md").exists():
            continue  # 无全文：不强行索引（摘要回填只针对本轮 selected）
        result = lifecycle.stage_index(sid, cfg, lib, store=store, mode="fulltext")
        if result.status == "ok":
            counts["indexed"] += 1
            counts["index_chunks"] += result.chunks
        elif result.status == "failed":
            notes.append(f"{sid} {result.detail}")
    # 本轮选中但无全文的：摘要单块入库，不改状态机
    for sid in selected:
        rec = lib.get(sid)
        if rec is None or rec.status != "discovered":
            continue
        if not rec.paper.abstract.strip():
            continue
        result = lifecycle.stage_index(sid, cfg, lib, store=store, mode="abstract")
        if result.status == "ok":
            counts["abstract_indexed"] += 1
    return counts, notes


# ---------------------------------------------------------------------------
# 图装配：节点薄封装（各自开关 Library，阶段间以 library.db 状态衔接）
# ---------------------------------------------------------------------------


def build_pipeline_graph():
    graph = StateGraph(PipelineState)

    def _node(stage):
        def _fn(state: PipelineState) -> dict:
            cfg = load_config()
            lib = paths.library(cfg)
            try:
                if stage == "search":
                    counts, notes, _new_ids = run_search(lib, cfg, state["params"], query=state["query"])
                    selected, reason = select_papers(
                        lib, {**_default_params(cfg), **state["params"]}, query=state["query"],
                    )
                    return {
                        "stats": {**state["stats"], **counts, "selected_n": len(selected)},
                        "notes": state["notes"] + notes + [f"选文：{reason}"],
                        "selected": selected,
                    }
                fn = {
                    "download": lambda: run_download(lib, cfg, state["params"], selected=state["selected"]),
                    "parse": lambda: run_parse(lib, cfg),
                    "analyze": lambda: run_analyze(lib, cfg),
                    "index": lambda: run_index(lib, cfg, selected=state["selected"]),
                }[stage]
                counts, notes = fn()
                return {"stats": {**state["stats"], **counts}, "notes": state["notes"] + notes}
            finally:
                lib.close()

        return _fn

    for stage in ("search", "download", "parse", "analyze", "index"):
        graph.add_node(stage, _node(stage))
    graph.add_edge(START, "search")
    for a, b in zip(("search", "download", "parse", "analyze"), ("download", "parse", "analyze", "index")):
        graph.add_edge(a, b)
    graph.add_edge("index", END)
    return graph.compile()


def run_pipeline(query: str, params: dict | None = None) -> PipelineState:
    """执行全链路；params 覆盖 config.yaml 的 pipeline 节。"""
    cfg = load_config()
    merged = {**_default_params(cfg), **(params or {})}
    return build_pipeline_graph().invoke(
        {"query": query, "params": merged, "stats": {}, "notes": [], "selected": []}
    )
